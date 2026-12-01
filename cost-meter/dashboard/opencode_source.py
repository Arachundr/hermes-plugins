"""OpenCode usage source: per-session aggregation from the local OpenCode DB.

Reads ~/.local/share/opencode/opencode.db (or $XDG_DATA_HOME / $OPENCODE_DB)
strictly read-only. Primary path is the v1 ``session`` + ``message`` tables;
if those are empty it falls back to the newer ``session_v2`` + ``session_message``
tables. Never raises: every call returns a dict with ``available``/``error``.

The 146 MB file is never re-read on every poll: results are cached for 60 s and
keyed by (path, days, mtime, size) under a lock.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 60.0
_RUNNING_WINDOW = 10 * 60.0


# --------------------------------------------------------------------------- #
# paths / hooks
# --------------------------------------------------------------------------- #

def _default_db_path() -> str:
    env = os.environ.get("OPENCODE_DB")
    if env:
        return env
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return os.path.join(xdg, "opencode", "opencode.db")
    return os.path.join(os.path.expanduser("~"), ".local", "share", "opencode", "opencode.db")


_db_path = _default_db_path


def _ro(path: str):
    if not path or not os.path.exists(path):
        return None
    try:
        return sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return None


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _num(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _flt(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _zero_tokens() -> dict:
    return {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}


def _add_tokens(a: dict, b: dict) -> dict:
    return {
        "input": a["input"] + b["input"],
        "output": a["output"] + b["output"],
        "reasoning": a["reasoning"] + b["reasoning"],
        "cache_read": a["cache_read"] + b["cache_read"],
        "cache_write": a["cache_write"] + b["cache_write"],
    }


def _tokens_from_obj(obj: dict) -> dict:
    t = obj.get("tokens") or {}
    cache = t.get("cache") or {}
    return {
        "input": _num(t.get("input")),
        "output": _num(t.get("output")),
        "reasoning": _num(t.get("reasoning")),
        "cache_read": _num(cache.get("read")),
        "cache_write": _num(cache.get("write")),
    }


def _cost_state(cost: float, model_ids: list, providers: list) -> str:
    if cost > 0:
        return "exact"
    ids = [m for m in model_ids if m]
    if ids and all(m.endswith(":free") for m in ids):
        return "subscription"
    if providers and all(p in ("free", "opencode-go") for p in providers if p):
        return "subscription"
    return "estimate"


def _model_label(model_id: str, provider: str) -> str:
    if provider and model_id and not model_id.startswith(provider + "/"):
        return provider + "/" + model_id
    return model_id or provider or "?"


def _project_name(directory: str) -> str:
    if not directory:
        return ""
    return os.path.basename(directory.rstrip("/\\")) or directory


# --------------------------------------------------------------------------- #
# v1 aggregation
# --------------------------------------------------------------------------- #

def _aggregate_v1(db, since_ms: float) -> list:
    sessions = {}
    try:
        meta = db.execute(
            "select id, coalesce(parent_id,''), coalesce(title,''),"
            " coalesce(directory,''), coalesce(agent,''), coalesce(time_updated,0)"
            " from session").fetchall()
    except sqlite3.Error:
        return []
    for sid, parent, title, directory, agent, updated in meta:
        sessions[sid] = {
            "id": sid, "title": (title or "")[:60], "parent_id": parent or None,
            "project": _project_name(directory), "models": {}, "agents": set(),
            "calls": 0, "tokens": _zero_tokens(), "cost": 0.0,
            "updated_at": _num(updated) / 1000.0, "newest": 0.0,
            "newest_completed": 0.0,
        }
    try:
        rows = db.execute(
            "select session_id, time_created, data from message"
            " where time_created >= ?", (since_ms,)).fetchall()
    except sqlite3.Error:
        return []
    for sid, created, data in rows:
        s = sessions.get(sid)
        if not s:
            continue
        try:
            obj = json.loads(data)
        except (ValueError, TypeError):
            continue
        if obj.get("role") != "assistant":
            continue
        s["calls"] += 1
        s["tokens"] = _add_tokens(s["tokens"], _tokens_from_obj(obj))
        s["cost"] += _flt(obj.get("cost"))
        mid = obj.get("modelID") or ""
        prov = obj.get("providerID") or ""
        label = _model_label(mid, prov)
        m = s["models"].setdefault(label, {"calls": 0, "tokens": _zero_tokens()})
        m["calls"] += 1
        m["tokens"] = _add_tokens(m["tokens"], _tokens_from_obj(obj))
        if obj.get("agent"):
            s["agents"].add(obj["agent"])
        t = obj.get("time") or {}
        c = _num(t.get("created"))
        comp = _num(t.get("completed"))
        if c > s["newest"]:
            s["newest"] = c
            s["newest_completed"] = comp
    return _finalize(sessions.values())


# --------------------------------------------------------------------------- #
# v2 aggregation
# --------------------------------------------------------------------------- #

def _aggregate_v2(db, since_ms: float) -> list:
    sessions = {}
    try:
        meta = db.execute(
            "select id, coalesce(parent_id,''), coalesce(title,''),"
            " coalesce(directory,''), coalesce(agent,''), coalesce(time_updated,0)"
            " from session_v2").fetchall()
    except sqlite3.Error:
        return []
    for sid, parent, title, directory, agent, updated in meta:
        sessions[sid] = {
            "id": sid, "title": (title or "")[:60], "parent_id": parent or None,
            "project": _project_name(directory), "models": {}, "agents": set(),
            "calls": 0, "tokens": _zero_tokens(), "cost": 0.0,
            "updated_at": _num(updated) / 1000.0, "newest": 0.0,
            "newest_completed": 0.0,
        }
    try:
        rows = db.execute(
            "select session_id, time_created, data from session_message"
            " where type='assistant' and time_created >= ?", (since_ms,)).fetchall()
    except sqlite3.Error:
        return []
    for sid, created, data in rows:
        s = sessions.get(sid)
        if not s:
            continue
        try:
            obj = json.loads(data)
        except (ValueError, TypeError):
            continue
        s["calls"] += 1
        s["tokens"] = _add_tokens(s["tokens"], _tokens_from_obj(obj))
        s["cost"] += _flt(obj.get("cost"))
        model = obj.get("model") or {}
        mid = model.get("id") or ""
        prov = model.get("providerID") or ""
        label = _model_label(mid, prov)
        m = s["models"].setdefault(label, {"calls": 0, "tokens": _zero_tokens()})
        m["calls"] += 1
        m["tokens"] = _add_tokens(m["tokens"], _tokens_from_obj(obj))
        if obj.get("agent"):
            s["agents"].add(obj["agent"])
        t = obj.get("time") or {}
        c = _num(t.get("created"))
        comp = _num(t.get("completed"))
        if c > s["newest"]:
            s["newest"] = c
            s["newest_completed"] = comp
    return _finalize(sessions.values())


def _finalize(session_list) -> list:
    out = []
    now_ms = time.time() * 1000.0
    for s in session_list:
        if s["calls"] <= 0:
            continue
        model_ids = list(s["models"].keys())
        providers = []
        for label in model_ids:
            if "/" in label:
                providers.append(label.split("/", 1)[0])
        state = _cost_state(s["cost"], model_ids, providers)
        running = (s["newest"] > 0 and s["newest_completed"] == 0
                   and (now_ms - s["newest"]) <= _RUNNING_WINDOW * 1000.0)
        out.append({
            "id": s["id"], "title": s["title"], "parent_id": s["parent_id"],
            "project": s["project"],
            "models": [{"model": k, "calls": v["calls"], "tokens": v["tokens"]}
                       for k, v in sorted(s["models"].items())],
            "agents": sorted(s["agents"]),
            "calls": s["calls"], "tokens": s["tokens"],
            "cost_usd": round(s["cost"], 6), "cost_state": state,
            "updated_at": s["updated_at"], "running": running,
        })
    out.sort(key=lambda x: x["updated_at"], reverse=True)
    return out


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #

def _empty(error: str, path: str) -> dict:
    return {
        "available": False, "error": error, "path": path,
        "sessions": [],
        "totals": {"calls": 0, "tokens": _zero_tokens(), "cost_usd": 0.0,
                   "cost_state": "unknown", "sessions": 0},
    }


def _totals(sessions: list) -> dict:
    calls = 0
    tokens = _zero_tokens()
    cost = 0.0
    for s in sessions:
        calls += s["calls"]
        tokens = _add_tokens(tokens, s["tokens"])
        cost += s["cost_usd"]
    states = {s["cost_state"] for s in sessions}
    if "exact" in states:
        state = "exact"
    elif states == {"subscription"}:
        state = "subscription"
    elif "estimate" in states:
        state = "estimate"
    else:
        state = "subscription" if states else "unknown"
    return {"calls": calls, "tokens": tokens, "cost_usd": round(cost, 6),
            "cost_state": state, "sessions": len(sessions)}


def summary(days: int = 7, limit: int = 40) -> dict:
    path = _db_path()
    if not path or not os.path.exists(path):
        return _empty("opencode db not found", path or "")
    try:
        st = os.stat(path)
        key = (path, int(days), int(st.st_mtime), int(st.st_size))
    except OSError:
        key = (path, int(days), 0, 0)

    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    since_ms = (now - int(days) * 86400) * 1000.0
    db = _ro(path)
    if not db:
        return _empty("opencode db locked", path)
    try:
        sessions = _aggregate_v1(db, since_ms)
        if not sessions:
            sessions = _aggregate_v2(db, since_ms)
    except sqlite3.Error as exc:
        return _empty("db error: " + str(exc)[:120], path)
    finally:
        db.close()

    sessions = sessions[:limit] if limit and limit > 0 else sessions
    result = {
        "available": True, "error": None, "path": path,
        "days": int(days), "sessions": sessions, "totals": _totals(sessions),
    }
    with _CACHE_LOCK:
        _CACHE[key] = (now, result)
    return result