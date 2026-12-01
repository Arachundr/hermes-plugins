"""Self-contained tests for hermes_source / opencode_source.

Run directly:  python tests/test_overview.py
Also collected by pytest (functions are named test_*).
"""
import os
import sqlite3
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_DASH = os.path.join(os.path.dirname(_HERE), "dashboard")
if _DASH not in sys.path:
    sys.path.insert(0, _DASH)

import hermes_source as H  # noqa: E402
import opencode_source as O  # noqa: E402

_ORIG_PROFILE_DBS = H.L.profile_dbs

NOW = time.time()


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #

def _sessions_schema(conn):
    conn.execute(
        "create table sessions (id text primary key, source text, model text,"
        " billing_provider text, billing_mode text, parent_session_id text,"
        " started_at real, ended_at real, end_reason text, api_call_count integer,"
        " input_tokens integer, output_tokens integer, cache_read_tokens integer,"
        " cache_write_tokens integer, reasoning_tokens integer,"
        " estimated_cost_usd real, actual_cost_usd real, cost_status text,"
        " cost_source text, title text, last_activity_at real)")


def _smu_schema(conn):
    conn.execute(
        "create table session_model_usage (session_id text, model text,"
        " billing_provider text, billing_base_url text, billing_mode text, task text,"
        " api_call_count integer, input_tokens integer, output_tokens integer,"
        " cache_read_tokens integer, cache_write_tokens integer, reasoning_tokens integer,"
        " estimated_cost_usd real, actual_cost_usd real, cost_status text,"
        " cost_source text, first_seen real, last_seen real)")


def _ledger_schema(conn):
    conn.execute(
        "create table generations (gen_id text primary key, session_id text,"
        " model text, model_billed text, cost_usd real, cost_status text)")


def _make_state_db(path):
    conn = sqlite3.connect(path)
    _sessions_schema(conn)
    _smu_schema(conn)
    conn.execute(
        "insert into sessions (id, source, model, billing_provider, parent_session_id,"
        " started_at, ended_at, end_reason, api_call_count, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
        " actual_cost_usd, cost_status, title, last_activity_at)"
        " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("parent", "local", "openrouter/model-a", "openrouter", None,
         NOW - 3600, NOW - 1800, "completed", 10, 100, 50, 10, 0, 5, 0.5, 0.0,
         "unknown", "Parent session", NOW - 1800))
    # child 1: subscription (opencode-go)
    conn.execute(
        "insert into sessions (id, source, model, billing_provider, parent_session_id,"
        " started_at, ended_at, end_reason, api_call_count, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
        " actual_cost_usd, cost_status, title, last_activity_at)"
        " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("child-sub", "subagent", "deepseek-v4.1-flash", "opencode-go", "parent",
         NOW - 3000, NOW - 2800, "agent_close", 6, 200, 80, 20, 0, 3, 0.0, 0.0,
         "unknown", "Subagent: subscription", NOW - 2800))
    # child 2: openrouter with a ledger exact row
    conn.execute(
        "insert into sessions (id, source, model, billing_provider, parent_session_id,"
        " started_at, ended_at, end_reason, api_call_count, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
        " actual_cost_usd, cost_status, title, last_activity_at)"
        " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("child-or", "subagent", "openrouter/model-b", "openrouter", "parent",
         NOW - 2500, NOW - 2400, "completed", 4, 300, 90, 30, 0, 2, 0.0, 0.0,
         "unknown", "Subagent: openrouter", NOW - 2400))
    conn.execute(
        "insert into session_model_usage (session_id, model, billing_provider,"
        " billing_mode, task, api_call_count, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
        " actual_cost_usd) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("child-sub", "deepseek-v4.1-flash", "opencode-go", "", "", 6, 200, 80, 20, 0, 3, 0.0, 0.0))
    conn.execute(
        "insert into session_model_usage (session_id, model, billing_provider,"
        " billing_mode, task, api_call_count, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
        " actual_cost_usd) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("child-or", "openrouter/model-b", "openrouter", "", "", 4, 300, 90, 30, 0, 2, 0.0, 0.0))
    conn.commit()
    conn.close()


def _make_ledger(path):
    conn = sqlite3.connect(path)
    _ledger_schema(conn)
    conn.execute(
        "insert into generations (gen_id, session_id, model, model_billed, cost_usd,"
        " cost_status) values (?,?,?,?,?,?)",
        ("gen-1", "child-or", "openrouter/model-b", "openrouter/model-b", 0.25, "actual"))
    conn.commit()
    conn.close()


def _make_opencode_db(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "create table session (id text primary key, project_id text, parent_id text,"
        " title text, directory text, cost real, tokens_input integer,"
        " tokens_output integer, tokens_reasoning integer, tokens_cache_read integer,"
        " tokens_cache_write integer, model text, agent text, time_created integer,"
        " time_updated integer)")
    conn.execute(
        "create table message (id text primary key, session_id text, time_created integer,"
        " data text)")
    now_ms = int(time.time() * 1000)
    conn.execute(
        "insert into session (id, title, directory, time_updated) values (?,?,?,?)",
        ("ses_a", "Session A", "/home/u/projA", now_ms))
    conn.execute(
        "insert into session (id, title, directory, time_updated) values (?,?,?,?)",
        ("ses_b", "Session B", "/home/u/projB", now_ms - 1000))
    a1 = ('{"role":"assistant","agent":"build","cost":0.10,'
          '"tokens":{"input":100,"output":40,"reasoning":5,"cache":{"read":10,"write":2}},'
          '"modelID":"baidu/ernie-5.5-flash-preview:free","providerID":"openrouter",'
          '"time":{"created":%d,"completed":%d}}' % (now_ms - 500, now_ms - 400))
    a2 = ('{"role":"assistant","agent":"plan","cost":0.20,'
          '"tokens":{"input":200,"output":60,"reasoning":7,"cache":{"read":20,"write":3}},'
          '"modelID":"anthropic/claude-x","providerID":"openrouter",'
          '"time":{"created":%d,"completed":%d}}' % (now_ms - 1500, now_ms - 1400))
    out = ('{"role":"assistant","agent":"build","cost":9.99,'
           '"tokens":{"input":9999,"output":9999,"reasoning":0,"cache":{"read":0,"write":0}},'
           '"modelID":"x/y","providerID":"openrouter",'
           '"time":{"created":%d,"completed":%d}}' % (now_ms - 10 * 86400 * 1000,
                                                      now_ms - 10 * 86400 * 1000 + 10))
    user = '{"role":"user","content":"hi"}'
    conn.execute("insert into message (id, session_id, time_created, data) values (?,?,?,?)",
                 ("m1", "ses_a", now_ms - 500, a1))
    conn.execute("insert into message (id, session_id, time_created, data) values (?,?,?,?)",
                 ("m2", "ses_a", now_ms - 1500, a2))
    a3 = ('{"role":"assistant","agent":"build","cost":0.05,'
          '"tokens":{"input":50,"output":20,"reasoning":1,"cache":{"read":5,"write":1}},'
          '"modelID":"baidu/ernie-5.5-flash-preview:free","providerID":"openrouter",'
          '"time":{"created":%d,"completed":%d}}' % (now_ms - 2000, now_ms - 1900))
    conn.execute("insert into message (id, session_id, time_created, data) values (?,?,?,?)",
                 ("m2b", "ses_b", now_ms - 2000, a3))
    conn.execute("insert into message (id, session_id, time_created, data) values (?,?,?,?)",
                 ("m3", "ses_a", now_ms - 10 * 86400 * 1000, out))
    conn.execute("insert into message (id, session_id, time_created, data) values (?,?,?,?)",
                 ("m4", "ses_a", now_ms - 300, user))
    conn.commit()
    conn.close()


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #

def _make_context_profile(d, log_line=None, compacted=0):
    """Temp profile: state.db (one session + messages), config.yaml, agent.log."""
    state = os.path.join(d, "state.db")
    conn = sqlite3.connect(state)
    _sessions_schema(conn)
    conn.execute(
        "insert into sessions (id, source, model, billing_provider, parent_session_id,"
        " started_at, ended_at, end_reason, api_call_count, title, last_activity_at)"
        " values (?,?,?,?,?,?,?,?,?,?,?)",
        ("sess-ctx", "local", "deepseek-v4.1-flash", "opencode-go", None,
         NOW - 100, NOW - 50, "completed", 7, "ctx", NOW - 50))
    conn.execute(
        "create table messages (id text primary key, session_id text,"
        " timestamp real, compacted integer)")
    for i in range(compacted):
        conn.execute(
            "insert into messages (id, session_id, timestamp, compacted)"
            " values (?,?,?,?)", ("m%d" % i, "sess-ctx", NOW - 10 * (i + 1), 1))
    conn.commit()
    conn.close()
    with open(os.path.join(d, "config.yaml"), "w", encoding="utf-8") as fh:
        fh.write("compression:\n  enabled: true\n  threshold: 0.3\n"
                 "model:\n  default: \"deepseek-v4.1-flash\"\n")
    logs = os.path.join(d, "logs")
    os.makedirs(logs)
    log = os.path.join(logs, "agent.log")
    with open(log, "w", encoding="utf-8") as fh:
        if log_line:
            fh.write(log_line + "\n")
    return state, log


def _patch_context(state, log, d):
    H._profile_db = lambda profile: state
    H.LEDGER = os.path.join(d, "missing-ledger.db")
    H._log_path = lambda profile: log
    H._profile_dir = lambda profile: d
    H._scan_cache.clear()
    H._ctx_cache.clear()


def _restore_context():
    H._profile_db = H._default_profile_db
    H.LEDGER = H.L.DB_PATH
    H._log_path = H.L._log_path
    H._profile_dir = H.L.profile_dir
    H._scan_cache.clear()
    H._ctx_cache.clear()


_CTX_LOG_LINE = (
    "2026-12-01 08:00:00,000 INFO [sess-ctx] agent.conversation_loop:"
    " API call #7: model=deepseek-v4.1-flash provider=opencode-go"
    " in=280563 out=1197 total=281760 latency=12.3s"
    " cache=277760/280563 (100%) id=gw-abc")


def test_context_from_log():
    with tempfile.TemporaryDirectory() as d:
        state, log = _make_context_profile(d, log_line=_CTX_LOG_LINE)
        _patch_context(state, log, d)
        try:
            c = H.overview("", "sess-ctx")["context"]
            assert c["used"] == 280563, c
            assert c["limit"] == 1000000, c
            assert c["threshold"] == 300000, c
            assert c["used_pct"] == 94, c
            assert c["source"] == "log", c
            assert c["model"] == "deepseek-v4.1-flash", c
            print("PASS test_context_from_log")
            return True
        finally:
            _restore_context()


def test_context_compactions():
    with tempfile.TemporaryDirectory() as d:
        state, log = _make_context_profile(d, log_line=_CTX_LOG_LINE, compacted=2)
        _patch_context(state, log, d)
        try:
            c = H.overview("", "sess-ctx")["context"]
            assert c["compactions"] == 2, c
            assert c["last_compaction_at"] is not None, c
            print("PASS test_context_compactions")
            return True
        finally:
            _restore_context()


def test_context_no_log():
    with tempfile.TemporaryDirectory() as d:
        state, log = _make_context_profile(d)
        _patch_context(state, log, d)
        try:
            c = H.overview("", "sess-ctx")["context"]
            assert c["source"] == "none", c
            assert c["used"] == 0, c
            assert c["used_pct"] is None, c
            print("PASS test_context_no_log")
            return True
        finally:
            _restore_context()


def test_subagents_and_states():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state.db")
        ledger = os.path.join(d, "ledger.db")
        _make_state_db(state)
        _make_ledger(ledger)
        H._profile_db = lambda profile: state
        H.LEDGER = ledger
        try:
            res = H.overview("", "parent")
            assert res["available"] is True, res
            subs = res["subagents"]
            assert len(subs) == 2, subs
            by_id = {s["id"]: s for s in subs}
            assert by_id["child-sub"]["cost_state"] == "subscription", by_id["child-sub"]
            assert by_id["child-or"]["cost_state"] == "exact", by_id["child-or"]
            assert by_id["child-or"]["cost_usd"] == 0.25, by_id["child-or"]
            assert by_id["child-sub"]["model"] == "deepseek-v4.1-flash"
            assert res["subagent_totals"]["count"] == 2
            print("PASS test_subagents_and_states")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH


def test_cost_state_precedence():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state.db")
        ledger = os.path.join(d, "ledger.db")
        conn = sqlite3.connect(state)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, estimated_cost_usd,"
            " actual_cost_usd, cost_status, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "local", "m", "openrouter", None, NOW - 100, NOW - 50, "completed",
             3, 0.0, 0.0, "unknown", "both", NOW - 50))
        conn.execute(
            "insert into session_model_usage (session_id, model, billing_provider,"
            " billing_mode, task, api_call_count, input_tokens, output_tokens,"
            " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
            " actual_cost_usd) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "m", "openrouter", "", "", 3, 10, 5, 0, 0, 0, 0.0, 0.0))
        conn.commit()
        conn.close()
        conn = sqlite3.connect(ledger)
        _ledger_schema(conn)
        conn.execute(
            "insert into generations (gen_id, session_id, model, model_billed, cost_usd,"
            " cost_status) values (?,?,?,?,?,?)",
            ("g1", "s1", "m", "m", 0.40, "actual"))
        conn.commit()
        conn.close()
        H._profile_db = lambda profile: state
        H.LEDGER = ledger
        try:
            res = H.overview("", "s1")
            assert res["session"]["cost_state"] == "exact", res["session"]
            assert res["session"]["cost_usd"] == 0.40, res["session"]
            assert res["totals"]["cost_state"] == "exact"
            print("PASS test_cost_state_precedence")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH


def test_unknown_not_free():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state.db")
        conn = sqlite3.connect(state)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, estimated_cost_usd,"
            " actual_cost_usd, cost_status, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("u1", "local", "m", "openrouter", None, NOW - 100, NOW - 50, "completed",
             2, 0.0, 0.0, "unknown", "unknown cost", NOW - 50))
        conn.commit()
        conn.close()
        H._profile_db = lambda profile: state
        H.LEDGER = os.path.join(d, "missing-ledger.db")
        try:
            res = H.overview("", "u1")
            assert res["session"]["cost_known"] is False, res["session"]
            assert res["session"]["cost_usd"] == 0.0, res["session"]
            assert res["session"]["cost_state"] == "unknown", res["session"]
            print("PASS test_unknown_not_free")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH


def test_opencode_summary():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "opencode.db")
        _make_opencode_db(db)
        O._db_path = lambda: db
        O._CACHE.clear()
        try:
            res = O.summary(days=7)
            assert res["available"] is True, res
            assert len(res["sessions"]) == 2, res["sessions"]
            # sorted by updated_at desc -> ses_a first
            assert res["sessions"][0]["id"] == "ses_a", res["sessions"]
            a = res["sessions"][0]
            # 2 assistant messages in window for ses_a (out-of-window excluded, user excluded)
            assert a["calls"] == 2, a
            assert a["tokens"]["input"] == 300, a["tokens"]
            assert a["tokens"]["output"] == 100, a["tokens"]
            assert abs(a["cost_usd"] - 0.30) < 1e-9, a["cost_usd"]
            assert res["totals"]["calls"] == 3, res["totals"]
            print("PASS test_opencode_summary")
            return True
        finally:
            O._db_path = O._default_db_path
            O._CACHE.clear()


def test_missing_paths():
    H._profile_db = lambda profile: os.path.join("nope", "state.db")
    H.LEDGER = os.path.join("nope", "ledger.db")
    O._db_path = lambda: os.path.join("nope", "opencode.db")
    O._CACHE.clear()
    try:
        h = H.overview("", "x")
        assert h["available"] is False, h
        o = O.summary()
        assert o["available"] is False, o
        assert o["sessions"] == [], o
        print("PASS test_missing_paths")
        return True
    finally:
        H._profile_db = H._default_profile_db
        H.LEDGER = H.L.DB_PATH
        O._db_path = O._default_db_path
        O._CACHE.clear()


def test_subscription_overrides_exact():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state.db")
        ledger = os.path.join(d, "ledger.db")
        conn = sqlite3.connect(state)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, estimated_cost_usd,"
            " actual_cost_usd, cost_status, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "local", "m", "openrouter", None, NOW - 100, NOW - 50, "completed",
             3, 0.0, 0.0, "unknown", "mixed", NOW - 50))
        conn.execute(
            "insert into session_model_usage (session_id, model, billing_provider,"
            " billing_mode, task, api_call_count, input_tokens, output_tokens,"
            " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
            " actual_cost_usd) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "m", "openrouter", "", "", 1, 10, 5, 0, 0, 0, 0.5, 0.0))
        conn.execute(
            "insert into session_model_usage (session_id, model, billing_provider,"
            " billing_mode, task, api_call_count, input_tokens, output_tokens,"
            " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
            " actual_cost_usd) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "m", "opencode-go", "", "", 2, 20, 10, 0, 0, 0, 0.0, 0.0))
        conn.commit()
        conn.close()
        conn = sqlite3.connect(ledger)
        _ledger_schema(conn)
        conn.execute(
            "insert into generations (gen_id, session_id, model, model_billed, cost_usd,"
            " cost_status) values (?,?,?,?,?,?)",
            ("g1", "s1", "m", "m", 0.40, "actual"))
        conn.commit()
        conn.close()
        H._profile_db = lambda profile: state
        H.LEDGER = ledger
        try:
            res = H.overview("", "s1")
            sess = res["session"]
            assert sess["cost_state"] == "subscription", sess
            assert sess["cost_known"] is False, sess
            assert sess["cost_usd"] == 0.0, sess
            assert res["totals"]["cost_state"] == "subscription", res["totals"]
            assert len(res["models"]) == 2, res["models"]
            print("PASS test_subscription_overrides_exact")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH


def test_models_merged_by_task():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state.db")
        conn = sqlite3.connect(state)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, estimated_cost_usd,"
            " actual_cost_usd, cost_status, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "local", "deepseek-v4.1-flash", "openrouter", None, NOW - 100,
             NOW - 50, "completed", 192, 0.0, 0.0, "unknown", "merged", NOW - 50))
        for task, calls, tin, tout in (("alpha", 1, 10, 2), ("beta", 183, 300, 60),
                                       ("gamma", 8, 40, 8)):
            conn.execute(
                "insert into session_model_usage (session_id, model, billing_provider,"
                " billing_mode, task, api_call_count, input_tokens, output_tokens,"
                " cache_read_tokens, cache_write_tokens, reasoning_tokens,"
                " estimated_cost_usd, actual_cost_usd)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("s1", "deepseek-v4.1-flash", "openrouter", "", task, calls, tin, tout,
                 0, 0, 0, 0.0, 0.0))
        conn.commit()
        conn.close()
        H._profile_db = lambda profile: state
        H.LEDGER = os.path.join(d, "missing-ledger.db")
        try:
            res = H.overview("", "s1")
            models = res["models"]
            assert len(models) == 1, models
            m = models[0]
            assert m["calls"] == 192, m
            assert m["task"] == "alpha,beta,gamma", m
            assert m["provider"] == "openrouter", m
            assert m["tokens"]["in"] == 350, m["tokens"]
            assert m["tokens"]["out"] == 70, m["tokens"]
            print("PASS test_models_merged_by_task")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH


def test_subagent_status_mapping():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state.db")
        conn = sqlite3.connect(state)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?)",
            ("parent", "local", "m", "openrouter", None, NOW - 400, NOW - 100,
             "agent_close", 1, "Parent", NOW - 100))
        for sid, reason in (("c-done", "agent_close"),
                            ("c-stop", "ws_orphan_reap"),
                            ("c-fail", "error_timeout")):
            conn.execute(
                "insert into sessions (id, source, model, billing_provider,"
                " parent_session_id, started_at, ended_at, end_reason, api_call_count,"
                " title, last_activity_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                (sid, "subagent", "m", "openrouter", "parent", NOW - 300, NOW - 200,
                 reason, 1, sid, NOW - 200))
        conn.commit()
        conn.close()
        H._profile_db = lambda profile: state
        H.LEDGER = os.path.join(d, "missing-ledger.db")
        try:
            res = H.overview("", "parent")
            by_id = {s["id"]: s for s in res["subagents"]}
            assert by_id["c-done"]["status"] == "done", by_id["c-done"]
            assert by_id["c-stop"]["status"] == "stopped", by_id["c-stop"]
            assert by_id["c-fail"]["status"] == "failed", by_id["c-fail"]
            assert by_id["c-done"]["end_reason"] == "agent_close", by_id["c-done"]
            assert by_id["c-stop"]["end_reason"] == "ws_orphan_reap", by_id["c-stop"]
            print("PASS test_subagent_status_mapping")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH


def test_resolve_profile_from_scan():
    with tempfile.TemporaryDirectory() as d:
        p1 = os.path.join(d, "p1", "state.db")
        p2 = os.path.join(d, "p2", "state.db")
        os.makedirs(os.path.dirname(p1))
        os.makedirs(os.path.dirname(p2))
        # DB 1 holds an unrelated session only.
        conn = sqlite3.connect(p1)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?)",
            ("other", "local", "m", "openrouter", None, NOW - 100, NOW - 50,
             "completed", 1, "other", NOW - 50))
        conn.commit()
        conn.close()
        # DB 2 holds the target session with 87 real calls.
        conn = sqlite3.connect(p2)
        _sessions_schema(conn)
        _smu_schema(conn)
        conn.execute(
            "insert into sessions (id, source, model, billing_provider, parent_session_id,"
            " started_at, ended_at, end_reason, api_call_count, title, last_activity_at)"
            " values (?,?,?,?,?,?,?,?,?,?,?)",
            ("sid-second", "local", "openrouter/model-x", "openrouter", None,
             NOW - 100, NOW - 50, "completed", 87, "target", NOW - 50))
        conn.execute(
            "insert into session_model_usage (session_id, model, billing_provider,"
            " billing_mode, task, api_call_count, input_tokens, output_tokens,"
            " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd,"
            " actual_cost_usd) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("sid-second", "openrouter/model-x", "openrouter", "", "", 87,
             1000, 500, 10, 0, 5, 0.0, 0.0))
        conn.commit()
        conn.close()
        H.LEDGER = os.path.join(d, "missing-ledger.db")
        H.L.profile_dbs = lambda: [("p1", p1), ("p2", p2)]
        H._profile_db = lambda profile: os.path.join(d, "default", "state.db")
        H._scan_cache.clear()
        try:
            res = H.overview("", "sid-second")
            assert res["available"] is True, res
            assert res["profile"] == "p2", res
            assert res["profile_resolved"] is True, res
            assert res["totals"]["calls"] == 87, res["totals"]
            print("PASS test_resolve_profile_from_scan")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH
            H.L.profile_dbs = _ORIG_PROFILE_DBS
            H._scan_cache.clear()


def test_unknown_session_not_resolved():
    with tempfile.TemporaryDirectory() as d:
        p1 = os.path.join(d, "p1", "state.db")
        p2 = os.path.join(d, "p2", "state.db")
        os.makedirs(os.path.dirname(p1))
        os.makedirs(os.path.dirname(p2))
        for p in (p1, p2):
            conn = sqlite3.connect(p)
            _sessions_schema(conn)
            _smu_schema(conn)
            conn.execute(
                "insert into sessions (id, source, model, billing_provider, parent_session_id,"
                " started_at, ended_at, end_reason, api_call_count, title, last_activity_at)"
                " values (?,?,?,?,?,?,?,?,?,?,?)",
                ("present", "local", "m", "openrouter", None, NOW - 100, NOW - 50,
                 "completed", 1, "present", NOW - 50))
            conn.commit()
            conn.close()
        H.LEDGER = os.path.join(d, "missing-ledger.db")
        H.L.profile_dbs = lambda: [("p1", p1), ("p2", p2)]
        # Fallback path exists but does not hold the ghost session.
        H._profile_db = lambda profile: p1
        H._scan_cache.clear()
        try:
            res = H.overview("", "ghost")
            assert res["available"] is False, res
            assert res["error"] == "session not found", res
            assert res["profile_resolved"] is False, res
            print("PASS test_unknown_session_not_resolved")
            return True
        finally:
            H._profile_db = H._default_profile_db
            H.LEDGER = H.L.DB_PATH
            H.L.profile_dbs = _ORIG_PROFILE_DBS
            H._scan_cache.clear()


def main():
    tests = [test_subagents_and_states, test_cost_state_precedence,
             test_unknown_not_free, test_opencode_summary, test_missing_paths,
             test_subscription_overrides_exact, test_models_merged_by_task,
             test_subagent_status_mapping, test_resolve_profile_from_scan,
             test_unknown_session_not_resolved, test_context_from_log,
             test_context_compactions, test_context_no_log]
    failed = 0
    for t in tests:
        try:
            t()
        except AssertionError as exc:
            failed += 1
            print("FAIL", t.__name__, "->", exc)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL", t.__name__, "->", type(exc).__name__, exc)
    print("---")
    if failed:
        print("FAILED", failed, "of", len(tests))
        sys.exit(1)
    print("ALL PASSED", len(tests))


if __name__ == "__main__":
    main()