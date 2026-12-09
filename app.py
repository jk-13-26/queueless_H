"""Queueless - intelligent queue management backend (FastAPI + SQLite).

Run:  uvicorn app:app --reload      Docs: http://127.0.0.1:8000/docs
"""
import os
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

DB_PATH = os.environ.get("QUEUELESS_DB", "queueless.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS queues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    avg_service_minutes REAL NOT NULL DEFAULT 5,
    last_token_number INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS counters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    queue_id INTEGER NOT NULL REFERENCES queues(id),
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    avg_service_minutes REAL,
    current_token_id INTEGER
);
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    queue_id INTEGER NOT NULL REFERENCES queues(id),
    number INTEGER NOT NULL,
    code TEXT NOT NULL UNIQUE,
    customer_name TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0 CHECK (priority IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting', 'serving', 'served', 'skipped', 'cancelled')),
    counter_id INTEGER REFERENCES counters(id),
    created_at TEXT NOT NULL,
    called_at TEXT,
    finished_at TEXT,
    UNIQUE (queue_id, number)
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, isolation_level=None)  # autocommit; transactions are explicit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def tx(conn):
    """One atomic transaction. BEGIN IMMEDIATE locks writers, so two counters cannot grab the same token."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


@asynccontextmanager
async def lifespan(_: FastAPI):
    with db() as conn:
        conn.executescript(SCHEMA)
    yield


app = FastAPI(title="Queueless", description="Digital queues, unique tokens, counters and wait-time estimates.", lifespan=lifespan)


# ---------- built-in demo page (works offline, no external files) ----------
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    page = Path(__file__).with_name("index.html")
    if not page.exists():
        raise HTTPException(404, "index.html not found next to app.py")
    return page.read_text(encoding="utf-8")


# ---------- request models ----------
class QueueIn(BaseModel):
    name: str = Field(min_length=1, examples=["General OPD"])
    avg_service_minutes: float = Field(5, gt=0, description="Default average service time per customer")


class TokenIn(BaseModel):
    customer_name: str = Field(min_length=1, examples=["Ayesha"])
    priority: int = Field(0, ge=0, le=1, description="1 = emergency / priority customer")


class CounterIn(BaseModel):
    queue_id: int
    name: str = Field(min_length=1, examples=["Counter 1"])
    avg_service_minutes: float | None = Field(None, gt=0, description="Overrides the queue average for this counter")


class CounterPatch(BaseModel):
    status: Literal["open", "closed"]


# ---------- helpers ----------
def get_or_404(conn, table: str, row_id: int):
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"{table[:-1]} {row_id} not found")
    return row


def estimate(conn, token) -> dict:
    """Customers ahead = waiting tokens that will be called before this one (priority first, then token number).
    If a counter is free, the customer is called straight away (0 min). Otherwise the wait is the number of
    service rounds needed x average service time / number of open counters."""
    ahead = conn.execute(
        """SELECT COUNT(*) FROM tokens WHERE queue_id = ? AND status = 'waiting'
           AND (priority > ? OR (priority = ? AND number < ?))""",
        (token["queue_id"], token["priority"], token["priority"], token["number"]),
    ).fetchone()[0]
    queue = conn.execute("SELECT * FROM queues WHERE id = ?", (token["queue_id"],)).fetchone()
    open_counters = conn.execute(
        "SELECT avg_service_minutes FROM counters WHERE queue_id = ? AND status = 'open'", (token["queue_id"],)
    ).fetchall()
    n_open = len(open_counters)
    avgs = [c["avg_service_minutes"] or queue["avg_service_minutes"] for c in open_counters]
    avg = sum(avgs) / n_open if n_open else queue["avg_service_minutes"]
    free = conn.execute(
        "SELECT COUNT(*) FROM counters WHERE queue_id = ? AND status = 'open' AND current_token_id IS NULL",
        (token["queue_id"],),
    ).fetchone()[0]
    wait = 0 if ahead < free else round((ahead - free + 1) * avg / max(n_open, 1), 1)
    return {"position": ahead + 1, "customers_ahead": ahead, "open_counters": n_open,
            "estimated_wait_minutes": wait, "no_open_counters": n_open == 0}


def token_view(conn, token) -> dict:
    data = dict(token)
    if token["status"] == "waiting":
        data.update(estimate(conn, token))
    return data


def finish_token(conn, token_id: int, new_status: str):
    """Move a serving token to served/skipped and free its counter. Rejects invalid transitions."""
    with tx(conn):
        token = get_or_404(conn, "tokens", token_id)
        if token["status"] != "serving":
            raise HTTPException(409, f"Token is '{token['status']}', only a token being served can be marked {new_status}")
        conn.execute("UPDATE tokens SET status = ?, finished_at = ? WHERE id = ?", (new_status, now(), token_id))
        conn.execute("UPDATE counters SET current_token_id = NULL WHERE id = ?", (token["counter_id"],))
        return get_or_404(conn, "tokens", token_id)


# ---------- queues ----------
@app.post("/queues", status_code=201)
def create_queue(body: QueueIn):
    with db() as conn:
        try:
            cur = conn.execute("INSERT INTO queues (name, avg_service_minutes, created_at) VALUES (?, ?, ?)",
                               (body.name, body.avg_service_minutes, now()))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "A queue with this name already exists")
        return dict(get_or_404(conn, "queues", cur.lastrowid))


@app.get("/queues")
def list_queues():
    with db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM queues ORDER BY id")]


@app.get("/queues/{queue_id}/status")
def queue_status(queue_id: int):
    with db() as conn:
        queue = get_or_404(conn, "queues", queue_id)
        counts = {s: 0 for s in ("waiting", "serving", "served", "skipped", "cancelled")}
        for r in conn.execute("SELECT status, COUNT(*) c FROM tokens WHERE queue_id = ? GROUP BY status", (queue_id,)):
            counts[r["status"]] = r["c"]
        waiting = conn.execute(
            "SELECT * FROM tokens WHERE queue_id = ? AND status = 'waiting' ORDER BY priority DESC, number ASC",
            (queue_id,)).fetchall()
        counters = [dict(c) for c in conn.execute("SELECT * FROM counters WHERE queue_id = ? ORDER BY id", (queue_id,))]
        serving = [dict(t) for t in conn.execute("SELECT * FROM tokens WHERE queue_id = ? AND status = 'serving' ORDER BY called_at", (queue_id,))]
        return {"queue": dict(queue), "counts": counts, "counters": counters, "serving": serving,
                "waiting": [token_view(conn, t) for t in waiting]}


# ---------- tokens ----------
@app.post("/queues/{queue_id}/tokens", status_code=201)
def issue_token(queue_id: int, body: TokenIn):
    with db() as conn, tx(conn):
        get_or_404(conn, "queues", queue_id)
        conn.execute("UPDATE queues SET last_token_number = last_token_number + 1 WHERE id = ?", (queue_id,))
        number = conn.execute("SELECT last_token_number FROM queues WHERE id = ?", (queue_id,)).fetchone()[0]
        code = f"Q{queue_id}-{number:03d}"
        cur = conn.execute(
            "INSERT INTO tokens (queue_id, number, code, customer_name, priority, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (queue_id, number, code, body.customer_name, body.priority, now()))
        return token_view(conn, get_or_404(conn, "tokens", cur.lastrowid))


@app.get("/tokens/{token_id}")
def token_details(token_id: int):
    with db() as conn:
        return token_view(conn, get_or_404(conn, "tokens", token_id))


@app.post("/tokens/{token_id}/serve")
def serve_token(token_id: int):
    with db() as conn:
        finish_token(conn, token_id, "served")
        return dict(get_or_404(conn, "tokens", token_id))


@app.post("/tokens/{token_id}/skip")
def skip_token(token_id: int):
    with db() as conn:
        finish_token(conn, token_id, "skipped")
        return dict(get_or_404(conn, "tokens", token_id))


@app.post("/tokens/{token_id}/cancel")
def cancel_token(token_id: int):
    with db() as conn, tx(conn):
        token = get_or_404(conn, "tokens", token_id)
        if token["status"] not in ("waiting", "serving"):
            raise HTTPException(409, f"Token is already '{token['status']}' and cannot be cancelled")
        conn.execute("UPDATE tokens SET status = 'cancelled', finished_at = ? WHERE id = ?", (now(), token_id))
        if token["status"] == "serving":
            conn.execute("UPDATE counters SET current_token_id = NULL WHERE id = ?", (token["counter_id"],))
        return dict(get_or_404(conn, "tokens", token_id))


# ---------- counters ----------
@app.post("/counters", status_code=201)
def create_counter(body: CounterIn):
    with db() as conn:
        get_or_404(conn, "queues", body.queue_id)
        cur = conn.execute("INSERT INTO counters (queue_id, name, avg_service_minutes) VALUES (?, ?, ?)",
                           (body.queue_id, body.name, body.avg_service_minutes))
        return dict(get_or_404(conn, "counters", cur.lastrowid))


@app.patch("/counters/{counter_id}")
def set_counter_status(counter_id: int, body: CounterPatch):
    with db() as conn, tx(conn):
        counter = get_or_404(conn, "counters", counter_id)
        if body.status == "closed" and counter["current_token_id"] is not None:
            raise HTTPException(409, "Finish or cancel the current token before closing this counter")
        conn.execute("UPDATE counters SET status = ? WHERE id = ?", (body.status, counter_id))
        return dict(get_or_404(conn, "counters", counter_id))


@app.post("/counters/{counter_id}/call-next")
def call_next(counter_id: int):
    """Counter calls the next eligible customer: priority tokens first, then lowest token number."""
    with db() as conn, tx(conn):
        counter = get_or_404(conn, "counters", counter_id)
        if counter["status"] != "open":
            raise HTTPException(409, "Counter is closed")
        if counter["current_token_id"] is not None:
            raise HTTPException(409, "Finish the current customer (serve, skip or cancel) before calling the next")
        nxt = conn.execute(
            "SELECT id FROM tokens WHERE queue_id = ? AND status = 'waiting' ORDER BY priority DESC, number ASC LIMIT 1",
            (counter["queue_id"],)).fetchone()
        if nxt is None:
            raise HTTPException(404, "No customers are waiting")
        conn.execute("UPDATE tokens SET status = 'serving', counter_id = ?, called_at = ? WHERE id = ?",
                     (counter_id, now(), nxt["id"]))
        conn.execute("UPDATE counters SET current_token_id = ? WHERE id = ?", (nxt["id"], counter_id))
        return dict(get_or_404(conn, "tokens", nxt["id"]))
