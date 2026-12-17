"""Exercise the bundled CLI sandbox without a model, network, or operator credentials."""

import asyncio
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory


async def probe(writable=False):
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
        proc = await asyncio.create_subprocess_exec(
            str(binary),
            "sandbox",
            "-c",
            f'sandbox_mode="{mode}"',
            "-c",
            "sandbox_workspace_write.exclude_slash_tmp=true",
            "-c",
            "sandbox_workspace_write.exclude_tmpdir_env_var=true",
            "-c",
            "sandbox_workspace_write.network_access=false",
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
    print("Codex read-only and workspace-write checks passed")


if __name__ == "__main__":
    asyncio.run(main())
