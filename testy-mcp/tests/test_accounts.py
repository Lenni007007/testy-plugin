from __future__ import annotations

import json
import shlex
import stat

import pytest
import requests

from testy_mcp import _accounts, _transport, server
from testy_mcp._transport import TestyError as AccountError


def account(alias="qa", **extra):
    value = {"alias": alias, "url": "https://testy.example", "project_id": 13, "username": "qa", "password": "pw"}
    value.update(extra)
    return value


@pytest.fixture
def home_registry(monkeypatch, tmp_path):
    for key in ("TESTY_ACCOUNT", "TESTY_ACCOUNTS_FILE", "TESTY_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    directory = tmp_path / "testy"
    monkeypatch.setattr(_transport, "HOME_CONFIG_PATH", directory / "plugin.env")
    return directory / "accounts.json"


def test_account_list_creates_private_legacy_template(home_registry, capsys):
    with pytest.raises(SystemExit) as result:
        server.main_sync(["account", "list"])
    assert result.value.code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["legacy"] and report["active"] is None and report["accounts"] == []
    assert stat.S_IMODE(home_registry.stat().st_mode) == 0o600
    assert stat.S_IMODE(home_registry.parent.stat().st_mode) == 0o700
    text = home_registry.read_text()
    assert json.loads(_accounts._strip_jsonc(text)) == {"active": None, "accounts": []}
    assert all(field in text for field in ('"alias"', '"url"', '"project_id"', '"username"', '"password"', '"token"', '"dev_url"', '"access"'))
    assert '"alias": "second"' in text and '"alias": "third"' in text
    assert _accounts.selected(_accounts.load_registry()) is None


def _uncomment_block(text: str, marker: str) -> str:
    lines = text.splitlines()
    inside = False
    output = []
    for line in lines:
        if marker in line:
            inside = True
            output.append(line)
            continue
        if inside and line.startswith("    // "):
            line = line[7:]
        output.append(line)
        if inside and line.strip() == "},":
            inside = False
    return "\n".join(output)


def test_template_blocks_become_valid_accounts_when_uncommented():
    first = _uncomment_block(_accounts.TEMPLATE, "// Первый аккаунт:")
    first = first.replace('"active": null', '"active": "main"').replace('your-login', 'alice').replace('your-password', 'secret')
    registry = _accounts._validate(json.loads(_accounts._strip_jsonc(first)))
    config = _accounts.account_config(registry["accounts"][0])
    assert config.account == "main" and config.access == "write" and config.dev_url is None

    second = _uncomment_block(_accounts.TEMPLATE, "// Второй аккаунт:")
    second = second.replace('"active": null', '"active": "second"').replace('your-login', 'bob').replace('your-password', 'secret')
    registry = _accounts._validate(json.loads(_accounts._strip_jsonc(second)))
    assert registry["accounts"][0]["alias"] == "second"

    third = _uncomment_block(_accounts.TEMPLATE, "// Третий аккаунт")
    third = third.replace('"active": null', '"active": "third"').replace('"token": "your-api-token"', '"token": "real-token"')
    registry = _accounts._validate(json.loads(_accounts._strip_jsonc(third)))
    assert registry["accounts"][0]["alias"] == "third" and "token" in registry["accounts"][0]


def test_jsonc_comments_strings_and_trailing_commas():
    text = r'''{
      // comment
      "url": "https://testy.example/a//b", /* inline */
      "quote": "escaped \\\" quote",
      "items": [1, 2,],
    }'''
    parsed = json.loads(_accounts._strip_jsonc(text))
    assert parsed["url"] == "https://testy.example/a//b"
    assert parsed["items"] == [1, 2]


def test_jsonc_registry_is_rewritten_as_plain_json(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text('''{"active": null, /* keep */ "accounts": [],}''', encoding="utf-8")
    _accounts.add_or_update_account(account(), path)
    text = path.read_text(encoding="utf-8")
    assert "/*" not in text and "// keep" not in text
    assert _accounts.load_registry(path)["accounts"][0]["alias"] == "qa"


def test_existing_registry_is_untouched(home_registry):
    home_registry.parent.mkdir()
    content = json.dumps({"active": "qa", "accounts": [account()]})
    home_registry.write_text(content)
    assert _accounts.selected(_accounts.load_registry()) == "qa"
    assert home_registry.read_text() == content


def test_concurrent_first_edit_wins(home_registry, monkeypatch):
    def publish(source, target):
        target.write_text(json.dumps({"active": "qa", "accounts": [account()]}))
        raise FileExistsError

    monkeypatch.setattr(_accounts.os, "link", publish)
    assert _accounts.selected(_accounts.load_registry()) == "qa"
    assert list(home_registry.parent.iterdir()) == [home_registry]


def test_read_only_home_does_not_block_legacy(home_registry, monkeypatch):
    def deny(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(_accounts, "NamedTemporaryFile", deny)
    assert _accounts.list_accounts()["legacy"]
    assert not home_registry.exists()


def test_explicit_paths_do_not_scaffold(home_registry, tmp_path, monkeypatch):
    other = tmp_path / "other.json"
    assert _accounts.load_registry(other)["accounts"] == []
    monkeypatch.setenv("TESTY_ACCOUNTS_FILE", str(other))
    assert _accounts.list_accounts()["accounts_file"] == str(other)
    monkeypatch.delenv("TESTY_ACCOUNTS_FILE")
    monkeypatch.setenv("TESTY_ENV_FILE", str(tmp_path / "ci.env"))
    assert _accounts.list_accounts()["legacy"]
    assert not home_registry.exists() and not other.exists()


@pytest.mark.parametrize("guard", ["git", "symlink"])
def test_template_refuses_unsafe_paths(home_registry, tmp_path, guard):
    if guard == "git":
        (tmp_path / ".git").mkdir()
    else:
        home_registry.parent.mkdir()
        home_registry.symlink_to(tmp_path / "missing")
    with pytest.raises(AccountError, match=guard):
        _accounts.load_registry()
    assert not home_registry.exists()


@pytest.mark.parametrize("auth", ["password", "token"])
def test_one_use_account_page(home_registry, monkeypatch, caplog, capsys, auth):
    from testy_mcp._service import TestyService as Service

    service = Service()
    probes = []

    def check(config):
        probes.append(config.account)
        assert (config.password or config.token) == "private-value"
        return {"ok": auth == "password", "username": "alice", "message": "private-value"}

    monkeypatch.setattr(server.configure, "live_check", check)
    fields = {"alias": "qa", "url": "https://testy.example", "project_id": "13", "auth": auth}
    if auth == "password":
        fields["username"] = "alice"
    result = service.account_add(fields)
    url = result["browser_url"]
    pages = service._account_pages
    assert pages.thread.daemon
    try:
        page = requests.get(url, timeout=3)
        assert 'type="password"' in page.text and "Аккаунт qa" in page.text
        assert page.headers["Cache-Control"] == "no-store" and page.headers["X-Frame-Options"] == "DENY"
        assert "form-action 'self'" in page.headers["Content-Security-Policy"]
        assert requests.get(url + "x", timeout=3).status_code == 404
        assert requests.post(url, data={"secret": " "}, timeout=3).status_code == 400
        assert requests.post(url, data={"secret": "x" * 8192}, timeout=3).status_code == 413
        assert requests.post(url, data={"secret": "bad"}, headers={"Origin": "https://other.example"}, timeout=3).status_code == 403
        assert not _accounts.list_accounts()["accounts"]
        done = requests.post(url, data={"secret": "private-value"}, timeout=3)
        assert ("вход выполнен как alice" if auth == "password" else "вход не удался") in done.text
        assert requests.post(url, data={"secret": "bad"}, timeout=3).status_code == 410
        assert probes == ["qa"] and _accounts.list_accounts()["active"] == "qa"
        assert stat.S_IMODE(home_registry.stat().st_mode) == 0o600
        other = service.account_add({**fields, "alias": "other"})
        pages.pending[-1].expires = 0
        assert requests.get(other["browser_url"], timeout=3).status_code == 410
        output = capsys.readouterr()
        logs = caplog.text + output.err + output.out
        assert url.split("/")[-1] not in logs
        assert "private-value" not in logs + done.text + str(result) + str(service.config()) + str(_accounts.list_accounts())
    finally:
        service.close()
    assert not pages.thread.is_alive()


@pytest.mark.parametrize("auth,make_active", [("token", True), ("password", False)])
def test_terminal_command_prompts_despite_inherited_secret(home_registry, monkeypatch, capsys, auth, make_active):
    _accounts.save_registry({"active": "qa", "accounts": [account()]})
    fields = {"alias": "new", "url": "https://testy.example", "project_id": "13", "auth": auth}
    if auth == "password":
        fields["username"] = "alice"
    args = shlex.split(_accounts.terminal_setup(fields, make_active=make_active)["terminal_command"])
    monkeypatch.setattr(server, "PROCESS_SECRETS", {"TESTY_API_TOKEN": "wrong", "TESTY_PASSWORD": "wrong"})
    monkeypatch.setattr(server.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(server.getpass, "getpass", lambda label: "private-value")
    monkeypatch.setattr(server.configure, "live_check", lambda config: {"ok": config.auth_mode == auth})
    with pytest.raises(SystemExit) as result:
        server.main_sync(args[1:])
    assert result.value.code == 0 and "private-value" not in capsys.readouterr().out
    registry = _accounts.load_registry()
    assert registry["active"] == ("new" if make_active else "qa")
    assert _accounts.lookup(registry, "new")[auth] == "private-value"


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
