from __future__ import annotations

import json
import stat

import pytest

from testy_mcp import _accounts, server
from testy_mcp._transport import TestyError as AccountError


def account(alias="qa", **extra):
    value = {"alias": alias, "url": "https://testy.example", "project_id": 13, "username": "qa", "password": "pw"}
    value.update(extra)
    return value


def test_registry_validation_rejects_unknown_and_duplicate_alias(tmp_path):
    with pytest.raises(AccountError, match="unknown field"):
        _accounts.save_registry({"accounts": [account(foo="bar")]}, tmp_path / "a.json")
    with pytest.raises(AccountError, match="duplicate alias"):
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
    with pytest.raises(AccountError, match="available"):
        _accounts.selected(_accounts.load_registry(path))


def test_remove_requires_matching_confirmation(tmp_path):
    path = tmp_path / "a.json"
    _accounts.save_registry({"accounts": [account()]}, path)
    with pytest.raises(AccountError, match="confirm"):
        _accounts.remove_account("qa", "no", path)


def test_save_refuses_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(AccountError, match="symlink"):
        _accounts.save_registry({"accounts": [account()]}, link)


@pytest.mark.parametrize("mode", ["password", "token", "prompt", "failed", "missing"])
def test_account_add_credentials_and_live_check(mode, monkeypatch, tmp_path, capsys):
    path = tmp_path / "accounts.json"
    monkeypatch.delenv("TESTY_ACCOUNT", raising=False)
    argv = ["account", "add", "qa", "--accounts-file", str(path), "--url", "https://testy.example",
            "--project-id", "13", "--live"]
    secrets = {}
    if mode in ("password", "prompt"):
        argv.extend(["--username", "qa"])
    if mode == "password":
        secrets["TESTY_PASSWORD"] = "private-value"
    if mode in ("token", "failed"):
        secrets["TESTY_API_TOKEN"] = "private-value"
    monkeypatch.setattr(server, "PROCESS_SECRETS", secrets)
    monkeypatch.setattr(server.sys.stdin, "isatty", lambda: mode == "prompt")
    monkeypatch.setattr(server.getpass, "getpass", lambda label: "private-value")

    def probe(config):
        assert path.is_file() and config.account == "qa"
        assert config.auth_mode == ("password" if mode in ("password", "prompt") else "token")
        assert (config.password or config.token) == "private-value"
        if mode == "failed":
            raise AccountError("authentication_error", "private-value")
        return {"username": "qa"}

    monkeypatch.setattr(server.configure, "_probe", probe)
    with pytest.raises(SystemExit) as exited:
        server.main_sync(argv)
    output = capsys.readouterr()
    assert "private-value" not in output.out + output.err
    if mode == "missing":
        assert exited.value.code == 2 and "Credentials required" in output.err
        assert not path.exists()
    else:
        live = json.loads(output.out)["live"]
        assert exited.value.code == (1 if mode == "failed" else 0)
        assert live["ok"] is (mode != "failed")
        if mode != "failed":
            assert live["username"] == "qa"
