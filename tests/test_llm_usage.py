# -*- coding: utf-8 -*-
"""core.llm_usage 独立账本自测；不调用模型或宿主，只使用临时 SQLite。"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import pathlib
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.llm_usage import UsageLedger, normalize_usage  # noqa: E402

TZ8 = timezone(timedelta(hours=8), 'UTC+8')


def book(version='local-v1', input='2', cache='0.5', output='8', *, task='*', model='*', **extra):
    return {'version': version, 'currency': 'CNY', 'rules': [{'task': task, 'model': model,
            'input_per_million': input, 'cache_input_per_million': cache, 'output_per_million': output}], **extra}


def raw_ok(**tokens):
    return {'success': True, 'response': '正文不应进入账本', 'reasoning': '', 'model_name': '配置显示名', 'model': '配置显示名', **tokens}


def test_normalize_missing_vs_true_zero_and_total_rules():
    missing = normalize_usage({'success': True, 'response': 'x'})
    assert (missing['prompt_tokens'], missing['completion_tokens'], missing['total_tokens']) == (None, None, None)
    assert not missing['usage_known'] and missing['cache_state'] == 'unknown'
    zeros = normalize_usage({'success': True, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0})
    assert (zeros['prompt_tokens'], zeros['completion_tokens'], zeros['total_tokens']) == (0, 0, 0)
    assert zeros['usage_known'] and zeros['cache_state'] == 'known' and zeros['total_derived'] is False
    only_total = normalize_usage({'total_tokens': 15, 'completion_tokens': None, 'prompt_tokens': None})
    assert only_total['total_tokens'] == 15 and only_total['prompt_tokens'] is None and only_total['completion_tokens'] is None
    assert only_total['usage_known'] and only_total['cache_state'] == 'unknown'
    summed = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 20})
    assert summed['total_tokens'] == 120 and summed['total_derived']
    explicit = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 333})
    assert explicit['total_tokens'] == 333 and not explicit['total_derived']
    partial = normalize_usage({'prompt_tokens': 100})
    assert partial['completion_tokens'] is None and partial['total_tokens'] is None and partial['usage_known']
    bad = normalize_usage({'prompt_tokens': True, 'completion_tokens': -1, 'total_tokens': '12', 'cache_hit_tokens': 1.5})
    assert all(bad[k] is None for k in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cache_hit_tokens'))
    assert not bad['usage_known']


def test_normalize_cache_split_known_unreported_unknown():
    split = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110, 'prompt_cache_hit_tokens': 80, 'prompt_cache_miss_tokens': 20})
    assert split['cache_state'] == 'split' and split['cache_hit_tokens'] == 80 and split['cache_miss_tokens'] == 20
    zero_hit = normalize_usage({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 100})
    assert zero_hit['cache_state'] == 'split' and zero_hit['cache_hit_tokens'] == 0 and zero_hit['cache_miss_tokens'] == 100
    # 宿主透传的两个默认 0 在 prompt>0 时是未上报歧义，不是真实零命中。
    unreported = normalize_usage({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 0})
    assert unreported['cache_state'] == 'unreported' and unreported['cache_hit_tokens'] is None
    assert normalize_usage({'prompt_tokens': 100})['cache_state'] == 'unreported'
    # 宿主缺 provider usage 时把扁平计数补零；有正文的全零响应当作用量未知，而非免费。
    host_missing = normalize_usage({'success': True, 'response': '真实输出', 'model_name': 'alias-A', 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 0})
    assert not host_missing['usage_known'] and host_missing['cache_state'] == 'unknown'
    assert all(host_missing[k] is None for k in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cache_hit_tokens', 'cache_miss_tokens'))
    assert host_missing['raw_usage']['prompt_tokens'] == 0 and host_missing['raw_usage']['missing_usage_inferred'] is True
    assert normalize_usage({'success': True, 'response': '有正文', 'total_tokens': 0})['total_tokens'] is None
    assert normalize_usage({'success': True, 'response': '有正文', 'reasoning': '推理', 'prompt_tokens': 0})['usage_known'] is False
    assert normalize_usage({'success': True, 'response': '有正文', 'prompt_tokens': 100, 'completion_tokens': 0, 'total_tokens': 100})['prompt_tokens'] == 100
    confirmed_zero = normalize_usage({'prompt_tokens': 100, 'prompt_cache_reported': True, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 0})
    assert confirmed_zero['cache_state'] == 'known' and confirmed_zero['cache_hit_tokens'] == 0
    assert normalize_usage({'prompt_tokens': 100, 'prompt_cache_reported': 'true'})['cache_state'] == 'unreported'
    only_hit = normalize_usage({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 30})
    assert only_hit['cache_state'] == 'split' and (only_hit['cache_hit_tokens'], only_hit['cache_miss_tokens']) == (30, 70)
    no_prompt = normalize_usage({'prompt_cache_hit_tokens': 30})
    assert no_prompt['cache_state'] == 'unknown' and no_prompt['cache_miss_tokens'] is None
    inconsistent = normalize_usage({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 120})
    assert inconsistent['cache_state'] == 'unreported' and inconsistent['raw_usage']['prompt_cache_hit_tokens'] == 120
    nested = normalize_usage({'usage': {'prompt_tokens': 20, 'completion_tokens': 5, 'total_tokens': 25, 'prompt_tokens_details': {'cached_tokens': 12}}})
    assert nested['cache_state'] == 'split' and nested['cache_miss_tokens'] == 8 and nested['total_tokens'] == 25


def test_record_time_attr_object_persistence_no_content(tmp_path):
    target = tmp_path / 'data' / 'usage.sqlite3'
    assert not target.exists()
    now = datetime(2026, 12, 18, 0, 30, 1, 23456, tzinfo=TZ8)
    raw = SimpleNamespace(success=True, response='secret response', model='alias-A', reasoning='', prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=4, prompt_cache_miss_tokens=6)
    with UsageLedger(target, now=lambda: now) as ledger:
        assert target.exists()
        got = ledger.record(raw, feature='polish', elapsed_ms=123.6)
        assert got['recorded'] is True and got['duplicate'] is False
        assert got['at_utc'] == '2026-12-17T16:30:01.023456+00:00'
        assert got['at_local'] == '2026-12-18T00:30:01.023456+08:00'
        assert got['tz_offset_minutes'] == 480 and got['local_date'] == '2026-12-18'
        assert got['feature'] == 'polish' and got['returned_model'] == 'alias-A'
        assert got['status'] == 'ok' and got['elapsed_ms'] == 124
        assert got['prompt_tokens'] == 10 and got['total_tokens'] == 15 and got['cache_hit_tokens'] == 4
        assert got['cache_state'] == 'split' and got['usage_known'] is True and got['estimated'] is False
        assert 'secret response' not in json.dumps(got, ensure_ascii=False)
        raw.total_tokens = 999
    with UsageLedger(target, now=lambda: now) as reopened:
        row = reopened.recent(1)[0]
        assert row['total_tokens'] == 15 and row['elapsed_ms'] == 124

def test_costs_decimal_fallback_and_unpriced_never_zero(tmp_path):
    price = book(input='0.05', cache='0.01', output='0.1')
    with UsageLedger(tmp_path / 'u.sqlite3', price_table=price) as ledger:
        got = ledger.record(raw_ok(prompt_tokens=50, completion_tokens=25, total_tokens=75, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=50), feature='polish')
        # 输入 50*0.05=2.5 微元 -> 3；输出 25*0.1=2.5 微元 -> 3；总计 6 微元（逐项 ROUND_HALF_UP）。
        assert got['cost_status'] == 'estimated' and got['estimated'] is True and got['price_version'] == 'local-v1'
        assert (got['input_cost_micros'], got['output_cost_micros'], got['cost_micros']) == (3, 3, 6)
        assert got['estimated_cost'] == '0.000006' and got['currency'] == 'CNY'
        assert got['price_snapshot']['basis'] == 'reported_cache_split'
        assert got['pricing_basis'] == 'reported_cache_split'

    with UsageLedger(tmp_path / 'p.sqlite3', price_table=book(input='2', cache='0.125', output='8')) as precise:
        got = precise.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=3, prompt_cache_miss_tokens=7))
        assert got['input_cost_micros'] == 14 and got['output_cost_micros'] == 40
        assert got['cost_micros'] == 54 and got['estimated_cost'] == '0.000054'
        unreported = precise.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=0), feature='unreported')
        assert unreported['cache_state'] == 'unreported' and unreported['cost_status'] == 'estimated'
        assert unreported['cost_micros'] == 60
        assert unreported['pricing_basis'] == 'all_prompt_as_miss_cache_unreported'
        assert unreported['price_snapshot']['billing'] == {'cache_hit_tokens_assumed': 0, 'cache_miss_tokens_assumed': 10}
        only_total = precise.record({'success': True, 'total_tokens': 15}, feature='only-total')
        assert only_total['total_tokens'] == 15 and only_total['prompt_tokens'] is None and only_total['completion_tokens'] is None
        assert only_total['cost_status'] == 'unpriced' and only_total['cost_micros'] is None and only_total['estimated_cost'] is None
        assert only_total['estimated'] is False and only_total['pricing_basis'] == 'usage_missing'
        missing = precise.record({'success': True, 'response': 'ok'}, feature='missing')
        assert not missing['usage_known'] and missing['cost_status'] == 'unpriced' and missing['cost_micros'] is None
        only_prompt = precise.record({'success': True, 'prompt_tokens': 10}, feature='only-prompt')
        assert only_prompt['usage_known'] and only_prompt['total_tokens'] is None and only_prompt['cost_status'] == 'unpriced'

    with UsageLedger(tmp_path / 'zero.sqlite3', price_table=book(input='0', cache='0', output='0')) as free:
        zero_cost = free.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=10))
        assert zero_cost['cost_status'] == 'estimated' and zero_cost['cost_micros'] == 0 and zero_cost['estimated_cost'] == '0.000000'
        zero_usage = free.record({'success': True, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 0})
        assert zero_usage['usage_known'] and zero_usage['cache_state'] == 'known' and zero_usage['cost_micros'] == 0
        host_missing = free.record(raw_ok(prompt_tokens=0, completion_tokens=0, total_tokens=0, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=0), feature='missing-host-usage')
        assert not host_missing['usage_known'] and host_missing['cache_state'] == 'unknown'
        assert host_missing['cost_status'] == 'unpriced' and host_missing['cost_micros'] is None and host_missing['estimated_cost'] is None
        assert host_missing['raw_usage']['prompt_tokens'] == 0 and host_missing['raw_usage']['missing_usage_inferred'] is True
    with UsageLedger(tmp_path / 'noprice.sqlite3') as no_price:
        unpriced = no_price.record(raw_ok(prompt_tokens=100, completion_tokens=20), feature='polish')
        assert unpriced['cost_status'] == 'unpriced' and unpriced['price_version'] is None and unpriced['estimated_cost'] is None
    with UsageLedger(tmp_path / 'scoped.sqlite3', price_table=book(task='polish', model='alias-A')) as scoped:
        assert scoped.record(raw_ok(prompt_tokens=100, completion_tokens=20, model='alias-A'), feature='polish')['cost_status'] == 'estimated'
        assert scoped.record(raw_ok(prompt_tokens=100, completion_tokens=20), feature='planner')['pricing_basis'] == 'no_price_rule'


def test_price_validation_and_immutable_versions(tmp_path):
    with pytest.raises(ValueError):
        UsageLedger(tmp_path / 'bad.sqlite3', price_table=book(input='-1'))
    bad = book()
    del bad['rules'][0]['cache_input_per_million']
    with pytest.raises(ValueError):
        UsageLedger(tmp_path / 'bad.sqlite3', price_table=bad)
    with pytest.raises(ValueError):
        UsageLedger(tmp_path / 'bad.sqlite3', price_table=book(currency='USD'))
    target = tmp_path / 'immutable.sqlite3'
    table = book(input='2', cache='0.5', output='8')
    ledger = UsageLedger(target, price_table=table, now=lambda: datetime(2026, 12, 1, 9, tzinfo=TZ8))
    usage = {'prompt_tokens': 100, 'completion_tokens': 20, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 100}
    first = ledger.record(raw_ok(**usage), feature='polish')
    assert first['cost_micros'] == 360 and first['price_version'] == 'local-v1'
    table['rules'][0]['input_per_million'] = '999'
    second = ledger.record(raw_ok(**usage), feature='polish')
    assert second['cost_micros'] == 360, '构造后原 dict 被改不应污染冻结价目'
    ledger.close()
    with pytest.raises(ValueError, match='不可变'):
        UsageLedger(target, price_table=book(input='9', cache='0.5', output='8'))
    with UsageLedger(target, price_table=book(input='2.0', cache='0.50', output='8.000'), now=lambda: datetime(2026, 12, 1, 10, tzinfo=TZ8)) as reopened:
        assert reopened.recent(1)[0]['cost_micros'] == 360
        versions = reopened.price_versions()
        assert len(versions) == 1 and versions[0]['version'] == 'local-v1'
        assert versions[0]['snapshot']['rules'][0]['input_per_million'] == '2'
        assert reopened.summary(today='2026-12-01')['known_cost_calls'] == 2
    with UsageLedger(target, now=lambda: datetime(2026, 12, 1, 12, tzinfo=TZ8)) as no_current_price:
        later = no_current_price.record(raw_ok(prompt_tokens=10, completion_tokens=5), feature='polish')
        assert later['cost_status'] == 'unpriced' and later['price_version'] is None and later['price_snapshot'] == {}
        assert no_current_price.summary(today=later['local_date'])['known_cost_calls'] == 2
        assert len(no_current_price.price_versions()) == 1
    versions = [
        book('v1', input='1', cache='0.1', output='1', effective_from='2026-12-01T00:00:00+08:00', effective_until='2026-12-10T00:00:00+08:00'),
        book('v2', input='2', cache='0.2', output='2', effective_from='2026-12-10T00:00:00+08:00'),
    ]
    current = [datetime(2026, 12, 9, 23, 59, tzinfo=TZ8)]
    with UsageLedger(tmp_path / 'versions.sqlite3', price_table=versions, now=lambda: current[0]) as lv:
        tokens = {'prompt_tokens': 10, 'completion_tokens': 5, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 10}
        r1 = lv.record(raw_ok(**tokens))
        assert r1['price_version'] == 'v1' and r1['cost_micros'] == 15
        current[0] = datetime(2026, 12, 10, 0, 0, tzinfo=TZ8)
        r2 = lv.record(raw_ok(**tokens))
        assert r2['price_version'] == 'v2' and r2['cost_micros'] == 30
        old = lv.recent(2)[1]
        assert old['price_version'] == 'v1' and old['cost_micros'] == 15
        assert old['price_snapshot']['rule']['input_per_million'] == '1'
        assert lv.summary(today='2026-12-09')['estimated_cost'] == '0.000015'

def test_failed_timeout_cancelled_invalid_still_recorded_and_estimated(tmp_path):
    target = tmp_path / 'outcomes.sqlite3'
    with UsageLedger(target, price_table=book()) as ledger:
        # 失败响应仍携带 usage 时，费用一样按实际已知用量估算。
        failed = ledger.record({'success': False, 'error': 'upstream detail', 'prompt_tokens': 10, 'completion_tokens': 5, 'prompt_cache_hit_tokens': 4, 'prompt_cache_miss_tokens': 6}, feature='polish', elapsed_ms=9)
        assert failed['status'] == 'error' and failed['usage_known'] and failed['cost_status'] == 'estimated'
        assert failed['cost_micros'] == 54 and failed['estimated_cost'] == '0.000054'
        timeout = ledger.record({'success': False, 'error': 'ReadTimeout', 'prompt_tokens': 10, 'completion_tokens': None}, feature='polish', status='timeout', elapsed_ms=30000)
        assert timeout['status'] == 'timeout' and timeout['cost_status'] == 'unpriced' and timeout['cost_micros'] is None
        cancelled = ledger.record({'success': False}, feature='polish', status='cancelled', elapsed_ms=1)
        assert cancelled['status'] == 'cancelled' and not cancelled['usage_known'] and cancelled['cost_status'] == 'unpriced'
        invalid = ledger.record(None, feature='polish')
        assert invalid['status'] == 'invalid' and invalid['recorded'] is True and invalid['cost_micros'] is None
        wrong = ledger.record({'success': True, 'prompt_tokens': 10, 'completion_tokens': 5}, feature='polish', status='made-up')
        assert wrong['status'] == 'invalid' and wrong['cost_status'] == 'estimated' and wrong['cost_micros'] == 60
        missing_success = ledger.record({'model_name': 'alias-A', 'prompt_tokens': 10, 'completion_tokens': 5}, feature='polish')
        assert missing_success['status'] == 'invalid' and missing_success['returned_model'] == 'alias-A'
        explicit_ok = ledger.record({'prompt_tokens': 10, 'completion_tokens': 5}, feature='polish', status='ok')
        assert explicit_ok['status'] == 'ok' and explicit_ok['prompt_tokens'] == 10
        assert ledger.summary()['calls'] == 7
        totals = ledger.summary()
        assert totals['ok_calls'] == 1 and totals['error_calls'] == 6
        assert totals['unknown_usage_calls'] == 2 and totals['known_calls'] == 5
        assert totals['unpriced_calls'] == 3 and totals['known_cost_calls'] == 4 and totals['estimated_cost'] == '0.000234'


def test_record_never_raises_and_closed_ledger_reports_error(tmp_path):
    target = tmp_path / 'closed.sqlite3'
    ledger = UsageLedger(target, price_table=book())
    assert ledger.record({'success': True, 'prompt_tokens': 10, 'completion_tokens': 5}, call_id='nice')['recorded']
    ledger.close()
    closed_result = ledger.record({'success': True})
    assert closed_result == {'recorded': False, 'duplicate': False, 'error': 'ledger_closed'}
    with pytest.raises(RuntimeError):
        ledger.summary()
    with pytest.raises(RuntimeError):
        ledger.recent()
    with pytest.raises(RuntimeError):
        ledger.price_versions()
    with UsageLedger(target) as reopened:
        assert reopened.summary()['calls'] == 1
        class Exploding:
            @property
            def success(self):
                raise RuntimeError('bad object')
        got = reopened.record(Exploding(), feature='polish', status='error', elapsed_ms=3)
        assert got['recorded'] is True and got['status'] == 'error' and not got['usage_known']
        assert reopened.summary()['calls'] == 2


def test_duplicate_id_is_idempotent_and_does_not_overwrite(tmp_path):
    target = tmp_path / 'idempotent.sqlite3'
    with UsageLedger(target, price_table=book()) as ledger:
        first = ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=10), feature='polish', call_id='call-1', elapsed_ms=10)
        second = ledger.record(raw_ok(prompt_tokens=999, completion_tokens=999, prompt_cache_hit_tokens=999, prompt_cache_miss_tokens=0), feature='other', call_id='call-1', elapsed_ms=99)
        assert first['recorded'] and not first['duplicate']
        assert second['duplicate'] is True and second['recorded'] is False
        assert second['feature'] == 'polish' and second['prompt_tokens'] == 10 and second['cost_micros'] == 60 and second['elapsed_ms'] == 10
        in_raw = ledger.record(raw_ok(prompt_tokens=7, completion_tokens=1, id='raw-id', call_id='raw-id'), feature='x')
        assert in_raw['id'] == 'raw-id' and in_raw['recorded']
        assert ledger.record({'success': True}, call_id='raw-id')['duplicate'] is True
        assert ledger.summary()['calls'] == 2
        explicit = ledger.record({'success': True}, call_id='override-id', status='ok')
        assert explicit['status'] == 'ok'
        generated1 = ledger.record({'success': True})
        generated2 = ledger.record({'success': True})
        assert generated1['id'] != generated2['id'] and not generated2['duplicate']
        assert ledger.summary()['calls'] == 5
        assert len(ledger.recent(100)) == 5


def test_concurrent_threads_and_async_record_and_read(tmp_path):
    target = tmp_path / 'concurrent.sqlite3'
    with UsageLedger(target, price_table=book()) as ledger:
        def write_many(prefix):
            for i in range(25):
                got = ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=2, prompt_cache_miss_tokens=8), feature='polish' if i % 2 else 'planner', call_id=prefix + str(i))
                assert got['recorded'], got
                if i % 5 == 0:
                    ledger.recent(7)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(write_many, 't' + str(n) + '-') for n in range(6)]
            for future in futures:
                future.result()
        assert ledger.summary()['calls'] == 150
        async def async_work():
            async def one(n):
                return ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=10), feature='async', call_id='a' + str(n))
            results = await asyncio.gather(*(one(n) for n in range(30)))
            assert all(row['recorded'] for row in results)
            async def read_one():
                return ledger.summary(feature='async')
            reads = await asyncio.gather(*(read_one() for _ in range(10)))
            assert all(r['calls'] == 30 for r in reads)
        asyncio.run(async_work())
        assert ledger.summary()['calls'] == 180
        assert len(ledger.recent(500)) == 180
        assert ledger.recent(-3) == [] and ledger.recent(0) == [] and ledger.recent(True) != [] and len(ledger.recent(10000)) == 180

def test_summary_daily_range_filter_breakdowns_and_empty(tmp_path):
    current = [datetime(2026, 12, 18, 10, 0, tzinfo=TZ8)]
    with UsageLedger(tmp_path / 'summary.sqlite3', price_table=book(), now=lambda: current[0]) as ledger:
        current[0] = datetime(2026, 12, 16, 23, 59, 59, tzinfo=TZ8)
        a = ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=2, prompt_cache_miss_tokens=8), feature='polish')
        current[0] = datetime(2026, 12, 16, 1, 0, tzinfo=TZ8)
        b = ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5, total_tokens=15, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=10), feature='polish')
        c = ledger.record({'success': False, 'error': 'upstream failed'}, feature='planner')
        current[0] = datetime(2026, 12, 17, 8, 0, tzinfo=TZ8)
        d = ledger.record({'success': True, 'total_tokens': 15, 'model_name': 'alias-B'}, feature='planner')
        current[0] = datetime(2026, 12, 18, 9, 0, tzinfo=TZ8)
        e = ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=0), feature='polish')
        f = ledger.record({'success': True, 'model_name': 'alias-B'}, feature='polish')
        assert a['cost_micros'] == 57 and b['cost_micros'] == 60 and c['cost_micros'] is None
        assert d['cost_micros'] is None and d['price_version'] is None and e['cost_micros'] == 60 and f['cost_micros'] is None
        day = ledger.summary()
        assert (day['start_date'], day['end_date']) == ('2026-12-18', '2026-12-18')
        assert (day['calls'], day['ok_calls'], day['error_calls']) == (2, 2, 0)
        assert (day['known_calls'], day['unknown_usage_calls']) == (1, 1)
        assert (day['input_tokens'], day['output_tokens'], day['total_tokens'], day['cached_tokens']) == (10, 5, 15, 0)
        assert (day['known_cache_calls'], day['known_cost_calls'], day['unpriced_calls']) == (0, 1, 1)
        assert day['cost_micros'] == 60 and day['estimated_cost'] == '0.000060' and day['currency'] == 'CNY'
        assert day['by_day']['2026-12-18']['calls'] == 2
        assert day['by_feature']['polish']['calls'] == 2
        assert day['by_feature']['polish']['estimated_cost'] == '0.000060'
        assert 'by_day' not in day['by_day']['2026-12-18'] and 'by_feature' not in day['by_feature']['polish']
        week = ledger.summary(days=7, today='2026-12-18')
        assert (week['start_date'], week['end_date']) == ('2026-12-12', '2026-12-18')
        assert (week['calls'], week['ok_calls'], week['error_calls']) == (6, 5, 1)
        assert (week['known_calls'], week['unknown_usage_calls']) == (4, 2)
        assert (week['input_tokens'], week['output_tokens'], week['total_tokens'], week['cached_tokens']) == (30, 15, 60, 2)
        assert (week['known_cache_calls'], week['known_cost_calls'], week['unpriced_calls']) == (2, 3, 3)
        assert week['cost_micros'] == 177 and week['estimated_cost'] == '0.000177'
        assert set(week['by_day']) == {'2026-12-16', '2026-12-17', '2026-12-18'}
        assert week['by_day']['2026-12-16']['calls'] == 3 and week['by_day']['2026-12-16']['error_calls'] == 1
        assert week['by_day']['2026-12-16']['cost_micros'] == 117
        assert week['by_day']['2026-12-17']['calls'] == 1 and week['by_day']['2026-12-17']['cost_micros'] is None
        assert week['by_day']['2026-12-17']['estimated_cost'] is None and week['by_day']['2026-12-17']['known_cost_calls'] == 0
        assert set(week['by_feature']) == {'planner', 'polish'}
        assert week['by_feature']['planner']['calls'] == 2 and week['by_feature']['planner']['cost_micros'] is None
        assert week['by_feature']['planner']['unpriced_calls'] == 2 and week['by_feature']['planner']['estimated_cost'] is None
        assert week['by_feature']['polish']['calls'] == 4 and week['by_feature']['polish']['known_cost_calls'] == 3
        assert week['by_feature']['polish']['cost_micros'] == 177 and week['by_feature']['planner']['error_calls'] == 1
        only = ledger.summary(days=7, today='2026-12-18', feature='polish')
        assert only['calls'] == 4 and only['error_calls'] == 0 and only['cost_micros'] == 177 and set(only['by_feature']) == {'polish'}
        selected = ledger.summary(date=datetime(2026, 12, 17, 23, 30, tzinfo=timezone.utc))
        assert (selected['start_date'], selected['end_date']) == ('2026-12-17', '2026-12-17')
        assert selected['calls'] == 1 and selected['cost_micros'] is None and selected['estimated_cost'] is None
        ranged = ledger.summary(start_date='2026-12-16', end_date='2026-12-17')
        assert (ranged['calls'], ranged['cost_micros'], ranged['known_cost_calls'], ranged['unpriced_calls']) == (4, 117, 2, 2)
        none_today = ledger.summary(today='2026-12-15')
        assert none_today['calls'] == 0 and none_today['known_cost_calls'] == 0 and none_today['cost_micros'] is None
        assert none_today['estimated_cost'] is None and none_today['by_day'] == {} and none_today['by_feature'] == {}
        assert none_today['currency'] == 'CNY' and none_today['input_tokens'] == 0
        missing_feature = ledger.summary(days=7, today='2026-12-18', feature='no-such-feature')
        assert missing_feature['calls'] == 0 and missing_feature['cost_micros'] is None
        with pytest.raises(ValueError):
            ledger.summary(days=True, today='2026-12-18')
        for kwargs in (
            {'date': '2026-12-18', 'start_date': '2026-12-01', 'end_date': '2026-12-18'},
            {'start_date': '2026-12-01'},
            {'end_date': '2026-12-18'},
            {'date': '2026-12-18', 'days': 7},
            {'days': 7, 'start_date': '2026-12-01', 'end_date': '2026-12-18'},
            {'start_date': '2026-12-18', 'end_date': '2026-12-01'},
            {'days': 0}, {'days': -1}, {'days': 36601}, {'days': '7'},
            {'today': 'not-a-date'}, {'date': '2026-02-31'},
        ):
            with pytest.raises(ValueError):
                ledger.summary(**kwargs)


def test_wal_busy_timeout_reader_coexists_with_writer(tmp_path, monkeypatch):
    target = tmp_path / 'wal.sqlite3'
    ledger = UsageLedger(target, price_table=book())
    try:
        assert ledger._conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'
        assert ledger._conn.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
        assert ledger._conn.execute('PRAGMA synchronous').fetchone()[0] == 1
        ledger.record({'success': True, 'total_tokens': 7}, feature='first', call_id='wal-1')
        reader = sqlite3.connect(target, timeout=0.1)
        try:
            reader.execute('BEGIN')
            before = reader.execute('SELECT COUNT(*) FROM llm_calls').fetchone()[0]
            assert before == 1
            # 独立连接持有旧读快照时，账本仍可提交新行，WAL 不阻塞两者。
            ledger.record({'success': True, 'prompt_tokens': 3}, feature='second', call_id='wal-2')
            still_old = reader.execute('SELECT COUNT(*) FROM llm_calls').fetchone()[0]
            assert still_old == 1
            reader.commit()
            assert reader.execute('SELECT COUNT(*) FROM llm_calls').fetchone()[0] == 2
        finally:
            reader.close()
        def broken_pricing(*args, **kwargs):
            raise ValueError('模拟估算故障')
        monkeypatch.setattr(ledger, '_price_usage', broken_pricing)
        result = ledger.record(raw_ok(prompt_tokens=10, completion_tokens=5), feature='polish')
        assert result['recorded'] is False and result['duplicate'] is False
        assert result['error'].startswith('ValueError:')
        del ledger._price_usage
        assert ledger.summary()['calls'] == 2
        ledger.close()
        reader = sqlite3.connect(target, timeout=0.1)
        try:
            assert reader.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            assert reader.execute('SELECT COUNT(*) FROM llm_calls').fetchone()[0] == 2
        finally:
            reader.close()
    finally:
        ledger.close()


def test_creates_missing_parent_and_invalid_price_does_not_touch_existing_file(tmp_path):
    target = tmp_path / 'missing-parent' / 'usage.sqlite3'
    with UsageLedger(target) as created:
        assert created.summary()['calls'] == 0
    assert target.exists() and target.parent.is_dir()
    invalid = book(input='NaN')
    target2 = tmp_path / 'valid.sqlite3'
    with pytest.raises(ValueError):
        UsageLedger(target2, price_table=invalid)
    assert not target2.exists()



