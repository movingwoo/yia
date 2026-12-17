from datetime import datetime, timedelta


def usage_report(store, timezone, now=None):
    now = now or datetime.now(timezone)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lines = ["이 호스트의 사용량"]
    for label, since in (("오늘", day), ("이번 주", day - timedelta(days=day.weekday()))):
        rows = store.stats(since, now)
        lines.append(label)
        for row in rows:
            total, output = row["inputs"], row["outputs"]
            hit = ratio(row)
            lines.append(
                f"{row['provider']} {row['n']}턴 · 입력 {total if total is not None else '?'} · 출력 {output if output is not None else '?'} · 캐시 {f'{hit:.1%}' if hit is not None else '?'}"
            )
        jobs = store.job_counts(since, now)
        for row in jobs:
            lines.append(f"{row['name']} · {row['outcome']} {row['n']}회")
        if not rows and not jobs:
            lines.append("기록 없음")
    return "\n".join(lines)


def ratio(row):
    return (
        row["cached"] / row["measured"] if row["measured"] and row["cached"] is not None else None
    )


def anomalies(store, now):
    start = now - timedelta(days=1)
    old = {r["provider"]: r for r in store.stats(start - timedelta(days=7), start)}
    alerts = []
    for row in store.stats(start, now):
        name = row["provider"]
        n = row["n"] - row["interrupted"]
        if row["limits"] >= 3:
            alerts.append(f"{name} 한도 초과 {row['limits']}회")
        if n < 5:
            continue
        if row["errors"] / n >= 0.2:
            alerts.append(f"{name} 오류율 {row['errors'] / n:.1%}")
        if name in old:
            prev, curr = ratio(old[name]), ratio(row)
            if prev is not None and curr is not None and prev - curr >= 0.3:
                alerts.append(f"{name} 캐시 적중률 {prev:.1%}에서 {curr:.1%}로 하락")
    return alerts
