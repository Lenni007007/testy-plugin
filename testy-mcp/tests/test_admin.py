import re
import shutil
import stat
import subprocess
import time
from html import escape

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


def test_sessions_and_csrf(admin, monkeypatch):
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
                assert f'href="/admin?tab={tab}&amp;new=1"' in page.text
                assert 'id="editor" class="panel collapsed"' in page.text
                assert ':target' not in page.text and '#editor"' not in page.text
            elif tab == 'settings':
                assert 'id="editor" class="panel"' in page.text
        data = {'action': 'stand', 'name': 'prod', 'url': 'https://testy.example'}
        assert client.post(url, data=data, timeout=3).status_code == 403
        data['csrf'] = csrf
        assert client.post(url, data=data, headers={'Origin': 'https://other.example'}, timeout=3).status_code == 403
        assert client.post(url, data=data, headers={'Origin': 'null'}, timeout=3).status_code == 403
        response = client.post(url, data=data, headers={'Origin': 'null', 'Sec-Fetch-Site': 'same-origin'}, timeout=3)
        assert 'Стенд сохранён' in response.text
        assert client.post(url, data={'body': 'x' * 32768}, timeout=3).status_code == 413
        assert client.get(url, headers={'Host': 'other.example'}, timeout=3).status_code == 404
        monotonic = time.monotonic
        with monkeypatch.context() as clock:
            clock.setattr(time, 'monotonic', lambda: monotonic() + 10**7)
            assert client.get(url, timeout=3).status_code == 200
            admin.invite()
            assert client.get(url, timeout=3).status_code == 403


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
        html = client.get(url + '?tab=accounts&new=1', timeout=3).text
        assert 'id="editor" class="panel"' in html and 'name="alias" value=""' in html
        assert 'placeholder="••••••••"' not in html
        assert html.count('class="icon-btn reveal" hidden disabled') == 2 and 'data-saved=' not in html
        html = post('accounts&new=1', 'account', **fields, password='')
        assert 'role="alert"' in html and 'id="editor" class="panel"' in html
        assert 'name="username" value="alice"' in html
        html = post('accounts&new=1', 'account', **fields, password='private-value')
        assert 'Аккаунт сохранён' in html and 'id="editor" class="panel collapsed"' in html
        for tab in ('stands', 'stands&edit=prod', 'accounts', 'accounts&edit=qa', 'settings', 'diagnostics'):
            html = client.get(url + '?tab=' + tab, timeout=3).text
            assert 'private-value' not in html and 'name="dev_url"' not in html and 'DEV URL' not in html
            assert '>Запись<' in html
            if tab.startswith(('stands', 'accounts')):
                for title in ('Изменить', 'Удалить'):
                    assert re.search(fr'aria-label="{title}"[^>]*><svg class="icon" aria-hidden="true"', html)
                assert 'aria-haspopup="dialog"' in html and 'name="confirm" value="yes"' in html
                assert 'Добавить стенд' in html or 'Добавить аккаунт' in html
                base = tab.split('&')[0]
                name = 'prod' if base == 'stands' else 'qa'
                assert f'href="/admin?tab={base}&amp;edit={name}"' in html
                assert f'href="/admin?tab={base}">Отмена</a>' in html
            if tab == 'accounts&edit=qa':
                assert 'placeholder="••••••••" aria-describedby="password-hint"' in html
                assert 'Сохранённый пароль скрыт' in html and 'Сохранённый токен' not in html
                assert 'class="icon-btn reveal" hidden data-saved="1" data-alias="qa" aria-label="Показать пароль"' in html
            if tab.startswith('accounts'):
                for name, noun in [('password', 'пароль'), ('token', 'токен')]:
                    assert f'type="password" name="{name}"' in html
                    assert f'aria-label="Показать {noun}"' in html
        fields.update(original='qa', access='read')
        html = post('accounts&edit=qa', 'account', **{**fields, 'project_id': '0'}, password='private-value2')
        assert 'role="alert"' in html and 'id="editor" class="panel"' in html and 'Сохранённый пароль скрыт' in html
        assert 'id="editor" class="panel collapsed"' in post('accounts&edit=qa', 'account', **fields, password='')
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
        assert 'placeholder="••••••••" aria-describedby="token-hint"' in html and 'Сохранённый токен скрыт' in html
        assert 'class="icon-btn reveal" hidden data-saved="1" data-alias="other" aria-label="Показать токен"' in html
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


@pytest.fixture
def saved_accounts(admin):
    for alias, auth in [('qa', dict(username='alice', password='private-value')), ('api', dict(token='private-token'))]:
        _accounts.add_or_update_account(dict(alias=alias, url='https://testy.example', project_id=13, **auth),
                                        make_active=alias == 'qa', activate_if_empty=True)
    return admin


def test_reveal_secret(saved_accounts):
    with requests.Session() as client:
        url, csrf = login(saved_accounts, client)
        url += '?tab=accounts'
        before = _accounts.registry_path().read_bytes()
        data = dict(action='reveal_secret', alias='qa', field='password')
        assert client.post(url, data=data, timeout=3).status_code == 403
        data['csrf'] = csrf
        for cookies in ({}, {'tadmin': 'wrong'}):
            assert requests.post(url, data=data, cookies=cookies, timeout=3).status_code == 403
        for headers, status in [({'Origin': 'https://other.example'}, 403), ({'Sec-Fetch-Site': 'same-site'}, 403),
                                ({'Host': 'other.example'}, 404)]:
            assert client.post(url, data=data, headers=headers, timeout=3).status_code == status
        for alias, field, secret in [('qa', 'password', 'private-value'), ('api', 'token', 'private-token')]:
            response = client.post(url, data=dict(data, alias=alias, field=field), timeout=3, allow_redirects=False)
            assert response.status_code == 200
            assert response.json() == dict(ok=True, alias=alias, field=field, secret=secret)
            assert response.headers['Content-Type'] == 'application/json; charset=utf-8'
            assert response.headers['Cache-Control'] == 'no-store'
            assert response.headers['Referrer-Policy'] == 'no-referrer'
            assert response.headers['X-Content-Type-Options'] == 'nosniff'
            assert response.headers['Content-Security-Policy'] == "default-src 'none'"
        for alias, field, status in [('missing', 'password', 404), ('qa', 'token', 404),
                                     ('qa', '', 400), ('qa', 'username', 400)]:
            response = client.post(url, data=dict(data, alias=alias, field=field), timeout=3)
            assert response.status_code == status
            assert response.json() == dict(ok=False, error='not_found' if status == 404 else 'invalid_field')
        assert _accounts.registry_path().read_bytes() == before
        saved_accounts.invite()
        assert client.post(url, data=data, timeout=3).status_code == 403


def test_reveal_saved_password_in_browser(saved_accounts, tmp_path, monkeypatch):
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    if not chrome:
        pytest.skip('Chrome or Chromium is required for browser checks')
    probe = '''
    if (!location.search) {
      location.replace('/admin?tab=accounts&edit=qa');
    } else {
      const password = document.querySelector('#password');
      const eye = password.nextElementSibling;
      const ready = !eye.hidden && !eye.disabled && !password.value;
      const observer = new MutationObserver(() => {
        if (eye.disabled) return;
        observer.disconnect();
        const shown = password.value === 'private-value' && password.type === 'text' && eye.ariaPressed === 'true';
        eye.click();
        const hidden = password.type === 'password' && password.value === 'private-value';
        const user = password.form.elements.username;
        user.value = 'bob';
        user.dispatchEvent(new Event('input'));
        if (ready && shown && hidden && !password.value && eye.ariaPressed === 'false') document.title = 'passed';
      });
      observer.observe(eye, {attributes:true, attributeFilter:['disabled']});
      eye.click();
    }
    '''
    monkeypatch.setattr(_admin.page, 'SCRIPT', _admin.page.SCRIPT + probe)
    result = subprocess.run(
        [chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking',
         f'--user-data-dir={tmp_path / "profile"}', '--virtual-time-budget=3000', '--dump-dom',
         saved_accounts.invite()['browser_url']], capture_output=True, text=True, timeout=20, check=True,
    )
    assert '<title>passed</title>' in result.stdout


@pytest.mark.parametrize('width', [1160, 390])
def test_account_actions_do_not_overlap(admin, tmp_path, width):
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    if not chrome:
        pytest.skip('Chrome or Chromium is required for layout checks')
    for alias in ('main', 'other'):
        _accounts.add_or_update_account(
            dict(alias=alias, url='https://testy.example', project_id=13, token='demo', access='write'),
            make_active=alias == 'main', activate_if_empty=True,
        )
    with requests.Session() as client:
        url, _ = login(admin, client)
        pages = [client.get(url + '?tab=accounts' + suffix, timeout=3).text
                 for suffix in ('', '&new=1', '&edit=main')]
    # Measure the actual row after the page script has replaced the no-JS fallback.
    probe = '''<script>
    window.onload = () => {
    const [list, add, edit] = Array.from(frames, frame => frame.document);
    const star = list.querySelector('[aria-label="Сделать основным"]');
    const row = star.closest('.actions');
    const [a, b, c] = [star, row.querySelector('a'), row.querySelector('[aria-haspopup]')]
        .map(button => button.getBoundingClientRect());
    const visible = doc => !!doc.querySelector('#editor').offsetParent;
    const input = add.querySelector('#password');
    const eye = input.closest('.field').querySelector('.reveal');
    const empty = eye.disabled && !eye.hidden && !input.value;
    input.value = 'demo';
    input.dispatchEvent(new Event('input'));
    eye.click();
    const shown = !eye.disabled && input.type === 'text';
    eye.click();
    const masked = input.type === 'password';
    input.value = '';
    input.dispatchEvent(new Event('input'));
    document.title = JSON.stringify([frames[0].innerWidth, a.width, b.width, c.width, b.left-a.right, c.left-b.right,
        ...[!visible(list), visible(add), visible(edit), empty, shown, masked, eye.disabled].map(Number)]);
    };
    </script>'''
    page = tmp_path / 'accounts.html'
    # Chrome enforces a 500px minimum top-level window, but not for frames.
    frames = ''.join(f'<iframe width="{width}" height="1600" srcdoc="{escape(html)}"></iframe>' for html in pages)
    page.write_text(f'<!doctype html>{frames}{probe}', encoding='utf-8')
    result = subprocess.run(
        [chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking',
         f'--user-data-dir={tmp_path / "profile"}', '--dump-dom', page.as_uri()],
        capture_output=True, text=True, timeout=20, check=True,
    )
    sizes = re.search(r'<title>\[([\d.,-]+)\]</title>', result.stdout)
    assert sizes is not None
    viewport, *dimensions = map(float, sizes[1].split(','))
    assert viewport == width
    assert all(value > 0 for value in dimensions), dimensions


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
