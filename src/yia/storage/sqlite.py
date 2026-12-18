import sqlite3
from dataclasses import astuple
from importlib.resources import files
from pathlib import Path

from yia.core.models import Refused, Route, StoredSession, timestamp

KEY = "provider_id=? AND channel=? AND external_id=?"
ARCHIVE_SCOPE = f"{KEY} AND identity_id=? AND lane=? AND cwd=?"
FIELDS = "provider_id, channel, external_id, identity_id, thread_id, lane, cwd, persona_hash, created_at, updated_at"


def key(route: Route) -> tuple[str, str, str]:
    return route.provider, route.key.channel, route.key.external_id


def archive_scope(route: Route, identity: str):
    return (*key(route), identity, route.profile.lane, str(route.profile.cwd))


class SQLite:
    """Single event-loop owner. Never await in a transaction."""

    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        migrations = ["001.sql", "002.sql", "003.sql", "004.sql"]
        if version > len(migrations):
            raise ValueError("지원하지 않는 DB 버전")
        for i, name in enumerate(migrations[version:], version + 1):
            ddl = files("yia.storage").joinpath(name).read_text()
            self.db.executescript(f"BEGIN IMMEDIATE;\n{ddl}\nPRAGMA user_version={i};\nCOMMIT;")

    def close(self):
        self.db.close()

    def binding(self, chat, topic):
        return self.db.execute(
            "SELECT * FROM topic_bindings WHERE chat_id=? AND topic_id=?", (chat, topic)
        ).fetchone()

    def bind(self, chat, topic, lane, project, provider):
        with self.db:
            old = self.binding(chat, topic)
            if old and (old["lane"], old["project"]) != (lane, project):
                self._archive(
                    "channel='telegram' AND external_id=?",
                    (f"{chat}:{topic}" if topic else str(chat),),
                    "replaced",
                )
            self.db.execute(
                """INSERT INTO topic_bindings VALUES(?,?,?,?,?)
                ON CONFLICT(chat_id,topic_id) DO UPDATE SET lane=excluded.lane,
                project=excluded.project,provider=excluded.provider""",
                (chat, topic, lane, project, provider),
            )

    def get(self, route: Route):
        row = self.db.execute(f"SELECT {FIELDS} FROM sessions WHERE {KEY}", key(route)).fetchone()
        return StoredSession(*row) if row else None

    def save(self, session: StoredSession):
        with self.db:
            if session.channel == "job" and self.removed(session.external_id):
                return
            self.db.execute(
                f"""INSERT INTO sessions ({FIELDS}) VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(provider_id,channel,external_id) DO UPDATE SET
                thread_id=excluded.thread_id,persona_hash=excluded.persona_hash,
                updated_at=excluded.updated_at""",
                astuple(session),
            )

    def _archive(self, where, args, reason):
        self.db.execute(
            f"""INSERT INTO archived_sessions ({FIELDS}, archived_at, reason)
            SELECT {FIELDS}, ?, ? FROM sessions WHERE {where}""",
            (timestamp(), reason, *args),
        )
        return self.db.execute(f"DELETE FROM sessions WHERE {where}", args).rowcount > 0

    def reset(self, route: Route):
        with self.db:
            return self._archive(KEY, key(route), "reset")

    def archive_counts(self, route: Route, identity: str, cutoff: str):
        row = self.db.execute(
            f"""SELECT COUNT(*), COUNT(CASE WHEN archived_at <= ? THEN 1 END)
            FROM archived_sessions WHERE {ARCHIVE_SCOPE}""",
            (cutoff, *archive_scope(route, identity)),
        ).fetchone()
        return row[0], row[1]

    def clean_archives(self, route: Route, identity: str, cutoff: str, expected: int):
        with self.db:
            deleted = self.db.execute(
                f"DELETE FROM archived_sessions WHERE {ARCHIVE_SCOPE} AND archived_at <= ?",
                (*archive_scope(route, identity), cutoff),
            ).rowcount
            if deleted != expected:
                raise Refused("보관 기록이 바뀌어 삭제하지 않았어요. /clean 으로 다시 확인하세요.")

    def undo(self, route: Route, identity: str):
        with self.db:
            row = self.db.execute(
                f"""SELECT archive_id,{FIELDS} FROM archived_sessions
                WHERE {ARCHIVE_SCOPE} AND restored_at IS NULL
                ORDER BY archive_id DESC LIMIT 1""",
                archive_scope(route, identity),
            ).fetchone()
            if not row:
                return False
            self._archive(KEY, key(route), "replaced")
            self.db.execute(
                f"INSERT INTO sessions ({FIELDS}) VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(row)[1:]
            )
            self.db.execute(
                "UPDATE archived_sessions SET restored_at=? WHERE archive_id=?",
                (timestamp(), row[0]),
            )
            return True

    def facts(self, identity: str):
        return [
            tuple(row)
            for row in self.db.execute(
                "SELECT fact_id,content FROM facts WHERE identity_id=? ORDER BY fact_id",
                (identity,),
            )
        ]

    def remember(self, identity: str, fact: str):
        if not 1 <= len(fact.strip()) <= 500:
            raise Refused("기억할 내용은 1~500자로 입력해 주세요.")
        with self.db:
            if len(self.facts(identity)) >= 100:
                raise Refused("기억 100개까지 저장 가능해요.")
            return (
                self.db.execute(
                    """INSERT OR IGNORE INTO facts(identity_id,content,source,created_at)
                VALUES (?,?,'operator',?)""",
                    (identity, fact.strip(), timestamp()),
                ).rowcount
                > 0
            )

    def forget(self, identity: str, fact_id: int):
        with self.db:
            return (
                self.db.execute(
                    "DELETE FROM facts WHERE identity_id=? AND fact_id=?", (identity, fact_id)
                ).rowcount
                > 0
            )

    def metric(self, metric):
        with self.db:
            self.db.execute("INSERT INTO turn_metrics VALUES(?,?,?,?,?,?,?,?)", astuple(metric))

    def stats(self, since, until):
        from datetime import UTC

        return self.db.execute(
            """SELECT provider,COUNT(*) n, SUM(input_tokens) inputs,
            SUM(output_tokens) outputs,SUM(cached_input_tokens) cached,
            SUM(CASE WHEN cached_input_tokens IS NOT NULL THEN input_tokens END) measured,
            SUM(outcome IN ('error','auth')) errors,SUM(outcome='rate_limit') limits,
            SUM(outcome='interrupted') interrupted
            FROM turn_metrics WHERE at>=? AND at<? GROUP BY provider ORDER BY provider""",
            (since.astimezone(UTC).isoformat(), until.astimezone(UTC).isoformat()),
        ).fetchall()

    def state(self, name):
        row = self.db.execute("SELECT value FROM state WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def set_state(self, name, value):
        with self.db:
            if value is None:
                self.db.execute("DELETE FROM state WHERE name=?", (name,))
            else:
                self.db.execute(
                    "INSERT OR REPLACE INTO state(name,value) VALUES (?,?)", (name, value)
                )

    def disable_host(self, host):
        # Reusing a revoked server's name must never resume delivery to it.
        with self.db:
            self.db.execute(
                "DELETE FROM state WHERE name IN (?, ?)", ("wake:" + host, "wake_reason:" + host)
            )
            self.db.execute(
                "UPDATE state SET value='disabled:' WHERE name LIKE 'host:%' AND value=?", (host,)
            )

    def unbind(self, chat, topic):
        with self.db:
            self._archive("channel='telegram' AND external_id=?", (f"{chat}:{topic}",), "replaced")
            self.db.execute(
                "DELETE FROM topic_bindings WHERE chat_id=? AND topic_id=?", (chat, topic)
            )

    def add_job(self, job):
        try:
            with self.db:
                self.db.execute(
                    """INSERT INTO jobs
                    (name,kind,schedule,timezone,payload,provider,target,next_run_at,once_only,keep_context)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    astuple(job),
                )
        except sqlite3.IntegrityError as exc:
            raise Refused("이미 등록된 이름이에요.") from exc

    def jobs(self):
        return self.db.execute("""SELECT * FROM jobs WHERE removed=0
            AND (once_only=0 OR next_run_at IS NOT NULL) ORDER BY job_id""").fetchall()

    def find_job(self, name):
        return self.db.execute("SELECT * FROM jobs WHERE name=? AND removed=0", (name,)).fetchone()

    def removed(self, job_id):
        return (
            self.db.execute("SELECT 1 FROM jobs WHERE job_id=? AND removed=0", (job_id,)).fetchone()
            is None
        )

    def update_job(self, job_id, action, due):
        with self.db:
            if action == "rm":
                self.db.execute(
                    """UPDATE jobs SET enabled=0,removed=1,name='removed#'||job_id,
                     payload='',next_run_at=NULL WHERE job_id=?""",
                    (job_id,),
                )
                self._archive("channel='job' AND external_id=?", (str(job_id),), "reset")
            else:
                self.db.execute(
                    "UPDATE jobs SET enabled=?,next_run_at=? WHERE job_id=?",
                    (int(action == "resume"), due, job_id),
                )

    def due_jobs(self, now):
        return self.db.execute(
            """SELECT * FROM jobs WHERE enabled=1 AND next_run_at<=?
            AND removed=0 ORDER BY next_run_at""",
            (now.isoformat(),),
        ).fetchall()

    def claim_job(self, job, now, following):
        # Advance before sending. A restarted process cannot send the same occurrence twice.
        with self.db:
            changed = self.db.execute(
                """UPDATE jobs SET last_run_at=?,next_run_at=?,enabled=?
                WHERE job_id=? AND enabled=1 AND next_run_at=?""",
                (
                    now.isoformat(),
                    following,
                    int(following is not None),
                    job["job_id"],
                    job["next_run_at"],
                ),
            )
            if changed.rowcount:
                return self.db.execute(
                    """INSERT INTO job_runs(job_id,started_at,outcome)
                    VALUES (?,?,'running')""",
                    (job["job_id"], now.isoformat()),
                ).lastrowid
        return None

    def recover_jobs(self):
        with self.db:
            self.db.execute("UPDATE job_runs SET outcome='error' WHERE outcome='running'")

    def finish_job(self, run_id, outcome, duration):
        with self.db:
            self.db.execute(
                "UPDATE job_runs SET outcome=?,duration_ms=? WHERE run_id=?",
                (outcome, duration, run_id),
            )
            self.db.execute(
                """UPDATE jobs SET payload='' WHERE once_only=1 AND enabled=0 AND next_run_at IS NULL
               AND job_id=(SELECT job_id FROM job_runs WHERE run_id=?)""",
                (run_id,),
            )

    def job_counts(self, since, until):
        from datetime import UTC

        return self.db.execute(
            """SELECT j.name, r.outcome,COUNT(*) n FROM job_runs r
            JOIN jobs j USING(job_id) WHERE r.started_at>=? AND r.started_at<?
            GROUP BY j.name,r.outcome ORDER BY j.name""",
            (since.astimezone(UTC).isoformat(), until.astimezone(UTC).isoformat()),
        ).fetchall()
