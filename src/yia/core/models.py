from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

type Lane = Literal["chat", "work", "scheduled"]


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


class TurnInterrupted(Exception):
    """The operator stopped this turn."""


class ProviderUnavailable(Exception):
    """A classified authentication or quota error."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class Refused(Exception):
    """Only operator-safe messages may be put in this exception."""


@dataclass(frozen=True, slots=True)
class SessionKey:
    channel: str
    external_id: str


@dataclass(frozen=True, slots=True)
class ModelInfo:
    name: str
    efforts: tuple[str, ...] = ()
    alias: str | None = None
    is_default: bool = False
    default_effort: str | None = None


@dataclass(frozen=True, slots=True)
class ExecutionProfile:
    lane: Lane
    cwd: Path
    writable: bool
    web_search: str
    approvals: bool
    auto_allow: tuple[str, ...] = ("Read", "Grep", "Glob")
    trusted_edits: bool = False
    ephemeral: bool = False
    dm: bool = False
    model: str | None = None
    effort: str | None = None
    cli: bool = False

    def __post_init__(self):
        if self.cli and not (
            self.dm and self.lane == "work" and self.ephemeral and self.writable and self.approvals
        ):
            raise ValueError("일반 CLI는 일회성 DM 작업 전용입니다.")

    @property
    def browse(self):
        return self.dm and self.lane == "chat"

    def reasoning_effort(self, chat_default):
        if self.model:
            return self.effort
        return chat_default if self.lane == "chat" else None


@dataclass(frozen=True, slots=True)
class Route:
    key: SessionKey
    provider: str
    profile: ExecutionProfile


@dataclass(frozen=True, slots=True)
class StoredSession:
    provider_id: str
    channel: str
    external_id: str
    identity_id: str
    thread_id: str
    lane: Lane
    cwd: str
    persona_hash: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class WorkRequest:
    folder: str
    task: str


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    text: str
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    model_context_window: int | None = None
    thread_id: str | None = None
    context_tokens: int | None = None
    work: WorkRequest | None = None
    model: str | None = None

    @property
    def occupancy(self) -> float | None:
        used = self.context_tokens if self.context_tokens is not None else self.input_tokens
        return (
            used / self.model_context_window
            if self.model_context_window and used is not None
            else None
        )


@dataclass(frozen=True, slots=True)
class ToolActivity:
    tool: str
    detail: str


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    tool: str
    detail: str
    cwd: str


type ApprovalDecision = Literal["allow", "deny", "session"]
type WorkMode = Literal["scoped", "cli", "deny"]
