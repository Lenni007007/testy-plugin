"""Проверяет запись и проверку пользовательских настроек Testy без раскрытия кредов"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

import testy_mcp.server as server_module
from testy_mcp import _configure as configure
from testy_mcp import _service as service_module
from testy_mcp import _transport as transport


@pytest.fixture(autouse=True)
def isolate_settings_environment():
    """Возвращает окружение и глобальный загруженный файл после каждого теста"""

    saved = {name: os.environ.get(name) for name in (*transport.ENV_SETTING_NAMES, "TESTY_ENV_FILE")}
    loaded = transport.LOADED_ENV_FILE
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    transport.LOADED_ENV_FILE = loaded


def clean_environment(monkeypatch) -> None:
    """Убирает из окружения теста все настройки Testy, чтобы файл был единственным источником"""

    for name in (*transport.ENV_SETTING_NAMES, "TESTY_ENV_FILE"):
        monkeypatch.delenv(name, raising=False)


def token_values(**overrides: str) -> dict[str, str]:
    """Собирает минимальный набор настроек с токеном"""

    values = {
        "TESTY_URL": "https://testy.example",
        "TESTY_PROJECT_ID": "13",
        "TESTY_USERNAME": "",
        "TESTY_PASSWORD": "",
        "TESTY_API_TOKEN": "tok-secret",
    }
    values.update(overrides)
    return values


def run_cli(monkeypatch, capsys, argv: list[str], tmp_path: Path) -> tuple[int, dict | str]:
    """Запускает подкоманду CLI сервера в изолированном домашнем каталоге"""

    monkeypatch.setattr(transport, "HOME_CONFIG_PATH", tmp_path / "home" / "plugin.env")
    clean_environment(monkeypatch)
    code = 0
    try:
        code = server_module._run_command(server_module._cli_parser().parse_args(argv))
    except SystemExit as exit_code:
        code = int(exit_code.code or 0)
    captured = capsys.readouterr()
    text = captured.out.strip() or captured.err.strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = text
    return code, payload


def test_configure_ignores_secrets_loaded_from_a_settings_file(monkeypatch, capsys, tmp_path):
    existing = tmp_path / "existing.env"
    existing.write_text("TESTY_URL=https://old.example\nTESTY_PROJECT_ID=7\nTESTY_API_TOKEN=old-token\n", encoding="utf-8")
    monkeypatch.setenv("TESTY_ENV_FILE", str(existing))
    transport.load_project_env()
    monkeypatch.setattr(server_module, "PROCESS_SECRETS", {})

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--path", str(tmp_path / "new.env")],
        tmp_path,
    )

    assert code == 2
    assert "TESTY_API_TOKEN" in json.dumps(payload)
    assert not (tmp_path / "new.env").exists()


def test_configure_writes_a_closed_file_and_never_echoes_the_secret(monkeypatch, capsys, tmp_path):
    settings = tmp_path / "settings" / "plugin.env"
    monkeypatch.setattr(server_module, "PROCESS_SECRETS", {"TESTY_API_TOKEN": "tok-secret"})

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--path", str(settings)],
        tmp_path,
    )

    assert code == 0
    assert payload["status"] == "configured"
    assert payload["auth"] == "token"
    assert payload["settings_file"] == str(settings)
    assert "tok-secret" not in json.dumps(payload)
    assert "TESTY_API_TOKEN=tok-secret" in settings.read_text(encoding="utf-8").splitlines()
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert stat.S_IMODE(settings.parent.stat().st_mode) == 0o700


def test_configure_replaces_credentials_and_keeps_unrelated_settings(tmp_path):
    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://old.example\nTESTY_PASSWORD=old\nTESTY_MCP_PROFILE=core\n", encoding="utf-8"
    )

    configure.write_settings(token_values(), target=str(settings))

    content = settings.read_text(encoding="utf-8")
    assert "old.example" not in content
    assert "TESTY_PASSWORD=old" not in content
    assert "TESTY_MCP_PROFILE=core" in content
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert sorted(path.name for path in tmp_path.iterdir()) == ["plugin.env"]


def test_configure_never_widens_a_read_only_file(tmp_path):
    """Смена стенда без --access сохраняет read: записи не открываются молча"""

    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://old.example\nTESTY_PROJECT_ID=13\nTESTY_USERNAME=q\nTESTY_PASSWORD=p\n"
        "TESTY_MCP_ACCESS=read\n",
        encoding="utf-8",
    )

    configure.write_settings(token_values(), target=str(settings))

    content = settings.read_text(encoding="utf-8")
    assert "TESTY_MCP_ACCESS=read" in content
    assert configure.load_file(settings).access == "read"


def test_configure_writes_access_only_when_asked(tmp_path):
    """--access записывает режим, неоднозначное значение отклоняется до записи"""

    settings = tmp_path / "plugin.env"

    configure.write_settings({**token_values(), configure.ACCESS_FIELD: "read"}, target=str(settings))
    assert configure.load_file(settings).access == "read"

    configure.write_settings({**token_values(), configure.ACCESS_FIELD: "write"}, target=str(settings))
    assert configure.load_file(settings).access == "write"
    assert settings.read_text(encoding="utf-8").count("TESTY_MCP_ACCESS=") == 1

    with pytest.raises(transport.TestyError) as refused:
        configure.write_settings({**token_values(), configure.ACCESS_FIELD: "readonly"}, target=str(settings))
    assert "TESTY_MCP_ACCESS" in str(refused.value)


def test_settings_template_explains_every_key(tmp_path):
    """Шаблон объясняет назначение каждого ключа, а не только перечисляет имена"""

    settings = tmp_path / "plugin.env"
    configure.ensure_settings_file(str(settings))

    content = settings.read_text(encoding="utf-8")
    assert "TESTY_URL=" in content and "TESTY_DEV_URL=" in content
    for marker in (
        "Адрес Тейсти",
        "Закрепляет один контур",
        "число после /projects/",
        "Логин и пароль",
        "Токен вместо логина",
        "только чтение",
        "полный доступ",
        "Профиль каталога",
        "Другой файл настроек",
    ):
        assert marker in content, f"the template does not explain: {marker}"


def test_configure_keeps_the_explanations_after_a_rewrite(tmp_path):
    """Комментарии шаблона остаются после записи: файл продолжает объяснять себя"""

    settings = tmp_path / "plugin.env"
    configure.write_settings(token_values(), target=str(settings))

    content = settings.read_text(encoding="utf-8")
    assert content.count("Режим доступа к Тейсти") == 1
    assert content.count("Профиль каталога инструментов") == 1
    assert "TESTY_MCP_ACCESS=write" in content or "# TESTY_MCP_ACCESS=write" in content
    assert configure.load_file(settings).access == "write"


def test_configure_refuses_a_file_inside_a_repository(tmp_path):
    repository = tmp_path / "repo"
    (repository / ".git").mkdir(parents=True)

    with pytest.raises(transport.TestyError) as refused:
        configure.write_settings(token_values(), target=str(repository / "plugin.env"))

    assert refused.value.code == "configuration_error"
    assert "inside the repository" in str(refused.value)
    assert not (repository / "plugin.env").exists()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (token_values(TESTY_URL="testy.example"), r"absolute http\(s\) URL"),
        (token_values(TESTY_PROJECT_ID="zero"), "positive integer"),
        (token_values(TESTY_USERNAME="qa", TESTY_PASSWORD="pw"), "not both"),
        (token_values(TESTY_API_TOKEN=""), "Provide TESTY_API_TOKEN"),
    ],
)
def test_configure_validates_before_touching_the_disk(tmp_path, values, message):
    settings = tmp_path / "plugin.env"

    with pytest.raises(transport.TestyError, match=message):
        configure.write_settings(values, target=str(settings))

    assert not settings.exists()


def test_configure_reads_secrets_only_from_the_process_environment(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(server_module, "PROCESS_SECRETS", {"TESTY_PASSWORD": "pw-secret"})

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--username", "qa", "--path", str(tmp_path / "plugin.env")],
        tmp_path,
    )

    assert code == 0
    assert payload["auth"] == "password"
    written = (tmp_path / "plugin.env").read_text(encoding="utf-8")
    assert "TESTY_PASSWORD=pw-secret" in written.splitlines()
    assert "pw-secret" not in json.dumps(payload)


def test_configure_reads_a_secret_from_stdin_without_argv(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "stdin", type("Stdin", (), {"readline": lambda _self: "piped-token\n"})())

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--token-stdin", "--path", str(tmp_path / "plugin.env")],
        tmp_path,
    )

    assert code == 0
    assert payload["auth"] == "token"
    assert "TESTY_API_TOKEN=piped-token" in (tmp_path / "plugin.env").read_text(encoding="utf-8")
    assert "piped-token" not in json.dumps(payload)


def test_configure_refuses_two_secret_sources(monkeypatch, capsys, tmp_path):
    code, message = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--password-stdin", "--token-stdin", "--path", str(tmp_path / "plugin.env")],
        tmp_path,
    )

    assert code == 2
    assert "either" in message
    assert not (tmp_path / "plugin.env").exists()


def test_configure_token_stdin_rejects_a_username(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "stdin", type("Stdin", (), {"readline": lambda _self: "piped-token\n"})())

    code, message = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--token-stdin", "--username", "qa", "--path", str(tmp_path / "plugin.env")],
        tmp_path,
    )

    assert code == 2
    assert "does not take --username" in message
    assert not (tmp_path / "plugin.env").exists()


def test_configure_without_a_secret_and_without_a_terminal_fails(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)

    code, message = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://testy.example", "--project-id", "13", "--username", "qa", "--path", str(tmp_path / "plugin.env")],
        tmp_path,
    )

    assert code == 2
    assert "TESTY_PASSWORD" in message
    assert not (tmp_path / "plugin.env").exists()


def test_doctor_reports_only_the_named_file(monkeypatch, capsys, tmp_path):
    written = tmp_path / "written.env"
    configure.write_settings(token_values(), target=str(written))
    other = tmp_path / "other.env"
    other.write_text("TESTY_URL=https://other.example\nTESTY_PROJECT_ID=99\n", encoding="utf-8")

    code, payload = run_cli(monkeypatch, capsys, ["doctor", "--path", str(written)], tmp_path)

    assert code == 0
    assert payload["base_url"] == "https://testy.example"
    assert payload["project_id"] == 13
    assert payload["file_exists"] is True
    assert payload["settings_file"] == str(written)
    assert payload["file_mode"] == "0600"
    assert payload["file_permissions_ok"] is True


def test_doctor_flags_a_settings_file_other_users_can_read(monkeypatch, capsys, tmp_path):
    settings = tmp_path / "plugin.env"
    configure.write_settings(token_values(), target=str(settings))
    settings.chmod(0o644)

    code, payload = run_cli(monkeypatch, capsys, ["doctor", "--path", str(settings)], tmp_path)

    assert code == 0
    assert payload["file_mode"] == "0644"
    assert payload["file_permissions_ok"] is False


def test_doctor_without_a_path_reports_the_file_the_process_resolved(monkeypatch, capsys, tmp_path):
    resolved = tmp_path / "explicit.env"
    configure.write_settings(token_values(), target=str(resolved))
    clean_environment(monkeypatch)
    monkeypatch.setenv("TESTY_ENV_FILE", str(resolved))
    transport.load_project_env()

    # No --path: the report must come from the process environment, not from the home file.
    code = server_module._run_command(server_module._cli_parser().parse_args(["doctor"]))
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["settings_file"] == str(resolved)
    assert payload["file_exists"] is True
    assert payload["file_mode"] == "0600"


def test_doctor_names_every_missing_setting_without_secrets(monkeypatch, capsys, tmp_path):
    empty = tmp_path / "empty.env"
    empty.write_text("TESTY_URL=https://testy.example\n", encoding="utf-8")

    code, payload = run_cli(monkeypatch, capsys, ["doctor", "--path", str(empty)], tmp_path)

    assert code == 1
    assert payload["status"] == "unconfigured"
    assert payload["configured"] is False
    assert payload["auth"] == "none"
    assert payload["setup_command"].endswith("testy-mcp-server configure")
    assert "TESTY_PROJECT_ID" in payload["missing"]
    assert any("TESTY_API_TOKEN" in entry for entry in payload["missing"])


def test_doctor_live_check_reports_the_failure_without_credentials(monkeypatch, capsys, tmp_path):
    from testy_mcp._transport import TestyError

    def refuse(_config):
        raise TestyError("authentication_error", "Testy authentication failed", operation="login")

    monkeypatch.setattr(configure, "_probe", refuse)

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["doctor", "--live", "--path", str(tmp_path / "missing.env")],
        tmp_path,
    )

    assert code == 1
    assert payload["live"]["ok"] is False
    assert payload["live"]["code"] == "configuration_error"
    assert str(tmp_path / "missing.env") in payload["live"]["help"]


def test_doctor_live_check_reports_the_account_without_secrets(monkeypatch, capsys, tmp_path):
    settings = tmp_path / "plugin.env"
    configure.write_settings(token_values(), target=str(settings))
    monkeypatch.setattr(
        configure,
        "_probe",
        lambda config: {"authenticated": True, "username": "qa", "base_url": config.base_url, "project_id": 13, "auth": "token"},
    )

    code, payload = run_cli(monkeypatch, capsys, ["doctor", "--live", "--path", str(settings)], tmp_path)

    assert code == 0
    assert payload["live"]["authenticated"] is True
    assert "tok-secret" not in json.dumps(payload)


def test_server_module_entry_routes_subcommands_before_stdio(monkeypatch, tmp_path):
    called: list[str] = []
    monkeypatch.setattr(server_module, "_run_command", lambda arguments: called.append(arguments.command) or 0)
    monkeypatch.setattr(server_module.asyncio, "run", lambda coroutine: called.append("stdio"))
    monkeypatch.setenv("TESTY_ENV_FILE", str(tmp_path / "missing.env"))

    with pytest.raises(SystemExit) as exited:
        server_module.main_sync(["doctor", "--path", str(tmp_path / "plugin.env")])

    assert exited.value.code == 0
    assert called == ["doctor"]


def test_configuration_error_carries_actionable_setup_help(monkeypatch, tmp_path):
    clean_environment(monkeypatch)
    monkeypatch.setenv("TESTY_ENV_FILE", str(tmp_path / "missing.env"))
    transport.load_project_env()

    client = transport.TestyClient(transport.TestyConfig.from_values())
    with pytest.raises(transport.TestyError) as missing:
        client.base_url

    help_text = missing.value.data["help"]
    assert str(tmp_path / "missing.env") in help_text
    assert "TESTY_URL" in help_text and "TESTY_PROJECT_ID" in help_text
    assert "перезапустите сессию" in help_text


def test_testy_config_names_the_setup_command_and_the_auth_mode(monkeypatch, tmp_path):
    settings = tmp_path / "plugin.env"
    configure.write_settings(token_values(), target=str(settings))
    clean_environment(monkeypatch)
    monkeypatch.setenv("TESTY_ENV_FILE", str(settings))
    transport.load_project_env()

    client = type("Client", (), {"config": transport.TestyConfig.from_values(), "refresh_settings": lambda _: None})()
    service = service_module.TestyService(client)
    payload = service.config()

    assert payload["configured"] is True
    assert payload["auth"] == "token"
    assert payload["missing"] == []
    assert payload["setup_command"].startswith("uvx --from ")
    assert payload["setup_command"].endswith("testy-mcp-server configure")
    assert "tok-secret" not in json.dumps(payload)


def test_setup_command_stays_runnable_for_an_installed_copy(monkeypatch, tmp_path):
    """Установленная копия лежит в site-packages: `uvx --from` по ней падает, нужен свой скрипт"""

    installed = tmp_path / "site-packages"
    (installed / "testy_mcp").mkdir(parents=True)
    monkeypatch.setattr(transport, "PACKAGE_ROOT", installed)

    command = transport.setup_command()

    assert "uvx" not in command
    assert command.endswith("testy-mcp-server configure")
    assert command.startswith(str(Path(sys.executable).parent))
    assert transport.launcher_command() == command[: -len(" configure")]


def test_setup_command_uses_uvx_only_for_a_project_checkout(monkeypatch, tmp_path):
    """Из клона и кэша плагина рядом с пакетом лежит pyproject.toml — тогда работает uvx"""

    checkout = tmp_path / "testy-mcp"
    (checkout / "testy_mcp").mkdir(parents=True)
    (checkout / "pyproject.toml").write_text("[project]\nname = 'testy-mcp'\n", encoding="utf-8")
    monkeypatch.setattr(transport, "PACKAGE_ROOT", checkout)

    assert transport.setup_command() == f"uvx --from {checkout} testy-mcp-server configure"


def test_configure_changes_the_stand_and_keeps_stored_credentials(monkeypatch, capsys, tmp_path):
    """Смена стенда — это один --url: прежние логин и пароль переносятся из файла"""

    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://old-stand.example\n"
        "TESTY_PROJECT_ID=13\n"
        "TESTY_USERNAME=qa\n"
        "TESTY_PASSWORD=stored-pass\n"
        "TESTY_REVIEW_CALIBRATION=/opt/cal\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server_module, "PROCESS_SECRETS", {})

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://new-stand.example", "--project-id", "17", "--path", str(settings)],
        tmp_path,
    )

    assert code == 0
    assert payload["base_url"] == "https://new-stand.example"
    assert payload["project_id"] == 17
    assert payload["auth"] == "password"
    written = settings.read_text(encoding="utf-8")
    assert "TESTY_URL=https://new-stand.example" in written
    assert "TESTY_USERNAME=qa" in written
    assert "TESTY_PASSWORD=stored-pass" in written, "the unchanged account must survive a URL-only change"
    assert "TESTY_REVIEW_CALIBRATION=/opt/cal" in written


def test_configure_keeps_a_stored_token_across_a_url_change(monkeypatch, capsys, tmp_path):
    """Токенный файл остаётся токенным: смена адреса не превращает его в пароль"""

    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://old.example\nTESTY_PROJECT_ID=13\nTESTY_API_TOKEN=tok-stored\n", encoding="utf-8"
    )
    monkeypatch.setattr(server_module, "PROCESS_SECRETS", {})

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://new.example", "--project-id", "13", "--path", str(settings)],
        tmp_path,
    )

    assert code == 0
    assert payload["auth"] == "token"
    written = settings.read_text(encoding="utf-8")
    assert "TESTY_API_TOKEN=tok-stored" in written
    assert "TESTY_PASSWORD=" in written


def test_configure_takes_an_explicit_login_over_a_stored_token(monkeypatch, capsys, tmp_path):
    """Явный логин означает парольный вход: сохранённый токен не переносится"""

    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://old.example\nTESTY_PROJECT_ID=13\nTESTY_API_TOKEN=tok-stored\n", encoding="utf-8"
    )
    monkeypatch.setattr(server_module, "PROCESS_SECRETS", {"TESTY_PASSWORD": "new-pass"})

    code, payload = run_cli(
        monkeypatch,
        capsys,
        ["configure", "--url", "https://new.example", "--project-id", "13", "--username", "qa2", "--path", str(settings)],
        tmp_path,
    )

    assert code == 0
    assert payload["auth"] == "password"
    written = settings.read_text(encoding="utf-8")
    assert "TESTY_USERNAME=qa2" in written
    assert "TESTY_PASSWORD=new-pass" in written
    assert "TESTY_API_TOKEN=\n" in written or written.rstrip().endswith("TESTY_API_TOKEN=")


def test_settings_creates_the_template_and_reports_it_unconfigured(monkeypatch, capsys, tmp_path):
    """`settings` даёт готовый файл и честно говорит, что он ещё не заполнен"""

    settings = tmp_path / "plugin.env"

    code, payload = run_cli(monkeypatch, capsys, ["settings", "--path", str(settings), "--print"], tmp_path)

    assert code == 0
    assert payload["status"] == "created"
    assert payload["template"] is True
    assert payload["configured"] is False
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert "TESTY_URL=" in settings.read_text(encoding="utf-8")


def test_settings_reports_an_existing_filled_file_without_touching_it(monkeypatch, capsys, tmp_path):
    """Повторный вызов не перезаписывает заполненный файл"""

    settings = tmp_path / "plugin.env"
    original = "TESTY_URL=https://kept.example\nTESTY_PROJECT_ID=13\nTESTY_USERNAME=q\nTESTY_PASSWORD=p\n"
    settings.write_text(original, encoding="utf-8")

    code, payload = run_cli(monkeypatch, capsys, ["settings", "--path", str(settings), "--print"], tmp_path)

    assert code == 0
    assert payload["status"] == "exists"
    assert payload["template"] is False
    assert payload["configured"] is True
    assert settings.read_text(encoding="utf-8") == original


def test_settings_never_prints_a_secret(monkeypatch, capsys, tmp_path):
    """Печать содержимого скрывает пароль и токен: они уже лежат в файле"""

    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://kept.example\nTESTY_PROJECT_ID=13\nTESTY_USERNAME=q\nTESTY_PASSWORD=pw-secret\n"
        "TESTY_API_TOKEN=tok-secret\n",
        encoding="utf-8",
    )

    code, payload = run_cli(monkeypatch, capsys, ["settings", "--path", str(settings), "--print"], tmp_path)

    assert code == 0
    rendered = json.dumps(payload)
    assert "pw-secret" not in rendered
    assert "tok-secret" not in rendered
    assert "TESTY_PASSWORD=<set>" in payload["content"]


def test_settings_refuses_a_path_inside_a_repository(monkeypatch, capsys, tmp_path):
    """Файл настроек внутри git-репозитория отклоняется, как и в configure"""

    repository = tmp_path / "repo"
    (repository / ".git").mkdir(parents=True)

    code, payload = run_cli(
        monkeypatch, capsys, ["settings", "--path", str(repository / "plugin.env"), "--print"], tmp_path
    )

    assert code == 2
    assert payload["code"] == "configuration_error"
    assert not (repository / "plugin.env").exists()


def test_doctor_publishes_an_edit_command(monkeypatch, capsys, tmp_path):
    """doctor подсказывает редактор, а не только команду configure"""

    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://kept.example\nTESTY_PROJECT_ID=13\nTESTY_USERNAME=q\nTESTY_PASSWORD=p\n", encoding="utf-8"
    )

    code, payload = run_cli(monkeypatch, capsys, ["doctor", "--path", str(settings)], tmp_path)

    assert code == 0
    assert payload["edit_command"].endswith(str(settings))
    assert payload["settings_file"] == str(settings)


def test_configuration_help_uses_default_settings_file_without_override(monkeypatch, tmp_path):
    monkeypatch.delenv("TESTY_ENV_FILE", raising=False)
    path = tmp_path / "home" / "plugin.env"
    monkeypatch.setattr(transport, "HOME_CONFIG_PATH", path)

    assert str(path) in transport.setup_help()


def test_settings_print_redacts_secrets_but_keeps_the_layout(tmp_path):
    """Печать файла скрывает значения секретов, оставляя ключи и остальное содержимое"""

    content = (
        "# comment\nTESTY_URL=https://x.example\nTESTY_PROJECT_ID=13\n"
        "TESTY_USERNAME=qa\nTESTY_PASSWORD=very-secret\nTESTY_API_TOKEN=\n"
    )

    rendered = configure.redact_content(content)

    assert "very-secret" not in rendered
    assert "TESTY_PASSWORD=<set>" in rendered
    assert "TESTY_API_TOKEN=\n" in rendered, "an empty secret stays an empty line"
    assert "TESTY_URL=https://x.example" in rendered
    assert "# comment" in rendered


def test_setting_values_reads_only_testy_keys_from_the_file():
    """Разбор содержимого игнорирует комментарии и посторонние ключи"""

    content = "# TESTY_URL=ignored\nTESTY_URL=https://x.example\nOTHER=1\nTESTY_PROJECT_ID=\n"

    values = configure.setting_values(content)

    assert values == {"TESTY_URL": "https://x.example"}
    assert configure.is_configured(values) is False


def test_is_configured_accepts_either_auth_mode():
    """Минимум для работы: адрес, проект и либо токен, либо логин с паролем"""

    base = {"TESTY_URL": "https://x.example", "TESTY_PROJECT_ID": "13"}

    assert configure.is_configured({**base, "TESTY_API_TOKEN": "t"})
    assert configure.is_configured({**base, "TESTY_USERNAME": "u", "TESTY_PASSWORD": "p"})
    assert not configure.is_configured({**base, "TESTY_USERNAME": "u"})
    assert not configure.is_configured({"TESTY_URL": "https://x.example"})
