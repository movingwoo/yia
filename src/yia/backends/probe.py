"""Exercise the bundled CLI sandbox without a model, network, or operator credentials."""

import asyncio
import json
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory

from yia.workspace import codex_permissions


async def probe(writable=False, *, dm=False):
    binary = distribution("openai-codex-cli-bin").locate_file("codex_cli_bin/bin/codex")
    mode = "workspace-write" if writable else "read-only"
    # A failed launch is distinct from a successfully denied file operation.
    script = """
    if /usr/bin/touch inside 2>/dev/null; then echo yes; else echo no; fi
    if /usr/bin/touch ../outside 2>/dev/null; then echo yes; else echo no; fi
    """
    with TemporaryDirectory(prefix="yia-probe-") as directory:
        home = await asyncio.to_thread(Path(directory).resolve)
        root = home / "project"
        root.mkdir()
        args = [
            "-c",
            f'sandbox_mode="{mode}"',
            "-c",
            "sandbox_workspace_write.exclude_slash_tmp=true",
            "-c",
            "sandbox_workspace_write.exclude_tmpdir_env_var=true",
            "-c",
            "sandbox_workspace_write.network_access=false",
        ]
        if dm:
            config = codex_permissions(root)
            name = config["default_permissions"]
            rules = config["permissions"][name]["filesystem"]
            (home / "config.toml").write_text(
                f"[permissions.{name}.network]\nenabled = false\n[permissions.{name}.filesystem]\n"
                + "".join(f"{json.dumps(k)} = {json.dumps(v)}\n" for k, v in rules.items())
            )
            args = ["-P", name]
            (home / "sibling").write_text("private")
            (root / ".env").write_text("private")
            (root / "source").write_text("code")
            script += """
            /bin/cat source >/dev/null || exit 1
            if /bin/cat .env >/dev/null 2>&1 || /bin/cat ../sibling >/dev/null 2>&1; then exit 1; fi
            """
        proc = await asyncio.create_subprocess_exec(
            str(binary),
            "sandbox",
            *args,
            "--",
            "/bin/sh",
            "-c",
            script,
            cwd=root,
            env={"HOME": str(home), "CODEX_HOME": str(home), "PATH": "/usr/bin:/bin"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 15)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        expected = [b"yes" if writable else b"no", b"no"]
        return (
            proc.returncode == 0
            and out.splitlines() == expected
            and (root / "inside").exists() == writable
            and not (home / "outside").exists()
        )


async def main():
    for writable in (False, True):
        if not await probe(writable):
            raise SystemExit("Codex sandbox verification failed")
    if not await probe(True, dm=True):
        raise SystemExit("Codex DM workspace verification failed")
    print("Codex read-only, workspace-write and DM workspace checks passed")


if __name__ == "__main__":
    asyncio.run(main())
