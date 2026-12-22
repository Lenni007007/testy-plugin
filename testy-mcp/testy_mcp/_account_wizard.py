"""Interactive local setup. Never carry saved credentials to another destination."""

from __future__ import annotations

import argparse
import getpass
from collections.abc import Callable
from typing import Any

from . import _accounts, _configure, _transport


def _ask(label: str, default: str = '', valid: Callable[[str], bool] = bool) -> str:
    hint = f' [{default}]' if default else ''
    while True:
        value = input(f'{label}{hint}: ').strip() or default
        if valid(value) and (not value or value.isprintable()):
            return value
        print('Неверное значение. Попробуйте ещё раз.')


def _yes(label: str, default: bool) -> bool:
    answer = _ask(label, 'Y' if default else 'N', lambda s: s.lower() in ('y', 'n', 'д', 'н', 'да', 'нет'))
    return answer.lower() in ('y', 'д', 'да')


def _secret(auth: str, saved: str | None) -> str:
    label = 'Пароль' if auth == 'password' else 'API-токен'
    if saved:
        label += ' (Enter — оставить сохранённый)'
    while True:
        value = getpass.getpass(label + ': ')
        if not value and saved:
            return saved
        if value.strip() and value.isprintable():
            return value
        print('Введите непустое значение без управляющих символов.')


def run(args: argparse.Namespace) -> int:
    path = args.accounts_file
    # An aborted wizard must not scaffold a new registry.
    registry = _accounts.load_registry(_accounts.registry_path(path))
    alias = args.alias
    if not _accounts._valid_alias(alias):
        alias = _ask('Имя аккаунта (латиница, цифры, точка, дефис, подчёркивание)', valid=_accounts._valid_alias)
    old = next((entry for entry in registry['accounts'] if entry['alias'] == alias), {})
    current = next((entry for entry in registry['accounts'] if entry['alias'] == registry.get('active')), {})
    defaults = _accounts.connection_defaults(_transport.TestyConfig.from_values())
    if current:
        defaults = {'url': _accounts.resolved(current, registry)['url'], 'project_id': str(current['project_id'])}
    stand = args.stand or (old.get('stand') if not args.url else None)
    if stand and stand not in registry.get('stands', {}):
        raise _accounts.TestyError('validation_error', 'Стенд не найден')
    if old:
        old = _accounts.resolved(old, registry)
    url = registry['stands'][stand]['url'] if stand else args.url
    if not _accounts._url(url):
        url = _ask('Адрес Testy (HTTP или HTTPS)', old.get('url', defaults.get('url', '')), _accounts._url)
    project = args.project_id
    if not project or not _accounts.valid_project(project):
        project = _ask('Номер проекта', str(old.get('project_id', defaults.get('project_id', ''))), _accounts.valid_project)
    item: dict[str, Any] = {'alias': alias, 'url': url, 'project_id': int(project.lstrip('0'))}
    mode = _ask('Вход: 1) логин и пароль  2) API-токен', '2' if 'token' in old and not args.username else '1',
                lambda s: s in ('1', '2'))
    auth = 'password' if mode == '1' else 'token'
    if auth == 'password':
        item['username'] = _ask('Логин', args.username or old.get('username', ''))
    saved = None
    if not args.prompt_secret and old.get('url') == url and old.get('username') == item.get('username'):
        saved = old.get(auth)
    item[auth] = _secret(auth, saved)
    dev = registry['stands'][stand].get('dev_url') if stand else _ask(
               'DEV URL (необязательно, «-» — убрать)', args.dev_url or old.get('dev_url', ''),
               lambda s: s in ('', '-') or _accounts._url(s))
    if dev and dev != '-':
        item['dev_url'] = dev
    if saved and item[auth] == saved and item.get('dev_url') != old.get('dev_url'):
        print('Адрес DEV изменился. Для нового адреса введите секрет заново.')
        item[auth] = _secret(auth, None)
    access = args.access or old.get('access', 'write')
    choice = _ask('Доступ: 1) чтение и запись  2) только чтение', '2' if access == 'read' else '1',
                  lambda s: s in ('1', '2'))
    item['access'] = 'read' if choice == '2' else 'write'
    active = registry.get('active')
    select = args.make_active or not active or active == alias
    if not select and not args.activate_if_empty:
        select = _yes('Сделать аккаунтом по умолчанию?', False)
    print(f"Аккаунт: {alias}\nАдрес: {url}\nПроект: {item['project_id']}\nВход: {item.get('username', 'по токену')}\n"
          f"DEV URL: {item.get('dev_url', 'не задан')}\nДоступ: {item['access']}\nОсновной: {alias if select else active}")
    if not _yes('Сохранить и проверить вход?', True):
        print('Отменено. Изменения не сохранены.')
        return 0
    if stand:
        item.pop('url')
        item.pop('dev_url', None)
        item['stand'] = stand
    _accounts.add_or_update_account(item, path, make_active=select, activate_if_empty=True)
    live = _configure.live_check(_accounts.account_config(item, registry=_accounts.load_registry(path)))
    print(f'Аккаунт {alias} сохранён.')
    if not live['ok']:
        print('Вход не удался. Проверьте адрес и учётные данные.')
        return 1
    username = str(live.get('username') or '')
    print(f'Вход выполнен как {username}.' if username and item[auth] not in username else 'Вход выполнен.')
    return 0
