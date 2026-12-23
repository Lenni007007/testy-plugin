"""Local-only administration. Each invitation supersedes the preceding session."""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from . import _accounts as accounts, _admin_page as page, _configure, _opener, _transport
from ._transport import TestyError

IDLE = 900
ABSOLUTE = 3600
MAX_BODY = 32768


@dataclass
class Session:
    invitation: str
    started: float
    touched: float
    cookie: str = ''
    csrf: str = ''
    flash: str = ''

    def expired(self, now: float) -> bool:
        return now - self.started >= ABSOLUTE or now - self.touched >= IDLE


class Admin(ThreadingHTTPServer):
    def __init__(self, context: dict[str, Any], port: int = 0):
        super().__init__(('127.0.0.1', port), Handler)
        self.context = context
        self.host = f'127.0.0.1:{self.server_port}'
        self.session: Session | None = None
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True)
        self.thread.start()

    def invite(self) -> dict[str, Any]:
        now = time.monotonic()
        session = Session(secrets.token_urlsafe(32), now, now)
        with self.lock:
            self.session = session
        port = self.server_port
        url = f'http://{self.host}/admin/{session.invitation}'
        settings = accounts.load_registry().get('settings', {})
        opener = _transport.auxiliary_settings(settings).get('TESTY_BROWSER_OPENER')
        result = _opener.open_admin(url, port, session.invitation, opener)
        how = f'Откройте ссылку на машине MCP. Для удалённого хоста: ssh -L {port}:127.0.0.1:{port} <хост>. '
        how += 'Если вкладка не появилась, откройте ссылку вручную. Ссылка одноразовая. Сессия завершается после 15 минут простоя или через час. Пароли в чат не вводите.'
        return {'status': 'admin_url', 'browser_url': url, 'expires_in': IDLE,
                'accounts_file': str(accounts.registry_path()), 'how': how, **result}

    def close(self) -> None:
        self.shutdown()
        self.server_close()
        self.thread.join()

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Never log cookies, the invitation URL or submitted values.
        return


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    @property
    def admin(self) -> Admin:
        return cast(Admin, self.server)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _headers(self, status: int, payload: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header('Content-Type', content_type + '; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')

    def _reply_json(self, status: int, obj: dict[str, Any]) -> None:
        payload = json.dumps(obj).encode()
        self._headers(status, payload, 'application/json')
        self.send_header('Content-Security-Policy', "default-src 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def _reply(self, status: int, body: str = '', *, location: str = '', cookie: str = '', nonce: str = '') -> None:
        payload = body.encode()
        self._headers(status, payload, 'text/html')
        self.send_header('Content-Security-Policy', "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                         f"style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; form-action 'self'; connect-src 'self'; img-src data:")
        if cookie:
            self.send_header('Set-Cookie', f'tadmin={cookie}; HttpOnly; SameSite=Strict; Path=/admin')
        if location:
            self.send_header('Location', location)
        self.end_headers()
        self.wfile.write(payload)

    def _session(self) -> Session | None:
        if self.headers.get('Host') != self.admin.host:
            self._reply(404)
            return None
        path = urlsplit(self.path).path
        login = self.command == 'GET' and path.startswith('/admin/')
        site = self.headers.get('Sec-Fetch-Site')
        origin = self.headers.get('Origin')
        # With no-referrer Chromium posts a null Origin even for our own forms.
        local = origin in (None, 'http://' + self.admin.host) or (origin == 'null' and site == 'same-origin')
        if not local or (not login and site in ('cross-site', 'same-site')):
            self._reply(403)
            return None
        cookies = SimpleCookie(self.headers.get('Cookie', ''))
        supplied = path[7:] if login else (cookies['tadmin'].value if 'tadmin' in cookies else '')
        with self.admin.lock:
            session = self.admin.session
            if (not session or not supplied or (not login and path != '/admin') or not secrets.compare_digest(
                    supplied.encode(), (session.invitation if login else session.cookie).encode())):
                self._reply(404 if login else 403)
                return None
            now = time.monotonic()
            if session.expired(now):
                self._reply(401, 'Сессия истекла, вызовите testy_admin снова.')
                return None
            if login:
                session.invitation = ''
                session.cookie = secrets.token_urlsafe(32)
                session.csrf = secrets.token_urlsafe(32)
                self._reply(303, location='/admin', cookie=session.cookie)
                return None
            session.touched = now
            return session

    def _render(self, session: Session, error: str = '', fields: dict[str, str] | None = None) -> None:
        query = parse_qs(urlsplit(self.path).query)
        tab = query.get('tab', ['stands'])[0]
        if tab not in page.TABS:
            return self._reply(404)
        nonce = secrets.token_urlsafe(18)
        try:
            body = page.render(self.admin.context, session.csrf, nonce, tab, query.get('edit', [''])[0],
                               error or session.flash, fields or {}, bool(error), new=query.get('new') == ['1'])
        except (TestyError, OSError):
            return self._reply(400, 'Не удалось прочитать конфигурацию. Проверьте файл настроек.')
        session.flash = ''
        self._reply(200, body, nonce=nonce)

    def do_GET(self) -> None:
        if session := self._session():
            self._render(session)

    def _reveal_secret(self, alias: str, field: str) -> None:
        if field not in ('password', 'token'):
            return self._reply_json(400, {'ok': False, 'error': 'invalid_field'})
        try:
            rows = accounts.load_registry()['accounts']
        except (TestyError, OSError):
            return self._reply_json(500, {'ok': False, 'error': 'registry_unavailable'})
        secret = next((row.get(field) for row in rows if row['alias'] == alias), None)
        if not secret:
            return self._reply_json(404, {'ok': False, 'error': 'not_found'})
        self._reply_json(200, {'ok': True, 'secret': secret, 'field': field, 'alias': alias})

    def do_POST(self) -> None:
        session = self._session()
        if not session:
            return
        if self.headers.get_content_type() != 'application/x-www-form-urlencoded' or self.headers.get('Transfer-Encoding'):
            return self._reply(415)
        try:
            size = int(self.headers.get('Content-Length', '-1'))
            if not 0 <= size <= MAX_BODY:
                return self._reply(413)
            raw = self.rfile.read(size)
            data = parse_qs(raw.decode(), keep_blank_values=True, max_num_fields=24, errors='strict')
            if len(raw) != size or any(len(v) != 1 for v in data.values()):
                return self._reply(400)
        except ValueError:
            return self._reply(400)
        fields = {k: v[0].strip() for k, v in data.items() if k not in ('password', 'token')}
        if not secrets.compare_digest(fields.pop('csrf', '').encode(), session.csrf.encode()):
            return self._reply(403)
        tab = parse_qs(urlsplit(self.path).query).get('tab', ['stands'])[0]
        if tab not in page.TABS:
            return self._reply(404)
        try:
            with self.admin.lock:
                if self.admin.session is not session or session.expired(time.monotonic()):
                    return self._reply(401, 'Сессия истекла, вызовите testy_admin снова.')
                if fields.get('action') == 'reveal_secret':
                    return self._reveal_secret(fields.get('alias', ''), fields.get('field', ''))
                session.flash = _apply(fields, data)
        except TestyError as exc:
            return self._render(session, str(exc) if exc.code == 'validation_error' else 'Проверьте поля и права на файл.', fields)
        except (ValueError, KeyError, OSError):
            return self._render(session, 'Проверьте обязательные поля и формат значений.', fields)
        self._reply(303, location='/admin?tab=' + tab)


def _save_account(fields: dict[str, str], data: dict[str, list[str]]) -> None:
    with accounts.edit_registry() as registry:
        alias = fields['alias']
        old = next((a for a in registry['accounts'] if a['alias'] == alias), None)
        if (fields.get('original') or None) != (old['alias'] if old else None):
            raise TestyError('validation_error', 'Имя занято или запись изменилась. Обновите страницу.')
        if not accounts._valid_alias(alias) or not accounts.valid_project(fields['project_id']):
            raise TestyError('validation_error', 'Проверьте имя и номер проекта.')
        item: dict[str, Any] = {'alias': alias, 'project_id': int(fields['project_id']), 'access': fields['access']}
        if fields.get('stand'):
            item['stand'] = fields['stand']
        else:
            item['url'] = fields['url']
        auth = fields['auth']
        if auth not in ('token', 'password'):
            raise ValueError
        if auth == 'password':
            item['username'] = fields['username']
        secret = data.get(auth, [''])[0]
        if not secret and old:
            previous = accounts.resolved(old, registry)
            target = accounts.resolved(item, registry)
            if all(previous.get(k) == target.get(k) for k in ('url', 'username')):
                secret = old.get(auth, '')
        if not secret.strip():
            raise TestyError('validation_error', 'Введите пароль или токен для выбранного адреса и логина.')
        item[auth] = secret
        accounts.put_account(registry, item, make_active='make_active' in fields, activate_if_empty=True)


def _apply(f: dict[str, str], data: dict[str, list[str]]) -> str:
    action = f['action']
    if action.startswith('delete_') and f.get('confirm') != 'yes':
        raise TestyError('validation_error', 'Подтвердите удаление.')
    if action == 'stand':
        if f.get('original') and f['original'] != f['name']:
            raise ValueError
        accounts.add_or_update_stand(f['name'], f['url'], create_only=not f.get('original'))
        return 'Стенд сохранён.'
    if action == 'delete_stand':
        accounts.remove_stand(f['name'])
        return 'Стенд удалён.'
    if action == 'account':
        _save_account(f, data)
        return 'Аккаунт сохранён.'
    if action == 'delete_account':
        accounts.remove_account(f['alias'], f['alias'])
        return 'Аккаунт удалён.'
    if action == 'activate':
        accounts.set_active(f['alias'])
        return 'Основной аккаунт изменён.'
    if action == 'settings':
        _, sources = _transport.setting_layers(accounts.load_registry().get('settings', {}))
        partial: dict[str, Any] = {k: f[k] for k in _transport.SETTING_KEYS if k in f and sources.get(k) != 'env'}
        if sources.get('verify_ssl') != 'env':
            partial['verify_ssl'] = 'verify_ssl' in f
        if 'api_timeout' in partial:
            partial['api_timeout'] = float(partial['api_timeout'])
        if 'page_size' in partial:
            partial['page_size'] = int(partial['page_size'])
        accounts.update_settings(partial)
        return 'Настройки сохранены. Перезапустите сеанс MCP.'
    if action == 'import':
        accounts.import_legacy()
        return 'Настройки plugin.env импортированы.'
    if action == 'check':
        result = _configure.live_check(_transport.TestyConfig.from_env())
        return 'Вход выполнен.' if result['ok'] else 'Вход не удался. Проверьте адрес и учётные данные.'
    raise ValueError
