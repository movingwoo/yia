from pathlib import Path

from claude_agent_sdk import HookMatcher, PermissionResultAllow, PermissionResultDeny

from yia.core.models import ApprovalRequest, ToolActivity

READ = {"Read", "Grep", "Glob"}
EDIT = {"Write", "Edit", "NotebookEdit"}
TOOLS = sorted(READ | EDIT | {"Bash"})


def inside(root: Path, name: str):
    try:
        path = (root / Path(name).expanduser()).resolve()
        if not path.is_relative_to(root) or any(
            part in {".git", ".claude", ".codex", ".env"} or part.startswith(".env.")
            for part in path.relative_to(root).parts
        ):
            return None
        if path.is_file() and path.stat().st_nlink > 1:
            return None
        return path
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def claude_work(profile, events, wait):
    root = profile.cwd

    async def decide(tool, data, ctx):
        def deny():
            return PermissionResultDeny(message="Action denied by YIA project policy")

        if not events or not profile.writable or not profile.approvals or tool not in TOOLS:
            return deny()
        if not root.is_dir() or root.resolve() != root:
            return deny()
        if tool == "Bash":
            detail = data.get("command", "")
            if (
                not detail.strip()
                or data.get("dangerouslyDisableSandbox")
                or data.get("run_in_background")
            ):
                return deny()
        else:
            name = data.get("file_path") or data.get("notebook_path") or data.get("path")
            if not name and tool not in {"Glob", "Grep"}:
                return deny()
            target = (name or ".") if profile.cli else inside(root, name or ".")
            if target is None:
                return deny()
            detail = str(target)
            if tool in {"Grep", "Glob"}:
                detail += " · " + str(data.get("pattern", ""))
        await events.on_progress(ToolActivity(tool, detail))
        if (
            profile.cli
            or (tool in READ and tool in profile.auto_allow)
            or (tool in EDIT and profile.trusted_edits)
        ):
            return PermissionResultAllow()
        decision = await events.request_approval(ApprovalRequest(tool, detail, str(root)))
        return PermissionResultAllow() if decision in {"allow", "session"} else deny()

    async def guard(event, tool_id, ctx):
        # Default permission mode can pre-approve some commands before can_use_tool.
        result = await decide(event["tool_name"], event["tool_input"], ctx)
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": result.behavior,
                "permissionDecisionReason": "YIA project authorization",
            }
        }

    hooks = {"PreToolUse": [HookMatcher(hooks=[guard], timeout=wait + 10, on_failure="block")]}
    if profile.cli:
        return dict(
            tools=TOOLS,
            permission_mode="bypassPermissions",
            hooks=hooks,
            sandbox={"enabled": False},
        )

    denied = [str(Path.home() / folder) for folder in (".ssh", ".codex", ".claude")]
    denied.extend(str(Path.cwd() / p) for p in ("data", "config", ".env"))
    if not profile.dm or not root.is_relative_to(Path.cwd() / "runtime/workspace"):
        denied.append(str(Path.cwd() / "runtime"))
    denied.append(str(root / ".env"))
    filesystem = {"allowWrite": [str(root)], "denyRead": denied, "denyWrite": denied}
    if profile.dm:
        filesystem["denyRead"] = [*denied, str(Path.home()), str(root.parent)]
        filesystem["allowRead"] = [str(root)]
    return dict(
        tools=TOOLS,
        permission_mode="acceptEdits" if profile.trusted_edits else "default",
        can_use_tool=decide,
        hooks=hooks,
        sandbox={
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": False,
            "filesystem": filesystem,
            "network": {"allowedDomains": [], "strictAllowlist": True},
        },
    )
