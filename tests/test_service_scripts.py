import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def shell(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def install(tmp_path):
    root = tmp_path / "installation with spaces"
    for directory in ("scripts", "deploy"):
        shutil.copytree(ROOT / directory, root / directory)
    tools = tmp_path / "bin"
    shell(tools / "uname", 'echo "$KERNEL"')
    shell(tools / "id", "echo 501")
    shell(tools / "systemctl", "exit 4")
    shell(tools / "sudo", 'echo sudo >> calls; exec "$@"')
    shell(tools / "launchctl", "exit 1")
    shell(
        root / ".venv/bin/yia",
        """
        case "$1" in
            status)
                if [ -f running ]; then echo 'running pid=123'; else echo stopped; exit 1; fi ;;
            start)
                echo start >> calls
                if [ ! -f data/tls/worker.json ]; then
                    [ "$TELEGRAM_BOT_TOKEN" = '$(touch unsafe)' ] || exit 2
                    [ "$YIA_HOST_NAME" = myhost ] || exit 2
                fi
                touch running ;;
            stop) echo stop >> calls; rm -f running ;;
            *) exit 2 ;;
        esac
        """,
    )

    def run(platform, action, expected=0, **env):
        result = subprocess.run(
            [root / "scripts" / platform / (action + ".sh")],
            cwd=tmp_path,
            env={
                "PATH": f"{tools}:/usr/bin:/bin",
                "HOME": str(tmp_path),
                "KERNEL": "Linux" if platform == "linux" else "Darwin",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == expected, result
        return result.stdout.strip()

    return root, tools, run


@pytest.mark.parametrize("platform", ["linux", "macos"])
def test_local_scripts(install, platform):
    root, _, run = install
    assert run(platform, "status", 1) == "stopped"
    run(platform, "start", 2)
    (root / ".env").write_bytes(b"TELEGRAM_BOT_TOKEN=$(touch unsafe)\r\nYIA_HOST_NAME=myhost")
    assert run(platform, "start") == "running pid=123"
    assert not (root / "unsafe").exists()
    (root / ".env").unlink()
    assert run(platform, "start") == run(platform, "status") == "running pid=123"
    assert run(platform, "stop") == "stopped"
    assert run(platform, "status", 1) == "stopped"
    assert (root / "calls").read_text().splitlines() == ["start", "stop"]
    (root / "data/tls").mkdir(parents=True)
    (root / "data/tls/worker.json").write_text("{}")
    assert run(platform, "start") == "running pid=123"
    run(platform, "stop", 2, KERNEL="wrong")
    assert run(platform, "status") == "running pid=123"


def test_invalid_env_and_failed_service_do_not_start_a_local_bot(install):
    root, tools, run = install
    (root / ".env").write_text("YIA_BAD KEY=value\n")
    run("macos", "start", 2)
    shell(tools / "systemctl", 'if [ "$2" = show ]; then pwd -P; else exit 5; fi')
    run("linux", "start", 5)
    assert not (root / "running").exists()
    assert (root / "calls").read_text().splitlines() == ["sudo"]


@pytest.mark.parametrize("scope", ["--system", "--user"])
def test_linux_uses_installed_unit(install, scope):
    root, tools, run = install
    shell(
        tools / "systemctl",
        """
        [ "$1" = "$SCOPE" ] || exit 4
        case "$2" in
            show) pwd -P ;;
            start|stop) echo "$2 $3" >> calls ;;
            --no-pager) echo "$4 $5" ;;
            *) exit 2 ;;
        esac
        """,
    )
    for action in ("start", "status"):
        assert run("linux", action, SCOPE=scope) == "status yia.service"
    run("linux", "stop", SCOPE=scope)
    sudo = ["sudo"] if scope == "--system" else []
    assert (root / "calls").read_text().splitlines() == [
        *sudo,
        "start yia.service",
        *sudo,
        "stop yia.service",
    ]


def test_macos_uses_registered_agent_and_reports_actual_process(install, tmp_path):
    root, tools, run = install
    plist = tmp_path / "Library/LaunchAgents/com.movingwoo.yia.plist"
    plist.parent.mkdir(parents=True)
    plist.touch()
    shell(tools / "plutil", "pwd -P")
    shell(
        tools / "launchctl",
        """
        case "$1" in
            print) test -f loaded ;;
            bootstrap) test "$2" = gui/501 && test -f "$3" || exit 2; touch loaded running ;;
            kickstart) test "$2" = gui/501/com.movingwoo.yia || exit 2; touch running ;;
            bootout) test "$2" = gui/501/com.movingwoo.yia || exit 2; rm loaded running ;;
            *) exit 2 ;;
        esac
        echo "$1" >> calls
        """,
    )
    run("macos", "start")
    (root / "running").unlink()
    assert run("macos", "status", 1) == "stopped"
    run("macos", "start")
    run("macos", "stop")
    assert (root / "calls").read_text().splitlines() == [
        "bootstrap",
        "print",
        "kickstart",
        "print",
        "bootout",
    ]
