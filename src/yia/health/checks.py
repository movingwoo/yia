import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from importlib.metadata import distribution, version
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from yia.core.models import ExecutionProfile, Route, SessionKey

from .catalog import changes, snapshot
from .metrics import anomalies

log = logging.getLogger(__name__)


def compare_hosts(directory: Path, host, release, now):
    peer = "mac" if host == "linux" else "linux"
    try:
        with NamedTemporaryFile("w", dir=directory, delete=False) as tmp:
            json.dump({"release": release, "at": now.isoformat()}, tmp)
        Path(tmp.name).replace(directory / f"{host}.json")
        remote = json.loads((directory / f"{peer}.json").read_text())
        if now - datetime.fromisoformat(remote["at"]) > timedelta(hours=48):
            return [f"{peer} 버전 기록이 48시간 넘게 갱신되지 않았어요."]
        if not re.fullmatch(r"[\w.+-]{1,80}", remote["release"]):
            raise ValueError
        if remote["release"] != release:
            return [f"버전 불일치 · {host} {release} / {peer} {remote['release']}"]
    except (KeyError, OSError, TypeError, ValueError):
        return [f"{peer} 버전 정보를 확인할 수 없어요."]
    return []


async def cli_version(path):
    proc = await asyncio.create_subprocess_exec(
        str(path), "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), 10)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return stdout.decode().strip()[:80] if not proc.returncode else "unavailable"


async def versions():
    result = {name: version(name) for name in ("yia", "openai-codex", "claude-agent-sdk")}
    for name, dist, binary in (
        ("codex", "openai-codex-cli-bin", "codex_cli_bin/bin/codex"),
        ("claude", "claude-agent-sdk", "claude_agent_sdk/_bundled/claude"),
    ):
        try:
            result[name] = await cli_version(distribution(dist).locate_file(binary))
        except (OSError, TimeoutError):
            result[name] = "unavailable"
    return result


class HealthCheck:
    def __init__(self, settings, store, service, notify):
        self.cfg, self.store, self.service, self.notify = settings, store, service, notify

    def changed(self, key, value):
        before = self.store.state(key)
        self.store.set_state(key, value)
        return before is not None and before != value

    async def github(self, now):
        if not self.cfg.repository:
            return []
        alerts = []
        headers = {"Accept": "application/vnd.github+json"}
        if self.cfg.github_token:
            headers["Authorization"] = "Bearer " + self.cfg.github_token
        url = f"https://api.github.com/repos/{self.cfg.repository}/"
        async with httpx.AsyncClient(base_url=url, headers=headers, timeout=12) as client:
            for path, label in (
                ("actions/workflows/nightly.yml/runs?status=success&per_page=1", "nightly"),
                ("releases/latest", "release"),
                ("issues?labels=yia-nightly&state=open", "issue"),
            ):
                try:
                    response = await client.get(path)
                    if label == "release" and response.status_code == 404:
                        continue
                    payload = response.raise_for_status().json()
                    if label == "nightly":
                        runs = payload["workflow_runs"]
                        if not runs or now - datetime.fromisoformat(
                            runs[0]["updated_at"]
                        ) > timedelta(hours=48):
                            alerts.append("nightly 성공 기록이 48시간 넘게 없어요.")
                    if label == "release":
                        tag = payload["tag_name"]
                        if self.changed("latest_release", tag):
                            alerts.append(f"새 릴리스 {tag}")
                    if label == "issue" and payload:
                        number = str(max(row["number"] for row in payload))
                        if self.store.state("last_issue") != number:
                            alerts.append(
                                f"https://github.com/{self.cfg.repository}/issues/{number}"
                            )
                            self.store.set_state("last_issue", number)
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    alerts.append(f"GitHub {label} 점검 실패")
        return alerts

    async def model_changes(self, name):
        key = f"catalog.{name}"
        try:
            current = snapshot(await self.service.list_models(name))
            previous = self.store.state(key)
            alerts = changes(name, json.loads(previous) if previous else None, current)
            self.store.set_state(key, json.dumps(current, sort_keys=True))
        except Exception as exc:
            return [f"{name} 모델 목록 점검 실패 ({type(exc).__name__})"]
        if alerts:
            alerts.append(f"/use {name} 후 /model 로 선택을 확인하세요.")
        return alerts

    async def canary(self, name):
        profile = ExecutionProfile(
            "scheduled", self.cfg.runtime / "jobs", False, "disabled", False, ephemeral=True
        )
        route = Route(SessionKey("health", name), name, profile)
        prompt = "Reply only YIA_OK in plain text. Do not use tools."
        alerts = []
        try:
            async with asyncio.timeout(120):
                result = await self.service.turn(route, prompt)
            if result.text.strip() != "YIA_OK":
                alerts.append(f"{name} 평문 응답 불일치")
            baseline = self.store.state("baseline." + name)
            if result.input_tokens:
                if not baseline:
                    self.store.set_state("baseline." + name, str(result.input_tokens))
                elif abs(result.input_tokens / int(baseline) - 1) > 0.30:
                    alerts.append(f"{name} 카나리 입력 토큰 기준선 대비 30% 초과 변동")
            else:
                alerts.append(f"{name} 카나리 사용량 누락")
            backend = self.service.registry.providers[name]
            if not await backend.read_only_policy(profile):
                alerts.append(f"{name} 금지 도구 정책 오류")
        except Exception as exc:
            alerts.append(f"{name} 카나리 실패 ({type(exc).__name__})")
        return alerts

    async def check(self, now):
        current = await versions()
        log.info("versions %s", current)
        alerts = []
        if self.cfg.version_dir:
            alerts.extend(
                await asyncio.to_thread(
                    compare_hosts, self.cfg.version_dir, self.cfg.host, current["yia"], now
                )
            )
        for name, value in current.items():
            if self.changed("version." + name, value) or value == "unavailable":
                alerts.append(f"{name} 버전 {value}")
        day = now.astimezone(self.cfg.timezone).date().isoformat()
        signature = day + json.dumps(current, sort_keys=True)
        if self.store.state("daily") != signature:
            for name in self.service.registry.providers:
                alerts.extend(await self.model_changes(name))
                alerts.extend(await self.canary(name))
            alerts.extend(anomalies(self.store, now))
            alerts.extend(await self.github(now))
            self.store.set_state("daily", signature)
        last = self.store.state("last_summary")
        if not last:
            self.store.set_state("last_summary", now.isoformat())
        elif now - datetime.fromisoformat(last) >= timedelta(days=7):
            alerts.append("주간 점검 완료 · " + " / ".join(f"{k} {v}" for k, v in current.items()))
            self.store.set_state("last_summary", now.isoformat())
        if alerts:
            await self.notify("\n".join(alerts))

    async def run(self, shutdown):
        previous = None
        while not shutdown.is_set():
            now = datetime.now(UTC)
            day = now.astimezone(self.cfg.timezone).date()
            if day != previous:
                try:
                    await self.check(now)
                    previous = day
                except Exception as exc:
                    log.error("health_failed type=%s", type(exc).__name__)
            await asyncio.sleep(60)
