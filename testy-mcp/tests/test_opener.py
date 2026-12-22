import sys

from testy_mcp import _opener


def test_template_opener_runs_with_url_port_and_token(tmp_path, monkeypatch):
    output = tmp_path / 'opened'
    template = f'{sys.executable} -c "from pathlib import Path; Path({str(output)!r}).write_text(\'{{url}}:{{port}}:{{token}}\')"'
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    result = _opener.open_admin('http://127.0.0.1:123/admin/a-token', 123, 'a-token', template)
    assert result == {'opened': True, 'opened_via': 'opener'}
    assert output.read_text() == 'http://127.0.0.1:123/admin/a-token:123:a-token'


def test_desktop_not_opened_on_server_x11(monkeypatch):
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    monkeypatch.setenv('DISPLAY', ':99')
    monkeypatch.delenv('TESTY_ADMIN_OPEN_DESKTOP', raising=False)
    monkeypatch.setattr(_opener.shutil, 'which', lambda _: '/bin/false')
    result = _opener.open_admin('http://127.0.0.1:1/admin/x', 1, 'x', None)
    assert result == {'opened': False, 'opened_via': None}


def test_opener_failure_does_not_leak_url(monkeypatch):
    result = _opener.open_admin('http://127.0.0.1:1/admin/secret-token', 1, 'secret-token', 'exit 9')
    assert not result['opened']
    assert 'secret-token' not in str(result) and 'http' not in str(result)
