# -*- coding: utf-8 -*-
"""Drive real plugin _llm_generate into SQLite, then read through exposed UI API."""
from __future__ import annotations
import asyncio
from types import SimpleNamespace as NS
import test_activity_rhythm as ar


def _ready(monkeypatch, tmp_path, generate, *, costs=("2", "0.5", "8"), timeout=0.05):
    plugin, box = ar.make_plugin(monkeypatch)
    plugin._data_dir = tmp_path
    plugin.config.llm = NS(enabled=True, daily_limit=40, timeout_seconds=timeout,
        usage_cost_input=costs[0], usage_cost_cached=costs[1], usage_cost_output=costs[2],
        task_for=lambda kind: {"polish": "utils", "planner": "planner", "utils": "utils"}[kind])
    async def no_background(prompt):
        return ""
    plugin._background_supplement = no_background
    plugin.ctx.llm = NS(generate=generate)
    plugin._reset_usage()
    return plugin


def test_live_call_success_is_billed_from_reported_tokens_and_local_rates(monkeypatch, tmp_path):
    calls = []
    async def generate(prompt, task_name=""):
        calls.append((prompt, task_name))
        return {"success": True, "response": "刚出锅的酸菜鱼，热气糊眼镜了。", "model_name": "real-model",
                "prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500,
                "prompt_cache_hit_tokens": 200}
    plugin = _ready(monkeypatch, tmp_path, generate)
    try:
        text = asyncio.run(plugin._llm_generate("写晚饭", "utils"))
        assert text.startswith("刚出锅") and calls and calls[0][1] == "utils"
        api = asyncio.run(plugin.ui_token_usage())
        assert api["ok"] is True and api["range_days"] == 14
        s = api["summary"]
        assert s["calls"] == 1 and s["ok_calls"] == 1 and s["error_calls"] == 0
        assert (s["input_tokens"], s["output_tokens"], s["total_tokens"], s["cached_tokens"]) == (1000, 500, 1500, 200)
        assert s["known_cache_calls"] >= 1 and s["estimated_cost_yuan"] is not None
        assert float(s["estimated_cost_yuan"]) > 0
        row = api["recent"][0]
        assert row["feature"] == "polish" and row["label"] == "表达润色"
        assert row["status"] == "ok" and row["model"] == "real-model"
        assert row["prompt_tokens"] == 1000 and row["completion_tokens"] == 500 and row["total_tokens"] == 1500
        assert api["by_feature"][0]["feature"] == "polish" and api["by_feature"][0]["calls"] == 1
        assert len(api["by_day"]) == 1 and api["by_day"][0]["total_tokens"] == 1500
    finally:
        plugin._close_usage()


def test_error_and_unreported_usage_stay_visible_not_fake_zero_cost(monkeypatch, tmp_path):
    replies = iter([
        {"success": False, "error": "provider quota", "model_name": "m", "prompt_tokens": 100, "total_tokens": 100},
        {"success": True, "response": "照样能写，但宿主没给用量"},
    ])
    async def generate(prompt, task_name=""):
        return next(replies)
    plugin = _ready(monkeypatch, tmp_path, generate)
    try:
        try:
            asyncio.run(plugin._llm_generate("a", "planner"))
            assert False, "provider error must still raise"
        except RuntimeError as exc:
            assert "provider quota" in str(exc)
        assert asyncio.run(plugin._llm_generate("b", "utils")).startswith("照样")
        api = asyncio.run(plugin.ui_token_usage())
        s = api["summary"]
        assert s["calls"] == 2 and s["ok_calls"] == 1 and s["error_calls"] == 1
        assert s["unknown_usage_calls"] == 1 and s["unpriced_calls"] >= 1
        statuses = {row["feature"]: row for row in api["recent"]}
        assert statuses["narrative"]["status"] == "error" and statuses["narrative"]["total_tokens"] == 100
        missing = statuses["polish"]
        assert missing["status"] == "ok" and missing["total_tokens"] is None and missing["prompt_tokens"] is None
    finally:
        plugin._close_usage()


def test_timeout_invalid_and_daily_limit_are_accounted_as_actual_attempts(monkeypatch, tmp_path):
    async def slow(prompt, task_name=""):
        await asyncio.sleep(0.08)
        return {"success": True, "response": "太晚"}
    plugin = _ready(monkeypatch, tmp_path, slow, timeout=0.01)
    try:
        try:
            asyncio.run(plugin._llm_generate("a", "utils"))
            assert False
        except asyncio.TimeoutError:
            pass
        api = asyncio.run(plugin.ui_token_usage())
        assert api["summary"]["calls"] == 1 and api["summary"]["unknown_usage_calls"] == 1
        assert api["recent"][0]["status"] == "timeout" and api["recent"][0]["total_tokens"] is None
        assert api["summary"]["estimated_cost_yuan"] is None
    finally:
        plugin._close_usage()


def test_unset_or_partial_rates_keep_tokens_but_never_invent_price(monkeypatch, tmp_path):
    async def generate(prompt, task_name=""):
        return {"success": True, "response": "ok", "model_name": "m", "prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
    plugin = _ready(monkeypatch, tmp_path, generate, costs=("2", "", "8"))
    try:
        assert asyncio.run(plugin._llm_generate("a")) == "ok"
        api = asyncio.run(plugin.ui_token_usage())
        assert api["summary"]["total_tokens"] == 30 and api["summary"]["estimated_cost_yuan"] is None
        assert api["recent"][0]["estimated_cost_yuan"] is None
        assert "未配置" in api["summary"]["pricing_version"]
    finally:
        plugin._close_usage()


def test_usage_api_is_read_only_after_ledger_closed_and_after_close_world_still_ok(monkeypatch, tmp_path):
    async def generate(prompt, task_name=""):
        return {"success": True, "response": "ok", "model_name": "m", "prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}
    plugin = _ready(monkeypatch, tmp_path, generate)
    try:
        asyncio.run(plugin._llm_generate("a"))
        before = plugin.world.state.to_dict()
        one = asyncio.run(plugin.ui_token_usage())
        two = asyncio.run(plugin.ui_token_usage())
        assert one["summary"]["calls"] == two["summary"]["calls"] == 1
        assert plugin.world.state.to_dict() == before
    finally:
        plugin._close_usage()
    assert asyncio.run(plugin.ui_token_usage())["ok"] is False
    assert ar.plugin_mod.MaiStudentPlugin() is not None

def test_only_this_plugins_model_calls_enter_the_ledger(monkeypatch, tmp_path):
    calls = []
    async def generate(prompt, task_name=''):
        calls.append((prompt, task_name))
        return {'success': True, 'response': '写好了', 'model_name': 'shared-model',
                'prompt_tokens': 100, 'completion_tokens': 50, 'total_tokens': 150}
    plugin = _ready(monkeypatch, tmp_path, generate)
    try:
        assert asyncio.run(plugin._llm_generate('插件自己的表达任务', 'planner')) == '写好了'
        # 同一宿主模型对象也被别的模块直接调用。它走宿主自己的统计，不该混入本账本。
        assert asyncio.run(plugin.ctx.llm.generate('宿主回复器等其他来源', task_name='replyer'))['response'] == '写好了'
        assert calls == [('插件自己的表达任务', 'planner'), ('宿主回复器等其他来源', 'replyer')]
        api = asyncio.run(plugin.ui_token_usage())
        assert api['ok'] is True
        assert api['summary']['calls'] == 1 and api['summary']['total_tokens'] == 150
        assert [x['feature'] for x in api['by_feature']] == ['narrative']
        assert len(api['recent']) == 1 and api['recent'][0]['task_name'] == 'planner'
        assert all(x['model'] == 'shared-model' for x in api['recent'])
    finally:
        plugin._close_usage()

def test_optional_external_model_usage_is_counted_when_plugin_makes_the_call(monkeypatch, tmp_path):
    import json
    from core.online_search import OnlineSearchClient, OnlineSearchConfig
    async def generate(prompt, task_name=''):
        return {'success': True, 'response': '麦麦自己的正文', 'model_name': 'host-model', 'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}
    class FakeResponse:
        status_code = 200
        def json(self):
            return {'model': 'provider-returned-model',
                    'choices': [{'message': {'content': json.dumps({'results': [{'title': '食堂夜宵窗口', 'url': 'https://example.test/menu', 'summary': '测试摘要'}]}, ensure_ascii=False)}}],
                    'usage': {'prompt_tokens': 321, 'completion_tokens': 45, 'total_tokens': 366, 'prompt_tokens_details': {'cached_tokens': 21}}}
    class FakeHttp:
        def __init__(self): self.requests = []
        async def post(self, url, headers=None, json=None): self.requests.append((url, headers, json)); return FakeResponse()
    plugin = _ready(monkeypatch, tmp_path, generate)
    try:
        async def scenario():
            assert await plugin._llm_generate('写正文', 'utils') == '麦麦自己的正文'
            http = FakeHttp()
            cfg = OnlineSearchConfig(enabled=True, use_host_tools=False, use_installed_plugins=False, external_enabled=True, api_base='https://example.test/v1', api_key='test-secret-value', model='requested-external-model')
            client = OnlineSearchClient(cfg, plugin=plugin, http_client=http)
            try:
                found, why = await client._external_search('学校食堂 推荐', 2)
            finally:
                await client.aclose()
            assert found and len(found) == 1 and why == ''
            assert len(http.requests) == 1 and http.requests[0][0] == 'https://example.test/v1/chat/completions'
            assert http.requests[0][2]['model'] == 'requested-external-model'
        asyncio.run(scenario())
        api = asyncio.run(plugin.ui_token_usage())
        s = api['summary']
        assert s['calls'] == 2 and s['total_tokens'] == 381 and s['cached_tokens'] == 21
        by = {row['feature']: row for row in api['by_feature']}
        assert set(by) == {'polish', 'online'} and by['online']['label'] == '联网补充'
        assert by['online']['total_tokens'] == 366 and by['online']['calls'] == 1
        online = next(x for x in api['recent'] if x['feature'] == 'online')
        assert online['status'] == 'ok' and online['prompt_tokens'] == 321 and online['completion_tokens'] == 45
        assert online['model'] == 'provider-returned-model' and online['task_name'] == 'online'
        assert api['recent'] and all('test-secret-value' not in json.dumps(x, ensure_ascii=False) for x in api['recent'])
    finally:
        plugin._close_usage()
