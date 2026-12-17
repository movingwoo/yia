from dataclasses import dataclass

from yia.core.models import ToolActivity


@dataclass
class Completion:
    status: object
    error: object
    final_response: str
    usage: object


async def collect(handle, events):
    answer = fallback = ""
    usage = turn = None
    async for event in handle.stream():
        data = event.payload
        if event.method == "item/started":
            item = data.item.root
            if item.type == "commandExecution":
                await events.on_progress(ToolActivity("Bash", item.command))
            elif item.type == "fileChange":
                await events.on_progress(
                    ToolActivity("Edit", ", ".join(str(c.path) for c in item.changes))
                )
        elif event.method == "item/completed":
            item = data.item.root
            if item.type == "agentMessage":
                phase = getattr(item.phase, "value", item.phase)
                if phase == "final_answer":
                    answer = item.text
                elif phase is None:
                    fallback = item.text
        elif event.method == "thread/tokenUsage/updated":
            usage = data.token_usage
        elif event.method == "turn/completed" and data.turn.id == handle.id:
            turn = data.turn
    if not turn:
        raise RuntimeError("Missing turn/completed")
    return Completion(turn.status, turn.error, answer or fallback, usage)
