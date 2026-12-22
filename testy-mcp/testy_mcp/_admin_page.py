"""Server-rendered administration. Only explicitly selected public fields enter HTML."""

from __future__ import annotations

from html import escape
from os import getenv
from typing import Any
from urllib.parse import quote

from . import _accounts as accounts, _transport as transport
from ._account_page import STYLE

TABS = {'stands': 'Стенды', 'accounts': 'Аккаунты', 'settings': 'Настройки', 'diagnostics': 'Диагностика'}
EXTRA = '''
main{max-width:64rem}header,nav,.actions{display:flex;align-items:center;gap:1rem;flex-wrap:wrap}
header{justify-content:space-between}header small{max-width:100%}nav{margin:1.75rem 0;border-bottom:1px solid #35404b}
a{color:var(--mint);text-underline-offset:.25rem}nav a{text-decoration:none;padding:.6rem 0;color:var(--muted)}
nav a[aria-current]{color:var(--mint);box-shadow:inset 0 -3px var(--mint)}
h2{font-size:1.25rem;margin:0 0 1rem}.panel{background:#171d24;border:1px solid #35404b;border-radius:.85rem;padding:1.2rem;margin:1.5rem 0}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}.grid>label{min-width:0}
.scroll{overflow:auto}table{border-collapse:collapse;text-align:left;width:100%;font-size:.92rem}
th,td{padding:.75rem .6rem;border-bottom:1px solid #35404b;min-width:6rem}th,dt{color:var(--muted);font-weight:500}
button{width:auto;padding:.6rem 1rem;margin:1rem 0 0}.actions button,.actions a{font-size:.88rem;margin:0;padding:.4rem 0;min-height:auto;white-space:nowrap}
.actions button{background:transparent;color:var(--mint)}button.danger{color:#ffada5}.actions{gap:.7rem;flex-wrap:nowrap}
.actions form{display:flex;gap:.45rem;align-items:center}.actions label{white-space:nowrap}summary{cursor:pointer;color:#ffada5}
[role=status]{color:var(--mint)}dl{display:grid;grid-template-columns:minmax(8rem,1fr) 2fr;gap:.8rem}dd{margin:0}
input:disabled,select:disabled{opacity:.75}.check{padding-top:.6rem}code{color:#b4d7f0}
@media(max-width:44rem){.grid,dl{grid-template-columns:1fr}nav{gap:.75rem;font-size:.88rem}.panel{padding:.9rem}dt{font-size:.85rem}}
'''


def e(value: Any) -> str:
    return escape(str(value if value is not None else ''))


def _input(name: str, title: str, value: object = '', kind: str = 'text', attrs: str = '') -> str:
    return f'<label>{title}<input type="{kind}" name="{name}" value="{e(value)}" {attrs}></label>'


def _select(name, title, options, selected, attrs=''):
    items = ''.join(f'<option value="{e(k)}" {"selected" if k == selected else ""}>{e(v)}</option>' for k, v in options.items())
    return f'<label>{title}<select name="{name}" {attrs}>{items}</select></label>'


def _check(name, title, checked, attrs=''):
    return f'<label class="check"><input type="checkbox" name="{name}" value="yes" {"checked" if checked else ""} {attrs}>{title}</label>'


def _info(values):
    return '<dl>' + ''.join(f'<dt>{e(k)}</dt><dd>{e(v) or "—"}</dd>' for k, v in values.items()) + '</dl>'


def render(context: dict[str, Any], csrf: str, nonce: str, tab: str, edit: str, message: str,
           submitted: dict[str, str], error: bool) -> str:
    registry = accounts.load_registry()
    stands = registry.get('stands', {})
    rows = registry['accounts']
    active = accounts.selected(registry)
    current = accounts.lookup(registry, active) if active else {}
    config = accounts.account_config(current, registry=registry) if current else transport.TestyConfig.from_env()
    status = (f'Аккаунт: {active} · {current.get("stand", config.base_url)} · проект {config.project_id}'
              if active else 'Источник: plugin.env') + f' · доступ: {context["access"]}'
    tabs = ''.join(f'<a href="/admin?tab={key}" {"aria-current=page" if tab == key else ""}>{label}</a>'
                   for key, label in TABS.items())
    body = f'<header><h1>Testy MCP — админка</h1><small>{e(status)}</small></header><nav>{tabs}</nav>'
    if message:
        body += f'<p role="{"alert" if error else "status"}">{e(message)}</p>'

    def form(action, content, button, *, danger=False):
        return (f'<form method="post" autocomplete="off"><input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="action" value="{action}">{content}'
                f'<button class="{"danger" if danger else ""}">{button}</button></form>')

    def actions(key, name, extra=''):
        delete = form('delete_' + ('stand' if key == 'name' else 'account'),
                      f'<input type="hidden" name="{key}" value="{e(name)}">' + _check('confirm', 'Подтверждаю', False, 'required'),
                      'Удалить', danger=True)
        return (f'<td><div class="actions">{extra}<a href="/admin?tab={tab}&amp;edit={quote(name)}">Изменить</a>'
                f'<details><summary>Удалить</summary>{delete}</details></div></td>')

    def table(headers, records):
        heading = ''.join(f'<th>{title}</th>' for title in headers + ['Действия'])
        return f'<div class="scroll"><table><thead><tr>{heading}</tr></thead><tbody>{records}</tbody></table></div>' if records else '<p>Записей пока нет.</p>'

    def editor(action, title, controls):
        hidden = f'<input type="hidden" name="original" value="{e(edit)}">'
        return '<section class="panel"><h2>' + title + '</h2>' + form(action, hidden + '<div class="grid">' + controls + '</div>', 'Сохранить') + '</section>'

    access = {'write': 'Чтение и запись', 'read': 'Только чтение'}
    import_form = form('import', '<p>Импорт заменит стенд prod и аккаунт main данными из plugin.env.</p>', 'Импортировать plugin.env')
    if tab == 'stands':
        records = ''
        for name, stand in stands.items():
            count = sum(a.get('stand') == name for a in rows)
            records += (f'<tr><td>{e(name)}</td><td>{e(stand["url"])}</td><td>{e(stand.get("dev_url", "—"))}</td>'
                        f'<td>{count}</td>{actions("name", name)}</tr>')
        body += table(['Имя', 'Адрес', 'DEV URL', 'Аккаунты'], records)
        values = submitted if submitted.get('action') == 'stand' else stands.get(edit, {})
        controls = _input('name', 'Имя стенда', edit or values.get('name'), attrs='readonly' if edit else 'required')
        controls += _input('url', 'Адрес Testy', values.get('url'), 'url', 'required')
        controls += _input('dev_url', 'DEV URL · только для отладки', values.get('dev_url'), 'url')
        if edit:
            controls += '<p>Изменение адреса затронет все связанные аккаунты. Проверьте получателя учётных данных.</p>'
        body += editor('stand', 'Изменить стенд' if edit else 'Добавить стенд', controls)
    elif tab == 'accounts':
        records = ''
        for item in rows:
            name = item['alias']
            activate = 'Основной' if name == registry.get('active') else form('activate', f'<input type="hidden" name="alias" value="{e(name)}">', 'Выбрать')
            records += (f'<tr><td>{e(name)}</td><td>{e(item.get("username", "По токену"))}</td>'
                        f'<td>{e(item.get("stand", item.get("url")))}</td><td>{item["project_id"]}</td>'
                        f'<td>{e(item.get("access", "write"))}</td>{actions("alias", name, activate)}</tr>')
        body += table(['Имя', 'Логин', 'Стенд', 'Проект', 'Доступ'], records)
        values = submitted if submitted.get('action') == 'account' else next((a for a in rows if a['alias'] == edit), {})
        controls = _input('alias', 'Имя аккаунта', edit or values.get('alias'), attrs='readonly' if edit else 'required')
        controls += _input('project_id', 'Проект', values.get('project_id'), 'number', 'min="1" required')
        controls += _select('stand', 'Стенд', {'': 'Свой URL', **{s: s for s in stands}}, values.get('stand'))
        controls += _select('access', 'Доступ', access, values.get('access'))
        controls += _input('url', 'Свой URL', values.get('url'), 'url') + _input('dev_url', 'Свой DEV URL', values.get('dev_url'), 'url')
        controls += _select('auth', 'Вход', {'password': 'Логин и пароль', 'token': 'API-токен'}, values.get('auth', 'token' if 'token' in values else 'password'))
        controls += _input('username', 'Логин', values.get('username'))
        attrs = 'autocomplete="new-password"' + (' placeholder="Оставьте пустым для сохранения"' if edit else '')
        controls += _input('password', 'Пароль', '', 'password', attrs) + _input('token', 'API-токен', '', 'password', attrs)
        controls += _check('make_active', 'Сделать основным', 'make_active' in values)
        controls += '<small>Секрет не отображается. При смене адреса или логина введите его заново.</small>'
        body += editor('account', 'Изменить аккаунт' if edit else 'Добавить аккаунт', controls)
    elif tab == 'settings':
        if not active:
            body += '<section class="panel"><h2>Сейчас используется plugin.env</h2>' + import_form + '</section>'
        raw, sources = transport.setting_layers(registry.get('settings', {}))
        effective = transport.TestyConfig.from_mapping(raw.get)
        values = {'access': effective.access, 'verify_ssl': effective.verify_ssl, 'api_timeout': effective.timeout,
                  'page_size': effective.page_size, 'auth_scheme': effective.auth_scheme,
                  'browser_opener': raw.get('TESTY_BROWSER_OPENER', '')}
        controls = ''
        for key, label in [('access', 'Доступ'), ('verify_ssl', 'Проверять сертификат TLS'), ('api_timeout', 'Таймаут, с'),
                           ('page_size', 'Размер страницы'), ('auth_scheme', 'Схема авторизации'),
                           ('browser_opener', 'Команда открытия браузера')]:
            source = sources.get(key, 'по умолчанию')
            disabled = 'disabled' if source == 'env' else ''
            hint = {'env': 'задано окружением сессии', 'registry': 'accounts.json'}.get(source, source)
            label += f' <small>· {e(hint)}</small>'
            value = submitted.get(key, values[key]) if not disabled else values[key]
            if key == 'access':
                controls += _select(key, label, access, value, disabled)
            elif key == 'verify_ssl':
                controls += _check(key, label, 'verify_ssl' in submitted if submitted and not disabled else value, disabled)
            else:
                kind = 'text' if key in ('auth_scheme', 'browser_opener') else 'number'
                attrs = disabled + (' rows="3"' if key == 'browser_opener' else ' required step="any"')
                controls += (f'<label>{label}<textarea name="{key}" {attrs}>{e(value)}</textarea>' if key == 'browser_opener'
                             else _input(key, label, value, kind, attrs))
        body += '<p>Изменения применятся в новой MCP-сессии.</p>' + editor('settings', 'Настройки подключения', controls)
        body += '<h2>Параметры запуска</h2><p>Меняются при запуске сервера или в окружении клиента.</p>'
        body += _info({'Профиль': context['profile'], 'TESTY_ENV_FILE': getenv('TESTY_ENV_FILE'), 'debug-dev': context['debug_dev'], 'DEV закреплён': bool(config.dev_url)})
    else:
        body += '<h2>Диагностика</h2>' + _info({'Реестр': accounts.registry_path(), 'Аккаунт': active or 'plugin.env',
            'Логин': config.username, 'Адрес': config.base_url if accounts._url(config.base_url) else None,
            'Проект': config.project_id, 'Доступ': config.access, 'Способ входа': config.auth_mode,
            'DEV закреплён': bool(config.dev_url), 'Отладка DEV': context['debug_dev'], 'Профиль': context['profile'],
            'Инструменты': context['tool_count'], 'Версия': context['version'],
            'Файлы настроек': ', '.join(str(p) for p in transport._settings_paths() if p and p.is_file())})
        body += form('check', '', 'Проверить вход') + '<section class="panel">' + import_form + '</section>'
    return f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Testy MCP — админка</title><style nonce="{nonce}">{STYLE}{EXTRA}</style><main>{body}</main>
<script nonce="{nonce}">
const editor = document.querySelector('select[name=stand]')?.form;
if (editor) {{
 const update = () => {{
  const fields = editor.elements;
  for (const name of ['url','dev_url','username','password','token']) {{
   const hide = ['url','dev_url'].includes(name) ? !!fields.stand.value : (name === 'token') !== (fields.auth.value === 'token');
   fields[name].disabled = hide;
   fields[name].parentElement.hidden = hide;
  }}
 }};
 editor.addEventListener('change', update); update();
}}
</script></html>'''
