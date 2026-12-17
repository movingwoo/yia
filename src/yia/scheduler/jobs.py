import re
import shlex
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from yia.core.models import Refused


@dataclass(frozen=True)
class Job:
    name: str
    kind: str
    schedule: str
    timezone: str
    payload: str
    provider: str | None
    target: str
    next_run_at: str
    once_only: bool = False
    keep_context: bool = False


def next_due(spec, zone, now):
    return croniter(spec, now.astimezone(ZoneInfo(zone))).get_next(datetime).astimezone(UTC)


def latest_due(job, now):
    if job["once_only"]:
        return datetime.fromisoformat(job["next_run_at"])
    local = now.astimezone(ZoneInfo(job["timezone"])) + timedelta(microseconds=1)
    return croniter(job["schedule"], local).get_prev(datetime).astimezone(UTC)


def reminder(args, cfg, now):
    when, _, payload = args.strip().partition(" ")
    local = now.astimezone(cfg.timezone)
    try:
        if re.fullmatch(r"\d\d:\d\d", when):
            due = datetime.combine(
                local.date(), datetime.strptime(when, "%H:%M").time(), cfg.timezone
            )
            if due <= local:
                due += timedelta(days=1)
        else:
            due = datetime.fromisoformat(when)
            if not due.tzinfo:
                due = due.replace(tzinfo=cfg.timezone)
        if not payload.strip() or due <= now:
            raise ValueError
    except (ValueError, OverflowError) as exc:
        raise Refused("/remind HH:MM 내용 또는 /remind YYYY-MM-DDTHH:MM 내용") from exc
    due = due.astimezone(cfg.timezone)
    return Job(
        "remind-" + uuid4().hex[:8],
        "reminder",
        due.strftime("%M %H %d %m *"),
        cfg.timezone.key,
        payload.strip(),
        None,
        cfg.notify,
        due.astimezone(UTC).isoformat(),
        True,
    )


def recurring(args, cfg, now):
    try:
        name, expr, *args = shlex.split(args)
        if len(expr.split()) == 1:
            expr = " ".join([expr] + args[:4])
            args = args[4:]
        if len(expr.split()) != 5 or not re.fullmatch(r"[\w.-]{1,64}", name):
            raise ValueError
        provider = None
        zone = cfg.timezone.key
        keep = False
        kind = "prompt"
        while args and args[0].startswith("--"):
            option = args.pop(0)
            if option == "--keep":
                keep = True
            elif option == "--reminder":
                kind = "reminder"
            elif option.startswith("--provider="):
                provider = option.partition("=")[2]
                if provider not in cfg.providers:
                    raise Refused("사용할 수 없는 백엔드예요.")
            elif option.startswith("--timezone="):
                zone = option.partition("=")[2]
            else:
                raise ValueError
        payload = " ".join(args)
        if not payload.strip() or (kind == "reminder" and (provider or keep)):
            raise ValueError
        due = next_due(expr, zone, now)
        return Job(
            name, kind, expr, zone, payload, provider, cfg.notify, due.isoformat(), False, keep
        )
    except (ValueError, OverflowError, KeyError, ZoneInfoNotFoundError, TypeError) as exc:
        raise Refused(
            '/job add 이름 "0 8 * * *" [--provider=codex] [--timezone=Asia/Seoul] [--keep] 내용'
        ) from exc


class Jobs:
    def __init__(self, cfg, store):
        self.cfg, self.store = cfg, store

    def command(self, cmd, args, now=None):
        now = now or datetime.now(UTC)
        if cmd == "jobs":
            lines = []
            for row in self.store.jobs():
                due = (
                    datetime.fromisoformat(row["next_run_at"]).astimezone(ZoneInfo(row["timezone"]))
                    if row["next_run_at"]
                    else None
                )
                status = due.strftime("%Y-%m-%d %H:%M %Z") if row["enabled"] and due else "중지"
                provider = (
                    row["provider"] or self.cfg.scheduled if row["kind"] == "prompt" else "reminder"
                )
                lines.append(f"{row['name']} · {provider} · {row['schedule']} · {status}")
            return "\n".join(lines) or "등록된 작업이 없어요."
        action, _, detail = args.strip().partition(" ")
        if cmd == "remind" or action == "add":
            job = (
                reminder(args, self.cfg, now)
                if cmd == "remind"
                else recurring(detail, self.cfg, now)
            )
            self.store.add_job(job)
            local = datetime.fromisoformat(job.next_run_at).astimezone(ZoneInfo(job.timezone))
            return f"{job.name} 등록 · {local:%Y-%m-%d %H:%M %Z}"
        if action in {"rm", "pause", "resume"} and detail.strip():
            row = self.store.find_job(detail.strip())
            if not row:
                raise Refused("해당 작업이 없어요.")
            due = row["next_run_at"]
            if action == "resume":
                if row["once_only"]:
                    if not due or datetime.fromisoformat(due) <= now:
                        raise Refused("이미 지난 리마인더예요.")
                else:
                    due = next_due(row["schedule"], row["timezone"], now).isoformat()
            self.store.update_job(row["job_id"], action, due)
            return {"rm": "삭제했어요.", "pause": "일시 정지했어요.", "resume": "다시 시작했어요."}[
                action
            ]
        raise Refused("/job add|rm|pause|resume 이름")
