"""Compare the same model metadata in the nightly CLI check and on logged-in hosts."""

from yia.core.models import ModelInfo


def snapshot(models: list[ModelInfo]) -> dict[str, str]:
    if not models:
        raise ValueError("Empty model catalog")
    result = {}
    for model in models:
        details = []
        if model.alias:
            details.append(model.alias)
        if model.is_default:
            details.append("default")
        if model.efforts:
            details.append(", ".join(sorted(model.efforts)))
        if model.default_effort:
            details.append(f"default effort {model.default_effort}")
        result[model.name] = " · ".join(details)
    return result


def changes(provider: str, previous: dict[str, str] | None, current: dict[str, str]) -> list[str]:
    if previous is None:
        return []
    alerts = []
    added = sorted(current.keys() - previous.keys())
    removed = sorted(previous.keys() - current.keys())
    if added:
        alerts.append(f"{provider} 모델 추가 · {', '.join(added)}")
    if removed:
        alerts.append(f"{provider} 모델 제외 · {', '.join(removed)}")
    for name in sorted(previous.keys() & current.keys()):
        if previous[name] != current[name]:
            alerts.append(
                f"{provider} {name} 설정 변경 · 이전 [{previous[name]}] 현재 [{current[name]}]"
            )
    return alerts
