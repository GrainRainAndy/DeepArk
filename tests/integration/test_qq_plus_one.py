import asyncio
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from weakref import WeakValueDictionary

from aiocqhttp import Event

from astrbot.core.message.components import At, Face, Plain
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent

from plugins.deepark_companion.plus_one import PlusOneTracker
from tests.integration import test_adapter as support


class PlusOneSDKTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await support.AdapterTests.asyncSetUp(self)
        self.bot.config["qq_plus_one_enabled"] = True
        self.bot.config["qq_plus_one_sessions"] = [self.scope]
        self.bot.store.policy.update(active_start_hour=0, active_end_hour=24)
        self.bot.plus_one = PlusOneTracker()
        self.bot.plus_one_locks = WeakValueDictionary()
        self.send_group_msg = AsyncMock()
        metrics = patch("astrbot.core.platform.astr_message_event.Metric.upload", new_callable=AsyncMock)
        metrics.start()
        self.addCleanup(metrics.stop)
        self.bot.output_allowed = AsyncMock(return_value=True)
        self.bot.maybe_participate = AsyncMock()

    def event(self, message_id, parts, *, group="42", user="u1", wake=False):
        message = AstrBotMessage()
        message.type = MessageType.GROUP_MESSAGE
        message.self_id = "bot"
        message.sender = MessageMember(user, "Synthetic")
        message.group_id = group
        message.session_id = group
        message.message_id = message_id
        message.message = parts
        text = "".join(part.text for part in parts if isinstance(part, Plain))
        message.message_str = text
        message.raw_message = Event({"self_id": "bot", "message": [part.toDict() for part in parts]})
        transport = SimpleNamespace(send_group_msg=self.send_group_msg)
        event = AiocqhttpMessageEvent(text, message, PlatformMetadata("aiocqhttp", "", "qq"), group, transport)
        event.is_at_or_wake_command = wake
        return event

    async def emit(self, message_id, parts, **kwargs):
        event = self.event(message_id, parts, **kwargs)
        await self.bot.observe_plus_one(event)
        return event

    async def test_second_matching_event_repeats_exact_chain_once_and_skips_model(self):
        first = [Plain("  跟一个 "), Face(id=14)]
        await self.emit("m1", first)
        self.send_group_msg.assert_not_awaited()
        second = await self.emit("m2", [Plain("  跟一个 "), Face(id=14)], user="u2")
        await self.emit("m3", first)
        self.send_group_msg.assert_awaited_once()
        self.send_group_msg.assert_awaited_once_with(
            group_id=42, self_id="bot", message=[part.toDict() for part in first],
        )
        self.assertTrue(second.call_llm)
        self.assertEqual([item async for item in self.bot.observe(second)], [])
        self.bot.maybe_participate.assert_not_awaited()

    async def test_same_run_can_repeat_again_only_after_180_seconds(self):
        now = 1_800_000_000.0
        for message_id, elapsed, expected_count in (
            ("m1", 0, 0),
            ("m2", 1, 1),
            ("m3", 180.99, 1),
            ("m4", 181, 2),
            ("m5", 182, 2),
        ):
            with patch("plugins.deepark_companion.main.monotonic", return_value=now + elapsed):
                await self.emit(message_id, [Plain("同一句")])
            self.assertEqual(self.send_group_msg.await_count, expected_count, message_id)

    async def test_previous_message_expires_after_180_seconds_of_inactivity(self):
        now = 1_800_000_000.0
        for message_id, elapsed, expected_count in (
            ("m1", 0, 0),
            ("m2", 180, 0),
            ("m3", 181, 1),
        ):
            with patch("plugins.deepark_companion.main.monotonic", return_value=now + elapsed):
                await self.emit(message_id, [Plain("同一句")])
            self.assertEqual(self.send_group_msg.await_count, expected_count, message_id)

    async def test_restart_starts_a_new_repeat_sequence_with_the_same_database(self):
        await self.emit("m1", [Plain("同一句")])
        await self.emit("m2", [Plain("同一句")])
        self.assertEqual(self.send_group_msg.await_count, 1)

        self.bot.plus_one = PlusOneTracker()
        await self.emit("m3", [Plain("同一句")])
        self.assertEqual(self.send_group_msg.await_count, 1)
        await self.emit("m4", [Plain("同一句")])
        self.assertEqual(self.send_group_msg.await_count, 2)

    async def test_raw_text_whitespace_is_preserved_despite_adapter_normalization(self):
        def incoming(mid, raw_text):
            event = self.event(mid, [Plain("同一句")])
            event.message_obj.raw_message = {
                "message": [{"type": "text", "data": {"text": raw_text}}]
            }
            return event

        await self.bot.observe_plus_one(incoming("m1", "同一句"))
        await self.bot.observe_plus_one(incoming("m2", "同一句 "))
        self.send_group_msg.assert_not_awaited()
        await self.bot.observe_plus_one(incoming("m3", "同一句 "))
        self.send_group_msg.assert_awaited_once()
        self.assertEqual(self.send_group_msg.await_args.kwargs["message"][0]["data"]["text"], "同一句 ")

    async def test_spaces_between_faces_are_compared_and_sent_unchanged(self):
        await self.emit("m1", [Face(id=14), Plain(" "), Face(id=14)])
        with_two_spaces = [Face(id=14), Plain("  "), Face(id=14)]
        await self.emit("m2", with_two_spaces)
        self.send_group_msg.assert_not_awaited()
        await self.emit("m3", with_two_spaces)
        self.send_group_msg.assert_awaited_once_with(
            group_id=42, self_id="bot", message=[part.toDict() for part in with_two_spaces],
        )

    async def test_whitespace_only_without_a_face_does_not_trigger_plus_one(self):
        for message_id in ("m1", "m2"):
            await self.emit(message_id, [Plain("  ")])
        self.send_group_msg.assert_not_awaited()

    async def test_plus_one_is_available_during_proactive_quiet_hours(self):
        self.bot.store.policy.update(active_start_hour=9, active_end_hour=4)
        quiet_time = datetime(2026, 12, 3, 22, tzinfo=timezone.utc).timestamp()
        with patch("plugins.deepark_companion.main.time.time", return_value=quiet_time):
            await self.emit("m1", [Plain("同一句")])
            await self.emit("m2", [Plain("同一句")])
        self.send_group_msg.assert_awaited_once()

    async def test_group_mute_changes_while_plus_one_deselected_are_respected_when_selected(self):
        async def command(text):
            event = self.event("command", [Plain(text)], user="admin")
            event.session_id = "admin_42"
            event.is_admin = lambda: True
            self.assertEqual(len([result async for result in self.bot.observe(event)]), 1)

        self.bot.config["qq_plus_one_sessions"] = []
        await command("/deepark 安静")
        self.bot.config["qq_plus_one_sessions"] = [self.scope]
        await self.emit("m1", [Plain("同一句")], user="u2")
        await self.emit("m2", [Plain("同一句")], user="u2")
        self.send_group_msg.assert_not_awaited()

        self.bot.config["qq_plus_one_sessions"] = []
        await command("/deepark 活跃")
        self.bot.config["qq_plus_one_sessions"] = [self.scope]
        await self.emit("m3", [Plain("再试一句")], user="u2")
        await self.emit("m4", [Plain("再试一句")], user="u2")
        self.send_group_msg.assert_awaited_once()

    async def test_wildcard_follows_native_group_authorization_changes(self):
        self.bot.config["qq_plus_one_sessions"] = ["*"]
        for message_id in ("m1", "m2"):
            await self.emit(message_id, [Plain("测试")], group="43")
        self.send_group_msg.assert_not_awaited()

        self.native["platform_settings"]["id_whitelist"].append("43")
        await self.emit("m3", [Plain("测试")], group="43")
        self.send_group_msg.assert_not_awaited()
        await self.emit("m4", [Plain("测试")], group="43")
        self.send_group_msg.assert_awaited_once()

        self.native["platform_settings"].update(enable_id_white_list=False, id_whitelist=[])
        with patch("plugins.deepark_companion.main.monotonic", return_value=time.monotonic() + 181):
            for message_id in ("m5", "m6"):
                await self.emit(message_id, [Plain("新消息")], group="43")
        self.send_group_msg.assert_awaited_once()

    async def test_other_authorized_groups_stay_disabled_without_a_plus_one_entry(self):
        self.native["platform_settings"]["id_whitelist"].append("43")
        self.bot.config["qq_plus_one_sessions"] = [self.scope]
        await self.emit("m1", [Plain("同一句")], group="43")
        await self.emit("m2", [Plain("同一句")], group="43")
        self.send_group_msg.assert_not_awaited()

    async def test_other_groups_wake_commands_and_nonrepeatable_messages_break_or_isolate(self):
        self.native["platform_settings"]["id_whitelist"].append("43")
        self.bot.config["qq_plus_one_sessions"].append("qq:GroupMessage:43")
        await self.emit("m1", [Plain("同一句")])
        await self.emit("m1", [Plain("同一句")], group="43")
        await self.emit("m2", [At(qq="bot"), Plain("同一句")], wake=True)
        await self.emit("m3", [Plain("同一句")])
        await self.emit("m4", [Plain("同一句 ")])
        self.send_group_msg.assert_not_awaited()
        await self.emit("m5", [Plain("同一句 ")])
        self.send_group_msg.assert_awaited_once()

    async def test_dry_run_mute_unauthorized_and_sensitive_text_do_not_send(self):
        self.bot.config["dry_run"] = True
        await self.emit("m1", [Plain("测试")])
        await self.emit("m2", [Plain("测试")])
        self.bot.config["dry_run"] = False
        self.bot.store.mute(self.scope, True)
        await self.emit("m3", [Plain("测试")])
        self.bot.store.mute(self.scope, False)
        self.bot.config["qq_plus_one_sessions"].append("qq:GroupMessage:99")
        for mid in ("m4", "m5"):
            await self.emit(mid, [Plain("测试")], group="99")
        for mid in ("m6", "m7"):
            await self.emit(mid, [Plain("密码：合成值")])
        self.send_group_msg.assert_not_awaited()

    async def test_new_topic_during_output_check_cancels_candidate(self):
        await self.emit("m1", [Plain("同一句")])
        checking = asyncio.Event()
        resume = asyncio.Event()

        async def check(*_):
            checking.set()
            await resume.wait()
            return True

        self.bot.output_allowed = check
        pending = asyncio.create_task(self.emit("m2", [Plain("同一句")]))
        await asyncio.wait_for(checking.wait(), 1)
        await self.emit("m3", [Plain("换话题")])
        resume.set()
        await pending
        self.send_group_msg.assert_not_awaited()

    async def test_concurrent_matches_and_ambiguous_delivery_get_one_attempt(self):
        self.send_group_msg.side_effect = TimeoutError()
        await self.emit("m1", [Face(id=14)])
        await asyncio.gather(
            self.emit("m2", [Face(id=14)]),
            self.emit("m3", [Face(id=14)]),
        )
        await self.emit("m4", [Face(id=14)])
        self.send_group_msg.assert_awaited_once()

    async def test_delayed_authorization_does_not_reorder_an_intervening_message(self):
        await self.emit("m1", [Plain("同一句")])
        original_allowed = self.bot.allowed
        waiting, resume = asyncio.Event(), asyncio.Event()

        async def allowed(*args):
            if asyncio.current_task().get_name() == "barrier":
                waiting.set()
                await resume.wait()
            return await original_allowed(*args)

        self.bot.allowed = allowed
        barrier = asyncio.create_task(self.emit("m2", [Plain("另一句")]), name="barrier")
        await asyncio.wait_for(waiting.wait(), 1)
        trailing = asyncio.create_task(self.emit("m3", [Plain("同一句")]))
        await asyncio.sleep(0)
        resume.set()
        await asyncio.gather(barrier, trailing)
        self.send_group_msg.assert_not_awaited()

    async def test_disabled_event_breaks_the_previous_run(self):
        await self.emit("m1", [Plain("同一句")])
        self.bot.config["qq_plus_one_enabled"] = False
        await self.emit("m2", [Plain("另一句")])
        self.bot.config["qq_plus_one_enabled"] = True
        await self.emit("m3", [Plain("同一句")])
        self.send_group_msg.assert_not_awaited()

    async def test_whitelist_revocation_during_final_preferences_read_blocks_send(self):
        reads = 0

        async def read_preferences(**kwargs):
            nonlocal reads
            if kwargs["key"] == "session_plugin_config":
                reads += 1
                if reads == 3:
                    self.native["platform_settings"]["id_whitelist"].clear()
            return {}

        with patch("plugins.deepark_companion.main.sp.get_async", side_effect=read_preferences):
            await self.emit("m1", [Plain("同一句")])
            await self.emit("m2", [Plain("同一句")])
        self.assertEqual(reads, 3)
        self.send_group_msg.assert_not_awaited()

    async def test_plus_one_does_not_consume_or_depend_on_the_hourly_reply_quota(self):
        self.bot.store.policy["group_reply_hourly_limit"] = 1
        self.assertTrue(self.bot.store.reserve_reply(self.scope, time.time()))
        await self.emit("m1", [Plain("同一句")])
        await self.emit("m2", [Plain("同一句")])
        self.send_group_msg.assert_awaited_once()
        reservations = self.bot.store.db.execute("SELECT COUNT(*) FROM reply_reservations").fetchone()[0]
        self.assertEqual(reservations, 1)

    async def test_unique_sessions_still_share_the_qq_group_run(self):
        first = self.event("m1", [Plain("同一句")], user="u1")
        second = self.event("m2", [Plain("同一句")], user="u2")
        first.session_id = "u1_42"
        second.session_id = "u2_42"
        self.native["platform_settings"]["id_whitelist"] = [self.scope]
        self.assertNotEqual(first.unified_msg_origin, second.unified_msg_origin)
        await self.bot.observe_plus_one(first)
        await self.bot.observe_plus_one(second)
        self.send_group_msg.assert_awaited_once()
        for mid, sender in (("m3", "u1"), ("m4", "u2")):
            event = self.event(mid, [Plain("下一句")], user=sender)
            event.session_id = f"{sender}_42"
            await self.bot.observe_plus_one(event)
        self.assertEqual(self.send_group_msg.await_count, 2)
