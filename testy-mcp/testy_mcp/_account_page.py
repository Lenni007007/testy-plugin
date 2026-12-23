"""One-use loopback forms. MCP receives the invitation, never the submitted credential."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from urllib.parse import parse_qs

from . import _accounts, _configure
from ._transport import TestyError
from ._ui import LOGO, REVEAL_SCRIPT, STYLE, icon, notice, secret_field

TTL = 600
MAX_BODY = 16 * 1024


@dataclass
class Invitation:
    key: str
    expires: float
    fields: dict[str, Any]
    make_active: bool
    current: str | None
    used: bool = False
    live_ok: bool | None = None


class AccountPages(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.pending: list[Invitation] = []
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.shutdown()
        self.server_close()
        self.thread.join()

    def invite(self, fields: dict[str, Any], make_active: bool, current: str | None) -> str:
        now = time.monotonic()
        entry = Invitation(secrets.token_urlsafe(32), now + TTL, fields, make_active, current)
        with self.lock:
            self.pending = [p for p in self.pending if p.expires > now][-63:]
            self.pending.append(entry)
        return f"http://{self.host}/s/{entry.key}"

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Never let the stdlib print a request traceback or an upstream response.
        return


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    @property
    def pages(self) -> AccountPages:
        return cast(AccountPages, self.server)

    def log_message(self, format: str, *args: Any) -> None:
        # BaseHTTPRequestHandler normally logs the request path, including the invitation.
        return

    def _reply(self, status: int, body: str = "", nonce: str = "") -> None:
        nonce = nonce or secrets.token_urlsafe(24)
        if not body:
            body = (f'<section class="panel result" role="alert"><span class="alert">{icon("warning", 32)}</span>'
                    '<h1>Ссылка недоступна</h1><p>Запросите новую ссылку в чате.</p></section>')
        page = f'''<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Новый аккаунт Testy</title>
<style nonce="{nonce}">{STYLE}</style><main>{body}</main></html>'''.encode()
        policy = ("default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; "
                  f"style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'")
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(page)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', policy)
        self.end_headers()
        self.wfile.write(page)

    def _lookup(self) -> Invitation | None:
        if self.headers.get('Host') != self.pages.host or not self.path.startswith('/s/'):
            self._reply(404)
            return None
        key = self.path[3:].encode()
        with self.pages.lock:
            entry = next((p for p in self.pages.pending if secrets.compare_digest(key, p.key.encode())), None)
        if entry is None or entry.used or time.monotonic() >= entry.expires:
            self._reply(410 if entry else 404)
            return None
        return entry

    def _form(self, entry: Invitation, values: dict[str, str], error: str = '') -> None:
        def value(key: str) -> str:
            return escape(values.get(key, ''))

        nonce = secrets.token_urlsafe(24)
        alias = entry.fields.get('alias')
        stand = entry.fields.get('stand')
        fixed_url = 'readonly' if stand else ''
        token = values.get('auth') == 'token'
        current = 'Сейчас: ' + escape(entry.current) if entry.current else 'Подключите проект для работы в чате'
        self._reply(200, f'''<header class="brand">{LOGO}<h1>Новый аккаунт Testy</h1></header>
<div><span class="pill">{current}</span></div>{notice(error, 'alert') if error else ''}
<form class="stack" method="post" autocomplete="off">
<section class="panel"><h2>{icon('link')}Подключение</h2>
<div class="grid"><label>Имя аккаунта<input name="alias" type="text" placeholder="main" required
 pattern="[A-Za-z0-9][A-Za-z0-9._\\-]*" title="Латиница, цифры, точка, дефис или подчёркивание"
 value="{escape(alias) if alias else value('alias')}" {'readonly' if alias else ''}></label>
<label>Номер проекта<input name="project_id" type="number" min="1" required placeholder="13" value="{value('project_id')}"></label></div>
<label>Адрес Testy<input name="url" type="url" placeholder="https://testy.example" required value="{value('url')}" {fixed_url}></label>
</section>
<section class="panel"><h2>{icon('key')}Вход</h2>
<div class="segments" role="radiogroup" aria-label="Способ входа"><label><input type="radio" name="auth" value="password" {'' if token else 'checked'}>Логин и пароль</label>
<label><input type="radio" name="auth" value="token" {'checked' if token else ''}>API-токен</label></div>
<div id="login" class="grid"><label>Логин<input name="username" type="text" placeholder="Логин" value="{value('username')}"></label>
{secret_field('password')}</div>
<div id="api">{secret_field('token')}</div>
<small>Пароль или токен сохраняется только в локальном файле <code>{escape(str(_accounts.registry_path()))}</code> (0600).</small>
</section>
<section class="panel"><h2>{icon('sliders')}Дополнительно</h2>
<label>Доступ<select name="access"><option value="write">Чтение и запись</option>
<option value="read" {'selected' if values.get('access') == 'read' else ''}>Только чтение</option></select></label>
<label class="check"><input type="checkbox" name="make_active" value="1" {'checked' if values.get('make_active') else ''}>Сделать аккаунтом по умолчанию</label>
<small>Первый аккаунт станет основным автоматически. Запись с тем же именем будет заменена.</small></section>
<button type="submit" class="primary">{icon('check')}Сохранить и проверить</button></form>
<script nonce="{nonce}">
{REVEAL_SCRIPT}
const form = document.forms[0];
function toggle() {{
  const token = form.elements.auth.value === 'token';
  for (const [id, hide] of [['login', token], ['api', !token]]) {{
    const group = document.getElementById(id);
    group.hidden = hide;
    for (const input of group.querySelectorAll('input')) {{
      input.disabled = hide;
      input.required = !hide;
    }}
  }}
}}
form.addEventListener('change', toggle);
toggle();
</script>''', nonce)

    def do_GET(self) -> None:
        if entry := self._lookup():
            self._form(entry, {**entry.fields, 'make_active': '1' if entry.make_active else ''})

    def do_POST(self) -> None:
        entry = self._lookup()
        if not entry:
            return
        if (self.headers.get('Origin') not in (None, 'null', 'http://' + self.pages.host)
                or self.headers.get('Sec-Fetch-Site') == 'cross-site'):
            return self._reply(403)
        if self.headers.get_content_type() != 'application/x-www-form-urlencoded' or self.headers.get('Transfer-Encoding'):
            return self._reply(415)
        try:
            length = int(self.headers.get('Content-Length', '-1'))
            if not 0 <= length <= MAX_BODY:
                return self._reply(413)
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self._reply(400)
            data = parse_qs(raw.decode(), max_num_fields=12, errors='strict', keep_blank_values=True)
            if any(len(v) != 1 for v in data.values()):
                raise ValueError
        except ValueError:
            return self._reply(400)
        fields = {k: v[0].strip() for k, v in data.items() if k in PUBLIC_FIELDS}
        try:
            item = _submission(fields, data, entry.fields.get('alias'))
        except ValueError as exc:
            return self._form(entry, fields, str(exc))
        try:
            with self.pages.lock:
                if entry.used or time.monotonic() >= entry.expires or entry not in self.pages.pending:
                    return self._reply(410)
                if stand := entry.fields.get('stand'):
                    if item['url'] != entry.fields['url']:
                        raise TestyError('validation_error', 'Адрес стенда изменён')
                    item.pop('url')
                    item['stand'] = stand
                _accounts.add_or_update_account(item, make_active=fields.get('make_active') in ('1', 'on', 'true'),
                                                activate_if_empty=True)
                entry.used = True
        except TestyError:
            return self._form(entry, fields, 'Не удалось сохранить аккаунт. Проверьте настройки и права на файл.')
        try:
            item = _accounts.resolved(item, _accounts.load_registry())
            live = _configure.live_check(_accounts.account_config(item))
        except (TestyError, ValueError, OSError):
            live = {'ok': False}
        entry.live_ok = bool(live['ok'])
        username = str(live.get('username') or '')
        if entry.live_ok:
            login = f' как {escape(username)}' if username and item[fields['auth']] not in username else ''
            message = f'вход выполнен{login}.'
        else:
            message = 'вход не удался. Запись сохранена. Для повторного ввода вызовите testy_account_add.'
        self._reply(200, f'''<section class="panel result" role="{'status' if entry.live_ok else 'alert'}">
<span class="{'mint' if entry.live_ok else 'alert'}">{icon('check' if entry.live_ok else 'warning', 32)}</span>
<h1>Готово: аккаунт {escape(item['alias'])} добавлен</h1><p>{message}</p>
<div class="row"><code class="pill">{escape(item['url'])}</code><span class="pill">Проект {item['project_id']}</span>
<span class="pill">{'Только чтение' if item['access'] == 'read' else 'Чтение и запись'}</span></div></section>''')


PUBLIC_FIELDS = {'alias', 'url', 'project_id', 'auth', 'username', 'access', 'make_active'}


def _submission(fields: dict[str, str], data: dict[str, list[str]], fixed: str | None) -> dict[str, Any]:
    alias = fields.get('alias')
    if not _accounts._valid_alias(alias) or (fixed and alias != fixed):
        raise ValueError('Проверьте имя аккаунта. Начните с латинской буквы или цифры, не используйте две точки подряд.')
    if not _accounts._url(fields.get('url')):
        raise ValueError('Укажите адрес HTTP или HTTPS без логина, пароля и параметров.')
    project = fields.get('project_id', '')
    if not _accounts.valid_project(project):
        raise ValueError('Укажите положительный целый номер проекта.')
    auth = fields.get('auth')
    access = fields.get('access') or 'write'
    if auth not in ('password', 'token') or access not in ('read', 'write'):
        raise ValueError('Выберите способ входа и доступ.')
    secret = data.get(auth, [''])[0]
    if not secret.strip() or not secret.isprintable():
        raise ValueError('Введите пароль или токен без управляющих символов.')
    item = {'alias': alias, 'url': fields['url'], 'project_id': int(project.lstrip('0')), 'access': access, auth: secret}
    if auth == 'password':
        if not fields.get('username'):
            raise ValueError('Для входа по паролю укажите логин.')
        item['username'] = fields['username']
    return item
