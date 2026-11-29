"""Real SDK models, fake event transport/provider; never connect to QQ or models."""
import asyncio
import json
import time
import types
import unittest
from unittest.mock import AsyncMock, patch
from astrbot.api.provider import ProviderRequest, LLMResponse
from astrbot.core.message.components import Plain, At
from plugins.deepark_topic_context.main import DeeparkTopicContext
from plugins.deepark_topic_context.core import ProbeSchedule, TopicStore
from plugins.deepark_companion.main import DeeparkCompanion
from tests.integration import test_adapter as companion_fixture


class TopicAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope='qq:GroupMessage:42'
        self.bot=DeeparkTopicContext.__new__(DeeparkTopicContext)
        self.bot.config={'enabled':True,'allowed_sessions':[self.scope],'classifier_provider_id':'fake'}
        self.bot.store=TopicStore(); self.bot.inflight=set()
        self.bot.deferred = {}
        self.addAsyncCleanup(self.bot.terminate)
        self.bot.probes=ProbeSchedule(); self.bot.semaphore=asyncio.Semaphore(2)
        self.native={'platform_settings':{'id_whitelist':['42']},'plugin_set':['*']}
        self.prefs={}
        async def classify(**kw):
            payload=json.loads(kw['prompt'])
            return LLMResponse(role='assistant',completion_text=json.dumps({'messages':[
                {'id':m['id'],'topic':'synthetic game','relation':'main'} for m in payload['messages']]}))
        self.provider=AsyncMock(side_effect=classify)
        self.bot.context=types.SimpleNamespace(get_config=lambda _:self.native,llm_generate=self.provider)
        async def read(**kw):return self.prefs.get(kw['key'],{})
        self.mock=patch('plugins.deepark_topic_context.main.sp.get_async',read)
        self.mock.start();self.addCleanup(self.mock.stop)

    def event(self,mid='1',text='synthetic game question',addressed=False):
        extra={}
        return types.SimpleNamespace(unified_msg_origin=self.scope,get_group_id=lambda:'42',
            get_platform_name=lambda:'aiocqhttp',plugins_name=None,get_sender_id=lambda:'user1',
            get_self_id=lambda:'bot',is_at_or_wake_command=addressed,
            message_obj=types.SimpleNamespace(message_id=mid,message=[Plain(text=text)]+([At(qq='bot')] if addressed else [])),
            set_extra=lambda k,v:extra.update({k:v}),get_extra=lambda k,d=None:extra.get(k,d))

    async def test_observe_and_enrich_preserves_tool_history(self):
        e=self.event(); await self.bot.observe(e)
        req=ProviderRequest(system_prompt='persona',contexts=[{'role':'user','content':'keep'}])
        await self.bot.inject(e,req)
        self.assertIn('synthetic game',req.system_prompt)
        self.assertEqual(req.contexts,[{'role':'user','content':'keep'}])
        self.assertEqual(self.provider.await_count,1)
        prompt=req.system_prompt; await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt,prompt)
        second=ProviderRequest(system_prompt='persona')
        await self.bot.inject(e,second)
        self.assertIn('TOPIC_DATA_JSON',second.system_prompt)

    async def test_sensitive_text_stays_out_of_classification_and_later_replies(self):
        from plugins.deepark_companion.core import SENSITIVE as companion_filter, safe_text
        from plugins.deepark_topic_context.core import SENSITIVE as topic_filter

        self.assertEqual(topic_filter.pattern, companion_filter.pattern)
        self.assertEqual(topic_filter.flags, companion_filter.flags)

        for text in ("api_key: synthetic-only", "密码：模拟文本", "x" * 1001 + " Bearer synthetic-only-token"):
            self.assertIsNone(safe_text(text))
            await self.bot.observe(self.event(text[:20], text))
        self.provider.assert_not_awaited()
        event = self.event("ordinary", "synthetic game question", addressed=True)
        await self.bot.observe(event)
        self.provider.assert_awaited_once()
        payload = json.loads(self.provider.await_args.kwargs["prompt"])
        self.assertEqual([m["id"] for m in payload["messages"]], ["ordinary"])
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(event, req)
        data = json.loads(req.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
        self.assertEqual([m["id"] for m in data["messages"]], ["ordinary"])

    async def test_classifies_throttled_burst_without_another_event(self):
        async def generate(**kwargs):
            rows = json.loads(kwargs["prompt"])["messages"]
            return LLMResponse(role="assistant", completion_text=json.dumps({
                "messages": [
                    {"id": m["id"], "topic": m["text"], "relation": "main"}
                    for m in rows
                ],
            }))

        self.provider.side_effect = generate
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.bot.observe(self.event("start", "game"))
            clock.monotonic.return_value = 2
            for i in range(4):
                event = self.event(str(i), "dinner")
                event.get_sender_id = lambda i=i: str(i % 2)
                await self.bot.observe(event)
            self.provider.assert_awaited_once()
            self.assertIn(self.scope, self.bot.deferred)
            ticks = iter((5, 9, 10))

            async def advance_clock(_delay):
                self.provider.assert_awaited_once()
                clock.monotonic.return_value = next(ticks)

            with patch("plugins.deepark_topic_context.main.asyncio.sleep", advance_clock):
                await asyncio.wait_for(self.bot.deferred[self.scope][2], timeout=1)
        self.assertEqual(self.provider.await_count, 2)
        self.assertEqual(self.bot.store.sessions[self.scope].topic, "dinner")

    async def test_deferred_classification_rechecks_session_permission(self):
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.bot.observe(self.event("seed"))
            clock.monotonic.return_value = 2
            await self.bot.observe(self.event("pending-a"))
            await self.bot.observe(self.event("pending-b"))
            task = self.bot.deferred[self.scope][2]
            self.prefs["session_service_config"] = {"llm_enabled": False}
            clock.monotonic.return_value = 10
            with patch("plugins.deepark_topic_context.main.asyncio.sleep", AsyncMock()):
                await asyncio.wait_for(task, timeout=1)
        self.provider.assert_awaited_once()
        self.assertNotIn(self.scope, self.bot.deferred)
        self.assertNotIn(self.scope, self.bot.store.sessions)

    async def test_forgetting_cancels_a_scheduled_probe(self):
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.bot.observe(self.event("seed"))
            clock.monotonic.return_value = 2
            await self.bot.observe(self.event("pending-a"))
            await self.bot.observe(self.event("pending-b"))
            task = self.bot.deferred[self.scope][2]
            await self.bot.observe(self.event("forget", "/deepark 忘记 全部"))
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.provider.assert_awaited_once()
        self.assertNotIn(self.scope, self.bot.deferred)
        self.assertNotIn(self.scope, self.bot.store.sessions)

    async def test_disabled_and_revoked_authorization(self):
        e=self.event(); self.bot.config['enabled']=False
        await self.bot.observe(e); self.provider.assert_not_awaited()
        self.bot.config['enabled']=True
        await self.bot.observe(e)
        self.native['platform_settings']['id_whitelist']=[]
        req=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt,'persona')
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_unknown_group_private_and_service_disabled(self):
        e=self.event(); e.get_group_id=lambda:''
        await self.bot.observe(e); self.provider.assert_not_awaited()
        e=self.event(); self.prefs['session_service_config']={'llm_enabled':False}
        await self.bot.observe(e); self.provider.assert_not_awaited()
        self.prefs.clear(); self.bot.config['allowed_sessions']=[]
        await self.bot.observe(e); self.provider.assert_not_awaited()

    async def test_explicit_mention_not_companion_wakeup(self):
        e=self.event(addressed=True); await self.bot.observe(e)
        e.is_at_or_wake_command=True
        data=await self.bot.snapshot(e)
        self.assertEqual(data['addressed_id'],'1')
        e=self.event('2'); await self.bot.observe(e)
        e.is_at_or_wake_command=True
        self.assertIsNone((await self.bot.snapshot(e))['addressed_id'])

    async def test_timeout_keeps_context_and_does_not_raise(self):
        self.provider.side_effect=asyncio.TimeoutError
        e=self.event(); await self.bot.observe(e)
        self.assertEqual(len(self.bot.store.sessions[self.scope].messages),1)
        self.assertEqual(self.bot.store.sessions[self.scope].topic,'')

    async def test_revoke_during_provider_call(self):
        async def revoke(**kw):
            self.bot.config['enabled']=False
            return LLMResponse(role='assistant',completion_text='{"messages":[]}')
        self.provider.side_effect=revoke
        await self.bot.observe(self.event())
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_forget_during_provider_call_cannot_restore_state(self):
        async def forget(**kw):
            self.bot.store.forget(self.scope)
            return LLMResponse(role='assistant',completion_text='{"messages":[{"id":"1","topic":"x","relation":"main"}]}')
        self.provider.side_effect=forget
        await self.bot.observe(self.event())
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_duplicate_throttle_and_global_budget(self):
        e=self.event(); await self.bot.observe(e); await self.bot.observe(e)
        await self.bot.observe(self.event('2'))
        self.assertEqual(self.provider.await_count,1)
        # Additional scopes share the same three-call burst.
        now = time.monotonic()
        self.assertTrue(self.bot.probes.reserve("other1",now))
        self.assertTrue(self.bot.probes.reserve("other2",now))
        self.bot.store.forget(self.scope)
        await self.bot.observe(self.event('3'))
        self.assertEqual(self.provider.await_count,1)

    async def test_busy_provider_keeps_waiting_group_priority_without_charging_it(self):
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            for group in ("a", "b", "c"):
                self.assertTrue(self.bot.probes.reserve(group, 0))
            clock.monotonic.return_value = 20
            async with self.bot.semaphore, self.bot.semaphore:
                await self.bot.observe(self.event())
                self.provider.assert_not_awaited()
        self.assertFalse(self.bot.probes.reserve("newer", 30))
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 30.1
            await self.bot.observe(self.event("2"))
        self.provider.assert_awaited_once()

    async def test_forgetting_command_purges_topic(self):
        await self.bot.observe(self.event())
        await self.bot.observe(self.event('2','/deepark 忘记 全部'))
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_bridge_present_absent_and_failure(self):
        companion=DeeparkCompanion.__new__(DeeparkCompanion)
        e=self.event(); self.assertIsNone(await companion.topic_snapshot(e))
        await self.bot.observe(e)
        self.assertEqual((await companion.topic_snapshot(e))['main_topic'],'synthetic game')
        async def fail():raise RuntimeError('synthetic failure')
        e.set_extra('deepark_topic_snapshot',fail)
        self.assertIsNone(await companion.topic_snapshot(e))

    async def test_bridge_supplies_dynamic_decision_history(self):
        companion=DeeparkCompanion.__new__(DeeparkCompanion)
        seen=[]
        async def generate(scope,prompt,*args,**kwargs):seen.append(json.loads(prompt)); return '{"action":"skip"}'
        companion.generate=generate; companion.config={}
        history=[{'subject':'synthetic','text':str(i)} for i in range(25)]
        await companion.participation_decision(self.scope,history,[],{'topic_context':{'main_topic':'x'}})
        self.assertEqual(len(seen[-1]['recent_messages']),25)
        await companion.participation_decision(self.scope,history,[],{})
        self.assertEqual(seen[-1]['recent_messages'], history[-20:])

    async def test_revoked_response_clears_text_tools_and_chain(self):
        e=self.event(); stopped=[]; e.stop_event=lambda:stopped.append(True)
        await self.bot.observe(e)
        req=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,req)
        self.bot.store.forget(self.scope)
        response=LLMResponse(role='assistant',completion_text='stale',tools_call_name=['fake'],tools_call_args=[{}])
        await self.bot.guard_response(e,response)
        self.assertEqual(response.completion_text,'')
        self.assertEqual(response.tools_call_name,[])
        self.assertIsNone(response.result_chain)
        self.assertTrue(stopped)

    async def test_failed_classification_preserves_existing_prompt(self):
        self.provider.side_effect=asyncio.TimeoutError
        e=self.event(); await self.bot.observe(e)
        req=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt,'persona')

    async def test_bot_context_is_request_scoped_and_budgeted(self):
        e=self.event(); await self.bot.observe(e)
        req=ProviderRequest(system_prompt='persona')
        e.set_extra('deepark_topic_bot_context',(req,[{'subject':'@bot','text':'b'*300}]))
        await self.bot.inject(e,req)
        data=json.loads(req.system_prompt.split('TOPIC_DATA_JSON:\n')[1])
        self.assertEqual(data['recent_bot_messages'][0]['text'],'b'*300)
        self.assertLessEqual(sum(len(m['text']) for m in data['messages'])+300,data['metrics']['context_chars'])
        other=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,other)
        data=json.loads(other.system_prompt.split('TOPIC_DATA_JSON:\n')[1])
        self.assertEqual(data['recent_bot_messages'],[])

    async def test_companion_and_topic_inject_once_and_keep_bot_reply(self):
        from pathlib import Path
        import tempfile
        from plugins.deepark_companion.core import Store
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        companion=DeeparkCompanion.__new__(DeeparkCompanion)
        companion.config={'enabled':True,'memory_backend':'local'}
        companion.context=self.bot.context
        companion.store=Store(Path(temp.name)/'test.db'); self.addCleanup(companion.store.close)
        e=self.event(text='unique synthetic human message',addressed=True)
        e.get_message_str=lambda:'unique synthetic human message'
        companion.store.observe(self.scope,'user1','1',e.get_message_str(),time.time())
        companion.store.record_bot(self.scope,'unique synthetic bot answer',time.time())
        await self.bot.observe(e)
        req=ProviderRequest(system_prompt='persona',contexts=[])
        await companion.inject(e,req)
        await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt.count('unique synthetic human message'),1)
        self.assertEqual(req.system_prompt.count('unique synthetic bot answer'),1)
        self.assertEqual(req.system_prompt.count('TOPIC_DATA_JSON'),1)
        self.assertTrue(e.get_extra('enable_streaming') is False)

    async def test_topic_request_respects_companion_history_permission(self):
        from unittest.mock import Mock
        companion = DeeparkCompanion.__new__(DeeparkCompanion)
        companion.context = self.bot.context
        companion.store = Mock()
        companion.store.history.return_value = [{"subject": "@bot", "text": "old bot marker"}]
        for enabled in (False, True):
            with self.subTest(companion_enabled=enabled):
                companion.config = {"enabled": enabled}
                if enabled:
                    self.prefs["session_plugin_config"] = {self.scope: {"disabled_plugins": ["deepark_companion"]}}
                event = self.event(str(enabled), "current side question", addressed=True)
                await self.bot.observe(event)
                request = ProviderRequest(system_prompt="persona", contexts=[])
                await companion.inject(event, request)
                await self.bot.inject(event, request)
                data = json.loads(request.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
                self.assertEqual(data["recent_bot_messages"], [])
                self.assertTrue(any(m["text"] == "current side question" and m["relation"] == "addressed"
                                    for m in data["messages"]))
                companion.store.history.assert_not_called()

    async def test_old_classification_cannot_relabel_new_epoch(self):
        state = self.bot.store.get(self.scope, 0)
        state.observe("seed", "u", "seed", 0)
        state.apply('{"messages":[{"id":"seed","topic":"A","relation":"main"}]}', ["seed"], 0)
        state.observe("same", "u", "old", 1)
        async def late(**kwargs):
            state.observe("new", "v", "new round", state.idle_until+1)
            state.observe("same", "u", "reused id", state.last_seen+1)
            return LLMResponse(role="assistant", completion_text='{"messages":[{"id":"same","topic":"A","relation":"main"}]}')
        self.provider.side_effect = late
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 1
            await self.bot.classify(self.event(),state)
        self.provider.assert_awaited_once()
        self.assertEqual(state.topic, "")
        self.assertEqual(state.messages[-1].relation, "unknown")

    async def test_addressed_request_after_expiry_with_no_budget(self):
        self.bot.config["probes_per_hour"] = 1
        await self.bot.observe(self.event())
        self.bot.store.sessions[self.scope].idle_until = time.monotonic()-1
        e = self.event("2", "Which tea?", addressed=True)
        await self.bot.observe(e)
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(e,req)
        data = json.loads(req.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
        self.assertEqual(data["main_topic"], "")
        self.assertEqual([(m["text"],m["relation"]) for m in data["messages"]], [("Which tea?", "addressed")])
        self.assertEqual(self.provider.await_count, 1)


class TopicParticipationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = companion_fixture.AdapterTests.asyncSetUp
    followup_event = companion_fixture.AdapterTests.followup_event

    async def test_topic_context_keeps_trigger_and_bot_turn_during_parallel_chat(self):
        event, extras = await self.followup_event()
        event.get_extra = lambda key, default=None: extras.get(key, default)
        self.bot.participation_decision = DeeparkCompanion.participation_decision.__get__(self.bot)
        # Parallel chat can arrive during the collection window. The judge
        # must still decide on the original follow-up from u1.
        self.bot.store.observe(self.scope, "u2", "aside", "旁聊：今晚吃什么？", time.time())

        async def topic_snapshot():
            return {
                "main_topic": "游戏美术", "candidate_topic": "", "metrics": {},
                "messages": [
                    {"sender": "u1", "text": "讨论这个角色的皮肤", "relation": "main"},
                    {"sender": "u2", "text": "旁聊：今晚吃什么？", "relation": "aside"},
                ],
            }

        event.set_extra("deepark_topic_snapshot", topic_snapshot)
        calls = []

        async def generate(scope, prompt, *args, **kwargs):
            calls.append(json.loads(prompt))
            return '{"action":"followup","addressed":0.65,"interest":0.1,"value":0.1,"interruption":0.2}'

        self.bot.generate = generate
        self.assertTrue(await self.bot.maybe_participate(event))
        self.assertTrue(extras["deepark_followup"])
        self.assertEqual(len(calls), 1)
        payload = calls[0]
        self.assertEqual(payload["current_message"], {"subject": "u1", "text": "为什么这么说？"})
        self.assertEqual(payload["recent_messages"][-1]["relation"], "aside")
        self.assertEqual(payload["hints"]["topic_context"]["main_topic"], "游戏美术")
        self.assertEqual(payload["hints"]["recent_bot_messages"], [
            {"subject": "@bot", "text": "我觉得阿米娅这个皮肤挺好看"},
        ])

    async def test_forget_during_topic_lookup_skips_decision(self):
        event, extras = await self.followup_event()
        event.get_extra = lambda key, default=None: extras.get(key, default)
        judge = AsyncMock(return_value="followup")
        self.bot.participation_decision = judge

        async def topic_snapshot():
            self.bot.store.forget(self.scope, "u1", None, time.time())
            return {"main_topic": "stale topic", "messages": []}

        event.set_extra("deepark_topic_snapshot", topic_snapshot)
        self.assertFalse(await self.bot.maybe_participate(event))
        judge.assert_not_awaited()
        self.assertFalse(event.is_at_or_wake_command)
