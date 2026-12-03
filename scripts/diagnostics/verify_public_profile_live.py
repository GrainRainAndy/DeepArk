"""Check installed public-profile behavior using temporary data and synthetic events."""
import argparse
import asyncio
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace


async def main(platform_id, member_id, group_id, bot_id, expected_provider):
    from astrbot.api import sp
    from astrbot.api.provider import LLMResponse, ProviderRequest
    from astrbot.core.message.components import Plain
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from data.plugins.astrbot_plugin_deepark_companion.core import Store
    from data.plugins.astrbot_plugin_deepark_companion.main import DeeparkCompanion
    from data.plugins.astrbot_plugin_deepark_companion.public_profile import PublicProfiles

    def event(text, *, group=False, user=member_id):
        message = AstrBotMessage()
        message.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        message.self_id = bot_id
        message.sender = MessageMember(user, 'synthetic')
        message.group_id = group_id if group else ''
        message.session_id = group_id if group else user
        message.message_id = 'synthetic-no-send'
        message.message = [Plain(text)]
        message.message_str = text
        platform = PlatformMetadata('aiocqhttp', 'synthetic', platform_id)
        result = AstrMessageEvent(text, message, platform, message.session_id)
        result.is_at_or_wake_command = True
        return result

    data = Path('/AstrBot/data')
    config_path = data / 'config' / 'astrbot_plugin_deepark_companion_config.json'
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    native = json.loads((data / 'cmd_config.json').read_text(encoding='utf-8-sig'))
    nickname = '合成验证昵称'
    with tempfile.TemporaryDirectory() as directory:
        bot = object.__new__(DeeparkCompanion)
        bot.config = config
        bot.context = SimpleNamespace(get_config=lambda _: native)
        bot.news_context = lambda: ''
        bot.store = Store(Path(directory) / 'state.db', config)
        bot.public_profiles = PublicProfiles(Path(directory) / 'public.db')
        try:
            private = event(f'/deepark 公开记住 昵称={nickname}')
            assert private.unified_msg_origin == f'{platform_id}:FriendMessage:{member_id}'
            result = [item async for item in bot.public_profile_command(private)]
            assert result and private.is_stopped() and private.call_llm

            group = event('你好', group=True)
            assert group.unified_msg_origin == f'{platform_id}:GroupMessage:{group_id}'
            assert [item async for item in bot.public_profile_command(group)] == []
            assert group.get_extra('enable_streaming') is False
            request = ProviderRequest(system_prompt='test', contexts=[])
            await bot.inject(group, request)
            assert nickname in request.system_prompt

            other_member = next(str(n) for n in range(10000, 10003) if str(n) not in {member_id, bot_id})
            other = event('你好', group=True, user=other_member)
            assert await bot.public_profile_identity(other) is not None
            other_request = ProviderRequest(system_prompt='test', contexts=[])
            await bot.inject(other, other_request)
            assert nickname not in other_request.system_prompt
            provider = await sp.session_get(group.unified_msg_origin, 'provider_perf_chat_completion', None)
            assert provider == expected_provider

            revoke = event('/deepark 取消公开 全部')
            assert [item async for item in bot.public_profile_command(revoke)]
            response = LLMResponse(role='assistant', completion_text=nickname)
            await bot.after_response(group, response)
            assert response.completion_text == '' and group.is_stopped()
            print('PASS: main-config scopes, sender isolation, revocation and group provider override.')
        finally:
            bot.public_profiles.close()
            bot.store.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-scope', required=True, help='authorized PLATFORM:FriendMessage:QQ')
    parser.add_argument('--group-scope', required=True, help='authorized PLATFORM:GroupMessage:GROUP')
    parser.add_argument('--bot-id', required=True, help='QQ ID of the bot for those scopes')
    parser.add_argument('--expected-provider', required=True, help='expected explicit group session provider override')
    args = parser.parse_args()

    private = re.fullmatch(r'([^:\s]+):FriendMessage:([1-9][0-9]{4,19})', args.private_scope)
    group = re.fullmatch(r'([^:\s]+):GroupMessage:([1-9][0-9]{4,19})', args.group_scope)
    if not private or not group or private[1] != group[1]:
        parser.error('provide private/group scopes for the same platform with 5–20 digit IDs')
    if not re.fullmatch(r'[1-9][0-9]{4,19}', args.bot_id) or args.bot_id == private[2]:
        parser.error('provide a 5–20 digit bot ID distinct from the member ID')
    asyncio.run(main(private[1], private[2], group[2], args.bot_id, args.expected_provider))
