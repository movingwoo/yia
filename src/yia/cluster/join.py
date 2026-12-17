"""Interactive worker enrollment. The invite is read from stdin, never argv."""

import asyncio
import getpass
import json
import os
import platform
import re
import socket
import sys
from pathlib import Path

from yia import lifecycle
from yia.settings import HOST_NAME, Settings, worker_environment

from . import tls
from .link import VERSION, Link, policy
from .pairing import decode, exchange


class ProvisionError(Exception):
    """The hub approved the request, but the worker could not finish provisioning."""


def system_name():
    system = platform.system()
    if system == "Linux":
        try:
            system = platform.freedesktop_os_release()["PRETTY_NAME"]
        except (OSError, KeyError):
            pass
    elif system == "Darwin":
        system = "macOS " + platform.mac_ver()[0]
    return re.sub(r"[^A-Za-z0-9 ._()-]", "", system)[:64] or "Unknown"


async def provision(root, address, port, name):
    # Retrieve the Telegram routing policy only after proving both identities via mTLS.
    ctx, expected = tls.worker_context(root)
    async with asyncio.timeout(10):
        reader, writer = await asyncio.open_connection(
            address, port, ssl=ctx, server_hostname=tls.SERVER_NAME, ssl_shutdown_timeout=2
        )
        link = Link(reader, writer)
        try:
            if link.peer != expected:
                raise ValueError
            await link.send(version=VERSION, host=name, provision=True)
            response = await link.receive()
            if response.get("version") != VERSION:
                raise ValueError
            users, group, general, notify = response["policy"]
            profile = {
                "YIA_HOST_NAME": name,
                "YIA_HUB_ADDRESS": address,
                "YIA_HUB_PORT": str(port),
                "TELEGRAM_ALLOWED_USER_IDS": ",".join(map(str, users)),
                "YIA_GROUP_ID": str(group),
                "YIA_GENERAL_TOPIC_ID": str(general),
                "YIA_NOTIFY_TARGET": notify,
            }
            cfg = Settings.load(worker_environment(os.environ, profile))
            if policy(cfg) != response["policy"] or cfg.host != name:
                raise ValueError("등록한 워커와 로컬 설정 불일치")
            tls.atomic_write(root / "worker.json", json.dumps(profile).encode())
        finally:
            await link.close()


async def enroll(value, root=tls.ROOT):
    address, port, requested, pin = decode(value)
    name = (
        os.environ.get("YIA_HOST_NAME") or requested or socket.gethostname().split(".")[0].lower()
    )
    if not HOST_NAME.fullmatch(name) or (requested and requested != name):
        raise ValueError("워커 이름 불일치")
    address = os.environ.get("YIA_HUB_ADDRESS") or address
    port = int(os.environ.get("YIA_HUB_PORT") or port)
    if not 0 < port <= 65535:
        raise ValueError
    tls.ensure_local(root)
    tls.context(False, root)
    fingerprint = tls.pin(tls.read_cert(root / "local.crt")).hex()[:16]
    print(
        f"호스트명 {name} · 키 지문 {fingerprint}\nTelegram DM에서 확인 후 허용하세요.", flush=True
    )
    await exchange(root, address, port, name, pin, invitation=value, system=system_name())
    try:
        await provision(root, address, port, name)
    except (OSError, ValueError, TypeError, EOFError, KeyError, tls.CertificateError) as exc:
        raise ProvisionError(name) from exc
    return name


def join():
    if lifecycle.running_pid():
        print("먼저 이 호스트의 YIA를 중지하세요.")
        return 2
    if os.environ.get("YIA_MODE", "worker") != "worker":
        print("워커에서만 등록할 수 있습니다. YIA_MODE=worker 설정을 확인하세요.")
        return 2
    try:
        if sys.stdin.isatty():
            value = getpass.getpass("Telegram /pair 등록 코드 입력 (숨김) ")
        else:
            value = sys.stdin.readline(601)
        persona = Path("config/persona.md")
        if not os.getenv("YIA_PERSONA_FILE") and not persona.exists():
            example = Path("config/persona.example.md").read_text()
            with persona.open("x") as file:
                file.write(example)
        name = asyncio.run(enroll(value.strip()))
    except ProvisionError as exc:
        print(
            f"허브 승인 후 로컬 설정 실패. 설정 확인 후 /unpair {exc} 명령으로 해제하고 다시 등록하세요."
        )
        return 2
    except (EOFError, TimeoutError):
        print("등록 요청이 만료됐거나 연결이 끊겼습니다. /hosts 확인 후 새 코드를 발급하세요.")
        return 2
    except (OSError, ValueError, TypeError, KeyError, tls.CertificateError) as exc:
        print(
            f"등록 실패 ({type(exc).__name__}). 승인 여부, 코드, 허브 연결 및 로컬 설정을 확인하세요."
        )
        return 2
    result = lifecycle.start()
    if result == 0:
        print(f"[{name}] 등록 완료. 워커를 시작했습니다. /hosts 로 접속을 확인하세요.")
    else:
        print("등록 완료. 워커 기동 실패. runtime/yia.log를 확인하세요.")
    return result
