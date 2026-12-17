import logging
import time
from dataclasses import dataclass

from .models import Route, TurnOutcome, timestamp

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Metric:
    at: str
    provider: str
    lane: str
    outcome: str
    duration_ms: int
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None


def record(
    route: Route,
    thread: str,
    start: float,
    gap: int | None,
    compacted: bool,
    outcome: str,
    result: TurnOutcome | None,
    error: str | None,
) -> Metric:
    used = result or TurnOutcome("")
    total, cached = used.input_tokens, used.cached_input_tokens
    duration = int((time.monotonic() - start) * 1000)
    fields = dict(
        provider=route.provider,
        thread=thread,
        outcome=outcome,
        duration_ms=duration,
        gap_ms=gap,
        compacted=compacted,
        input_tokens=total,
        cached_input_tokens=cached,
        uncached_input_tokens=total - cached if total is not None and cached is not None else None,
        output_tokens=used.output_tokens,
        cache_hit=round(cached / total, 3) if total and cached is not None else None,
        context=round(used.occupancy, 3) if used.occupancy is not None else None,
    )
    if error:
        fields["error"] = error
    log.info(
        "turn %s", " ".join(f"{k}={v if v is not None else 'unknown'}" for k, v in fields.items())
    )
    return Metric(
        timestamp(),
        route.provider,
        route.profile.lane,
        outcome,
        duration,
        total,
        cached,
        used.output_tokens,
    )
