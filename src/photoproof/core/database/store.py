"""SQLite persistence layer with versioned migrations.

The schema version is ``PRAGMA user_version``. Migrations run in a single transaction
each; an existing database is backed up with the SQLite backup API before any
migration is applied to it.
"""

import atexit
import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from photoproof.contracts.exceptions import DatabaseError, MigrationRequiredError
from photoproof.core.storage.store import sha256_file

MIGRATIONS: Sequence[str] = (
    # 1: initial schema
    """
    CREATE TABLE runs (
        run_id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        mode TEXT NOT NULL,
        profile TEXT NOT NULL,
        cache_key TEXT,
        cache_hit INTEGER NOT NULL DEFAULT 0,
        manifest_sha256 TEXT
    );
    CREATE TABLE plugin_executions (
        run_id TEXT NOT NULL REFERENCES runs(run_id),
        plugin_id TEXT NOT NULL,
        state TEXT NOT NULL,
        failure_category TEXT,
        message TEXT,
        started_at TEXT,
        finished_at TEXT,
        PRIMARY KEY (run_id, plugin_id)
    );
    CREATE TABLE artifacts (
        sha256 TEXT NOT NULL,
        run_id TEXT NOT NULL REFERENCES runs(run_id),
        plugin_id TEXT NOT NULL,
        name TEXT NOT NULL,
        media_type TEXT NOT NULL,
        size INTEGER NOT NULL,
        PRIMARY KEY (run_id, plugin_id, name)
    );
    CREATE TABLE cache_entries (
        cache_key TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE health_checks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        checked_at TEXT NOT NULL,
        check_id TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL
    );
    """,
    # 2: original evidence and who submitted it
    """
    CREATE TABLE evidence (
        sha256 TEXT PRIMARY KEY CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
        size INTEGER NOT NULL,
        first_seen_at TEXT NOT NULL
    );
    CREATE TABLE submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sha256 TEXT NOT NULL REFERENCES evidence(sha256),
        role TEXT NOT NULL,
        original_name TEXT,
        submitted_at TEXT NOT NULL,
        run_id TEXT REFERENCES runs(run_id)
    );
    CREATE INDEX submissions_sha256 ON submissions(sha256);
    """,
    # 3: concurrency - record owning process and hostname; set busy_timeout
    """
    ALTER TABLE runs ADD COLUMN pid INTEGER;
    ALTER TABLE runs ADD COLUMN hostname TEXT;
    """,
    # 4: durable job queue for asynchronous analysis
    """
    CREATE TABLE jobs (
        job_id TEXT PRIMARY KEY,
        state TEXT NOT NULL
            CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
        payload TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 1,
        lease_until TEXT,
        worker_id TEXT,
        idempotency_key TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        error_message TEXT
    );
    CREATE INDEX jobs_state_lease ON jobs(state, lease_until);
    CREATE INDEX jobs_idempotency ON jobs(idempotency_key);
    """,
    # 5: per-plugin cache entries record plugin_id and source_run_id
    """
    ALTER TABLE cache_entries ADD COLUMN plugin_id TEXT;
    ALTER TABLE cache_entries ADD COLUMN source_run_id TEXT;
    CREATE INDEX cache_entries_plugin ON cache_entries(plugin_id);
    """,
)
LATEST_VERSION = len(MIGRATIONS)

#: Track open database connections so they can be closed at interpreter shutdown.
#: This prevents ``sqlite3.Connection.__del__`` warnings during garbage collection
#: on platforms where ``__del__`` is not reliably called before the sqlite3 library
#: is torn down.
_open_connections: set[sqlite3.Connection] = set()


def open_connection_count() -> int:
    """Number of database connections still open (for tests and health diagnostics)."""
    return len(_open_connections)


def _close_all_connections() -> None:
    """Close all open database connections at interpreter shutdown."""
    for conn in list(_open_connections):
        with suppress(Exception):  # nosec B110 - best-effort cleanup at shutdown
            conn.close()
    _open_connections.clear()


atexit.register(_close_all_connections)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def is_process_alive(pid: int | None) -> bool:
    """Return True if ``pid`` refers to a process that is still running.

    On Windows, uses os.kill(pid, 0) which raises if the process doesn't exist.
    On POSIX, the same. Returns False for None or non-existent processes.
    """
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


class Database:
    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._conn = connection
        self.path = path
        self._closed = False
        _open_connections.add(connection)

    def __del__(self) -> None:
        with suppress(Exception):  # nosec B110 - best-effort cleanup during garbage collection
            self.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    # --------------------------------------------------------------- lifecycle

    @classmethod
    def open(
        cls, path: Path, *, allow_migration: bool = False, read_only: bool = False
    ) -> "Database":
        """Open and, when safe, migrate the database.

        A new (empty) database is always initialized. Migrating an existing database
        requires ``allow_migration`` (the CONTROLLED ``--repair`` path).
        """
        if not read_only:
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = None
        try:
            conn = (
                sqlite3.connect(
                    path.resolve().as_uri() + "?mode=ro",
                    uri=True,
                    isolation_level=None,
                    timeout=30.0,
                )
                if read_only
                else sqlite3.connect(path, isolation_level=None, timeout=30.0)
            )
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            if not read_only:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as error:
            if conn is not None:
                conn.close()
            raise DatabaseError(f"{path}: unreadable database: {error}") from error
        db = cls(conn, path)
        try:
            version = db.schema_version()
        except sqlite3.DatabaseError as error:  # e.g. the file is not a SQLite database
            conn.close()
            _open_connections.discard(conn)
            raise DatabaseError(f"{path}: unreadable database: {error}") from error
        if version > LATEST_VERSION:
            conn.close()
            _open_connections.discard(conn)
            raise DatabaseError(
                f"{path}: schema version {version} is newer than this release supports "
                f"({LATEST_VERSION}). Manual action required: upgrade PhotoProof."
            )
        if 0 < version < LATEST_VERSION and not allow_migration:
            conn.close()
            _open_connections.discard(conn)
            raise MigrationRequiredError(
                f"{path}: schema version {version} needs migration to {LATEST_VERSION}. "
                "Run `python main.py --repair` (a backup is taken first)."
            )
        if version < LATEST_VERSION:
            if read_only:
                conn.close()
                _open_connections.discard(conn)
                raise MigrationRequiredError(
                    "database needs initialization or migration; run local repair"
                )
            try:
                db._migrate(version)
            except DatabaseError:
                conn.close()
                _open_connections.discard(conn)
                raise
        return db

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._conn.close()
        except sqlite3.Error as error:
            # Retain ownership and tracking until the connection actually closes.
            # In particular, SQLite rejects closing from a different thread.
            raise DatabaseError(
                f"{self.path}: could not close database; retry cleanup on its owning thread: "
                f"{error}"
            ) from error
        _open_connections.discard(self._conn)
        self._closed = True

    def schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self, current: int) -> None:
        if current > 0:
            self.backup(self.path.with_name(f"{self.path.name}.v{current}.bak"))
        for version in range(current + 1, LATEST_VERSION + 1):
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                # ponytail: naive ";" split — migrations must not contain ";" inside
                # string literals or triggers; switch to a statement parser if they do.
                for statement in MIGRATIONS[version - 1].split(";"):
                    if statement.strip():
                        self._conn.execute(statement)
                self._conn.execute(f"PRAGMA user_version = {version}")
                self._conn.execute("COMMIT")
            except sqlite3.Error as error:
                with suppress(sqlite3.Error):  # never mask the original failure
                    self._conn.execute("ROLLBACK")
                raise DatabaseError(
                    f"{self.path}: migration to version {version} failed and was rolled back: "
                    f"{error}. The database is unchanged; see `python main.py --doctor`."
                ) from error

    def backup(self, target: Path) -> Path:
        destination = sqlite3.connect(target)
        try:
            self._conn.backup(destination)
        finally:
            destination.close()
        return target

    @staticmethod
    def verify_backup(target: Path) -> dict[str, object]:
        """Verify a backup database file.

        Opens the backup read-only, runs ``PRAGMA integrity_check`` and
        ``PRAGMA foreign_key_check``, computes SHA-256, and counts rows in each
        table. Returns a manifest dict with ``sha256``, ``schema_version``,
        ``row_counts``, ``integrity_check``, ``foreign_key_issues`` and
        ``verified``.
        """
        uri = f"file:{target}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            _TABLE_QUERIES = {
                "runs": "SELECT COUNT(*) FROM runs",
                "plugin_executions": "SELECT COUNT(*) FROM plugin_executions",
                "artifacts": "SELECT COUNT(*) FROM artifacts",
                "cache_entries": "SELECT COUNT(*) FROM cache_entries",
                "health_checks": "SELECT COUNT(*) FROM health_checks",
                "evidence": "SELECT COUNT(*) FROM evidence",
                "submissions": "SELECT COUNT(*) FROM submissions",
            }
            row_counts: dict[str, int | None] = {}
            for table, query in _TABLE_QUERIES.items():
                try:
                    row = conn.execute(query).fetchone()
                    row_counts[table] = row[0] if row else None
                except sqlite3.Error:
                    row_counts[table] = None
            schema_version = conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()

        sha = sha256_file(target)
        verified = integrity == "ok" and len(fk_issues) == 0

        return {
            "sha256": sha,
            "schema_version": schema_version,
            "row_counts": row_counts,
            "integrity_check": integrity,
            "foreign_key_issues": [list(r) for r in fk_issues],
            "verified": verified,
        }

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run statements atomically; any exception rolls everything back."""
        self._conn.execute("BEGIN")
        try:
            yield self._conn
        except BaseException:
            with suppress(sqlite3.Error):  # never mask the original failure
                self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def integrity_problems(self) -> list[str]:
        rows = self._conn.execute("PRAGMA integrity_check").fetchall()
        problems = [str(row[0]) for row in rows if row[0] != "ok"]
        problems += [
            f"foreign key violation in {row[0]}"
            for row in self._conn.execute("PRAGMA foreign_key_check").fetchall()
        ]
        return problems

    # ------------------------------------------------------------------ writes

    def _write(self, sql: str, params: Sequence[object]) -> None:
        try:
            with self.transaction() as conn:
                conn.execute(sql, params)
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: write failed: {error}") from error

    def create_run(
        self,
        run_id: str,
        *,
        mode: str,
        profile: str,
        cache_key: str | None,
        pid: int | None = None,
        hostname: str | None = None,
    ) -> None:
        self._write(
            "INSERT OR IGNORE INTO runs (run_id, created_at, status, mode, profile, "
            "cache_key, pid, hostname) VALUES (?, ?, 'CREATED', ?, ?, ?, ?, ?)",
            (run_id, _now(), mode, profile, cache_key, pid, hostname),
        )

    def set_run_status(self, run_id: str, status: str) -> None:
        self._write("UPDATE runs SET status = ? WHERE run_id = ?", (status, run_id))

    def claim_job(self, worker_id: str, lease_seconds: int) -> dict[str, object] | None:
        """Atomically claim the oldest queued job.

        Uses ``BEGIN IMMEDIATE`` for an immediate write lock so concurrent
        claimers cannot both select the same job. Returns the job row as a
        dict, or ``None`` if no queued jobs are available.
        """
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            now = datetime.now(UTC)
            until = (now + timedelta(seconds=lease_seconds)).isoformat()
            try:
                row = self._conn.execute(
                    """
                    UPDATE jobs
                    SET state = 'running',
                        worker_id = ?,
                        lease_until = ?,
                        attempts = attempts + 1,
                        updated_at = ?
                    WHERE job_id = (
                        SELECT job_id FROM jobs
                        WHERE state = 'queued'
                        ORDER BY created_at
                        LIMIT 1
                    )
                    RETURNING job_id, state, payload, attempts, max_attempts,
                              lease_until, worker_id, idempotency_key,
                              created_at, updated_at, error_message
                    """,
                    (worker_id, until, now.isoformat()),
                ).fetchone()
                self._conn.execute("COMMIT")
                return dict(row) if row else None
            except BaseException:
                with suppress(sqlite3.Error):
                    self._conn.execute("ROLLBACK")
                raise
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: job claim failed: {error}") from error

    def submit_job(
        self, *, job_id: str, payload: str, max_attempts: int, idempotency_key: str
    ) -> str:
        """Atomically insert or return the existing idempotent submission."""
        now = _now()
        try:
            self._conn.execute(
                "INSERT INTO jobs (job_id,state,payload,attempts,max_attempts,"
                "idempotency_key,created_at,updated_at) VALUES (?, 'queued', ?, 0, ?, ?, ?, ?) "
                "ON CONFLICT(idempotency_key) DO NOTHING",
                (job_id, payload, max_attempts, idempotency_key, now, now),
            )
            row = self._conn.execute(
                "SELECT job_id FROM jobs WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            return str(row[0])
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: job submission failed: {error}") from error

    def get_job(self, job_id: str) -> dict[str, object] | None:
        """Return one job without changing its lease or execution state."""
        try:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: job lookup failed: {error}") from error

    def transition_claimed_job(
        self, job_id: str, *, worker_id: str, attempt: int, error_message: str | None = None
    ) -> bool:
        """Fence completion/failure by owner, attempt and a live lease.

        Claiming alone increments attempts. Returning a failed attempt to the queue
        does not consume a second attempt. Duplicate completion by the same owner
        is harmless; stale workers cannot change a newer claim.
        """
        now = _now()
        try:
            if error_message is None:
                updated = self._conn.execute(
                    "UPDATE jobs SET state='succeeded', updated_at=? "
                    "WHERE job_id=? AND state='running' AND worker_id=? AND attempts=? "
                    "AND julianday(lease_until) > julianday(?)",
                    (now, job_id, worker_id, attempt, now),
                )
                if updated.rowcount:
                    return True
                row = self._conn.execute(
                    "SELECT state,worker_id,attempts FROM jobs WHERE job_id=?", (job_id,)
                ).fetchone()
                return bool(row and tuple(row) == ("succeeded", worker_id, attempt))
            updated = self._conn.execute(
                "UPDATE jobs SET state=CASE WHEN attempts < max_attempts THEN 'queued' "
                "ELSE 'failed' END, error_message=?, updated_at=?, lease_until=NULL, "
                "worker_id=CASE WHEN attempts < max_attempts THEN NULL ELSE worker_id END "
                "WHERE job_id=? AND state='running' AND worker_id=? AND attempts=? "
                "AND julianday(lease_until) > julianday(?)",
                (error_message, now, job_id, worker_id, attempt, now),
            )
            return updated.rowcount == 1
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: fenced job transition failed: {error}") from error

    def renew_job_claim(
        self, job_id: str, *, worker_id: str, attempt: int, lease_seconds: int
    ) -> bool:
        """Renew only a still-live claim held by this worker and attempt."""
        now = datetime.now(UTC)
        try:
            cursor = self._conn.execute(
                "UPDATE jobs SET lease_until=?, updated_at=? WHERE job_id=? "
                "AND state='running' AND worker_id=? AND attempts=? "
                "AND julianday(lease_until) > julianday(?)",
                (
                    (now + timedelta(seconds=lease_seconds)).isoformat(),
                    now.isoformat(),
                    job_id,
                    worker_id,
                    attempt,
                    now.isoformat(),
                ),
            )
            return cursor.rowcount == 1
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: lease renewal failed: {error}") from error

    def recover_expired_jobs(self) -> list[str]:
        """Atomically recover expired claims; parse legacy and ISO timestamps alike."""
        now = _now()
        try:
            with self.transaction() as conn:
                rows = conn.execute(
                    "UPDATE jobs SET state=CASE WHEN attempts < max_attempts THEN 'queued' "
                    "ELSE 'failed' END, worker_id=NULL, lease_until=NULL, updated_at=?, "
                    "error_message='lease expired' WHERE state='running' "
                    "AND (julianday(lease_until) IS NULL "
                    "OR julianday(lease_until) <= julianday(?)) "
                    "RETURNING job_id",
                    (now, now),
                ).fetchall()
            return [str(row[0]) for row in rows]
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: stale job recovery failed: {error}") from error

    def unfinished_runs(self, *, older_than: str) -> list[dict[str, object]]:
        """Runs without ``finished_at`` created before the ISO timestamp ``older_than``,
        excluding runs whose owning process is still alive."""
        rows = self._conn.execute(
            "SELECT * FROM runs WHERE finished_at IS NULL AND created_at < ? ORDER BY created_at",
            (older_than,),
        ).fetchall()
        result = []
        for row in rows:
            run = dict(row)
            pid = run.get("pid")
            if not is_process_alive(pid):
                result.append(run)
        return result

    def mark_runs_aborted(self, run_ids: Sequence[str]) -> None:
        try:
            with self.transaction() as conn:
                conn.executemany(
                    "UPDATE runs SET status = 'ABORTED', finished_at = ? "
                    "WHERE run_id = ? AND finished_at IS NULL",
                    [(_now(), run_id) for run_id in run_ids],
                )
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: write failed: {error}") from error

    def finish_run(
        self, run_id: str, *, status: str, cache_hit: bool, manifest_sha256: str | None
    ) -> None:
        self._write(
            "UPDATE runs SET status = ?, finished_at = ?, cache_hit = ?, manifest_sha256 = ? "
            "WHERE run_id = ?",
            (status, _now(), int(cache_hit), manifest_sha256, run_id),
        )

    def record_plugin_state(
        self,
        run_id: str,
        plugin_id: str,
        *,
        state: str,
        failure_category: str | None = None,
        message: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        self._write(
            "INSERT INTO plugin_executions VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (run_id, plugin_id) DO UPDATE SET state = excluded.state, "
            "failure_category = excluded.failure_category, message = excluded.message, "
            "started_at = COALESCE(excluded.started_at, started_at), "
            "finished_at = excluded.finished_at",
            (run_id, plugin_id, state, failure_category, message, started_at, finished_at),
        )

    def record_artifact(
        self, *, sha256: str, run_id: str, plugin_id: str, name: str, media_type: str, size: int
    ) -> None:
        self._write(
            "INSERT OR REPLACE INTO artifacts VALUES (?, ?, ?, ?, ?, ?)",
            (sha256, run_id, plugin_id, name, media_type, size),
        )

    def record_cache_entry(self, cache_key: str, run_id: str) -> None:
        self._write(
            "INSERT OR REPLACE INTO cache_entries (cache_key, run_id, created_at) VALUES (?, ?, ?)",
            (cache_key, run_id, _now()),
        )

    def record_plugin_cache_entry(self, cache_key: str, plugin_id: str, source_run_id: str) -> None:
        self._write(
            "INSERT OR REPLACE INTO cache_entries "
            "(cache_key, run_id, created_at, plugin_id, source_run_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (cache_key, source_run_id, _now(), plugin_id, source_run_id),
        )

    def delete_cache_entry(self, cache_key: str) -> None:
        self._write("DELETE FROM cache_entries WHERE cache_key = ?", (cache_key,))

    def delete_plugin_cache_entry(self, cache_key: str) -> None:
        self._write("DELETE FROM cache_entries WHERE cache_key = ?", (cache_key,))

    def record_health_check(self, check_id: str, severity: str, message: str) -> None:
        self._write(
            "INSERT INTO health_checks (checked_at, check_id, severity, message) "
            "VALUES (?, ?, ?, ?)",
            (_now(), check_id, severity, message),
        )

    def record_submission(
        self, *, sha256: str, size: int, role: str, original_name: str | None
    ) -> dict[str, object]:
        """Record one submission of stored evidence, atomically with its first sighting.

        Returns ``submission_id``, ``first_seen_at`` and ``is_new`` (first time these bytes
        were seen).
        """
        now = _now()
        try:
            with self.transaction() as conn:
                inserted = conn.execute(
                    "INSERT OR IGNORE INTO evidence (sha256, size, first_seen_at) VALUES (?, ?, ?)",
                    (sha256, size, now),
                )
                submission = conn.execute(
                    "INSERT INTO submissions (sha256, role, original_name, submitted_at) "
                    "VALUES (?, ?, ?, ?)",
                    (sha256, role, original_name, now),
                )
                first_seen = conn.execute(
                    "SELECT first_seen_at FROM evidence WHERE sha256 = ?", (sha256,)
                ).fetchone()
                return {
                    "submission_id": submission.lastrowid,
                    "first_seen_at": first_seen[0],
                    "is_new": inserted.rowcount == 1,
                }
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: write failed: {error}") from error

    def link_submissions(self, submission_ids: Sequence[int], run_id: str) -> None:
        try:
            with self.transaction() as conn:
                conn.executemany(
                    "UPDATE submissions SET run_id = ? WHERE id = ?",
                    [(run_id, submission_id) for submission_id in submission_ids],
                )
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: write failed: {error}") from error

    # ------------------------------------------------------------------- reads

    def get_run(self, run_id: str) -> dict[str, object] | None:
        row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def delete_run(self, run_id: str) -> None:
        """Delete a run record and its plugin states from the database."""
        self._conn.execute("DELETE FROM plugin_executions WHERE run_id = ?", (run_id,))
        self._conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
        self._conn.execute("COMMIT")

    def plugin_states(self, run_id: str) -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT plugin_id, state FROM plugin_executions WHERE run_id = ? ORDER BY plugin_id",
            (run_id,),
        )
        return {row["plugin_id"]: row["state"] for row in rows}

    def recent_runs(self, limit: int = 20) -> list[dict[str, object]]:
        rows = self._conn.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def submissions(self, sha256: str) -> list[dict[str, object]]:
        rows = self._conn.execute(
            "SELECT * FROM submissions WHERE sha256 = ? ORDER BY id", (sha256,)
        ).fetchall()
        return [dict(row) for row in rows]

    def evidence_hashes(self) -> list[str]:
        try:
            rows = self._conn.execute("SELECT sha256 FROM evidence ORDER BY sha256").fetchall()
        except sqlite3.Error as error:
            raise DatabaseError(f"{self.path}: read failed: {error}") from error
        return [str(row[0]) for row in rows]
