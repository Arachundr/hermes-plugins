"""cost-meter ledger: exact billed cost per generation.

Two sources, strictly separated:
  * WHO / WHICH SESSION / WHICH MODEL — Hermes' own generation map
    (<profile>/state.db -> session_generation_map). We only read it.
  * HOW MUCH — OpenRouter GET /api/v1/generation?id=<gen_id>. The only
    number that reflects an actual charge.

Nothing here calls a model, so it never costs a token. Writes go to a single
SQLite file with WAL + busy_timeout + retries so a concurrent reader cannot
kill a whole batch again (the 1.0 failure mode).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERMES = os.path.join(os.environ.get("LOCALAPPDATA", ""), "hermes")
DB_PATH = os.path.join(HERMES, "usage_ledger.db")
PROFILES_DIR = os.path.join(HERMES, "profiles")

MAX_FETCH_PER_CYCLE = 80
RETRY_AFTER = 40.0
WORKERS = 4
REQUEST_TIMEOUT = 12

_write_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# connections
# --------------------------------------------------------------------------- #

def connect_write() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _ro(path: str) -> sqlite3.Connection | None:
    if not os.path.exists(path):
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return None


# --------------------------------------------------------------------------- #
# schema
# --------------------------------------------------------------------------- #

def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS generations (
            gen_id TEXT PRIMARY KEY,
            ts_utc TEXT,
            profile TEXT,
            session_id TEXT,
            model TEXT,
            tokens_in INTEGER,
            tokens_out INTEGER,
            tokens_cached INTEGER,
            cost_usd REAL,
            model_billed TEXT,
            fetched_at TEXT
        )
    """)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(generations)")}
    added = False
    for col, decl in (
        ("task", "TEXT"),
        ("source", "TEXT"),
        ("cost_status", "TEXT"),
        ("checked_at", "REAL"),
        ("attempts", "INTEGER DEFAULT 0"),
        ("provider", "TEXT"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE generations ADD COLUMN {col} {decl}")
            added = True
    # 1.0 rows: a positive cost came from a real fetch; a zero may simply never
    # have settled. Mark them so the pane can say "н/д" instead of "$0".
    if added:
        conn.execute("UPDATE generations SET cost_status='actual' "
                     "WHERE cost_status IS NULL AND cost_usd > 0")
        conn.execute("UPDATE generations SET cost_status='unknown' "
                     "WHERE cost_status IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_gen_session ON generations(session_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_gen_status ON generations(cost_status)")
    conn.commit()


# --------------------------------------------------------------------------- #
# discovery
# --------------------------------------------------------------------------- #

def profile_dbs() -> list[tuple[str, str]]:
    """(profile_name, state.db path) for every profile that has one."""
    out = []
    default_db = os.path.join(HERMES, "state.db")
    if os.path.exists(default_db):
        out.append(("default", default_db))
    if os.path.isdir(PROFILES_DIR):
        for name in sorted(os.listdir(PROFILES_DIR)):
            p = os.path.join(PROFILES_DIR, name, "state.db")
            if os.path.isfile(p):
                out.append((name, p))
    return out


def profile_dir(profile: str | None) -> str:
    if not profile or profile == "default":
        return HERMES
    d = os.path.join(PROFILES_DIR, profile)
    return d if os.path.isdir(d) else HERMES


def api_key(profile: str | None) -> str | None:
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        return key.strip()
    env = os.path.join(profile_dir(profile), ".env")
    try:
        for line in open(env, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line.startswith("OPENROUTER_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return None


# --------------------------------------------------------------------------- #
# the work queue: rows Hermes knows about that we don't have settled
# --------------------------------------------------------------------------- #

def _read_map(path: str) -> list[dict]:
    db = _ro(path)
    if not db:
        return []
    rows = []
    try:
        has = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_generation_map'"
        ).fetchone()
        if not has:
            return []
        for gid, sid, model, task, source, created in db.execute(
                "SELECT generation_id, session_id, model, task, source, created_at "
                "FROM session_generation_map WHERE created_at IS NOT NULL "
                "ORDER BY created_at"):
            rows.append({"gen_id": gid, "session_id": sid, "model": model,
                         "task": task or "", "source": source or "main",
                         "created": float(created)})
    except sqlite3.Error:
        return []
    finally:
        db.close()
    return rows


def _known(conn: sqlite3.Connection) -> dict[str, tuple]:
    out = {}
    for gid, status, checked in conn.execute(
            "SELECT gen_id, cost_status, checked_at FROM generations"):
        out[gid] = (status, float(checked or 0.0))
    return out


# The map occasionally lags a few generations behind the live log (a couple of
# calls per session). The log is therefore a *gap filler*, never the primary
# source: we only take ids the map does not know yet.
LOG_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+INFO\s+"
    r"\[(?P<session>[^]]+)\]\s+agent\.conversation_loop:\s+API call #\d+:\s+"
    r"model=(?P<model>\S+)\s+provider=\S+\s+in=\d+\s+out=\d+.*?id=(?P<gen_id>(?:gen-|gw-)\S+)"
)
LOG_TAIL_BYTES = 4_000_000
LOG_ACTIVE_WINDOW = 3600.0


def _log_path(profile: str) -> str:
    if profile == "default":
        return os.path.join(HERMES, "logs", "agent.log")
    return os.path.join(PROFILES_DIR, profile, "logs", "agent.log")


def _log_generations(profile: str, known_ids: set[str]) -> list[dict]:
    path = _log_path(profile)
    try:
        if not os.path.exists(path):
            return []
        if time.time() - os.path.getmtime(path) > LOG_ACTIVE_WINDOW:
            return []
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > LOG_TAIL_BYTES:
                fh.seek(size - LOG_TAIL_BYTES)
                fh.readline()
            data = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []

    out = []
    for line in data.splitlines():
        m = LOG_RE.search(line)
        if not m:
            continue
        gid = m.group("gen_id")
        if gid in known_ids:
            continue
        try:
            ts = time.mktime(time.strptime(m.group("ts")[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        out.append({"gen_id": gid, "session_id": m.group("session"),
                    "model": m.group("model"), "task": "", "source": "log",
                    "created": ts})
        known_ids.add(gid)
    return out


# --------------------------------------------------------------------------- #
# OpenRouter
# --------------------------------------------------------------------------- #

def fetch_generation(gen_id: str, key: str) -> dict | None:
    url = f"https://openrouter.ai/api/v1/generation?id={gen_id}"
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "hermes-cost-meter")
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("success") is False:
                return None
            return data.get("data")
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(1.5)
                continue
            return None
        except Exception:
            if attempt == 0:
                time.sleep(1.0)
                continue
            return None
    return None


# --------------------------------------------------------------------------- #
# sync
# --------------------------------------------------------------------------- #

def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"


def _write_rows(conn: sqlite3.Connection, rows: list[tuple]) -> int:
    """Insert with retries so a concurrent reader can never lose the batch."""
    done = 0
    for row in rows:
        for attempt in range(4):
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO generations "
                    "(gen_id, ts_utc, profile, session_id, model, tokens_in, tokens_out, "
                    " tokens_cached, cost_usd, model_billed, fetched_at, task, source, "
                    " cost_status, checked_at, attempts, provider) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                done += 1
                break
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc).lower() and attempt < 3:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise
        if done and done % 20 == 0:
            conn.commit()
    conn.commit()
    return done


def sync(limit: int | None = None) -> dict:
    """Top up the ledger. Returns a status dict; never raises."""
    if not os.path.exists(DB_PATH):
        return {"ok": False, "error": "ledger db missing"}
    if not _write_lock.acquire(timeout=20):
        return {"ok": False, "error": "sync already running"}
    started = time.time()
    stats = {"ok": True, "fetched": 0, "failed": 0, "queued": 0, "profiles": 0}
    conn = None
    try:
        conn = connect_write()
        ensure_schema(conn)
        known = _known(conn)
        now = time.time()
        queue: list[tuple[dict, str, str]] = []

        for name, path in profile_dbs():
            rows = _read_map(path)
            if rows:
                stats["profiles"] += 1
            else:
                rows = []
            key = api_key(name)
            if not key:
                continue
            # gap filler: ids the map hasn't caught up with yet
            map_ids = {rec["gen_id"] for rec in rows}
            extra = _log_generations(name, map_ids | set(known))
            if extra:
                stats["log_extra"] = stats.get("log_extra", 0) + len(extra)
                rows = rows + extra
            if not rows:
                continue
            for rec in rows:
                status, checked = known.get(rec["gen_id"], (None, 0.0))
                if status == "actual":
                    continue
                if status == "unknown":  # 1.0 zero row, user asked to leave it
                    continue
                if status == "pending" and now - checked < RETRY_AFTER:
                    continue
                queue.append((rec, key, name))

        queue.sort(key=lambda item: item[0]["created"], reverse=True)
        cap = MAX_FETCH_PER_CYCLE if limit is None else limit
        queue = queue[:cap]
        stats["queued"] = len(queue)

        if queue:
            def work(item):
                rec, key, name = item
                return rec, name, fetch_generation(rec["gen_id"], key)

            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                results = list(pool.map(work, queue))

            out_rows = []
            for rec, name, data in results:
                gid = rec["gen_id"]
                if data is None:
                    prev_status, _ = known.get(gid, (None, 0.0))
                    attempts = 2 if prev_status == "pending" else 1
                    out_rows.append((
                        gid, _iso(rec["created"]), name, rec["session_id"],
                        rec["model"], None, None, None, None, rec["model"], None,
                        rec["task"], rec["source"], "pending", time.time(),
                        attempts, None))
                    stats["failed"] += 1
                    continue

                out_rows.append((
                    gid,
                    _iso(rec["created"]),
                    name,
                    rec["session_id"],
                    rec["model"],
                    int(data.get("native_tokens_prompt") or 0),
                    int(data.get("native_tokens_completion") or 0),
                    int(data.get("native_tokens_cached") or 0),
                    float(data.get("total_cost") or 0),
                    data.get("model") or rec["model"],
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    rec["task"],
                    rec["source"],
                    "actual",
                    time.time(),
                    1,
                    data.get("provider"),
                ))

            stats["fetched"] = _write_rows(conn, out_rows)
        stats["elapsed"] = round(time.time() - started, 2)
        stats["at"] = time.time()
        return stats
    except Exception as exc:  # noqa: BLE001 - never crash the pane
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200],
                "elapsed": round(time.time() - started, 2)}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        _write_lock.release()
