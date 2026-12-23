import re
import stat

import pytest
import requests

from testy_mcp import _accounts, _admin, _configure, _transport, server


@pytest.fixture
def admin(tmp_path, monkeypatch):
    monkeypatch.setenv('TESTY_ACCOUNTS_FILE', str(tmp_path / 'accounts.json'))
    monkeypatch.setenv('TESTY_ENV_FILE', str(tmp_path / 'plugin.env'))
    monkeypatch.delenv('TESTY_ACCOUNT', raising=False)
    # The legacy config reader can add previously absent names to os.environ.
    for key in _transport.ENV_SETTING_NAMES:
        monkeypatch.setenv(key, '')
        monkeypatch.delenv(key)
    instance = _admin.Admin({'access': 'write', 'debug_dev': False, 'profile': 'core', 'tool_count': 67, 'version': 'demo'})
    try:
        yield instance
    finally:
        instance.close()


def login(admin, client):
    link = admin.invite()['browser_url']
    response = client.get(link, timeout=3)
    assert response.status_code == 200 and response.url.endswith('/admin')
    assert requests.get(link, timeout=3).status_code == 404
    cookie = response.history[0].headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'SameSite=Strict' in cookie and 'Path=/admin' in cookie
    return response.url, re.search('name="csrf" value="([^"]+)"', response.text)[1]


def test_sessions_and_csrf(admin):
    with requests.Session() as client:
        url, csrf = login(admin, client)
        assert requests.get(url, timeout=3).status_code == 403
        for tab in ('stands', 'accounts', 'settings', 'diagnostics'):
            page = client.get(url + '?tab=' + tab, timeout=3)
            assert 'color-scheme: dark' in page.text and page.headers['Cache-Control'] == 'no-store'
            nonce = re.search('<style nonce="([^"]+)"', page.text)[1]
            assert f"script-src 'nonce-{nonce}'" in page.headers['Content-Security-Policy']
            policy = page.headers['Content-Security-Policy']
            assert "default-src 'none'" in policy and f"style-src 'nonce-{nonce}'" in policy
            assert 'unsafe-inline' not in policy
            assert not re.search(r'<link\b|<script[^>]*\bsrc=|@import|[\U0001f300-\U0001faff\u2600-\u27bf]', page.text)
            assert f'href="/admin?tab={tab}" aria-current="page"' in page.text
            assert '<svg class="icon" aria-hidden="true"' in page.text
            if tab in ('stands', 'accounts'):
                assert ('Добавить стенд' if tab == 'stands' else 'Добавить аккаунт') in page.text
                assert 'пока нет' in page.text
        data = {'action': 'stand', 'name': 'prod', 'url': 'https://testy.example'}
        assert client.post(url, data=data, timeout=3).status_code == 403
        data['csrf'] = csrf
        assert client.post(url, data=data, headers={'Origin': 'https://other.example'}, timeout=3).status_code == 403
        assert client.post(url, data=data, headers={'Origin': 'null'}, timeout=3).status_code == 403
        response = client.post(url, data=data, headers={'Origin': 'null', 'Sec-Fetch-Site': 'same-origin'}, timeout=3)
        assert 'Стенд сохранён' in response.text
        assert client.post(url, data={'body': 'x' * 32768}, timeout=3).status_code == 413
        assert client.get(url, headers={'Host': 'other.example'}, timeout=3).status_code == 404
        admin.session.touched -= 901
        assert client.get(url, timeout=3).status_code == 401
        login(admin, client)
        admin.session.started -= 3601
        assert client.get(url, timeout=3).status_code == 401


def test_admin_changes(admin, monkeypatch):
    with requests.Session() as client:
        url, csrf = login(admin, client)

        def post(tab, action, **fields):
            response = client.post(url + '?tab=' + tab, data={'csrf': csrf, 'action': action, **fields}, timeout=4)
            assert response.status_code == 200 and 'private-value' not in response.text
            if response.history:
                assert response.history[0].status_code == 303
            return response.text

        assert 'Стенд сохранён' in post('stands', 'stand', name='prod', url='https://testy.example')
        assert stat.S_IMODE(_accounts.registry_path().stat().st_mode) == 0o600
        fields = dict(alias='qa', username='alice', auth='password', stand='prod', project_id='13', access='write')
        assert 'Аккаунт сохранён' in post('accounts', 'account', **fields, password='private-value')
        for tab in ('stands', 'stands&edit=prod', 'accounts', 'accounts&edit=qa', 'settings', 'diagnostics'):
            html = client.get(url + '?tab=' + tab, timeout=3).text
            assert 'private-value' not in html and 'name="dev_url"' not in html and 'DEV URL' not in html
            assert '>Запись<' in html
            if tab.startswith(('stands', 'accounts')):
                for title in ('Изменить', 'Удалить'):
                    assert re.search(fr'aria-label="{title}"[^>]*><svg class="icon" aria-hidden="true"', html)
                assert 'aria-haspopup="dialog"' in html and 'name="confirm" value="yes"' in html
                assert 'Добавить стенд' in html or 'Добавить аккаунт' in html
            if tab.startswith('accounts'):
                for name, noun in [('password', 'пароль'), ('token', 'токен')]:
                    assert f'type="password" name="{name}"' in html
                    assert f'aria-label="Показать {noun}"' in html
        fields.update(original='qa', access='read')
        post('accounts', 'account', **fields, password='')
        saved = _accounts.load_registry()['accounts'][0]
        assert saved['password'] == 'private-value' and saved['access'] == 'read'
        post('accounts', 'account', **fields, password='private-value2')
        assert _accounts.load_registry()['accounts'][0]['password'] == 'private-value2'
        before = _accounts.registry_path().read_bytes()
        assert 'используют: qa' in post('stands', 'delete_stand', name='prod', confirm='yes')
        assert before == _accounts.registry_path().read_bytes()
        post('accounts', 'account', alias='other', auth='token', url='https://other.example', access='write',
             project_id='123', token='private-value', make_active='yes')
        assert _accounts.load_registry()['active'] == 'other'
        html = client.get(url + '?tab=accounts&edit=other', timeout=3).text
        assert 'private-value' not in html and '>Основной<' in html and 'aria-label="Сделать основным"' in html
        assert '>Только чтение<' in html and '>Запись<' in html
        before = _accounts.registry_path().read_bytes()
        for tab, action, target in [('stands', 'delete_stand', {'name': 'prod'}),
                                    ('accounts', 'delete_account', {'alias': 'other'})]:
            for confirmation in ({}, {'confirm': 'no'}):
                html = post(tab, action, **target, **confirmation)
                assert 'role="alert"' in html and 'Подтвердите удаление.' in html
                assert before == _accounts.registry_path().read_bytes()
        post('accounts', 'activate', alias='qa')
        assert _accounts.load_registry()['active'] == 'qa'
        post('settings', 'settings', api_timeout='32', verify_ssl='yes', access='read', page_size='12', auth_scheme='Token')
        assert _transport.auxiliary_settings()['TESTY_PAGE_SIZE'] == '12'
        assert _transport.TestyConfig.from_env().timeout == 32
        monkeypatch.setenv('TESTY_PAGE_SIZE', '7')
        assert '>окружение<' in post('settings', 'settings', page_size='20')
        assert _accounts.load_registry()['settings']['page_size'] == 12
        for ok in (True, False):
            monkeypatch.setattr(_configure, 'live_check', lambda config: {'ok': ok, 'message': 'private-value'})
            assert ('Вход выполнен' if ok else 'Вход не удался') in post('diagnostics', 'check')
        post('accounts', 'delete_account', alias='qa', confirm='yes')
        assert _accounts.load_registry()['active'] is None
        post('stands', 'delete_stand', name='prod', confirm='yes')
        assert not _accounts.list_stands()
        _accounts.registry_path().with_name('plugin.env').write_text(
            'TESTY_URL=https://testy.example\nTESTY_PROJECT_ID=3\nTESTY_API_TOKEN=private-value\n')
        assert 'импортированы' in post('diagnostics', 'import')
        assert _accounts.load_registry()['active'] == 'main'


def test_named_stand_cli_and_page(admin, monkeypatch):
    from testy_mcp._service import TestyService as Service

    _accounts.add_or_update_stand('prod', 'https://testy.example')
    monkeypatch.setattr(server, 'PROCESS_SECRETS', {'TESTY_API_TOKEN': 'private-value'})
    with pytest.raises(SystemExit) as exit_code:
        server.main_sync(['account', 'add', 'first', '--stand', 'prod', '--project-id', '13', '--no-input'])
    assert exit_code.value.code == 0
    service = Service()
    try:
        result = service.account_add({'stand': 'prod'})
        url = result['browser_url']
        assert 'https://testy.example' in requests.get(url, timeout=3).text
        monkeypatch.setattr(_configure, 'live_check', lambda config: {'ok': True})
        data = {'alias': 'second', 'url': 'https://testy.example', 'auth': 'token', 'token': 'private-value', 'project_id': '4'}
        assert 'Готово' in requests.post(url, data=data, timeout=3).text
        first, second = _accounts.load_registry()['accounts']
        assert first['stand'] == second['stand'] == 'prod' and 'url' not in second
    finally:
        service.close()
