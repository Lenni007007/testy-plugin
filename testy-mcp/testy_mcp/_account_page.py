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

TTL = 600
MAX_BODY = 8192


@dataclass
class Invitation:
    key: str
    expires: float
    fields: dict[str, Any]
    make_active: bool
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

    def invite(self, fields: dict[str, Any], make_active: bool) -> str:
        now = time.monotonic()
        entry = Invitation(secrets.token_urlsafe(32), now + TTL, fields, make_active)
        with self.lock:
            self.pending = [p for p in self.pending if p.expires > now and p.fields['alias'] != fields['alias']][-63:]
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

    def _reply(self, status: int, body: str = "") -> None:
        page = f'''<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Аккаунт Testy</title>
<style>body{{margin:10vh auto;padding:0 1.25rem;max-width:29rem;font:17px/1.5 system-ui;color:#172e37;
overflow-wrap:anywhere}}h1{{line-height:1.2;font-size:1.75rem}}form{{margin-top:2rem}}
input,button{{font:inherit;border:1px solid #58737b;border-radius:6px;padding:.65rem .85rem}}
input{{display:block;width:100%;box-sizing:border-box;margin:.35rem 0 1rem}}
button{{background:#006354;color:white;cursor:pointer}}button:hover{{background:#00483e}}
:focus-visible{{outline:3px solid #1675bb;outline-offset:3px}}[role=alert]{{color:#a12213}}</style>
<main><strong>Testy</strong>{body or '<p>Ссылка недоступна.</p>'}</main></html>'''.encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(page)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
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

    def _form(self, entry: Invitation, error: str = '') -> None:
        item = entry.fields
        label = 'Пароль' if 'username' in item else 'API-токен'
        login = escape(item.get('username', 'по токену'))
        destination = escape(item.get('dev_url', item['url']))
        notice = f'<p role="alert">{error}</p>' if error else ''
        self._reply(400 if error else 200, f'''<h1>Аккаунт {escape(item['alias'])}</h1>
<p>Проект {item['project_id']} · {login} · {item.get('access', 'write')}</p>
<p>Проверьте адрес перед вводом. Для проверки входа секрет будет отправлен на <strong>{destination}</strong>.</p>
<p>Запись с тем же именем будет заменена на этом компьютере.</p>{notice}
<form method="post"><label>{label}<input type="password" name="secret" autocomplete="off" required></label>
<button>Сохранить</button></form>''')

    def do_GET(self) -> None:
        if entry := self._lookup():
            self._form(entry)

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
            values = parse_qs(raw.decode(), max_num_fields=1, errors='strict')
            secret = values['secret'][0]
            if not secret.strip() or not secret.isprintable():
                raise ValueError
        except (ValueError, KeyError):
            return self._form(entry, 'Введите пароль или токен без управляющих символов.')
        field = 'password' if 'username' in entry.fields else 'token'
        item = {**entry.fields, field: secret}
        try:
            with self.pages.lock:
                if entry.used or time.monotonic() >= entry.expires or entry not in self.pages.pending:
                    return self._reply(410)
                _accounts.add_or_update_account(item, make_active=entry.make_active, activate_if_empty=True)
                entry.used = True
        except TestyError:
            return self._form(entry, 'Не удалось сохранить аккаунт. Проверьте настройки и права на файл.')
        try:
            live = _configure.live_check(_accounts.account_config(item))
        except (TestyError, ValueError, OSError):
            live = {'ok': False}
        entry.live_ok = bool(live['ok'])
        username = str(live.get('username') or '')
        if entry.live_ok:
            login = f' как {escape(username)}' if username and secret not in username else ''
            message = f'вход выполнен{login}.'
        else:
            message = 'вход не удался. Проверьте адрес и запросите новую ссылку для повторного ввода.'
        self._reply(200, f"<h1>Готово</h1><p>Аккаунт {escape(item['alias'])} добавлен, {message}</p>")
