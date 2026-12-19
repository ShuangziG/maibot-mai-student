# -*- coding: utf-8 -*-
"""用量账本的真实接线与只读 WebUI 契约。

只使用临时 SQLite、显式注入的本地估算单价和离线 SDK 替身；不访问宿主配置、
真实模型或网络，不推进世界。API 名称/版本元数据形状对照已安装 SDK 的
API 装饰器与 collect_components；未在真实 Runner 中加载插件。
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
import inspect
import json
from pathlib import Path
import sqlite3
import sys
import types
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
MODULE_NAME = "maibot_student_life_usage_integration_test"


def _load_modules():
    """在私有模块名下装配真实插件代码，只在导入期间替换 SDK 替身。

    其它测试会先往 sys.modules 放只有空壳 PluginConfigBase / 不保存元数据的 API
    stub。直接复用会把真实配置类退化成无字段对象，也会丢掉 API 名称/版本。
    这里临时安装保真替身，加载完立刻恢复原 sys.modules；本文件模块保留对替身
    对象的引用，因此既不受收集顺序影响，也不把替身泄漏给其它测试。
    """
    from pydantic import BaseModel, ConfigDict, Field

    sdk = types.ModuleType("maibot_sdk")

    class PluginConfigBase(BaseModel):
        model_config = ConfigDict(validate_assignment=True, extra="ignore")

    class MaiBotPlugin:
        def __init__(self):
            self.config = None
            self.ctx = None

    def API(name, description="", version="1", public=False, **metadata):
        def decorator(fn):
            fn.__api_name__ = name
            fn.__maibot_component_info__ = SimpleNamespace(
                name=name,
                description=description,
                version=str(version or "1").strip() or "1",
                public=bool(public),
                metadata=metadata,
                type=SimpleNamespace(value="api"),
            )
            return fn

        return decorator

    def HookHandler(*args, **kwargs):
        return lambda fn: fn

    sdk.Field = Field
    sdk.PluginConfigBase = PluginConfigBase
    sdk.MaiBotPlugin = MaiBotPlugin
    sdk.HookHandler = HookHandler
    sdk.API = API
    sdk_types = types.ModuleType("maibot_sdk.types")
    sdk_types.ErrorPolicy = SimpleNamespace(SKIP="skip")
    sdk_types.HookMode = SimpleNamespace(BLOCKING="blocking", OBSERVE="observe")
    sdk_types.HookOrder = SimpleNamespace(LATE="late")
    sdk.types = sdk_types

    sdk_names = ("maibot_sdk", "maibot_sdk.types")
    previous = {name: sys.modules.get(name) for name in sdk_names}
    sys.modules["maibot_sdk"] = sdk
    sys.modules["maibot_sdk.types"] = sdk_types
    try:
        if MODULE_NAME not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                MODULE_NAME,
                ROOT / "__init__.py",
                submodule_search_locations=[str(ROOT)],
            )
            assert spec and spec.loader
            package = importlib.util.module_from_spec(spec)
            sys.modules[MODULE_NAME] = package
            spec.loader.exec_module(package)

        plugin = importlib.import_module(MODULE_NAME + ".plugin")
        config = importlib.import_module(MODULE_NAME + ".config")
        usage = importlib.import_module(MODULE_NAME + ".core.llm_usage")
    finally:
        for name in sdk_names:
            prior = previous[name]
            if prior is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prior
    return plugin, config, usage


plugin_mod, config_mod, usage_mod = _load_modules()

HANG = object()
TZ8 = timezone(timedelta(hours=8))


class FakeHostLLM:
    """只模拟 ctx.llm.generate 的返回/异常；不假装跑过宿主 SDK 路由。"""

    def __init__(self):
        self.outcomes = deque()
        self.calls = []
        self.entered = None

    def enqueue(self, *outcomes):
        self.outcomes.extend(outcomes)

    async def generate(self, prompt, *, task_name=None):
        self.calls.append({"prompt": prompt, "task_name": task_name})
        outcome = self.outcomes.popleft()
        if outcome is HANG:
            if self.entered is not None:
                self.entered.set()
            await asyncio.sleep(60)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def wired(tmp_path):
    p = plugin_mod.MaiStudentPlugin()
    p.config = config_mod.MaiStudentConfig()
    p.world = None
    p._persona = plugin_mod.PersonaProfile()
    p._online = None
    p._data_dir = tmp_path
    fake = FakeHostLLM()
    p.ctx = SimpleNamespace(llm=fake)
    p._reset_usage()
    try:
        yield p, fake
    finally:
        p._close_usage()


def set_prices(p, input_rate, cached_rate, output_rate):
    cfg = p.config.llm
    cfg.usage_cost_input = input_rate
    cfg.usage_cost_cached = cached_rate
    cfg.usage_cost_output = output_rate


def rows_oldest_first(p):
    return list(reversed(p._usage.recent(100)))


def test_config_prices_need_three_explicit_values_and_versions_are_frozen(tmp_path):
    p = plugin_mod.MaiStudentPlugin()
    p.config = config_mod.MaiStudentConfig()
    p._data_dir = tmp_path

    cfg = p.config.llm
    assert (cfg.usage_cost_input, cfg.usage_cost_cached, cfg.usage_cost_output) == ("", "", "")
    assert p._local_price_table() is None

    # 缺任意一项，以及非法数字，都不会暗中借用宿主价格或默认成 0。
    for values in (("2", "", ""), ("2", "0.5", ""), ("", "0.5", "8"),
                   ("-1", "0.5", "8"), ("NaN", "0.5", "8"), ("2", "Infinity", "8"),
                   ("2", "不能估价", "8")):
        set_prices(p, *values)
        assert p._local_price_table() is None, values

    set_prices(p, "2.00", " .500 ", "8")
    table = p._local_price_table()
    assert table == {
        "version": "本地估算-输入2-缓存0.5-输出8",
        "currency": "CNY",
        "rules": [{
            "task": "*", "model": "*", "priority": 0,
            "input_per_million": "2",
            "cache_input_per_million": "0.5",
            "output_per_million": "8",
        }],
    }

    try:
        p._reset_usage()
        assert p._usage is not None
        assert (tmp_path / "usage.sqlite3").is_file()
        versions = p._usage.price_versions()
        assert [v["version"] for v in versions] == ["本地估算-输入2-缓存0.5-输出8"]
        assert versions[0]["currency"] == "CNY"
        assert versions[0]["snapshot"]["rules"][0]["input_per_million"] == "2"

        # 相同价目重载（例如配置热更新）允许；内容改了必须形成新版本。
        first = p._usage
        p._reset_usage()
        assert p._usage is not None and p._usage is not first
        assert [v["version"] for v in p._usage.price_versions()] == ["本地估算-输入2-缓存0.5-输出8"]

        p.config.llm.usage_cost_output = "9"
        p._reset_usage()
        versions = p._usage.price_versions()
        assert [v["version"] for v in versions] == [
            "本地估算-输入2-缓存0.5-输出8",
            "本地估算-输入2-缓存0.5-输出9",
        ]
        old = next(v for v in versions if v["version"].endswith("输出8"))
        assert old["snapshot"]["rules"][0]["output_per_million"] == "8"
    finally:
        p._close_usage()
    assert p._usage is None


def test_three_zero_prices_are_explicit_free_not_missing(tmp_path):
    p = plugin_mod.MaiStudentPlugin()
    p.config = config_mod.MaiStudentConfig()
    p._data_dir = tmp_path
    set_prices(p, "0", "0", "0")
    table = p._local_price_table()
    assert table is not None
    assert table["version"] == "本地估算-输入0-缓存0-输出0"
    assert [table["rules"][0][name] for name in (
        "input_per_million", "cache_input_per_million", "output_per_million")] == ["0", "0", "0"]


def test_wiring_success_cache_cost_and_alias_without_storing_content(wired, tmp_path):
    p, fake = wired
    set_prices(p, "2", "0.5", "8")
    p._reset_usage()
    alias = "配置别名-不是供应商原始模型ID"
    prompt = "请生成今天的校园叙事。PROMPT_SECRET_ALPHA"
    result_text = "晚自习后，她绕操场慢跑了一圈。RESPONSE_SECRET_BETA"
    raw = {
        "success": True,
        "response": "  " + result_text + "  ",
        "reasoning": "REASONING_SECRET_GAMMA",
        "model_name": alias,
        "model": alias,  # SDK 对 result.model 的兼容补充，与 model_name 相同
        "prompt_tokens": 1000,
        "completion_tokens": 250,
        "total_tokens": 1250,
        "prompt_cache_hit_tokens": 400,
        "prompt_cache_miss_tokens": 600,
    }
    fake.enqueue(raw)

    assert asyncio.run(p._llm_generate(prompt, task_name="planner")) == result_text
    assert fake.calls and fake.calls[0]["task_name"] == "planner"
    assert prompt in fake.calls[0]["prompt"]
    rows = p._usage.recent(10)
    assert len(rows) == 1
    row = rows[0]

    assert row["status"] == "ok"
    assert row["feature"] == "narrative" and row["task_name"] == "planner"
    assert row["returned_model"] == alias
    assert row["requested_model"] in ("", None)  # 这次没有另外指定请求模型
    assert isinstance(row["elapsed_ms"], int) and row["elapsed_ms"] >= 0
    assert row["at_local"].endswith("+08:00") or row["at_utc"].endswith("+00:00")
    datetime.fromisoformat(row["at_utc"])
    local = datetime.fromisoformat(row["at_local"])
    assert local.utcoffset() is not None
    assert row["local_date"] == local.date().isoformat()
    assert row["tz_offset_minutes"] == int(local.utcoffset().total_seconds() // 60)

    assert row["usage_known"] is True
    assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"]) == (1000, 250, 1250)
    assert (row["cache_hit_tokens"], row["cache_miss_tokens"], row["cache_state"]) == (400, 600, "split")
    # 400*.5 + 600*2 + 250*8 = 3400 微元 = 0.003400 元；只是这份本地价目的估算。
    assert row["cost_status"] == "estimated" and row["estimated"] is True
    assert row["currency"] == "CNY" and row["cost_micros"] == 3400
    assert row["estimated_cost"] == "0.003400"
    assert row["price_version"] == "本地估算-输入2-缓存0.5-输出8"
    assert row["pricing_basis"] == "reported_cache_split"
    assert row["input_cost_micros"] == 1400 and row["output_cost_micros"] == 2000
    assert row["price_snapshot"]["billing"] == {"cache_hit_tokens": 400, "cache_miss_tokens": 600}

    # 公开记录只含计量；即使直接翻库也不应出现提示词、返回正文或推理正文。
    assert "response" not in row["raw_usage"] and "reasoning" not in row["raw_usage"]
    assert "PROMPT_SECRET_ALPHA" not in json.dumps(row, ensure_ascii=False)
    assert "RESPONSE_SECRET_BETA" not in json.dumps(row, ensure_ascii=False)
    assert "REASONING_SECRET_GAMMA" not in json.dumps(row, ensure_ascii=False)
    conn = sqlite3.connect(tmp_path / "usage.sqlite3")
    try:
        dump = json.dumps(conn.execute("SELECT * FROM llm_calls").fetchall(), ensure_ascii=False)
    finally:
        conn.close()
    for secret in ("PROMPT_SECRET_ALPHA", "RESPONSE_SECRET_BETA", "REASONING_SECRET_GAMMA"):
        assert secret not in dump
    assert alias in dump  # 保存的是响应别名，供核对；未伪造或推断底层供应商模型名。


def test_wiring_missing_usage_true_zero_and_total_only_are_distinct(wired):
    p, fake = wired
    set_prices(p, "2", "0.5", "8")
    p._reset_usage()
    alias = "本地路由别名"

    # 1. 宿主拿不到 provider usage 时，真实成功响应仍可能带五项全零；不能记成免费。
    fake.enqueue({
        "success": True, "response": "有正文但上游没报用量", "reasoning": "",
        "model_name": alias, "model": alias,
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 0,
    })
    assert asyncio.run(p._llm_generate("略", task_name="utils")) == "有正文但上游没报用量"

    # 2. 只有明确上报标志为 True 的全零才确认是真实零用量、零缓存命中。
    #    Host 正常扁平返回不透传这个标志；此分支是账本对未来 adapter 的兼容。
    fake.enqueue({
        "success": True, "response": "确实零用量的兼容样例", "model_name": alias,
        "prompt_cache_reported": True,
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 0,
    })
    assert asyncio.run(p._llm_generate("略", task_name="planner")) == "确实零用量的兼容样例"

    # 3. 只有 total 就是只知道 total；不反推输入/输出，也不能套用输入输出单价。
    fake.enqueue({"success": True, "response": "只有总用量", "model_name": alias, "total_tokens": 321})
    assert asyncio.run(p._llm_generate("略", task_name="自定义任务")) == "只有总用量"

    # 4. 完全没有 usage 字段（provider 原始形态）同样是未知。
    fake.enqueue({"success": True, "response": "没有计量字段", "model_name": alias})
    assert asyncio.run(p._llm_generate("略", task_name="utils")) == "没有计量字段"

    rows = rows_oldest_first(p)
    assert len(rows) == 4
    missing, true_zero, total_only, no_fields = rows

    assert missing["status"] == "ok" and missing["feature"] == "polish"
    assert missing["usage_known"] is False and missing["cache_state"] == "unknown"
    assert all(missing[k] is None for k in (
        "prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens", "cache_miss_tokens"))
    assert missing["raw_usage"]["missing_usage_inferred"] is True
    assert missing["cost_status"] == "unpriced" and missing["estimated"] is False
    assert missing["cost_micros"] is None and missing["estimated_cost"] is None
    assert missing["pricing_basis"] == "usage_missing"
    # 原始双零留在诊断快照，不污染规范化计量或费用。
    assert missing["raw_usage"]["prompt_tokens"] == 0 and missing["raw_usage"]["prompt_cache_hit_tokens"] == 0

    assert true_zero["status"] == "ok" and true_zero["feature"] == "narrative"
    assert true_zero["usage_known"] is True and true_zero["cache_state"] == "known"
    assert all(true_zero[k] == 0 for k in (
        "prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens", "cache_miss_tokens"))
    assert true_zero["cost_status"] == "estimated" and true_zero["estimated"] is True
    assert true_zero["cost_micros"] == 0 and true_zero["estimated_cost"] == "0.000000"
    assert true_zero["price_version"] == "本地估算-输入2-缓存0.5-输出8"

    assert total_only["status"] == "ok" and total_only["feature"] == "other"
    assert total_only["task_name"] == "自定义任务"
    assert total_only["usage_known"] is True and total_only["cache_state"] == "unknown"
    assert total_only["total_tokens"] == 321
    assert total_only["prompt_tokens"] is None and total_only["completion_tokens"] is None
    assert total_only["cache_hit_tokens"] is None and total_only["cache_miss_tokens"] is None
    assert total_only["cost_status"] == "unpriced" and total_only["estimated"] is False
    assert total_only["cost_micros"] is None and total_only["estimated_cost"] is None
    assert total_only["pricing_basis"] == "usage_missing"

    assert no_fields["status"] == "ok" and no_fields["usage_known"] is False
    assert no_fields["cost_status"] == "unpriced" and no_fields["cost_micros"] is None

    totals = p._usage.summary(date=missing["local_date"])
    assert totals["calls"] == 4 and totals["ok_calls"] == 4 and totals["error_calls"] == 0
    assert totals["known_calls"] == 2 and totals["unknown_usage_calls"] == 2
    assert (totals["input_tokens"], totals["output_tokens"], totals["total_tokens"]) == (0, 0, 321)
    assert totals["known_cache_calls"] == 1 and totals["known_cost_calls"] == 1
    assert totals["unpriced_calls"] == 3 and totals["cost_micros"] == 0
    assert totals["estimated_cost"] == "0.000000"


def test_wiring_provider_failure_invalid_results_and_missing_dict(wired):
    p, fake = wired
    set_prices(p, "2", "0.5", "8")
    p._reset_usage()
    alias = "错误响应别名"
    fake.enqueue(
        {
            "success": False, "error": "upstream 503 busy", "model_name": alias,
            "prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105,
            "prompt_cache_hit_tokens": 20, "prompt_cache_miss_tokens": 80,
        },
        {
            "success": True, "response": "   ", "model_name": alias,
            "prompt_tokens": 30, "completion_tokens": 2, "total_tokens": 32,
            "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 20,
        },
        ["不是字典", "没有可抽取的 usage"],
        {"success": False, "error": "credentials rejected", "model_name": alias},
    )
    with pytest.raises(RuntimeError, match="upstream 503 busy"):
        asyncio.run(p._llm_generate("失败样例", task_name="planner"))
    with pytest.raises(RuntimeError, match="没有可用文本"):
        asyncio.run(p._llm_generate("空响应样例", task_name="utils"))
    with pytest.raises(RuntimeError, match="不是字典"):
        asyncio.run(p._llm_generate("非字典样例", task_name="utils"))
    with pytest.raises(RuntimeError, match="credentials rejected"):
        asyncio.run(p._llm_generate("无计量失败样例", task_name="分类任务"))

    assert len(fake.calls) == 4
    rows = rows_oldest_first(p)
    assert len(rows) == 4
    failed_with_usage, invalid_with_usage, invalid_type, failed_unknown = rows

    # 失败不能洗掉已经真实返回的 usage；显式 error 状态优先，仍可本地估算。
    assert failed_with_usage["status"] == "error" and failed_with_usage["feature"] == "narrative"
    assert "upstream 503 busy" in failed_with_usage["error_summary"]
    assert failed_with_usage["usage_known"] is True
    assert (failed_with_usage["prompt_tokens"], failed_with_usage["completion_tokens"],
            failed_with_usage["total_tokens"]) == (100, 5, 105)
    assert (failed_with_usage["cache_hit_tokens"], failed_with_usage["cache_miss_tokens"],
            failed_with_usage["cache_state"]) == (20, 80, "split")
    # 20*.5 + 80*2 + 5*8 = 10 + 160 + 40 = 210 微元。
    assert failed_with_usage["cost_micros"] == 210 and failed_with_usage["estimated_cost"] == "0.000210"
    assert failed_with_usage["cost_status"] == "estimated"
    assert failed_with_usage["returned_model"] == alias

    assert invalid_with_usage["status"] == "invalid" and invalid_with_usage["feature"] == "polish"
    assert "error_summary" in invalid_with_usage
    assert invalid_with_usage["usage_known"] is True
    # 10*.5 + 20*2 + 2*8 = 5 + 40 + 16 = 61 微元。
    assert invalid_with_usage["cost_micros"] == 61 and invalid_with_usage["estimated_cost"] == "0.000061"
    assert invalid_with_usage["cost_status"] == "estimated"

    assert invalid_type["status"] == "invalid" and invalid_type["feature"] == "polish"
    assert invalid_type["usage_known"] is False and invalid_type["cache_state"] == "unknown"
    assert invalid_type["returned_model"] in ("", None)
    assert invalid_type["cost_status"] == "unpriced" and invalid_type["cost_micros"] is None

    assert failed_unknown["status"] == "error" and failed_unknown["feature"] == "other"
    assert failed_unknown["usage_known"] is False
    assert failed_unknown["raw_usage"] == {}
    assert failed_unknown["cost_status"] == "unpriced" and failed_unknown["cost_micros"] is None
    assert failed_unknown["estimated_cost"] is None

    totals = p._usage.summary(date=rows[0]["local_date"])
    assert totals["calls"] == 4 and totals["ok_calls"] == 0 and totals["error_calls"] == 4
    assert totals["known_calls"] == 2 and totals["unknown_usage_calls"] == 2
    assert totals["known_cost_calls"] == 2 and totals["unpriced_calls"] == 2
    assert totals["cost_micros"] == 271 and totals["estimated_cost"] == "0.000271"


def test_wiring_timeout_and_task_cancel_leave_terminal_records(wired):
    p, fake = wired
    set_prices(p, "2", "0.5", "8")
    p._reset_usage()
    # 生产配置下限是 3 秒；只为单测缩短实例值，真走 wait_for 而非直接抛异常。
    object.__setattr__(p.config.llm, "timeout_seconds", 0.02)
    assert p.config.llm.timeout_seconds == pytest.approx(0.02)

    fake.enqueue(HANG)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(p._llm_generate("慢请求", task_name="utils"))

    async def cancel_scenario():
        fake.entered = asyncio.Event()
        task = asyncio.create_task(p._llm_generate("取消我", task_name="planner"))
        await fake.entered.wait()
        await asyncio.sleep(0.01)  # 确认已进入模型调用等待，而非排队于日额度检查
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    fake.enqueue(HANG)
    asyncio.run(cancel_scenario())

    assert len(fake.calls) == 2
    rows = rows_oldest_first(p)
    assert len(rows) == 2
    timeout_row, cancel_row = rows
    assert timeout_row["status"] == "timeout" and timeout_row["feature"] == "polish"
    assert timeout_row["task_name"] == "utils"
    assert timeout_row["usage_known"] is False and timeout_row["cache_state"] == "unknown"
    assert all(timeout_row[k] is None for k in (
        "prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens", "cache_miss_tokens"))
    assert timeout_row["cost_status"] == "unpriced" and timeout_row["cost_micros"] is None
    assert timeout_row["estimated_cost"] is None and timeout_row["estimated"] is False
    assert isinstance(timeout_row["elapsed_ms"], int) and timeout_row["elapsed_ms"] >= 0

    assert cancel_row["status"] == "cancelled" and cancel_row["feature"] == "narrative"
    assert cancel_row["task_name"] == "planner"
    assert cancel_row["usage_known"] is False and cancel_row["cache_state"] == "unknown"
    assert cancel_row["cost_status"] == "unpriced" and cancel_row["cost_micros"] is None
    assert cancel_row["estimated_cost"] is None and cancel_row["estimated"] is False

    totals = p._usage.summary(date=rows[0]["local_date"])
    assert totals["calls"] == 2 and totals["ok_calls"] == 0 and totals["error_calls"] == 2
    assert totals["unknown_usage_calls"] == 2 and totals["known_cost_calls"] == 0
    assert totals["unpriced_calls"] == 2
    assert totals["cost_micros"] is None and totals["estimated_cost"] is None


def test_daily_limit_guard_does_not_fabricate_a_model_call(wired):
    p, fake = wired
    p.config.llm.daily_limit = 1
    fake.enqueue({"success": True, "response": "第一次成功", "total_tokens": 42})
    assert asyncio.run(p._llm_generate("第一次")) == "第一次成功"
    with pytest.raises(RuntimeError, match="今日 LLM 额度已用完"):
        asyncio.run(p._llm_generate("第二次应当在调用前被拦住"))
    assert len(fake.calls) == 1 and fake.outcomes == deque()
    rows = p._usage.recent(10)
    assert len(rows) == 1 and rows[0]["total_tokens"] == 42 and rows[0]["status"] == "ok"


def test_webui_registers_the_usage_page_and_readonly_api_without_ledger(wired):
    p, fake = wired
    assert inspect.iscoroutinefunction(p.ui_token_usage)
    found = None
    for attr_name in dir(p):
        attr = getattr(p, attr_name)
        info = getattr(attr, "__maibot_component_info__", None)
        if info is not None and info.name == "ui_token_usage":
            found = (attr_name, info)
            break
    assert found is not None, "真实接口应带 SDK API 装饰元数据"
    handler_name, info = found
    assert handler_name == "ui_token_usage" and info.type.value == "api"
    assert info.version == "1" and info.description
    assert "近 14 天" in info.description and "最近 30 笔" in info.description

    manifest = json.loads((ROOT / "webui.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 2
    assert "custom_pages" in manifest["required_capabilities"]
    pages = {page["id"]: page for page in manifest["pages"]}
    assert "usage" in pages
    page = pages["usage"]
    assert page["title"] == "Token 用量小账本"
    assert page["mode"] == "custom" and page["layout"] == "document"
    entry = ROOT / page["entry"]
    assert entry.is_file(), page["entry"]
    page_source = entry.read_text(encoding="utf-8")
    assert 'query("usage"' in page_source or "query('usage'" in page_source
    query = page["queries"]["usage"]
    assert query["api"] == info.name and str(query["version"]) == info.version
    assert not query.get("actions") and not query.get("parameters")
    assert set(page.get("actions", {})) == set()

    marker = SimpleNamespace(name="只读世界哨兵")
    p.world = marker
    response = asyncio.run(p.ui_token_usage())
    json.dumps(response, ensure_ascii=False)  # 必须可直接交给宿主/页面的 JSON 边界
    assert p.world is marker and fake.calls == []
    assert set(response) == {"ok", "generated_at", "range_days", "summary",
                             "by_feature", "by_day", "recent"}
    assert response["ok"] is True and response["range_days"] == 14
    generated = datetime.fromisoformat(response["generated_at"])
    assert generated.tzinfo is not None and generated.utcoffset() is not None
    summary = response["summary"]
    assert "by_feature" not in summary and "by_day" not in summary
    assert "estimated_cost" not in summary
    assert summary["calls"] == 0 and summary["ok_calls"] == 0 and summary["error_calls"] == 0
    assert summary["unknown_usage_calls"] == 0 and summary["known_calls"] == 0
    assert summary["known_cost_calls"] == 0 and summary["unpriced_calls"] == 0
    assert summary["total_tokens"] == 0 and summary["cached_tokens"] == 0
    assert summary["estimated_cost_yuan"] is None and summary["cost_micros"] is None
    assert summary["currency"] == "CNY"
    assert summary["pricing_version"] == "未配置（只记实际用量）"
    assert summary["end_date"] > summary["start_date"]
    assert response["by_feature"] == [] and response["by_day"] == [] and response["recent"] == []

    p._close_usage()
    unavailable = asyncio.run(p.ui_token_usage())
    assert unavailable == {"ok": False, "error": "用量账本尚未就绪，可以稍后重新查账"}


def test_webui_read_failure_is_readable_and_does_not_throw(wired):
    p, _ = wired
    p._usage.close()
    response = asyncio.run(p.ui_token_usage())
    assert response == {"ok": False, "error": "用量账本暂时读不出来，可以稍后重新查账"}


def test_webui_usage_no_pricing_is_unpriced_and_explicit_zero_prices_display_zero(wired):
    p, fake = wired
    assert p._usage.price_versions() == []
    first_raw = {
        "success": True, "response": "统计真实用量，但未设置本地价目",
        "model_name": "别名-未定价",
        "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
        "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 100,
    }
    fake.enqueue(first_raw)
    assert asyncio.run(p._llm_generate("未定价样例", task_name="utils")) == first_raw["response"]

    response = asyncio.run(p.ui_token_usage())
    assert response["ok"] is True
    summary = response["summary"]
    assert summary["calls"] == 1 and summary["known_calls"] == 1 and summary["known_cost_calls"] == 0
    assert summary["unpriced_calls"] == 1 and summary["cost_micros"] is None
    assert summary["estimated_cost_yuan"] is None
    assert summary["pricing_version"] == "未配置（只记实际用量）"
    assert (summary["input_tokens"], summary["output_tokens"], summary["total_tokens"],
            summary["cached_tokens"]) == (100, 20, 120, 0)
    assert summary["known_cache_calls"] == 1  # 命中 0 是明确上报的拆分，不是未上报
    row = response["recent"][0]
    assert row["status"] == "ok" and row["feature"] == "polish" and row["label"] == "表达润色"
    assert row["model"] == "别名-未定价" and row["cache_state"] == "split"
    assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], row["cache_hit_tokens"]) == (100, 20, 120, 0)
    assert row["cost_state"] == "unpriced" and row["estimated_cost_yuan"] is None
    assert response["by_feature"][0]["cost_state"] == "unpriced"
    assert response["by_feature"][0]["estimated_cost_yuan"] is None

    # 用户明确填写三项 0 才是确认免费；新调用费用为数值零，旧的无价记录仍不计为 0。
    set_prices(p, "0", "0", "0")
    p._reset_usage()
    second_raw = {
        "success": True, "response": "本地配置确认免费",
        "model_name": "别名-零价",
        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
        "prompt_cache_hit_tokens": 2, "prompt_cache_miss_tokens": 8,
    }
    fake.enqueue(second_raw)
    assert asyncio.run(p._llm_generate("零价样例", task_name="planner")) == second_raw["response"]
    rows = rows_oldest_first(p)
    assert rows[0]["cost_status"] == "unpriced" and rows[0]["estimated_cost"] is None
    assert rows[1]["cost_status"] == "estimated" and rows[1]["estimated_cost"] == "0.000000"

    response = asyncio.run(p.ui_token_usage())
    assert response["ok"] is True
    summary = response["summary"]
    assert summary["calls"] == 2 and summary["known_calls"] == 2 and summary["ok_calls"] == 2
    assert summary["known_cost_calls"] == 1 and summary["unpriced_calls"] == 1
    assert summary["cost_micros"] == 0 and summary["estimated_cost_yuan"] == "0.000000"
    assert summary["pricing_version"] == "本地估算-输入0-缓存0-输出0"
    newest, oldest = response["recent"]
    assert newest["cost_state"] == "estimated" and newest["estimated_cost_yuan"] == "0.000000"
    assert newest["feature"] == "narrative" and newest["label"] == "校园叙事"
    assert (newest["cache_hit_tokens"], newest["cache_state"]) == (2, "split")
    assert oldest["cost_state"] == "unpriced" and oldest["estimated_cost_yuan"] is None
    by_feature = {item["feature"]: item for item in response["by_feature"]}
    assert by_feature["narrative"]["cost_state"] == "estimated"
    assert by_feature["narrative"]["estimated_cost_yuan"] == "0.000000"
    assert by_feature["polish"]["cost_state"] == "unpriced"
    assert by_feature["polish"]["estimated_cost_yuan"] is None


def test_webui_real_wiring_aggregates_features_days_cache_and_unknown_rows(wired):
    p, fake = wired
    set_prices(p, "2", "0.5", "8")
    p.config.llm.narrative_task = "规划器（planner）"
    p.config.llm.polish_task = "工具（utils）"
    db_path = p._data_dir / "usage.sqlite3"
    old_day = datetime(2026, 11, 30, 10, 0, 0, tzinfo=TZ8)
    today = datetime(2026, 12, 18, 12, 30, 0, tzinfo=TZ8)

    def switch_ledger_clock(at):
        p._close_usage()
        p._usage = usage_mod.UsageLedger(db_path, price_table=p._local_price_table(), now=lambda: at)
        assert p._usage is not None

    expected_versions = "本地估算-输入2-缓存0.5-输出8"
    try:
        # 14 天窗口以外的一条旧记录：只应在独立的“最近 30 笔”中出现。
        switch_ledger_clock(old_day)
        old_raw = {
            "success": True, "response": "旧记录", "model_name": "old-alias",
            "prompt_tokens": 999, "completion_tokens": 1, "total_tokens": 1000,
            "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 999,
        }
        fake.enqueue(old_raw)
        assert asyncio.run(p._llm_generate("旧记录", task_name="utils")) == "旧记录"

        switch_ledger_clock(today)
        outcomes = [
            # narrative 1：可靠缓存拆分，已定价，估算 3400 微元。
            {
                "success": True, "response": "叙事一", "model_name": "narrative-alias",
                "prompt_tokens": 1000, "completion_tokens": 250, "total_tokens": 1250,
                "prompt_cache_hit_tokens": 400, "prompt_cache_miss_tokens": 600,
            },
            # polish 1：命中 0 是确定上报，估算 800 微元。
            {
                "success": True, "response": "润色一", "model_name": "cheap-alias",
                "prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250,
                "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 200,
            },
            # polish 2：失败且完全无用量，状态 error 而不是 ok，不伪装成零费用。
            {"success": False, "error": "temporary upstream failure", "model_name": "cheap-alias"},
            # other：只有 total 的已知用量，不推断输入/输出，也不定价。
            {"success": True, "response": "分类结果", "model_name": "other-alias", "total_tokens": 321},
            # narrative 2：成功正文 + 宿主全零，实际是未上报用量，不能计入 0 费用。
            {
                "success": True, "response": "叙事二：用量未上报", "model_name": "narrative-alias",
                "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 0,
            },
        ]
        fake.enqueue(*outcomes)
        assert asyncio.run(p._llm_generate("叙事一", task_name="planner")) == outcomes[0]["response"]
        assert asyncio.run(p._llm_generate("润色一", task_name="utils")) == outcomes[1]["response"]
        with pytest.raises(RuntimeError, match="temporary upstream failure"):
            asyncio.run(p._llm_generate("润色失败", task_name="utils"))
        assert asyncio.run(p._llm_generate("分类", task_name="custom_classifier")) == outcomes[3]["response"]
        assert asyncio.run(p._llm_generate("叙事二", task_name="planner")) == outcomes[4]["response"]
        assert len(fake.calls) == 6

        marker = SimpleNamespace(name="不触碰")
        p.world = marker
        response = asyncio.run(p.ui_token_usage())
        json.dumps(response, ensure_ascii=False)
        assert p.world is marker and len(fake.calls) == 6
        assert set(response) == {"ok", "generated_at", "range_days", "summary",
                                 "by_feature", "by_day", "recent"}
        assert response["ok"] is True and response["range_days"] == 14
        generated = datetime.fromisoformat(response["generated_at"])
        assert generated.tzinfo is not None

        summary = response["summary"]
        assert summary["start_date"] == "2026-12-05" and summary["end_date"] == "2026-12-18"
        assert (summary["calls"], summary["ok_calls"], summary["error_calls"]) == (5, 4, 1)
        assert (summary["known_calls"], summary["unknown_usage_calls"]) == (3, 2)
        assert (summary["input_tokens"], summary["output_tokens"], summary["total_tokens"],
                summary["cached_tokens"]) == (1200, 300, 1821, 400)
        assert summary["known_cache_calls"] == 2  # narrative一、polish一；未上报全零不计
        # 新总结值 3400 + 800 = 4200 微元；3 条未定价（失败未知、只有 total、全零未知）。
        assert (summary["known_cost_calls"], summary["unpriced_calls"]) == (2, 3)
        assert summary["cost_micros"] == 4200 and summary["estimated_cost_yuan"] == "0.004200"
        assert summary["currency"] == "CNY" and summary["pricing_version"] == expected_versions
        assert "estimated_cost" not in summary and "by_feature" not in summary and "by_day" not in summary

        features = response["by_feature"]
        assert [f["feature"] for f in features] == ["narrative", "other", "polish"]
        narrative, other, polish = features
        assert (narrative["label"], narrative["calls"], narrative["ok_calls"], narrative["error_calls"]) == ("校园叙事", 2, 2, 0)
        assert (narrative["known_calls"], narrative["unknown_usage_calls"]) == (1, 1)
        assert (narrative["input_tokens"], narrative["output_tokens"], narrative["total_tokens"], narrative["cached_tokens"]) == (1000, 250, 1250, 400)
        assert (narrative["known_cache_calls"], narrative["known_cost_calls"], narrative["unpriced_calls"]) == (1, 1, 1)
        assert (narrative["cost_micros"], narrative["estimated_cost_yuan"], narrative["cost_state"]) == (3400, "0.003400", "partial_estimated")

        assert (other["label"], other["calls"], other["ok_calls"], other["error_calls"]) == ("其他模型调用", 1, 1, 0)
        assert (other["known_calls"], other["unknown_usage_calls"]) == (1, 0)
        assert (other["input_tokens"], other["output_tokens"], other["total_tokens"], other["cached_tokens"]) == (0, 0, 321, 0)
        assert (other["known_cache_calls"], other["known_cost_calls"], other["unpriced_calls"]) == (0, 0, 1)
        assert (other["cost_micros"], other["estimated_cost_yuan"], other["cost_state"]) == (None, None, "unpriced")

        assert (polish["label"], polish["calls"], polish["ok_calls"], polish["error_calls"]) == ("表达润色", 2, 1, 1)
        assert (polish["known_calls"], polish["unknown_usage_calls"]) == (1, 1)
        assert (polish["input_tokens"], polish["output_tokens"], polish["total_tokens"], polish["cached_tokens"]) == (200, 50, 250, 0)
        assert (polish["known_cache_calls"], polish["known_cost_calls"], polish["unpriced_calls"]) == (1, 1, 1)
        assert (polish["cost_micros"], polish["estimated_cost_yuan"], polish["cost_state"]) == (800, "0.000800", "partial_estimated")

        days = response["by_day"]
        assert len(days) == 1 and days[0]["date"] == "2026-12-18"
        day = days[0]
        assert (day["calls"], day["known_calls"], day["unknown_usage_calls"]) == (5, 3, 2)
        assert (day["total_tokens"], day["cached_tokens"]) == (1821, 400)
        assert (day["cost_micros"], day["estimated_cost_yuan"], day["cost_state"]) == (4200, "0.004200", "partial_estimated")
        assert all(item["date"] != "2026-11-30" for item in days)

        recent = response["recent"]
        assert len(recent) == 6 and all("date" not in item for item in recent)
        newest, total_only, failed, polish_one, narrative_one, old = recent
        # API 只读最近 30 笔不按 14 天裁剪；14 天约束作用于摘要、by_feature、by_day。
        assert datetime.fromisoformat(old["at"]).date().isoformat() == "2026-11-30"
        assert old["feature"] == "polish" and old["total_tokens"] == 1000
        assert old["cost_state"] == "estimated" and old["estimated_cost_yuan"] == "0.002006"  # 999*2 + 1*8 = 2006 微元

        assert newest["status"] == "ok" and newest["feature"] == "narrative" and newest["label"] == "校园叙事"
        assert newest["cost_state"] == "unknown_usage" and newest["estimated_cost_yuan"] is None
        assert newest["cache_state"] == "unknown" and newest["total_tokens"] is None
        assert all(newest[k] is None for k in ("prompt_tokens", "completion_tokens", "cache_hit_tokens"))
        assert newest["model"] == "narrative-alias" and newest["task_name"] == "planner"

        assert total_only["status"] == "ok" and total_only["feature"] == "other"
        assert total_only["label"] == "其他模型调用" and total_only["task_name"] == "custom_classifier"
        assert total_only["total_tokens"] == 321 and total_only["prompt_tokens"] is None and total_only["completion_tokens"] is None
        assert total_only["cost_state"] == "unpriced" and total_only["estimated_cost_yuan"] is None
        assert total_only["model"] == "other-alias"

        assert failed["status"] == "error" and failed["feature"] == "polish" and failed["label"] == "表达润色"
        assert failed["task_name"] == "utils" and failed["model"] == "cheap-alias"
        assert failed["cost_state"] == "unknown_usage" and failed["estimated_cost_yuan"] is None
        assert failed["total_tokens"] is None and failed["cache_state"] == "unknown"

        assert polish_one["status"] == "ok" and polish_one["feature"] == "polish"
        assert (polish_one["prompt_tokens"], polish_one["completion_tokens"], polish_one["total_tokens"]) == (200, 50, 250)
        assert (polish_one["cache_hit_tokens"], polish_one["cache_state"]) == (0, "split")
        assert (polish_one["cost_state"], polish_one["estimated_cost_yuan"]) == ("estimated", "0.000800")

        assert narrative_one["status"] == "ok" and narrative_one["feature"] == "narrative"
        assert (narrative_one["prompt_tokens"], narrative_one["completion_tokens"], narrative_one["total_tokens"]) == (1000, 250, 1250)
        assert (narrative_one["cache_hit_tokens"], narrative_one["cache_state"]) == (400, "split")
        assert (narrative_one["cost_state"], narrative_one["estimated_cost_yuan"]) == ("estimated", "0.003400")

        # 白名单以外无原始正文/推理/错误详情；不把服务端内部诊断字段漏给展示层。
        recent_keys = {"at", "feature", "label", "task_name", "status", "elapsed_ms", "model",
                       "prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens",
                       "cache_state", "estimated_cost_yuan", "cost_state"}
        assert all(set(item) == recent_keys for item in recent)
        payload = json.dumps(response, ensure_ascii=False)
        for forbidden in ("temporary upstream failure", "叙事一", "叙事二", "润色一", "分类结果", "raw_usage"):
            assert forbidden not in payload
    finally:
        p._close_usage()

