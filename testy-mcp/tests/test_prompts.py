import asyncio
import re
import sys

import pytest
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError


@pytest.mark.parametrize('profile,access', [('core', 'read'), ('full', 'write')])
def test_prompts_over_stdio_without_setup(tmp_path, profile, access):
    params = StdioServerParameters(
        command=sys.executable,
        args=['-m', 'testy_mcp.server', '--profile', profile, '--access', access],
        env={'TESTY_ENV_FILE': str(tmp_path / 'missing.env'), 'TESTY_ACCOUNTS_FILE': str(tmp_path / 'missing.json')},
    )

    async def run():
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
            handshake = await session.initialize()
            assert handshake.capabilities.prompts is not None
            prompts = (await session.list_prompts()).prompts
            names = [p.name for p in prompts]
            assert names == ['testy-onboarding', 'testy-admin', 'testy-manual-review']
            for prompt in prompts:
                for label in [prompt.title, prompt.description, *(arg.description for arg in prompt.arguments or [])]:
                    assert re.search('[А-Яа-яЁё]', label)
                    assert not re.search('[A-Za-z]', label.replace('Testy', '').replace('MCP', ''))
                assert not any(arg.required for arg in prompt.arguments or [])
                result = await session.get_prompt(prompt.name)
                assert result.description == prompt.description
                message, = result.messages
                assert message.role == 'user' and isinstance(message.content, types.TextContent)
                text = message.content.text
                assert not re.search(r'https?://|\$|TESTY_(PASSWORD|API_TOKEN)|Bearer ', text)
                if prompt.name == 'testy-onboarding':
                    assert text.index('testy_config') < text.index('first_message') < text.index('testy_overview')
                    assert all(marker in text for marker in ('дословно', 'help', 'TESTY_MCP_ACCESS', 'добавь аккаунт Testy'))
                    assert all(marker in text for marker in ('overview.skills', 'overview.examples', 'testy_case_update', 'testy_admin'))
                elif prompt.name == 'testy-admin':
                    assert all(marker in text for marker in ('testy_admin', 'browser_url', 'how', 'одноразовая', 'действует', 'Не вводи'))
                else:
                    assert text.index('testy_config') < text.index('testy_review_bundle') < text.index('видимый отчёт')
                    assert all(marker in text for marker in ('в текущем чате', 'handoff', 'agent mail', 'NO_REPLY'))
                    assert text.index('Сейчас:') < text.index('Предлагаю:') < text.index('Для копирования:') < text.index('functions.ask')
                    assert all(marker in text for marker in ('полным исходным', 'полным новым', 'жирным', 'без служебного выделения'))
                    assert text.index('access=read') < text.index('functions.ask') < text.index('testy_case_update')
                    assert all(marker in text for marker in ('testy-manual-review', 'пустой', 'Отмена', 'только выбранные', 'статус'))
                    assert '<input type="checkbox" name="fixes"' in text and 'checked' not in text
                    task = 'Проверь запись 20271 в плане'
                    review = await session.get_prompt(prompt.name, {'task': task})
                    assert review.messages[0].content.text == f'{text}\nЦель пользователя: {task}'
                    assert (await session.get_prompt(prompt.name)).messages[0].content.text == text
            with pytest.raises(MCPError) as error:
                await session.get_prompt('unknown')
            assert error.value.code == types.INVALID_PARAMS and 'не найден' in error.value.message
            task = 'Найти кейсы по метке'
            customized = await session.get_prompt('testy-onboarding', {'task': task})
            assert task in customized.messages[0].content.text
            assert task not in (await session.get_prompt('testy-onboarding')).messages[0].content.text
            config = (await session.call_tool('testy_config', {})).structured_content['data']
            assert not config['configured'] and config['access'] == access
            overview = (await session.call_tool('testy_overview', {})).structured_content['data']
            assert overview['prompts'] == names

    asyncio.run(run())
