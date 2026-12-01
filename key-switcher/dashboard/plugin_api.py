"""Key Switcher plugin backend — mounted at /api/plugins/key-switcher/.

Reads the OpenRouter credential pool from the profile's auth.json and switches
the active key by moving the chosen entry to priority 0 (the same operation
`hermes auth priority openrouter <target> 0` performs). No secrets are ever
returned to the renderer — only labels and a short masked hint.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)
router = APIRouter()

PROVIDER = "openrouter"


def _home() -> Path:
    from hermes_constants import get_hermes_home
    return get_hermes_home()


def _auth_file() -> Path:
    return _home() / "auth.json"


def _load_store() -> Dict[str, Any]:
    import json
    path = _auth_file()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("key-switcher: cannot read auth.json: %s", exc)
        return {}


def _atomic_save(store: Dict[str, Any]) -> None:
    import json
    path = _auth_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".auth.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(store, out, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _mask(secret: str) -> str:
    if not secret:
        return ""
    tail = secret[-4:] if len(secret) > 8 else ""
    return f"…{tail}" if tail else "…"


def _entries(store: Dict[str, Any]) -> List[Dict[str, Any]]:
    pool = store.get("credential_pool")
    if isinstance(pool, dict) and isinstance(pool.get(PROVIDER), list):
        return pool[PROVIDER]
    return []


_META_CACHE: Dict[str, tuple] = {}
_META_TTL = 300.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def http_error_30x(self, code, msg, headers, fp):  # noqa: N802
        return None

    http_error_301 = http_error_302 = http_error_303 = http_error_307 = http_error_30x


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fetch_key_meta(secret: str) -> Dict[str, Any]:
    if not secret:
        return {}
    cache_key = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    cached = _META_CACHE.get(cache_key)
    if cached is not None and now - cached[0] < _META_TTL:
        return cached[1]
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/key",
        headers={
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json",
        },
    )
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(req, timeout=7) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        payload = data.get("data") or {}
        free = payload.get("free_model_daily_requests") or {}
        result = {
            "used": _as_int(free.get("used")),
            "limit": _as_int(free.get("limit")),
            "remaining": _as_int(free.get("remaining")),
            "usage_daily": _as_float(payload.get("usage_daily")),
        }
        _META_CACHE[cache_key] = (now, result)
        return result
    except Exception:  # noqa: BLE001
        _META_CACHE[cache_key] = (now, {})
        return {}


def _secret_for(entry: Dict[str, Any]) -> str:
    token = entry.get("access_token")
    if token:
        return token
    source = entry.get("source") or ""
    if isinstance(source, str) and source.startswith("env:"):
        var = source[len("env:"):]
        try:
            from hermes_cli.config import get_env_value_prefer_dotenv
            return get_env_value_prefer_dotenv(var) or ""
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _reset_at(entry: Dict[str, Any]) -> Optional[float]:
    if (entry.get("last_status") or "") != "exhausted":
        return None
    raw = entry.get("last_error_reset_at")
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw)
        except ValueError:
            pass
    status_at = entry.get("last_status_at")
    if isinstance(status_at, (int, float)):
        return float(status_at) + 3600.0
    if isinstance(status_at, str):
        try:
            return float(status_at) + 3600.0
        except ValueError:
            pass
    return None


def _public_view() -> Dict[str, Any]:
    store = _load_store()
    entries = _entries(store)
    items = []
    active_id = None
    best = None
    for e in entries:
        if not isinstance(e, dict):
            continue
        pr = e.get("priority")
        pr = pr if isinstance(pr, int) else 0
        if best is None or pr < best:
            best = pr
            active_id = e.get("id")
        secret = e.get("access_token") or ""
        meta = _fetch_key_meta(_secret_for(e))
        items.append({
            "id": e.get("id"),
            "label": e.get("label") or e.get("id") or "key",
            "source": e.get("source") or "",
            "priority": pr,
            "hint": _mask(secret) if secret else "",
            "status": e.get("last_status") or "ok",
            "remaining": meta.get("remaining"),
            "limit": meta.get("limit"),
            "used": meta.get("used"),
            "usage_daily": meta.get("usage_daily"),
            "reset_at": _reset_at(e),
        })
    items.sort(key=lambda x: (x.get("priority") or 0))
    return {"provider": PROVIDER, "activeId": active_id, "items": items}


class SwitchBody(BaseModel):
    id: Optional[str] = None
    label: Optional[str] = None


class AddBody(BaseModel):
    label: Optional[str] = None
    key: Optional[str] = None


class RemoveBody(BaseModel):
    id: Optional[str] = None


def _resolve_index(entries: List[Dict[str, Any]], body: SwitchBody) -> Optional[int]:
    if body.id:
        for i, e in enumerate(entries):
            if isinstance(e, dict) and e.get("id") == body.id:
                return i
        return None
    if body.label:
        for i, e in enumerate(entries):
            if isinstance(e, dict) and e.get("label") == body.label:
                return i
        return None
    return None


@router.get("/keys")
def list_keys() -> Dict[str, Any]:
    return _public_view()


@router.post("/switch")
def switch_key(body: SwitchBody) -> Dict[str, Any]:
    store = _load_store()
    entries = _entries(store)
    if not entries:
        raise HTTPException(status_code=404, detail="No OpenRouter credential pool found")
    idx = _resolve_index(entries, body)
    if idx is None:
        raise HTTPException(status_code=404, detail="Credential not found")
    # Move chosen entry to front, renumber priorities (move-to-front = activate).
    chosen = entries.pop(idx)
    entries.insert(0, chosen)
    for pos, e in enumerate(entries):
        if isinstance(e, dict):
            e["priority"] = pos
    store.setdefault("credential_pool", {})[PROVIDER] = entries
    _atomic_save(store)
    try:
        from agent.credential_pool import load_pool
        pool = load_pool(PROVIDER)
        pool.reset_status(chosen.get("id"))
    except Exception as exc:  # noqa: BLE001
        logger.debug("key-switcher: reset_status failed: %s", exc)
    return _public_view()


@router.post("/add")
def add_key(body: AddBody) -> Dict[str, Any]:
    label = (body.label or "").strip()
    key = (body.key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Ключ обязателен")
    if not key.startswith("sk-or-"):
        raise HTTPException(status_code=400, detail="Ключ должен начинаться с sk-or-")
    if len(key) < 20:
        raise HTTPException(status_code=400, detail="Ключ слишком короткий (минимум 20 символов)")
    store = _load_store()
    if not store:
        store = {"version": 1, "credential_pool": {PROVIDER: []}}
    pool = store.setdefault("credential_pool", {})
    entries = pool.get(PROVIDER)
    if not isinstance(entries, list):
        entries = []
        pool[PROVIDER] = entries
    if not label:
        label = f"ключ {len(entries) + 1}"
    priorities = [
        e.get("priority")
        for e in entries
        if isinstance(e, dict) and isinstance(e.get("priority"), int)
    ]
    next_priority = (max(priorities) + 1) if priorities else 0
    entries.append({
        "id": secrets.token_hex(3),
        "label": label,
        "auth_type": "api_key",
        "priority": next_priority,
        "source": "manual",
        "access_token": key,
        "base_url": "https://openrouter.ai/api/v1",
        "request_count": 0,
        "last_status": None,
        "last_status_at": None,
        "last_error_code": None,
        "last_error_message": None,
        "last_error_reason": None,
        "last_error_reset_at": None,
    })
    _atomic_save(store)
    try:
        from agent.credential_pool import load_pool
        load_pool(PROVIDER)
    except Exception as exc:  # noqa: BLE001
        logger.debug("key-switcher: load_pool failed: %s", exc)
    return _public_view()


@router.post("/remove")
def remove_key(body: RemoveBody) -> Dict[str, Any]:
    store = _load_store()
    entries = _entries(store)
    idx = None
    for i, e in enumerate(entries):
        if isinstance(e, dict) and e.get("id") == body.id:
            idx = i
            break
    if idx is None:
        raise HTTPException(status_code=404, detail="Credential not found")
    entries.pop(idx)
    for pos, e in enumerate(entries):
        if isinstance(e, dict):
            e["priority"] = pos
    store.setdefault("credential_pool", {})[PROVIDER] = entries
    _atomic_save(store)
    return _public_view()


@router.get("/meta")
def get_meta() -> Dict[str, Any]:
    return _public_view()