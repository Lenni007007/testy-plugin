"""Server-rendered administration. Only explicitly selected public fields enter HTML."""

from __future__ import annotations

from collections import Counter
from html import escape
from os import getenv
from typing import Any
from urllib.parse import quote

from . import _accounts as accounts, _transport as transport
from ._ui import LOGO, REVEAL_SCRIPT, STYLE, icon, notice, secret_field

TABS = {'stands': 'Стенды', 'accounts': 'Аккаунты', 'settings': 'Настройки', 'diagnostics': 'Диагностика'}
SYMBOLS = {'stands': 'server', 'accounts': 'users', 'settings': 'gear', 'diagnostics': 'activity'}
ACCESS = {'write': 'Запись', 'read': 'Только чтение'}

EXTRA = '''
main{width:min(68rem,100% - 48px);gap:24px}header,.heading,.actions,.source{display:flex;align-items:center;gap:12px}
header,.heading,.source{justify-content:space-between;flex-wrap:wrap}.brand small{font-size:14px}
nav{width:fit-content;max-width:100%}.segments a{flex:none}.heading h2 .icon{color:var(--mint)}
.empty{display:grid;justify-items:center;gap:16px;padding:32px 0;color:var(--muted)}
#editor.collapsed{display:none}.wide{grid-column:1/-1}
.source{gap:4px}.source small{font-weight:400;background:var(--surface-2);border-radius:6px;padding:2px 6px}
.check:has(.source){align-self:end;min-height:40px}.check .source{flex:1}
table{border-collapse:collapse;text-align:left;width:100%;font-size:14px}td,th{padding:6px 8px;border-bottom:1px solid var(--border)}
th{font-weight:500;letter-spacing:.04em;text-transform:uppercase;font-size:12px;color:var(--muted)}td{height:48px}
tr:last-child td{border-bottom:0}tbody tr:nth-child(even){background:rgba(255,255,255,.015)}tbody tr:hover{background:var(--surface-2)}
th:last-child,td:last-child{text-align:right;width:1%}.actions{justify-content:flex-end;gap:4px}.actions .danger{border-color:transparent}
form.inline{display:flex;flex:none;gap:0;max-width:100%}
.actions .danger:hover{border-color:rgba(255,143,134,.35)}summary{list-style:none}summary::-webkit-details-marker{display:none}
details[open] form{width:16rem;padding:12px;text-align:left;background:var(--bg)}
dialog{background:var(--surface);color:var(--text);padding:24px;border:1px solid var(--border);border-radius:14px;
 width:min(24rem,100% - 32px);overflow-wrap:anywhere}dialog[open]{animation:appear .14s ease-out}dialog::backdrop{background:rgba(0,0,0,.62)}
@keyframes appear{from{opacity:0;transform:translateY(4px)}}dialog .row{justify-content:flex-end}
dl>div{display:grid;align-items:center;grid-template-columns:1fr 2fr;gap:12px;padding:12px 0;font-size:14px}
dl>div+div{border-top:1px solid var(--border)}dt{color:var(--muted)}dd{text-align:right;word-break:break-all}
.copyable{display:flex;align-items:center;gap:4px}dd .copyable{justify-content:flex-end}.copyable code{min-width:0}
.copyable output{font-size:12.5px;color:var(--mint)}.copyable output:empty{display:none}
@media(max-width:54rem){thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
 table,tbody,tr{display:block}tr{padding:8px 0;border-top:1px solid var(--border)}
 td,td:last-child{display:flex;width:100%;align-items:center;justify-content:space-between;gap:8px;border:0;height:auto;text-align:right;padding:4px 0}
 td:before{content:attr(data-label);font-size:12px;color:var(--muted);flex:none}.copyable,.actions{min-width:0}.actions{flex-wrap:wrap}
 td .row{justify-content:flex-end}td:last-child{justify-content:flex-end}}
@media(max-width:44rem){main{width:calc(100% - 24px);gap:16px}.heading{gap:8px}.heading .btn,.segments a{padding:0 10px}
 header .ghost{padding:0 4px}dl>div{grid-template-columns:minmax(0,1fr) minmax(0,1.5fr)}.heading .btn{font-size:13px}}
'''

SCRIPT = '''
const editor = document.querySelector('select[name=stand]')?.form;
if (editor) {
  const fields = editor.elements;
  const update = () => {
    for (const name of ['url','username','password','token']) {
      const hide = name === 'url' ? !!fields.stand.value : (name === 'token') !== (fields.auth.value === 'token');
      fields[name].disabled = hide;
      fields[name].closest('.field').hidden = hide;
    }
  };
  editor.addEventListener('change', update);
  update();
}
const dialog = document.querySelector('dialog');
if (dialog?.showModal) {
  for (const details of document.querySelectorAll('details')) {
    const button = details.previousElementSibling;
    const form = details.querySelector('form');
    details.remove();
    button.hidden = false;
    button.addEventListener('click', () => {
      dialog.replaceChildren(form);
      button.setAttribute('aria-expanded', 'true');
      dialog.setAttribute('aria-label', form.querySelector('h2').textContent);
      dialog.onclose = () => {
        button.setAttribute('aria-expanded', 'false');
        button.focus();
      };
      dialog.showModal();
      form.querySelector('.cancel').focus();
    });
    form.querySelector('.cancel').addEventListener('click', event => {
      event.preventDefault();
      dialog.close();
    });
  }
}
for (const button of document.querySelectorAll('.copy')) {
  button.hidden = !navigator.clipboard;
  button.addEventListener('click', async () => {
    const output = button.nextElementSibling;
    try {
      await navigator.clipboard.writeText(button.previousElementSibling.textContent);
      output.textContent = 'Скопировано';
    } catch {
      output.textContent = 'Нет доступа к буферу';
    }
    setTimeout(() => { output.textContent = ''; }, 2000);
  });
}
document.querySelector('[aria-current]')?.scrollIntoView({inline:'nearest',block:'nearest'});
'''


def e(value: Any) -> str:
    return escape(str(value if value is not None else ''))


def _input(name: str, title: str, value: object = '', kind: str = 'text', attrs: str = '') -> str:
    return f'<label class="field">{title}<input type="{kind}" name="{name}" value="{e(value)}" {attrs}></label>'


def _select(name, title, options, selected, attrs=''):
    items = ''.join(f'<option value="{e(k)}" {"selected" if k == selected else ""}>{e(v)}</option>' for k, v in options.items())
    return f'<label class="field">{title}<select name="{name}" {attrs}>{items}</select></label>'


def _check(name, title, checked, attrs=''):
    return f'<label class="check"><input type="checkbox" name="{name}" value="yes" {"checked" if checked else ""} {attrs}>{title}</label>'


def _badge(access: str) -> str:
    return f'<span class="pill{" mint" if access == "write" else ""}">{ACCESS[access]}</span>'


def _copyable(value: object, noun: str) -> str:
    return (f'<span class="copyable"><code>{e(value)}</code><button type="button" class="icon-btn copy" hidden '
            f'aria-label="Копировать {noun}" title="Копировать {noun}">{icon("copy")}</button><output></output></span>')


def _info(values: dict[str, object]) -> str:
    lines = []
    for key, value in values.items():
        text = f'<code>{e(value) or "—"}</code>'
        if key in ('Реестр', 'Адрес') and value:
            text = _copyable(value, 'путь' if key == 'Реестр' else 'адрес')
        symbol = icon('lock') if key == 'Секреты' else ''
        lines.append(f'<div><dt class="row">{symbol}{key}</dt><dd>{text}</dd></div>')
    return '<dl>' + ''.join(lines) + '</dl>'


def _panel(symbol: str, title: str, content: str, action: str = '') -> str:
    return (f'<section class="panel"><div class="heading"><h2>{icon(symbol)}{title}</h2>{action}</div>'
            f'{content}</section>')


def _settings(registry: dict[str, Any], submitted: dict[str, str]) -> str:
    raw, sources = transport.setting_layers(registry.get('settings', {}))
    effective = transport.TestyConfig.from_mapping(raw.get)
    controls = ''
    for key, title, default in [('access', 'Доступ', effective.access),
                                ('verify_ssl', 'Проверять сертификат TLS', effective.verify_ssl),
                                ('api_timeout', 'Таймаут, с', effective.timeout),
                                ('page_size', 'Размер страницы', effective.page_size),
                                ('auth_scheme', 'Схема авторизации', effective.auth_scheme),
                                ('browser_opener', 'Команда открытия браузера', raw.get('TESTY_BROWSER_OPENER', ''))]:
        source = sources.get(key, 'по умолчанию')
        disabled = 'disabled' if source == 'env' else ''
        hint = {'env': 'окружение', 'registry': 'accounts.json'}.get(source, source)
        label = f'<span class="source">{title}<small>{e(hint)}</small></span>'
        value = submitted.get(key, default) if not disabled else default
        if key == 'access':
            controls += _select(key, label, ACCESS, value, disabled)
        elif key == 'verify_ssl':
            controls += _check(key, label, 'verify_ssl' in submitted if submitted and not disabled else value, disabled)
        elif key == 'browser_opener':
            controls += f'<label>{label}<textarea name="{key}" rows="2" {disabled}>{e(value)}</textarea></label>'
        else:
            kind = 'text' if key == 'auth_scheme' else 'number'
            controls += _input(key, label, value, kind, disabled + ' required step="any"')
    return controls


def render(context: dict[str, Any], csrf: str, nonce: str, tab: str, edit: str, message: str,
           submitted: dict[str, str], error: bool, *, new: bool = False) -> str:
    if new:
        edit = ''
    registry = accounts.load_registry()
    stands = registry.get('stands', {})
    rows = registry['accounts']
    active = accounts.selected(registry)
    current = accounts.lookup(registry, active) if active else {}
    config = accounts.account_config(current, registry=registry) if current else transport.TestyConfig.from_env()
    status = (f'{active} · {current.get("stand", config.base_url)} · проект {config.project_id}'
              if active else 'Источник: plugin.env')
    base = f'/admin?tab={tab}'
    tabs = ''.join(f'<a href="/admin?tab={key}"' + (' aria-current="page"' if tab == key else '')
                   + f'>{icon(SYMBOLS[key])}{label}</a>' for key, label in TABS.items())
    body = f'''<header><div class="brand">{LOGO}<h1>Testy MCP</h1><small>Админка</small></div>
<div class="row"><span class="pill dot">{e(status)}</span>{_badge(context['access'])}
<a class="btn ghost" href="{base}">{icon('refresh')}Обновить</a></div></header>
<nav class="segments" aria-label="Разделы">{tabs}</nav>'''
    if message:
        body += notice(message, 'alert' if error or message.startswith('Вход не удался') else 'status')

    def form(action: str, content: str, *, inline: bool = False) -> str:
        layout = 'inline' if inline else 'stack'
        return (f'<form method="post" class="{layout}" autocomplete="off"><input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="action" value="{action}">{content}</form>')

    def actions(name: str, activate: bool = False) -> str:
        key, action, noun = ('name', 'delete_stand', 'стенд') if tab == 'stands' else ('alias', 'delete_account', 'аккаунт')
        field = f'<input type="hidden" name="{key}" value="{e(name)}">'
        star = form('activate', field + '<button type="submit" class="icon-btn" aria-label="Сделать основным" '
                    f'title="Сделать основным">{icon("star")}</button>', inline=True) if activate else ''
        delete = form(action, f'''{field}<input type="hidden" name="confirm" value="yes">
<h2>Удалить {noun} «{e(name)}»?</h2><div class="row"><button type="submit" class="danger">Удалить</button>
<a class="btn cancel" href="{base}" autofocus>Отмена</a></div>''')
        trash = 'class="icon-btn danger" aria-label="Удалить" title="Удалить"'
        return f'''<div class="actions">{star}<a class="btn icon-btn" href="{base}&amp;edit={quote(name)}"
 aria-label="Изменить" title="Изменить">{icon('pencil')}</a>
<button type="button" {trash} hidden aria-haspopup="dialog" aria-expanded="false">{icon('trash')}</button>
<details><summary {trash}>{icon('trash')}</summary>{delete}</details></div>'''

    def table(headers: list[str], records: list[list[str]], add: str) -> str:
        symbol = SYMBOLS[tab]
        button = f'<a class="btn primary" href="{base}&amp;new=1">{icon("plus")}{add}</a>'
        if not records:
            text = 'Стендов пока нет' if tab == 'stands' else 'Аккаунтов пока нет'
            return _panel(symbol, TABS[tab], f'<div class="empty">{icon(symbol, 32)}{text}{button}</div>')
        titles = [*headers, 'Действия']
        heading = ''.join(f'<th scope="col">{title}</th>' for title in titles)
        lines = []
        for record in records:
            cells = ''.join(f'<td data-label="{title}">{cell}</td>' for title, cell in zip(titles, record, strict=True))
            lines.append(f'<tr>{cells}</tr>')
        content = f'<table><thead><tr>{heading}</tr></thead><tbody>{"".join(lines)}</tbody></table>'
        return _panel(symbol, TABS[tab], content, button)

    def editor(action: str, title: str, controls: str, hint: str = '') -> str:
        collapsed = '' if new or edit or action == 'settings' or submitted.get('action') == action else ' collapsed'
        symbol = 'gear' if action == 'settings' else ('pencil' if edit else 'plus')
        content = f'''<input type="hidden" name="original" value="{e(edit)}">{hint}<div class="grid">{controls}</div>
<div class="row"><button class="primary" type="submit">{icon('check')}Сохранить</button>
<a class="btn" href="{base}">Отмена</a></div>'''
        return (f'<section id="editor" class="panel{collapsed}" tabindex="-1"><h2>{icon(symbol)}{title}</h2>'
                f'{form(action, content)}</section>')

    if tab == 'stands':
        counts = Counter(a.get('stand') for a in rows)
        records = [[f'<code>{e(name)}</code>', _copyable(stand['url'], 'адрес'),
                    f'<span class="pill">{counts[name]}</span>', actions(name)] for name, stand in stands.items()]
        body += table(['Имя', 'Адрес', 'Аккаунты'], records, 'Добавить стенд')
        values = submitted if submitted.get('action') == 'stand' else stands.get(edit, {})
        controls = _input('name', 'Имя стенда', edit or values.get('name'), attrs='readonly' if edit else 'required')
        controls += _input('url', 'Адрес Testy', values.get('url'), 'url', 'required')
        hint = notice('Изменение адреса затронет все связанные аккаунты. Проверьте получателя учётных данных.', 'warning') if edit else ''
        body += editor('stand', 'Изменить стенд' if edit else 'Добавить стенд', controls, hint)
    elif tab == 'accounts':
        records = []
        for item in rows:
            name = item['alias']
            primary = name == registry.get('active')
            badge = '<span class="pill dot mint">Основной</span>' if primary else ''
            records.append([f'<span class="row"><code>{e(name)}</code>{badge}</span>',
                            f'<code>{e(item.get("username", "По токену"))}</code>',
                            f'<code>{e(item.get("stand", item.get("url")))}</code>', e(item['project_id']),
                            _badge(item.get('access', 'write')), actions(name, not primary)])
        body += table(['Имя', 'Логин', 'Стенд', 'Проект', 'Доступ'], records, 'Добавить аккаунт')
        old = next((a for a in rows if a['alias'] == edit), {}) if edit else {}
        values = submitted if submitted.get('action') == 'account' else old
        controls = _input('alias', 'Имя аккаунта', edit or values.get('alias'), attrs='readonly' if edit else 'required')
        controls += _input('project_id', 'Проект', values.get('project_id'), 'number', 'min="1" required')
        controls += _select('stand', 'Стенд', {'': 'Свой URL', **{s: s for s in stands}}, values.get('stand'))
        controls += _select('access', 'Доступ', ACCESS, values.get('access'))
        controls += _input('url', 'Свой URL', values.get('url'), 'url')
        controls += _check('make_active', 'Сделать основным', 'make_active' in values)
        controls += f'<h2 class="wide">{icon("lock")}Секрет</h2>'
        auth = values.get('auth', 'token' if 'token' in values else 'password')
        controls += _select('auth', 'Вход', {'password': 'Логин и пароль', 'token': 'API-токен'}, auth)
        controls += _input('username', 'Логин', values.get('username'))
        for key in ('password', 'token'):
            controls += secret_field(key, editing=bool(edit), has_secret=bool(old.get(key)), alias=edit)
        if edit:
            controls += '<small class="wide">При смене адреса или логина введите пароль или токен заново.</small>'
        body += editor('account', 'Изменить аккаунт' if edit else 'Добавить аккаунт', controls)
    elif tab == 'settings':
        body += editor('settings', 'Настройки подключения', _settings(registry, submitted),
                       notice('Изменения применятся в новой MCP-сессии.', 'info'))
        body += _panel('sliders', 'Параметры запуска', '<small>Меняются при запуске сервера или в окружении клиента.</small>'
                       + _info({'Профиль': context['profile'], 'TESTY_ENV_FILE': getenv('TESTY_ENV_FILE'),
                                'debug-dev': context['debug_dev'], 'DEV закреплён': bool(config.dev_url)}))
    else:
        info = _info({'Реестр': accounts.registry_path(), 'Аккаунт': active or 'plugin.env',
                      'Логин': config.username, 'Адрес': config.base_url if accounts._url(config.base_url) else None,
                      'Проект': config.project_id, 'Доступ': ACCESS[config.access], 'Способ входа': config.auth_mode,
                      'Секреты': 'Скрыты', 'DEV закреплён': bool(config.dev_url), 'Отладка DEV': context['debug_dev'],
                      'Профиль': context['profile'], 'Инструменты': context['tool_count'], 'Версия': context['version'],
                      'Файлы настроек': ', '.join(str(p) for p in transport._settings_paths() if p and p.is_file())})
        check = form('check', f'<button type="submit" class="primary">{icon("check")}Проверить вход</button>', inline=True)
        body += _panel('activity', 'Диагностика', info, check)
    if tab == 'diagnostics' or (tab == 'settings' and not active):
        warning = notice('Импорт заменит стенд prod и аккаунт main данными из plugin.env.', 'warning')
        button = f'<button type="submit">{icon("download")}Импортировать plugin.env</button>'
        body += _panel('download', 'Импорт настроек', warning, form('import', button, inline=True))
    return f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{TABS[tab]} · Testy MCP — админка</title><style nonce="{nonce}">{STYLE}{EXTRA}</style><main>{body}</main>
<dialog role="dialog" aria-modal="true"></dialog><script nonce="{nonce}">{REVEAL_SCRIPT}{SCRIPT}</script></html>'''
