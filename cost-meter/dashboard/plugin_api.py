"""cost-meter backend: exact per-session OpenRouter spend, per model.

Numbers come from two places only:
  * ledger.py -> the local SQLite ledger, one row per generation
  * OpenRouter /credits for the account balance (cached 60 s per profile)

Nothing here calls an LLM, so the pane itself never costs a token.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import urllib.request

from fastapi import APIRouter

# The plugin host imports this file standalone (no package context), so its own
# directory must be importable before `ledger` can be found next to it.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:  # normal import path (plugin package)
    from . import ledger as L
    from . import hermes_source as H
    from . import opencode_source as O
except Exception:  # standalone import: the host loads this file by path
    import ledger as L  # type: ignore
    import hermes_source as H  # type: ignore
    import opencode_source as O  # type: ignore

router = APIRouter()

HERMES = L.HERMES
PROFILES = L.PROFILES_DIR
LEDGER = L.DB_PATH

SYNC_EVERY = 25.0  # seconds between background top-ups while the pane polls

_sync_state = {"running": False, "last_attempt": 0.0,
               "last_ok": None, "last_error": None, "last_stats": None}
_balance_cache: dict[str, dict] = {}
_state_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _ro(path: str) -> sqlite3.Connection | None:
    if not os.path.exists(path):
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return None


def _profile_db(profile: str | None) -> str:
    return os.path.join(L.profile_dir(profile), "state.db")


def _kick_sync() -> None:
    """Start one background top-up at most every SYNC_EVERY seconds."""
    now = time.time()
    with _state_lock:
        if _sync_state["running"] or now - _sync_state["last_attempt"] < SYNC_EVERY:
            return
        _sync_state["running"] = True
        _sync_state["last_attempt"] = now

    def run():
        try:
            stats = L.sync()
        except Exception as exc:  # noqa: BLE001
            stats = {"ok": False, "error": str(exc)[:200]}
        with _state_lock:
            _sync_state["running"] = False
            _sync_state["last_stats"] = stats
            if stats.get("ok"):
                _sync_state["last_ok"] = stats.get("at") or time.time()
                _sync_state["last_error"] = None
            else:
                _sync_state["last_error"] = stats.get("error") or "sync failed"

    threading.Thread(target=run, daemon=True).start()


def _session_tokens(profile: str | None, session_id: str) -> dict:
    tokens = {"calls": 0, "in": 0, "out": 0, "cache": 0, "cache_write": 0}
    db = _ro(_profile_db(profile))
    if not db or not session_id:
        return tokens
    try:
        row = db.execute(
            "select coalesce(api_call_count,0), coalesce(input_tokens,0),"
            " coalesce(output_tokens,0), coalesce(cache_read_tokens,0),"
            " coalesce(cache_write_tokens,0)"
            " from sessions where id = ?", (session_id,)).fetchone()
        if row:
            tokens = {"calls": row[0], "in": row[1], "out": row[2],
                      "cache": row[3], "cache_write": row[4]}
    except sqlite3.Error:
        pass
    finally:
        db.close()
    return tokens


def _session_models(session_id: str) -> tuple[list[dict], dict]:
    """Per-model rows plus an aggregate; both derived from one SQL pass."""
    models: list[dict] = []
    total = {"calls": 0, "cost_usd": 0.0, "unknown": 0, "pending": 0,
             "in": 0, "out": 0, "cache": 0, "actual_calls": 0}
    if not session_id:
        return models, total
    db = _ro(LEDGER)
    if not db:
        return models, total
    try:
        rows = db.execute(
            "select coalesce(nullif(model_billed,''), nullif(model,''), '?') as m,"
            " count(*), sum(coalesce(cost_usd,0)),"
            " sum(case when cost_status='actual' then 1 else 0 end),"
            " sum(case when cost_status is null or cost_status='unknown' then 1 else 0 end),"
            " sum(case when cost_status='pending' then 1 else 0 end),"
            " sum(coalesce(tokens_in,0)), sum(coalesce(tokens_out,0)),"
            " sum(coalesce(tokens_cached,0)), max(provider)"
            " from generations where session_id = ? group by m"
            " order by 3 desc, 2 desc", (session_id,)).fetchall()
        for (model, calls, cost, actual, unknown, pending,
             tin, tout, cache, provider) in rows:
            row = {"model": model, "calls": int(calls), "cost_usd": round(cost or 0, 6),
                   "actual_calls": int(actual or 0), "unknown_calls": int(unknown or 0),
                   "pending_calls": int(pending or 0), "in": int(tin or 0),
                   "out": int(tout or 0), "cache": int(cache or 0),
                   "provider": provider or ""}
            models.append(row)
            total["calls"] += row["calls"]
            total["cost_usd"] += row["cost_usd"]
            total["unknown"] += row["unknown_calls"]
            total["pending"] += row["pending_calls"]
            total["actual_calls"] += row["actual_calls"]
            total["in"] += row["in"]
            total["out"] += row["out"]
            total["cache"] += row["cache"]
    except sqlite3.Error:
        pass
    finally:
        db.close()
    total["cost_usd"] = round(total["cost_usd"], 6)
    return models, total


def _sync_info() -> dict:
    with _state_lock:
        running = _sync_state["running"]
        last_ok = _sync_state["last_ok"]
        err = _sync_state["last_error"]
        last_attempt = _sync_state["last_attempt"]
    if last_ok is None:  # fresh process: fall back to the newest confirmed row
        db = _ro(LEDGER)
        if db:
            try:
                row = db.execute("select max(checked_at) from generations"
                                 " where cost_status='actual'").fetchone()
                last_ok = row[0] if row and row[0] else None
            except sqlite3.Error:
                pass
            finally:
                db.close()
    return {"at": last_ok, "running": running, "error": err,
            "age_s": round(time.time() - last_ok, 1) if last_ok else None,
            "attempted_at": last_attempt or None}


# --------------------------------------------------------------------------- #
# routes
# --------------------------------------------------------------------------- #

@router.get("/health")
async def health():
    return {"ok": True, "ledger": os.path.exists(LEDGER)}


@router.get("/overview")
async def overview(profile: str = "", session_id: str = "", oc_days: int = 7):
    _kick_sync()
    try:
        hermes = H.overview(profile, session_id)
    except Exception as exc:  # noqa: BLE001 - one source must not break the pane
        hermes = {"available": False, "error": str(exc)[:200]}
    try:
        opencode = O.summary(days=oc_days)
    except Exception as exc:  # noqa: BLE001
        opencode = {"available": False, "error": str(exc)[:200], "sessions": []}
    return {"hermes": hermes, "opencode": opencode,
            "sync": _sync_info(), "at": time.time()}


@router.get("/sources")
async def sources():
    opencode_path = O._db_path()
    opencode_size = None
    try:
        if opencode_path and os.path.exists(opencode_path):
            opencode_size = os.path.getsize(opencode_path)
    except OSError:
        pass
    return {
        "hermes": {"path": _profile_db(""), "available": os.path.exists(_profile_db(""))},
        "opencode": {"path": opencode_path, "size": opencode_size,
                     "available": bool(opencode_size)},
        "ledger": {"path": LEDGER, "available": os.path.exists(LEDGER)},
        "openrouter_key": bool(L.api_key("")),
        "sync": _sync_info(),
    }


@router.get("/sync")
async def sync_now(limit: int = 80):
    """Synchronous top-up; used by tests and the manual refresh."""
    stats = L.sync(limit=limit)
    with _state_lock:
        if stats.get("ok"):
            _sync_state["last_ok"] = stats.get("at") or time.time()
            _sync_state["last_error"] = None
        else:
            _sync_state["last_error"] = stats.get("error") or "sync failed"
    return stats


@router.get("/session")
async def session(profile: str = "", session_id: str = ""):
    resolved_name, _ = H.resolve_profile(profile, session_id)
    tokens = _session_tokens(resolved_name, session_id)
    models, total = _session_models(session_id)
    _kick_sync()

    complete = total["unknown"] == 0 and total["pending"] == 0
    cost_state = "exact" if total["calls"] > 0 and total["unknown"] == 0 and total["pending"] == 0 else (
        "estimate" if total["calls"] > 0 else "unknown")
    cost_known = cost_state in ("exact", "estimate")

    subagent_count = 0
    subagent_cost_known = True
    try:
        tree = H.session_tree(resolved_name, session_id)
        subagent_count = tree["subagent_totals"]["count"]
        subagent_cost_known = tree["subagent_totals"]["cost_known"]
    except Exception:  # noqa: BLE001 - never break /session
        pass

    return {
        "session_id": session_id,
        "profile": resolved_name,
        "tokens": tokens,
        "cost_usd": total["cost_usd"],
        "billed_calls": total["calls"],
        "unknown_calls": total["unknown"],
        "pending_calls": total["pending"],
        "complete": complete,
        "cost_state": cost_state,
        "cost_known": cost_known,
        "subagent_count": subagent_count,
        "subagent_cost_known": subagent_cost_known,
        "models": models,
        "sync": _sync_info(),
    }


@router.get("/mru")
async def mru(profile: str = "", limit: int = 8):
    out = []
    db = _ro(_profile_db(profile))
    if not db:
        return {"items": []}
    try:
        rows = db.execute(
            "select id, coalesce(title,''), coalesce(api_call_count,0),"
            " coalesce(input_tokens,0), coalesce(output_tokens,0), coalesce(last_activity_at,0)"
            " from sessions order by last_activity_at desc limit ?", (limit,)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        db.close()

    costs = {}
    led = _ro(LEDGER)
    if led:
        try:
            for sid, c, n in led.execute(
                    "select session_id, coalesce(sum(cost_usd),0), count(*)"
                    " from generations group by session_id"):
                costs[sid] = (round(c, 6), n)
        except sqlite3.Error:
            pass
        finally:
            led.close()

    for sid, title, calls, tin, tout, last in rows:
        c, n = costs.get(sid, (None, 0))
        out.append({"id": sid, "title": title[:60], "calls": calls, "in": tin,
                    "out": tout, "last": last, "cost_usd": c, "billed_calls": n})
    return {"items": out}


@router.get("/balance")
async def balance(profile: str = "", fresh: int = 0):
    now = time.time()
    cached = _balance_cache.get(profile)
    if not fresh and cached and now - cached["at"] < 60:
        return {"cached": True, **cached["data"]}
    key = L.api_key(profile)
    if not key:
        return {"error": "no api key"}
    try:
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/credits",
            headers={"Authorization": f"Bearer {key}",
                     "User-Agent": "hermes-cost-meter"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.load(resp)["data"]
        data = {"total_credits": d.get("total_credits"),
                "total_usage": d.get("total_usage")}
        _balance_cache[profile] = {"at": now, "data": data}
        return {"cached": False, **data}
    except Exception as exc:  # noqa: BLE001 - surface, never crash the pane
        return {"error": str(exc)[:200]}
