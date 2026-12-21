from __future__ import annotations

import json
import os
import stat

import pytest

from testy_mcp import _accounts
from testy_mcp._transport import TestyError


def account(alias="qa", **extra):
    value = {"alias": alias, "url": "https://testy.example", "project_id": 13, "username": "qa", "password": "pw"}
    value.update(extra)
    return value


def test_registry_validation_rejects_unknown_and_duplicate_alias(tmp_path):
    with pytest.raises(TestyError, match="unknown field"):
        _accounts.save_registry({"accounts": [account(foo="bar")]}, tmp_path / "a.json")
    with pytest.raises(TestyError, match="duplicate alias"):
        _accounts.save_registry({"accounts": [account(), account()]}, tmp_path / "a.json")


def test_registry_round_trip_has_0600_mode_and_no_secret_in_listing(tmp_path):
    path = tmp_path / "a.json"
    _accounts.save_registry({"active": "qa", "accounts": [account()]}, path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    payload = _accounts.list_accounts(path)
    assert payload["active"] == "qa"
    assert "pw" not in json.dumps(payload)
    assert '"token"' not in json.dumps(payload)


def test_account_selection_prefers_process_alias(monkeypatch, tmp_path):
    path = tmp_path / "a.json"
    _accounts.save_registry({"active": "qa", "accounts": [account(), account("reviewer", username="r", password="x")]}, path)
    monkeypatch.setenv("TESTY_ACCOUNT", "reviewer")
    monkeypatch.setenv("TESTY_ACCOUNTS_FILE", str(path))
    assert _accounts.selected(_accounts.load_registry()) == "reviewer"


def test_unknown_process_alias_does_not_fallback(monkeypatch, tmp_path):
    path = tmp_path / "a.json"
    _accounts.save_registry({"active": "qa", "accounts": [account()]}, path)
    monkeypatch.setenv("TESTY_ACCOUNT", "missing")
    with pytest.raises(TestyError, match="available"):
        _accounts.selected(_accounts.load_registry(path))


def test_remove_requires_matching_confirmation(tmp_path):
    path = tmp_path / "a.json"
    _accounts.save_registry({"accounts": [account()]}, path)
    with pytest.raises(TestyError, match="confirm"):
        _accounts.remove_account("qa", "no", path)


def test_save_refuses_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(TestyError, match="symlink"):
        _accounts.save_registry({"accounts": [account()]}, link)
