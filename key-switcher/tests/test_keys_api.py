"""Тесты маршрутов /add и /remove плагина key-switcher.

Сеть и настоящий auth.json не используются: путь к файлу подменяется на
tmp_path, а обращения к openrouter.ai (_fetch_key_meta) заглушены.

Запуск:  python -m pytest key-switcher/tests -q
Модуль грузится через importlib по пути (папка с дефисом, обычный import не
сработает).
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_API_PATH = _HERE.parent / "dashboard" / "plugin_api.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("ks_plugin_api", _API_PATH)
    mod = importlib.util.module_from_spec(spec)
    # Регистрируем в sys.modules до exec, чтобы pydantic разрешил
    # строковые аннотации (from __future__ import annotations).
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def api(tmp_path, monkeypatch):
    mod = _load_module()
    # auth.json — во временной папке, сети нет.
    monkeypatch.setattr(mod, "_auth_file", lambda: tmp_path / "auth.json")
    monkeypatch.setattr(mod, "_fetch_key_meta", lambda secret: {})
    return mod


def _ids(view):
    return [it["id"] for it in view["items"]]


def test_add_first_key_priority_zero(api):
    view = api.add_key(api.AddBody(label="Первый", key="sk-or-" + "a" * 30))
    assert len(view["items"]) == 1
    assert view["items"][0]["priority"] == 0
    assert view["items"][0]["label"] == "Первый"


def test_add_second_key_priority_one(api):
    api.add_key(api.AddBody(label="A", key="sk-or-" + "a" * 30))
    view = api.add_key(api.AddBody(label="B", key="sk-or-" + "b" * 30))
    priorities = [it["priority"] for it in view["items"]]
    assert priorities == [0, 1]


def test_public_view_hides_secret(api):
    secret = "sk-or-" + "c" * 30
    view = api.add_key(api.AddBody(label="Секрет", key=secret))
    item = view["items"][0]
    assert "access_token" not in item
    assert secret not in str(view)
    assert item["label"] == "Секрет"
    assert item["hint"]  # маска присутствует


def test_add_garbage_key_rejected(api):
    with pytest.raises(api.HTTPException) as ei:
        api.add_key(api.AddBody(label="Мусор", key="abc"))
    assert ei.value.status_code == 400


def test_remove_renumbers_priority(api):
    api.add_key(api.AddBody(label="A", key="sk-or-" + "a" * 30))
    v2 = api.add_key(api.AddBody(label="B", key="sk-or-" + "b" * 30))
    first_id = _ids(v2)[0]
    view = api.remove_key(api.RemoveBody(id=first_id))
    assert [it["label"] for it in view["items"]] == ["B"]
    assert [it["priority"] for it in view["items"]] == [0]


def test_remove_last_key_empties_pool(api):
    v = api.add_key(api.AddBody(label="A", key="sk-or-" + "a" * 30))
    only_id = _ids(v)[0]
    view = api.remove_key(api.RemoveBody(id=only_id))
    assert view["items"] == []


def test_remove_unknown_id_404(api):
    api.add_key(api.AddBody(label="A", key="sk-or-" + "a" * 30))
    with pytest.raises(api.HTTPException) as ei:
        api.remove_key(api.RemoveBody(id="deadbeef"))
    assert ei.value.status_code == 404