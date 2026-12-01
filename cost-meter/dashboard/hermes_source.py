"""Hermes usage source: per-session and per-subagent usage from state.db.

Reads the live profile SQLite (read-only) plus the local usage ledger for exact
OpenRouter amounts. Never writes to either database and never raises: every
public call returns a dict with ``available`` and ``error`` keys.

Money is never silently reported as zero: when the per-call amount is unknown
(subscription or unpriced) ``cost_known`` is False so the UI can print "n/a".
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:  # normal import path (plugin package)
    from . import ledger as L
except Exception:  # standalone import: the host loads this file by path
    import ledger as L  # type: ignore

# Module-level hooks so tests can point at temporary fixtures.
LEDGER = L.DB_PATH
_log_path = L._log_path
_profile_dir = L.profile_dir


def _default_profile_db(profile: str) -> str:
    return os.path.join(L.profile_dir(profile), "state.db")


_profile_db = _default_profile_db

_RUNNING_WINDOW = 15 * 60.0
_MAX_DEPTH = 3

# Static context windows (input + output) for models we know; matched by exact
# id first, then by longest substring. Config ``model.context_length`` wins.
CONTEXT_LIMITS = {
    "deepseek-v4.1-flash": 1000000,
    "deepseek-v4-flash": 1000000,
    "deepseek-v4-pro": 1000000,
    "deepseek-chat": 1000000,
    "glm-5.3-flash": 200000,
}

# The live context size comes from the newest "API call #" log line, not from
# the cumulative session counters. Parsed lines are cached per (path, mtime,
# size, session) so a 5 s poll never re-reads the log.
_CTX_TAIL_BYTES = 4_000_000
_CTX_CACHE_TTL = 20.0
_ctx_cache: dict = {}
_ctx_cache_lock = threading.Lock()
_CTX_LOG_RE = re.compile(
    r"\[(?P<session>[^\]]+)\].*?API call #\d+:.*?"
    r"model=(?P<model>\S+).*?\bin=(?P<in>\d+)")

# Session-id -> (profile, path, scanned_at). A 5 s poll must not rescan every
# profile DB, so a hit (or a bounded miss) is reused for _SCAN_TTL seconds.
_SCAN_TTL = 60.0
_scan_cache: dict[str, tuple] = {}
_scan_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# low-level helpers
# --------------------------------------------------------------------------- #

def _ro(path: str):
    if not path or not os.path.exists(path):
        return None
    try:
        return sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return None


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


def _tokens(row) -> dict:
    """row is a mapping/sequence with input/output/cache_read/cache_write/reasoning."""
    get = row.get if hasattr(row, "get") else (lambda k: row[k])
    return {
        "in": _num(get("input_tokens")),
        "out": _num(get("output_tokens")),
        "cache_read": _num(get("cache_read_tokens")),
        "cache_write": _num(get("cache_write_tokens")),
        "reasoning": _num(get("reasoning_tokens")),
    }


def _add_tokens(a: dict, b: dict) -> dict:
    return {
        "in": a["in"] + b["in"],
        "out": a["out"] + b["out"],
        "cache_read": a["cache_read"] + b["cache_read"],
        "cache_write": a["cache_write"] + b["cache_write"],
        "reasoning": a["reasoning"] + b["reasoning"],
    }


def _zero_tokens() -> dict:
    return {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0, "reasoning": 0}


def _is_subscription_provider(provider: str) -> bool:
    return "opencode" in (provider or "").lower()


def _row_subscription(row: dict) -> bool:
    """True when one session_model_usage row is billed by a subscription."""
    return (_is_subscription_provider(row.get("provider", ""))
            or (row.get("mode") or "").lower() == "subscription")


def _any_subscription(rows: list) -> bool:
    return any(_row_subscription(r) for r in rows)


def _session_subscription(row: dict, smu_rows: list) -> bool:
    if smu_rows:
        return _any_subscription(smu_rows)
    return (_is_subscription_provider(row.get("provider", ""))
            or (row.get("billing_mode") or "").lower() == "subscription")


def _cost_state(subscription: bool, exact: bool, estimated: float,
                actual: float) -> str:
    # A subscription call has no knowable per-call price, so it outranks an
    # exact ledger amount: a mixed session must not claim a billed total.
    if subscription:
        return "subscription"
    if exact:
        return "exact"
    if estimated > 0 or actual > 0:
        return "estimate"
    return "unknown"


def _cost_usd(state: str, exact_total: float, estimated: float) -> float:
    if state == "exact":
        return round(exact_total, 6)
    if state == "estimate":
        return round(estimated, 6)
    return 0.0


def _cost_known(state: str) -> bool:
    return state in ("exact", "estimate")


def _status(ended_at, end_reason, last_activity, now: float) -> str:
    ended = _flt(ended_at)
    last = _flt(last_activity)
    if not ended:
        return "running" if last and (now - last) <= _RUNNING_WINDOW else "stale"
    erl = (end_reason or "").lower()
    if erl in ("", "agent_close", "completed", "done"):
        return "done"
    if "reap" in erl or "orphan" in erl:
        return "stopped"
    if "error" in erl or "fail" in erl or "abort" in erl:
        return "failed"
    return "done"


def _duration(started_at, ended_at, last_activity) -> float:
    started = _flt(started_at)
    if not started:
        return 0.0
    end = _flt(ended_at) or _flt(last_activity)
    if not end or end < started:
        return 0.0
    return round(end - started, 1)


# --------------------------------------------------------------------------- #
# ledger (exact OpenRouter amounts)
# --------------------------------------------------------------------------- #

def _ledger_sums() -> dict:
    """{session_id: {"total", "count", "by_model": {model: {"total","count"}}}}"""
    out: dict = {}
    db = _ro(LEDGER)
    if not db:
        return out
    try:
        rows = db.execute(
            "select session_id, coalesce(nullif(model_billed,''), nullif(model,''), '?') as m,"
            " coalesce(cost_usd,0), count(*)"
            " from generations where cost_status='actual'"
            " group by session_id, m").fetchall()
    except sqlite3.Error:
        return out
    finally:
        db.close()
    for sid, model, cost, count in rows:
        entry = out.setdefault(sid, {"total": 0.0, "count": 0, "by_model": {}})
        entry["total"] += _flt(cost)
        entry["count"] += _num(count)
        bm = entry["by_model"].setdefault(model, {"total": 0.0, "count": 0})
        bm["total"] += _flt(cost)
        bm["count"] += _num(count)
    return out


# --------------------------------------------------------------------------- #
# row readers
# --------------------------------------------------------------------------- #

def _session_row(db, session_id: str):
    try:
        cur = db.execute(
            "select id, coalesce(title,''), coalesce(model,''),"
            " coalesce(billing_provider,''), coalesce(source,''),"
            " parent_session_id, coalesce(api_call_count,0),"
            " coalesce(input_tokens,0), coalesce(output_tokens,0),"
            " coalesce(cache_read_tokens,0), coalesce(cache_write_tokens,0),"
            " coalesce(reasoning_tokens,0), coalesce(started_at,0),"
            " coalesce(last_activity_at,0), coalesce(ended_at,0),"
            " coalesce(end_reason,''), coalesce(billing_mode,''),"
            " coalesce(estimated_cost_usd,0), coalesce(actual_cost_usd,0)"
            " from sessions where id = ?", (session_id,))
        row = cur.fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    keys = ("id", "title", "model", "provider", "source", "parent_id", "calls",
            "in", "out", "cache_read", "cache_write", "reasoning", "started_at",
            "last_activity_at", "ended_at", "end_reason", "billing_mode",
            "estimated", "actual")
    return dict(zip(keys, row))


def _smu_rows(db, session_id: str) -> list:
    try:
        cur = db.execute(
            "select model, coalesce(billing_provider,''), coalesce(billing_mode,''),"
            " coalesce(task,''), coalesce(api_call_count,0),"
            " coalesce(input_tokens,0), coalesce(output_tokens,0),"
            " coalesce(cache_read_tokens,0), coalesce(cache_write_tokens,0),"
            " coalesce(reasoning_tokens,0), coalesce(estimated_cost_usd,0),"
            " coalesce(actual_cost_usd,0)"
            " from session_model_usage where session_id = ?", (session_id,))
        rows = cur.fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        out.append({
            "model": r[0] or "", "provider": r[1], "mode": r[2], "task": r[3],
            "calls": _num(r[4]),
            "tokens": {"in": _num(r[5]), "out": _num(r[6]),
                       "cache_read": _num(r[7]), "cache_write": _num(r[8]),
                       "reasoning": _num(r[9])},
            "estimated": _flt(r[10]), "actual": _flt(r[11]),
        })
    return out


def _children(db, parent_id: str) -> list:
    try:
        cur = db.execute(
            "select id from sessions where parent_session_id = ? order by started_at",
            (parent_id,))
        return [r[0] for r in cur.fetchall()]
    except sqlite3.Error:
        return []


# --------------------------------------------------------------------------- #
# aggregation
# --------------------------------------------------------------------------- #

def _agg_cost(smu_rows: list, row: dict) -> tuple:
    if smu_rows:
        return (sum(r["estimated"] for r in smu_rows),
                sum(r["actual"] for r in smu_rows))
    return (_flt(row["estimated"]), _flt(row["actual"]))


def _build_models(smu_rows: list, ledger_entry: dict) -> list:
    """One row per (model, provider); SMU is keyed by task so merge first."""
    by_model = (ledger_entry or {}).get("by_model", {})
    groups: dict = {}
    order: list = []
    for r in smu_rows:
        provider = r["provider"] or "unknown"
        key = (r["model"], provider)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "model": r["model"], "provider": provider, "modes": set(),
                "tasks": set(), "calls": 0, "tokens": _zero_tokens(),
                "estimated": 0.0, "actual": 0.0,
            }
            order.append(key)
        g["modes"].add((r["mode"] or "").lower())
        if r["task"]:
            g["tasks"].add(r["task"])
        g["calls"] += r["calls"]
        g["tokens"] = _add_tokens(g["tokens"], r["tokens"])
        g["estimated"] += r["estimated"]
        g["actual"] += r["actual"]

    models = []
    for key in order:
        g = groups[key]
        subscription = (_is_subscription_provider(g["provider"])
                        or "subscription" in g["modes"])
        exact = g["model"] in by_model and by_model[g["model"]]["count"] > 0
        state = _cost_state(subscription, exact, g["estimated"], g["actual"])
        exact_total = by_model.get(g["model"], {}).get("total", 0.0)
        tasks = g["tasks"]
        task_str = ",".join(sorted(tasks)) if len(tasks) > 1 else ""
        models.append({
            "model": g["model"], "provider": g["provider"], "task": task_str,
            "calls": g["calls"], "tokens": g["tokens"],
            "cost_usd": _cost_usd(state, exact_total, g["estimated"]),
            "cost_state": state, "cost_known": _cost_known(state),
        })
    return models


def _session_block(row: dict, smu_rows: list, ledger_entry: dict) -> dict:
    exact = bool(ledger_entry and ledger_entry["count"] > 0)
    est, act = _agg_cost(smu_rows, row)
    state = _cost_state(_session_subscription(row, smu_rows), exact, est, act)
    exact_total = (ledger_entry or {}).get("total", 0.0)
    tokens = {"in": row["in"], "out": row["out"], "cache_read": row["cache_read"],
              "cache_write": row["cache_write"], "reasoning": row["reasoning"]}
    return {
        "id": row["id"], "title": (row["title"] or "")[:70],
        "model": row["model"], "provider": row["provider"], "source": row["source"],
        "parent_id": row["parent_id"], "calls": row["calls"], "tokens": tokens,
        "started_at": row["started_at"], "last_activity_at": row["last_activity_at"],
        "cost_usd": _cost_usd(state, exact_total, est),
        "cost_state": state, "cost_known": _cost_known(state),
    }


def _totals(models: list, row: dict, ledger_entry: dict, smu_rows: list) -> dict:
    calls = 0
    tokens = _zero_tokens()
    unknown_calls = 0
    for m in models:
        calls += m["calls"]
        tokens = _add_tokens(tokens, m["tokens"])
        if not m["cost_known"]:
            unknown_calls += m["calls"]
    exact = bool(ledger_entry and ledger_entry["count"] > 0)
    est, act = _agg_cost(smu_rows, row)
    state = _cost_state(_session_subscription(row, smu_rows), exact, est, act)
    exact_total = (ledger_entry or {}).get("total", 0.0)
    return {
        "calls": calls, "tokens": tokens,
        "cost_usd": _cost_usd(state, exact_total, est),
        "cost_state": state, "cost_known": _cost_known(state),
        "unknown_calls": unknown_calls,
    }


# --------------------------------------------------------------------------- #
# context window (live size from the call log, not the cumulative counters)
# --------------------------------------------------------------------------- #

def _empty_context() -> dict:
    return {
        "used": 0, "limit": None, "threshold": None, "used_pct": None,
        "ratio": 0.3, "compactions": 0, "last_compaction_at": None,
        "model": "", "source": "none",
    }


def _last_api_call(profile: str, session_id: str) -> tuple[int, str, str]:
    """Newest ``in=`` from the session's last "API call #" log line.

    Returns (used, model, source). Never raises; caches per log state for 20 s.
    """
    path = _log_path(profile)
    try:
        st = os.stat(path)
        mtime, size = st.st_mtime, st.st_size
    except OSError:
        return 0, "", "none"
    key = (path, mtime, size, session_id)
    now = time.time()
    with _ctx_cache_lock:
        hit = _ctx_cache.get(key)
    if hit is not None and now - hit[0] < _CTX_CACHE_TTL:
        return hit[1], hit[2], hit[3]
    try:
        with open(path, "rb") as fh:
            if size > _CTX_TAIL_BYTES:
                fh.seek(size - _CTX_TAIL_BYTES)
                fh.readline()  # drop the half-line we landed in
            data = fh.read().decode("utf-8", errors="replace")
    except OSError:
        data = ""
    marker = "[" + session_id + "]"
    used, model, found = 0, "", False
    for line in data.splitlines():
        if marker in line and "API call #" in line:
            m = _CTX_LOG_RE.search(line)
            if m:
                used = int(m.group("in"))
                model = m.group("model")
                found = True
    result = (used, model, "log" if found else "none")
    with _ctx_cache_lock:
        _ctx_cache[key] = (now, used, model, result[2])
    return result


def _read_profile_config(profile: str) -> dict:
    """compression.threshold / enabled and model.context_length; never raises."""
    out = {"threshold": 0.3, "enabled": True, "context_length": None}
    path = os.path.join(_profile_dir(profile), "config.yaml")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return out
    try:  # PyYAML when available
        import yaml  # type: ignore
        data = yaml.safe_load(text) or {}
        comp = data.get("compression") if isinstance(data, dict) else None
        if isinstance(comp, dict):
            if comp.get("threshold") is not None:
                out["threshold"] = float(comp["threshold"])
            if comp.get("enabled") is not None:
                out["enabled"] = bool(comp["enabled"])
        model = data.get("model") if isinstance(data, dict) else None
        if isinstance(model, dict) and model.get("context_length") is not None:
            out["context_length"] = int(model["context_length"])
        return out
    except Exception:  # noqa: BLE001 - fall through to the regex reader
        pass
    block = None
    for line in text.splitlines():
        if line and not line[0].isspace():  # a top-level key ends the block
            block = "compression" if line.startswith("compression:") else (
                "model" if line.startswith("model:") else None)
            continue
        if block == "compression":
            m = re.match(r"\s+threshold:\s*([0-9.]+)", line)
            if m:
                out["threshold"] = float(m.group(1))
            m = re.match(r"\s+enabled:\s*(true|false)", line, re.I)
            if m:
                out["enabled"] = m.group(1).lower() == "true"
        elif block == "model":
            m = re.match(r"\s+context_length:\s*(\d+)", line)
            if m:
                out["context_length"] = int(m.group(1))
    return out


def _context_limit(model: str, cfg: dict):
    """Config context_length first, then the static map (exact, then substring)."""
    if cfg.get("context_length"):
        return int(cfg["context_length"])
    if not model:
        return None
    if model in CONTEXT_LIMITS:
        return CONTEXT_LIMITS[model]
    best = None
    for key, val in CONTEXT_LIMITS.items():
        if key in model and (best is None or len(key) > len(best[0])):
            best = (key, val)
    return best[1] if best else None


def _compaction_stats(db_path: str, session_id: str) -> tuple[int, float | None]:
    db = _ro(db_path)
    if not db:
        return 0, None
    try:
        row = db.execute(
            "select count(*), max(timestamp) from messages"
            " where session_id = ? and coalesce(compacted,0) = 1",
            (session_id,)).fetchone()
        if not row:
            return 0, None
        last = row[1]
        return _num(row[0]), (float(last) if last is not None else None)
    except sqlite3.Error:
        return 0, None
    finally:
        db.close()


def _context_block(profile: str, session_id: str, db_path: str) -> dict:
    used, model, source = _last_api_call(profile, session_id)
    cfg = _read_profile_config(profile)
    ratio = cfg["threshold"]
    limit = _context_limit(model, cfg)
    threshold = int(round(limit * ratio)) if limit else None
    used_pct = int(round(used / threshold * 100)) if threshold else None
    compactions, last_at = _compaction_stats(db_path, session_id)
    block = {
        "used": used, "limit": limit, "threshold": threshold,
        "used_pct": used_pct, "ratio": ratio, "compactions": compactions,
        "last_compaction_at": last_at, "model": model, "source": source,
    }
    if not cfg["enabled"]:
        block["enabled"] = False
    return block


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #

def _empty_overview(error: str, profile: str = "",
                    profile_resolved: bool = False) -> dict:
    return {
        "available": False, "error": error,
        "profile": profile, "profile_resolved": profile_resolved,
        "session": {},
        "models": [],
        "totals": {"calls": 0, "tokens": _zero_tokens(), "cost_usd": 0.0,
                   "cost_state": "unknown", "cost_known": False, "unknown_calls": 0},
        "context": _empty_context(),
        "subagents": [],
        "subagent_totals": {"count": 0, "running": 0, "calls": 0,
                            "tokens": _zero_tokens(), "cost_usd": 0.0,
                            "cost_known": True, "by_model": {}},
    }


def session_tree(profile: str, session_id: str) -> dict:
    """Collect descendant subagent sessions (max depth 3) and their totals."""
    subagents: list = []
    db = _ro(_profile_db(profile))
    if not db:
        return {"subagents": [], "subagent_totals": _empty_overview("")["subagent_totals"]}
    ledger = _ledger_sums()
    now = time.time()
    try:
        frontier = [(sid, 1) for sid in _children(db, session_id)]
        seen = set()
        while frontier:
            sid, depth = frontier.pop(0)
            if sid in seen or depth > _MAX_DEPTH:
                continue
            seen.add(sid)
            row = _session_row(db, sid)
            if not row:
                continue
            smu = _smu_rows(db, sid)
            entry = ledger.get(sid)
            block = _session_block(row, smu, entry)
            if smu:
                dom = max(smu, key=lambda r: r["calls"])
                block["model"] = dom["model"]
                block["provider"] = dom["provider"] or "unknown"
                tokens = _zero_tokens()
                calls = 0
                for r in smu:
                    tokens = _add_tokens(tokens, r["tokens"])
                    calls += r["calls"]
                block["tokens"] = tokens
                block["calls"] = calls
            block["duration_s"] = _duration(row["started_at"], row["ended_at"],
                                            row["last_activity_at"])
            block["depth"] = depth
            block["status"] = _status(row["ended_at"], row["end_reason"],
                                      row["last_activity_at"], now)
            block["end_reason"] = row["end_reason"]
            block["started_at"] = row["started_at"]
            block["last_activity_at"] = row["last_activity_at"]
            subagents.append(block)
            for child in _children(db, sid):
                frontier.append((child, depth + 1))
    except sqlite3.Error:
        pass
    finally:
        db.close()

    subagents.sort(key=lambda s: (s["depth"], s["started_at"] or 0))
    totals = _subagent_totals(subagents)
    return {"subagents": subagents, "subagent_totals": totals}


def _subagent_totals(subagents: list) -> dict:
    count = len(subagents)
    running = sum(1 for s in subagents if s.get("status") == "running")
    calls = 0
    tokens = _zero_tokens()
    cost = 0.0
    all_known = True
    by_model: dict = {}
    for s in subagents:
        calls += s["calls"]
        tokens = _add_tokens(tokens, s["tokens"])
        cost += s["cost_usd"]
        if not s["cost_known"]:
            all_known = False
        bm_key = s["model"] + "::" + (s.get("provider") or "unknown")
        bm = by_model.setdefault(bm_key, {
            "model": s["model"], "provider": s.get("provider") or "unknown",
            "calls": 0, "tokens": _zero_tokens(), "cost_usd": 0.0,
            "cost_known": True})
        bm["calls"] += s["calls"]
        bm["tokens"] = _add_tokens(bm["tokens"], s["tokens"])
        bm["cost_usd"] = round(bm["cost_usd"] + s["cost_usd"], 6)
        if not s["cost_known"]:
            bm["cost_known"] = False
    return {
        "count": count, "running": running, "calls": calls, "tokens": tokens,
        "cost_usd": round(cost, 6), "cost_known": all_known, "by_model": by_model,
    }


def _session_exists(path: str, session_id: str) -> bool:
    db = _ro(path)
    if not db:
        return False
    try:
        cur = db.execute("select 1 from sessions where id = ? limit 1",
                         (session_id,))
        return cur.fetchone() is not None
    except sqlite3.Error:
        return False
    finally:
        db.close()


def _scan_profile_dbs(session_id: str):
    """First (name, path) from ledger.profile_dbs() holding the session."""
    try:
        dbs = L.profile_dbs()
    except Exception:  # noqa: BLE001 - discovery must never break the pane
        return None
    for name, path in dbs:
        if _session_exists(path, session_id):
            return name, path
    return None


def resolve_profile(profile: str, session_id: str) -> tuple[str, str]:
    """Map a (possibly empty) profile + session id to (profile_name, state.db).

    1. A non-empty profile that already holds the session wins.
    2. Otherwise the first profile DB (read-only scan) holding it wins.
    3. Otherwise fall back to the requested profile so the caller still reports
       "session not found" against a real path.
    """
    requested = profile or ""
    req_path = _profile_db(requested)
    if requested and session_id and _session_exists(req_path, session_id):
        return requested, req_path

    now = time.time()
    with _scan_lock:
        hit = _scan_cache.get(session_id)
    if hit is not None and now - hit[2] < _SCAN_TTL:
        if hit[0] is not None:
            return hit[0], hit[1]
        return requested, req_path  # cached miss, still within TTL

    found = _scan_profile_dbs(session_id) if session_id else None
    with _scan_lock:
        if found is not None:
            _scan_cache[session_id] = (found[0], found[1], now)
        else:
            _scan_cache[session_id] = (None, None, now)
    if found is not None:
        return found[0], found[1]
    return requested, req_path


def overview(profile: str, session_id: str) -> dict:
    if not session_id:
        return _empty_overview("no session id", profile or "", False)
    resolved_name, db_path = resolve_profile(profile, session_id)
    profile_resolved = resolved_name != (profile or "")
    db = _ro(db_path)
    if not db:
        return _empty_overview("state.db unavailable", resolved_name,
                               profile_resolved)
    ledger = _ledger_sums()
    try:
        row = _session_row(db, session_id)
        if not row:
            return _empty_overview("session not found", resolved_name,
                                   profile_resolved)
        smu = _smu_rows(db, session_id)
        entry = ledger.get(session_id)
        session = _session_block(row, smu, entry)
        models = _build_models(smu, entry)
        totals = _totals(models, row, entry, smu)
        tree = session_tree(resolved_name, session_id)
    except sqlite3.Error as exc:
        return _empty_overview("db error: " + str(exc)[:120], resolved_name,
                               profile_resolved)
    finally:
        db.close()
    try:
        context = _context_block(resolved_name, session_id, db_path)
    except Exception:  # noqa: BLE001 - context must never break the overview
        context = _empty_context()
    return {
        "available": True, "error": None,
        "profile": resolved_name, "profile_resolved": profile_resolved,
        "session": session,
        "models": models,
        "totals": totals,
        "context": context,
        "subagents": tree["subagents"],
        "subagent_totals": tree["subagent_totals"],
    }