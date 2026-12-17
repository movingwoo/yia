from dataclasses import dataclass
from typing import Protocol

from .models import (
    ApprovalDecision,
    ApprovalRequest,
    ExecutionProfile,
    Route,
    StoredSession,
    ToolActivity,
    TurnOutcome,
)


@dataclass(frozen=True, slots=True)
class BackendCapabilities:
    compact: bool
    interrupt: bool
    approvals: bool
    context_usage: bool


class TurnEvents(Protocol):
    async def on_progress(self, activity: ToolActivity) -> None: ...
    async def request_approval(self, request: ApprovalRequest) -> ApprovalDecision: ...


class BrainBackend(Protocol):
    @property
    def provider_id(self) -> str: ...
    @property
    def capabilities(self) -> BackendCapabilities: ...
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def create_thread(
        self, *, developer_instructions: str, profile: ExecutionProfile
    ) -> str: ...
    async def run_turn(
        self,
        thread_id: str,
        prompt: str,
        *,
        developer_instructions: str,
        profile: ExecutionProfile,
        events: TurnEvents | None = None,
    ) -> TurnOutcome: ...
    async def compact(
        self, thread_id: str, *, developer_instructions: str, profile: ExecutionProfile
    ) -> bool: ...
    async def interrupt(self, thread_id: str) -> bool: ...
    async def read_only_policy(self, profile: ExecutionProfile) -> bool: ...


class Conversations(Protocol):
    def get(self, route: Route) -> StoredSession | None: ...
    def save(self, session: StoredSession) -> None: ...
    def reset(self, route: Route) -> bool: ...
    def undo(self, route: Route, identity: str) -> bool: ...
    def facts(self, identity: str) -> list[tuple[int, str]]: ...
    def remember(self, identity: str, fact: str) -> bool: ...
    def forget(self, identity: str, fact_id: int) -> bool: ...
