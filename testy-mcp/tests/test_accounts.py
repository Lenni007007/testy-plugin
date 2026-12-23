from __future__ import annotations

import json
import re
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
    assert all(field in text for field in ('"alias"', '"url"', '"project_id"', '"username"', '"password"', '"token"', '"access"'))
    assert 'dev_url' not in text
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
        assert 'type="password"' in page.text and 'value="qa" readonly' in page.text
        assert page.headers["Cache-Control"] == "no-store" and page.headers["X-Frame-Options"] == "DENY"
        assert "form-action 'self'" in page.headers["Content-Security-Policy"]
        assert requests.get(url + "x", timeout=3).status_code == 404
        assert requests.post(url, data={"alias": "other"}, timeout=3).status_code == 200
        assert requests.post(url, data={auth: "x" * 16384}, timeout=3).status_code == 413
        assert requests.get(url, headers={"Host": "other.example"}, timeout=3).status_code == 404
        assert requests.post(url, data={"secret": "bad"}, headers={"Origin": "https://other.example"}, timeout=3).status_code == 403
        assert not _accounts.list_accounts()["accounts"]
        done = requests.post(url, data={**fields, auth: "private-value"}, timeout=3)
        assert "Готово" in done.text and requests.get(url, timeout=3).status_code == 410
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
    command = _accounts.terminal_setup(fields, make_active=make_active)["terminal_command"]
    assert command.startswith(_transport.launcher_command()) and "private-value" not in command
    args = shlex.split(command.removeprefix(_transport.launcher_command()))
    monkeypatch.setattr(server, "PROCESS_SECRETS", {"TESTY_API_TOKEN": "wrong", "TESTY_PASSWORD": "wrong"})
    monkeypatch.setattr(server.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(server.getpass, "getpass", lambda label: "private-value")
    monkeypatch.setattr(server.configure, "live_check", lambda config: {"ok": config.auth_mode == auth})
    with pytest.raises(SystemExit) as result:
        server.main_sync(args)
    assert result.value.code == 0 and "private-value" not in capsys.readouterr().out
    registry = _accounts.load_registry()
    assert registry["active"] == ("new" if make_active else "qa")
    assert _accounts.lookup(registry, "new")[auth] == "private-value"


def test_empty_form_retries_and_activates(home_registry, monkeypatch):
    from testy_mcp._service import TestyService as Service

    _accounts.save_registry({"active": "qa", "accounts": [account()]})
    original = home_registry.read_bytes()
    service = Service()
    monkeypatch.setattr(server.configure, "live_check", lambda _: {"ok": True, "username": "alice"})
    try:
        url = service.account_add({})["browser_url"]
        page = requests.get(url, timeout=3)
        assert "color-scheme: dark" in page.text and "Новый аккаунт Testy" in page.text
        nonce = re.search(r'<script nonce="([^"]+)"', page.text)[1]
        assert f"script-src 'nonce-{nonce}'" in page.headers["Content-Security-Policy"]
        policy = page.headers['Content-Security-Policy']
        assert "default-src 'none'" in policy and f"style-src 'nonce-{nonce}'" in policy and 'unsafe-inline' not in policy
        assert not re.search(r'<link\b|<script[^>]*\bsrc=|@import|[\U0001f300-\U0001faff\u2600-\u27bf]', page.text)
        assert 'class="segments" role="radiogroup"' in page.text
        assert page.text.count('type="radio" name="auth"') == 2
        assert page.text.count('autocomplete="new-password"') == 2
        assert 'placeholder="••••••••"' not in page.text
        assert not re.search(r'<input type="password"[^>]*disabled', page.text)
        assert page.text.count('class="icon-btn reveal" hidden disabled') == 2
        assert 'data-saved=' not in page.text and 'data-alias=' not in page.text
        assert '<svg class="icon" aria-hidden="true"' in page.text
        assert 'name="dev_url"' not in page.text and 'DEV URL' not in page.text
        for name, noun in [('password', 'пароль'), ('token', 'токен')]:
            assert f'type="password" name="{name}"' in page.text
            assert f'aria-label="Показать {noun}"' in page.text
        for field in ["alias", "url", "project_id", "auth", "username", "access", "make_active"]:
            assert f'name="{field}"' in page.text
        fields = {"alias": "next", "url": "https://testy.example", "project_id": "12", "username": "alice",
                  "auth": "password", "password": "private-value", "access": "read",
                  "make_active": "on"}
        for invalid in ({"url": "bad"}, {"alias": "../other"}, {"username": ""}, {"project_id": "0"}, {"password": ""}):
            fail = requests.post(url, data=fields | invalid, timeout=3)
            assert fail.status_code == 200 and 'role="alert"' in fail.text
            assert 'value="next"' in fail.text or 'alias' in invalid
            assert "private-value" not in fail.text
            assert home_registry.read_bytes() == original
        assert "Готово" in requests.post(url, data=fields, timeout=3).text
        registry = _accounts.load_registry()
        assert registry["active"] == "next"
        saved = _accounts.lookup(registry, "next")
        assert saved["access"] == "read" and saved["url"] == fields["url"]
        assert saved["password"] == "private-value" and "token" not in saved
    finally:
        service.close()


@pytest.mark.parametrize("mode", ["password", "token", "cancel", "defaults", "failed"])
def test_wizard(home_registry, mode, monkeypatch, capsys):
    monkeypatch.setattr(server.sys.stdin, "isatty", lambda: True)
    monkeypatch.setenv("TESTY_URL", "https://testy.example")
    monkeypatch.delenv("TESTY_DEV_URL", raising=False)
    monkeypatch.setenv("TESTY_PROJECT_ID", "13")
    if mode == "defaults":
        _accounts.save_registry({"active": "qa", "accounts": [account(password="private-value")]})
    answers = ["../bad", "qa", "invalid", "", "0", "", "2" if mode == "token" else ""]
    if mode != "token":
        answers.append("" if mode == "defaults" else "alice")
    answers.extend(["2", "n" if mode == "cancel" else ""])
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return answers.pop(0)

    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr(server.getpass, "getpass", lambda _: "" if mode == "defaults" else "private-value")
    probes = []

    def probe(config):
        probes.append(config.account)
        return {"ok": mode != "failed", "username": "alice"}

    monkeypatch.setattr(server.configure, "live_check", probe)
    with pytest.raises(SystemExit) as result:
        server.main_sync(["account", "add"])
    output = capsys.readouterr()
    assert "private-value" not in output.out + output.err + str(prompts)
    assert not answers and result.value.code == int(mode == "failed")
    if mode == "cancel":
        assert not home_registry.exists() and not probes
        return
    registry = _accounts.load_registry()
    saved = _accounts.lookup(registry, "qa")
    assert saved["token" if mode == "token" else "password"] == "private-value"
    assert saved["project_id"] == 13 and saved["access"] == "read" and saved["url"] == "https://testy.example"
    assert registry["active"] == "qa" and probes == ["qa"]
    assert ("Вход не удался" if mode == "failed" else "Вход выполнен как alice") in output.out


@pytest.mark.parametrize("tty,flags,code", [(False, [], 2), (True, ["--no-input"], 2), (True, [], 130),
    (True, ["qa", "--no-input", "--url", "https://testy.example", "--project-id", "13", "--username", "a"], 2)])
def test_wizard_no_input_or_eof(home_registry, tty, flags, code, monkeypatch):
    monkeypatch.setattr(server.sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(server, "PROCESS_SECRETS", {})
    monkeypatch.setattr(server.getpass, "getpass", lambda _: pytest.fail("unexpected prompt"))

    def stop(prompt):
        assert code == 130
        raise EOFError

    monkeypatch.setattr("builtins.input", stop)
    with pytest.raises(SystemExit) as result:
        server.main_sync(["account", "add", *flags])
    assert result.value.code == code and not home_registry.exists()


@pytest.mark.parametrize('bad', [
    {'stands': {'../test': {'url': 'https://testy.example'}}}, {'stands': {'qa': {'url': 'bad'}}},
    {'stands': {'qa': {'url': 'https://testy.example', 'extra': True}}},
    {'accounts': [account(stand='qa')], 'stands': {'qa': {'url': 'https://testy.example'}}},
    {'accounts': [{'alias': 'a', 'stand': 'missing', 'project_id': 7, 'token': 'secret'}]},
    *[{'settings': {key: value}} for key, value in [('bad', 1), ('page_size', 201), ('page_size', 0),
      ('access', 'rw'), ('api_timeout', -1), ('verify_ssl', 1), ('auth_scheme', '')]],
])
def test_bad_registry_extensions(home_registry, bad):
    with pytest.raises(AccountError):
        _accounts.save_registry({'accounts': [], **bad})
    assert not home_registry.exists()


def test_legacy_debug_urls_are_ignored_and_removed_on_save(home_registry):
    home_registry.parent.mkdir()
    home_registry.write_text(json.dumps({
        'stands': {'prod': {'url': 'https://prod.example', 'dev_url': 'https://dev.example'}},
        'accounts': [
            {'alias': 'main', 'stand': 'prod', 'project_id': 13, 'token': 'private', 'dev_url': 'invalid'},
            account(dev_url='https://dev.example'),
        ],
    }))
    registry = _accounts.load_registry()
    urls = ['https://prod.example', 'https://testy.example']
    for item, url in zip(registry['accounts'], urls, strict=True):
        cfg = _accounts.account_config(item, registry=registry)
        assert cfg.dev_url is None and cfg.base_url == url
    assert [row['base_url'] for row in _accounts.list_accounts()['accounts']] == urls
    assert 'dev_url' in home_registry.read_text()
    _accounts.save_registry(registry)
    assert 'dev_url' not in home_registry.read_text()


@pytest.mark.parametrize('auth', ['token', 'password'])
def test_import_stand_and_precedence(home_registry, monkeypatch, auth):
    path = home_registry.with_name('plugin.env')
    path.parent.mkdir()
    creds = 'TESTY_API_TOKEN=private' if auth == 'token' else 'TESTY_USERNAME=user\nTESTY_PASSWORD=private'
    path.write_text('TESTY_URL=https://testy.example\nTESTY_DEV_URL=https://dev.example\nTESTY_PROJECT_ID=23\n'
                    'TESTY_MCP_ACCESS=read\nTESTY_VERIFY_SSL=false\nTESTY_PAGE_SIZE=15\n' + creds)
    for key in _transport.SETTING_KEYS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('TESTY_ENV_FILE', str(path))
    _accounts.import_legacy()
    _accounts.import_legacy()
    registry = _accounts.load_registry()
    assert registry['active'] == 'main' and len(registry['accounts']) == 1
    assert _accounts.list_stands()['prod']['url'] == 'https://testy.example'
    item = _accounts.lookup(registry, 'main')
    assert item[auth] == 'private' and item['stand'] == 'prod'
    cfg = _accounts.account_config(item)
    assert cfg.dev_url is None and cfg.base_url == 'https://testy.example' and not cfg.verify_ssl
    assert 'TESTY_DEV_URL=https://dev.example' in path.read_text()
    assert 'dev_url' not in home_registry.read_text()
    assert cfg.access == 'read' and cfg.page_size == 15
    _accounts.update_settings({'access': 'write', 'page_size': 19, 'api_timeout': 11, 'auth_scheme': 'Token'})
    cfg = _transport.TestyConfig.from_env()
    assert cfg.access == 'write' and cfg.page_size == 19 and cfg.timeout == 11 and cfg.auth_scheme == 'Token'
    monkeypatch.setenv('TESTY_PAGE_SIZE', '21')
    monkeypatch.setenv('TESTY_MCP_ACCESS', 'read')
    assert _transport.TestyConfig.from_env().page_size == 21
    assert _transport.TestyConfig.from_env().access == 'read'
    assert _transport.TestyConfig.from_env(access='write').access == 'write'
    with pytest.raises(AccountError, match='main'):
        _accounts.remove_stand('prod')
    with pytest.raises(AccountError):
        _accounts.add_or_update_stand('prod', 'https://x.example', create_only=True)


def test_duplicate_stands_are_not_silently_overwritten(home_registry):
    home_registry.parent.mkdir()
    home_registry.write_text('{"stands":{"qa":{"url":"https://one"},"qa":{"url":"https://two"}},"accounts":[]}')
    with pytest.raises(AccountError, match='Повторяющееся'):
        _accounts.load_registry()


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
