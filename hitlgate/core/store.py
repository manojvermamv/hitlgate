"""Stores: the action records, an append-only event chain, and small key/value state.

``StoreProtocol`` is what the rest of the package depends on. ``Store`` is the
default SQLite implementation; ``MemoryStore`` in ``memory_store.py`` is for
tests and ephemeral runs.

Connections are short-lived and per-call, which keeps the module usable from the
CLI, a daemon thread and tests without a pool. Every state change is a
conditional UPDATE (``WHERE status = 'open'``), so two callers racing to decide
the same request cannot both win. The same applies to confirmations and to the
webhook dedupe table: an atomic insert decides who processes an update.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from functools import wraps
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import state
from .files import FileRef
from .jcs import canonical_bytes
from .models import Action, Decision, Kind, Option, Request, Status

UPDATE_RETENTION = 7 * 24 * 3600  # webhook dedupe rows kept for a week

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    prompt TEXT NOT NULL,
    options TEXT NOT NULL,
    context TEXT NOT NULL,
    source TEXT NOT NULL,
    chat_id INTEGER,
    actor_id INTEGER,
    status TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    fingerprint TEXT NOT NULL,
    token_hash TEXT,
    idempotency_key TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    decided_at REAL,
    decision TEXT,
    message_id INTEGER,
    outcome TEXT,
    input_type TEXT,
    input_value TEXT,
    confirm_at REAL,
    confirm_by INTEGER,
    confirm_option TEXT,
    details_url TEXT,
    files TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_requests_token
    ON requests(token_hash) WHERE token_hash IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_requests_idem
    ON requests(source, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_requests_status ON requests(status, expires_at);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    at REAL NOT NULL,
    type TEXT NOT NULL,
    actor_id INTEGER,
    detail TEXT NOT NULL,
    prev_hash TEXT,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_request ON events(request_id, seq);

CREATE TABLE IF NOT EXISTS updates (
    update_id TEXT PRIMARY KEY,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_updates_at ON updates(at);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Columns added after the first release; applied to existing databases.
_ADDED_COLUMNS: dict[str, str] = {
    "input_type": "TEXT",
    "input_value": "TEXT",
    "confirm_at": "REAL",
    "confirm_by": "INTEGER",
    "confirm_option": "TEXT",
    "details_url": "TEXT",
    "files": "TEXT",
}


class DuplicateRequest(Exception):
    """An idempotency key or token already exists; ``existing`` is the row."""

    def __init__(self, existing: Request) -> None:
        super().__init__(f"request {existing.id} already exists")
        self.existing = existing


def fingerprint_of(prompt: str, options: tuple[Option, ...], context: dict[str, Any], **scope: Any) -> str:
    payload = {
        "scope": scope,
        "prompt": prompt,
        "options": [
            {
                "id": o.id,
                "label": o.label,
                "popup": o.popup,
                "alert": o.alert,
                "confirm": o.confirm,
                "url": o.url,
                "value": o.value,
            }
            for o in options
        ],
        "context": context,
    }
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


def _encode_options(options: tuple[Option, ...]) -> str:
    return json.dumps(
        [
            {
                "id": o.id,
                "label": o.label,
                "popup": o.popup,
                "alert": o.alert,
                "confirm": o.confirm,
                "url": o.url,
                "value": o.value,
            }
            for o in options
        ],
        default=str,
    )


def _decode_options(raw: str) -> tuple[Option, ...]:
    return tuple(
        Option(
            o["id"],
            o["label"],
            popup=o.get("popup"),
            alert=bool(o.get("alert")),
            confirm=bool(o.get("confirm")),
            url=o.get("url"),
            value=o.get("value"),
        )
        for o in json.loads(raw)
    )


@runtime_checkable
class StoreProtocol(Protocol):
    """Everything the gateway and the update handler need from storage."""

    def create(self, request: Request, token_digest: str | None) -> Request: ...

    def get(self, request_id: str) -> Request | None: ...

    def find_by_token(self, token_digest: str) -> Request | None: ...

    def find_by_idempotency(self, source: str, key: str) -> Request | None: ...

    def find_by_message(self, chat_id: int | str | None, message_id: int) -> Request | None: ...

    def list_open(self, source: str | None = None) -> list[Request]: ...

    def set_message_ref(self, request_id: str, chat_id: int | str, message_id: int) -> None: ...

    def begin_confirm(
        self, request_id: str, actor_id: int | str, at: float, window: float, option_id: str
    ) -> bool: ...

    def decide(
        self,
        request_id: str,
        option_id: str,
        *,
        actor_id: int | str | None,
        actor_name: str | None,
        at: float,
        token_digest: str | None = None,
    ) -> Request | None: ...

    def answer_text(
        self,
        request_id: str,
        text: str,
        *,
        actor_id: int | str | None,
        actor_name: str | None,
        at: float,
        token_digest: str | None = None,
    ) -> Request | None: ...

    def close(
        self,
        request_id: str,
        action: Action,
        *,
        at: float,
        decision: Decision | None = None,
        reason: str = "",
    ) -> Request | None: ...

    def expire_due(self, at: float) -> list[str]: ...

    def record_outcome(self, request_id: str, outcome: dict[str, Any]) -> None: ...

    def events(self, request_id: str) -> list[dict[str, Any]]: ...

    def verify_chain(self) -> bool: ...

    def claim_update(self, update_id: str | int) -> bool: ...

    def processing_update(self, update_id: str | int) -> AbstractContextManager[bool]: ...

    def get_meta(self, key: str) -> str | None: ...

    def set_meta(self, key: str, value: str) -> None: ...


def _atomic(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._transaction():
            return method(self, *args, **kwargs)
    return wrapped


class Store:
    """SQLite store (the default)."""

    def __init__(self, path: Path | str) -> None:
        self._local = threading.local()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(SCHEMA)
            self._ensure_columns(conn)

    # -- plumbing -----------------------------------------------------------

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection) -> None:
        """Add columns introduced after a database was first created."""
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}
        for name, ddl in _ADDED_COLUMNS.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE requests ADD COLUMN {name} {ddl}")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """A connection that is always closed (the sqlite3 context manager is not)."""
        active = getattr(self._local, "connection", None)
        if active is not None:
            yield active
            return
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Nested store calls on this thread share the outer commit or rollback."""
        if getattr(self._local, "connection", None) is not None:
            yield
            return
        with self._connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._local.connection = conn
            try:
                yield
            finally:
                del self._local.connection

    @contextmanager
    def processing_update(self, update_id: str | int) -> Iterator[bool]:
        with self._transaction():
            yield self.claim_update(update_id)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    # -- requests -----------------------------------------------------------

    @_atomic
    def create(self, request: Request, token_digest: str | None) -> Request:
        try:
            with self._connection() as conn:
                conn.execute(
                    """INSERT INTO requests (id, kind, prompt, options, context, source,
                       chat_id, actor_id, status, version, fingerprint, token_hash,
                       idempotency_key, created_at, expires_at, message_id,
                       input_type, details_url, files)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        request.id,
                        request.kind.value,
                        request.prompt,
                        _encode_options(request.options),
                        json.dumps(request.context, default=str),
                        request.source,
                        request.chat_id,
                        request.actor_id,
                        request.status.value,
                        request.version,
                        request.fingerprint,
                        token_digest,
                        request.idempotency_key,
                        request.created_at,
                        request.expires_at,
                        request.message_id,
                        request.input_type,
                        request.details_url,
                        json.dumps([f.to_dict() for f in request.files]) if request.files else None,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            existing = None
            if request.idempotency_key is not None:
                existing = self.find_by_idempotency(request.source, request.idempotency_key)
            if existing is None and token_digest is not None:
                existing = self.find_by_token(token_digest)
            if existing is None:
                raise
            raise DuplicateRequest(existing) from exc
        detail: dict[str, Any] = {"status": request.status.value}
        if request.files:
            detail["files"] = [f.sha256 for f in request.files]
        self._event(request.id, "created", None, detail)
        return request

    def get(self, request_id: str) -> Request | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
        return _row_to_request(row) if row else None

    def find_by_token(self, token_digest: str) -> Request | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE token_hash = ?", (token_digest,)
            ).fetchone()
        return _row_to_request(row) if row else None

    def find_by_idempotency(self, source: str, key: str) -> Request | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE source = ? AND idempotency_key = ?",
                (source, key),
            ).fetchone()
        return _row_to_request(row) if row else None

    def find_by_message(self, chat_id: int | str | None, message_id: int) -> Request | None:
        """The open text request whose prompt message this reply answers."""
        if chat_id is None:
            return None
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE status = 'open' AND input_type IS NOT NULL"
                " AND chat_id = ? AND message_id = ? ORDER BY created_at DESC LIMIT 1",
                (chat_id, message_id),
            ).fetchone()
        return _row_to_request(row) if row else None

    def list_open(self, source: str | None = None) -> list[Request]:
        sql = "SELECT * FROM requests WHERE status = 'open'"
        args: list[Any] = []
        if source is not None:
            sql += " AND source = ?"
            args.append(source)
        sql += " ORDER BY created_at"
        with self._connection() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [_row_to_request(row) for row in rows]

    def set_message_ref(self, request_id: str, chat_id: int | str, message_id: int) -> None:
        with self._connection() as conn:
            conn.execute(
                "UPDATE requests SET chat_id = ?, message_id = ? WHERE id = ?",
                (chat_id, message_id, request_id),
            )

    # -- transitions --------------------------------------------------------

    def begin_confirm(
        self, request_id: str, actor_id: int | str, at: float, window: float, option_id: str
    ) -> bool:
        """Atomically claim the first of two presses.

        True means this press *started* a confirmation and the human must press
        again. False means this press is the confirming one (or the request has
        moved on, which the caller re-checks).
        """
        cutoff = at - max(0.0, window)
        with self._connection() as conn:
            cur = conn.execute(
                "UPDATE requests SET confirm_at = ?, confirm_by = ?, confirm_option = ?"
                " WHERE id = ? AND status = 'open'"
                " AND (confirm_at IS NULL OR confirm_at < ? OR confirm_by IS NOT ? OR confirm_option IS NOT ?)",
                (at, actor_id, option_id, request_id, cutoff, actor_id, option_id),
            )
        return cur.rowcount == 1

    @_atomic
    def decide(
        self,
        request_id: str,
        option_id: str,
        *,
        actor_id: int | str | None,
        actor_name: str | None,
        at: float,
        token_digest: str | None = None,
    ) -> Request | None:
        """Conditionally move open -> resolved. None means someone else won."""
        request = self.get(request_id)
        if request is None or not state.can(request.status, Action.RESOLVE):
            return None
        option = request.option(option_id)
        if option is None:
            return None
        decision = Decision(
            status=Status.RESOLVED,
            option=option.id,
            label=option.label,
            actor_id=actor_id,
            actor_name=actor_name,
            at=at,
            request_id=request_id,
            value=option.value,
        )
        sql = (
            "UPDATE requests SET status = 'resolved', version = version + 1,"
            " decided_at = ?, decision = ?, confirm_at = NULL, confirm_by = NULL, confirm_option = NULL"
            " WHERE id = ? AND status = 'open'"
        )
        args: list[Any] = [at, json.dumps(decision.to_dict(), default=str), request_id]
        if token_digest is not None:
            sql += " AND token_hash = ?"
            args.append(token_digest)
        with self._connection() as conn:
            cur = conn.execute(sql, args)
        if cur.rowcount != 1:
            return None
        self._event(
            request_id,
            "resolved",
            actor_id,
            {"option": option.id, "label": option.label, "actor_name": actor_name},
        )
        return self.get(request_id)

    @_atomic
    def answer_text(
        self,
        request_id: str,
        text: str,
        *,
        actor_id: int | str | None,
        actor_name: str | None,
        at: float,
        token_digest: str | None = None,
    ) -> Request | None:
        """Resolve a text request with the human's reply."""
        request = self.get(request_id)
        if request is None or not state.can(request.status, Action.RESOLVE):
            return None
        if not request.expects_text or request.answer_error(text):
            return None
        decision = Decision(
            status=Status.RESOLVED,
            option=None,
            label="Text answer",
            actor_id=actor_id,
            actor_name=actor_name,
            at=at,
            request_id=request_id,
            value=text,
        )
        sql = (
            "UPDATE requests SET status = 'resolved', version = version + 1,"
            " decided_at = ?, decision = ?, input_value = ?,"
            " confirm_at = NULL, confirm_by = NULL, confirm_option = NULL"
            " WHERE id = ? AND status = 'open'"
        )
        args: list[Any] = [at, json.dumps(decision.to_dict(), default=str), text, request_id]
        if token_digest is not None:
            sql += " AND token_hash = ?"
            args.append(token_digest)
        with self._connection() as conn:
            cur = conn.execute(sql, args)
        if cur.rowcount != 1:
            return None
        # The event chain stores the shape, not the answer body.
        self._event(request_id, "answered_text", actor_id, {"chars": len(text)})
        return self.get(request_id)

    @_atomic
    def close(
        self,
        request_id: str,
        action: Action,
        *,
        at: float,
        decision: Decision | None = None,
        reason: str = "",
    ) -> Request | None:
        request = self.get(request_id)
        if request is None:
            return None
        try:
            target = state.next_status(request.status, action)
        except state.TransitionError:
            return None
        payload = (
            decision.to_dict()
            if decision
            else Decision(status=target, at=at, request_id=request_id, reason=reason or None).to_dict()
        )
        with self._connection() as conn:
            cur = conn.execute(
                "UPDATE requests SET status = ?, version = version + 1, decided_at = ?,"
                " decision = ?, confirm_at = NULL, confirm_by = NULL, confirm_option = NULL"
                " WHERE id = ? AND status = 'open'",
                (target.value, at, json.dumps(payload, default=str), request_id),
            )
        if cur.rowcount != 1:
            return None
        self._event(request_id, target.value, None, {"reason": reason} if reason else {})
        return self.get(request_id)

    def expire_due(self, at: float) -> list[str]:
        """Mark every open request past its deadline as expired. Returns their ids."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT id FROM requests WHERE status = 'open' AND expires_at <= ?", (at,)
            ).fetchall()
        expired: list[str] = []
        for row in rows:
            if self.close(
                row["id"],
                Action.EXPIRE,
                at=at,
                decision=Decision(
                    status=Status.EXPIRED, at=at, reason="timeout", request_id=row["id"]
                ),
                reason="timeout",
            ):
                expired.append(row["id"])
        return expired

    @_atomic
    def record_outcome(self, request_id: str, outcome: dict[str, Any]) -> None:
        with self._connection() as conn:
            conn.execute(
                "UPDATE requests SET outcome = ? WHERE id = ?",
                (json.dumps(outcome, default=str), request_id),
            )
        self._event(request_id, "outcome", None, outcome)

    # -- dedupe -------------------------------------------------------------

    def claim_update(self, update_id: str | int) -> bool:
        """True the first time this update is seen; False on every replay."""
        key = str(update_id)
        now = time.time()
        with self._connection() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO updates (update_id, at) VALUES (?, ?)", (key, now)
            )
            claim = cur.rowcount == 1
            if claim:
                conn.execute("DELETE FROM updates WHERE at < ?", (now - UPDATE_RETENTION,))
        return claim

    # -- events -------------------------------------------------------------

    def _event(
        self, request_id: str, event_type: str, actor_id: int | str | None, detail: dict[str, Any]
    ) -> None:
        at = time.time()
        body = json.dumps(
            {"r": request_id, "t": event_type, "d": detail, "actor": actor_id, "at": at},
            sort_keys=True, default=str,
        )
        with self._connection() as conn:
            row = conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row["hash"] if row else None
            digest = hashlib.sha256(((prev or "") + body).encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT INTO events (request_id, at, type, actor_id, detail, prev_hash, hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (request_id, at, event_type, actor_id, body, prev, digest),
            )

    def events(self, request_id: str) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE request_id = ? ORDER BY seq", (request_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def verify_chain(self) -> bool:
        """True when every event hash still follows from the one before it."""
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        prev: str | None = None
        for row in rows:
            digest = hashlib.sha256(((prev or "") + row["detail"]).encode("utf-8")).hexdigest()
            if row["prev_hash"] != prev or row["hash"] != digest:
                return False
            detail = json.loads(row["detail"])
            if detail["r"] != row["request_id"] or detail["t"] != row["type"]:
                return False
            # Legacy events did not bind the actor or time.
            if "at" in detail and (detail["at"] != row["at"] or detail["actor"] != row["actor_id"]):
                return False
            prev = row["hash"]
        return True

    # -- meta ---------------------------------------------------------------

    @_atomic
    def bind_bot(self, bot_id: str) -> bool:
        """Bind once under the SQLite write lock. Legacy offsets have no known owner."""
        owner = self.get_meta("telegram_bot_id")
        if owner is None:
            self.set_meta("telegram_bot_id", bot_id)
            with self._connection() as conn:
                conn.execute("DELETE FROM meta WHERE key IN ('telegram_offset', 'telegram_offset_time')")
            return True
        return owner == bot_id

    def get_meta(self, key: str) -> str | None:
        with self._connection() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


SQLiteStore = Store


def _row_to_request(row: sqlite3.Row) -> Request:
    return Request(
        id=row["id"],
        kind=Kind(row["kind"]),
        prompt=row["prompt"],
        options=_decode_options(row["options"]),
        context=json.loads(row["context"]),
        source=row["source"],
        chat_id=row["chat_id"],
        actor_id=row["actor_id"],
        status=Status(row["status"]),
        version=row["version"],
        fingerprint=row["fingerprint"],
        idempotency_key=row["idempotency_key"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        decided_at=row["decided_at"],
        decision=Decision.from_dict(json.loads(row["decision"])) if row["decision"] else None,
        message_id=row["message_id"],
        outcome=json.loads(row["outcome"]) if row["outcome"] else None,
        input_type=row["input_type"],
        input_value=row["input_value"],
        confirm_at=row["confirm_at"],
        confirm_by=row["confirm_by"],
        confirm_option=row["confirm_option"],
        details_url=row["details_url"],
        files=tuple(FileRef(**f) for f in json.loads(row["files"] or "[]")),
    )
