# -*- coding: utf-8 -*-
"""独立、仅标准库的模型调用账本。

只观察学生插件自己实际发起的模型调用：不调用模型、不读宿主私有配置、不扣款。
用量可能缺失，费用只能是按显式注入本地价目算出的估算；两者都不能用 0 冒充未知。

典型用法（接线示例，模块导入/实例化前不触碰磁盘）::

    ledger = UsageLedger(data_dir / "usage.sqlite3", price_table=PRICE_BOOKS)
    started = time.perf_counter()
    try:
        raw = await asyncio.wait_for(ctx.llm.generate(prompt, task_name=task), timeout)
    except asyncio.TimeoutError:
        ledger.record(None, feature="polish", status="timeout", elapsed_ms=...)
        raise
    else:
        ledger.record(raw, feature="polish", elapsed_ms=...)  # 只用 raw，不写正文/密钥
        return text_from(raw)

record() 不向主流程抛异常；失败时返回 {"recorded": False, "error": ...}。
所有公开同步方法内部用 RLock 串行访问本实例连接，单次调用短小且无 await，
可在单个事件循环的多任务或 UI 只读线程中使用；跨实例/重载由 SQLite WAL 与 busy_timeout 协调。
"""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date as _date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

__all__ = ["UsageLedger", "normalize_usage"]

_STATUSES = frozenset({'ok', 'error', 'timeout', 'cancelled', 'invalid'})
_CACHE_STATES = frozenset({'known', 'split', 'unreported', 'unknown'})
_COST_STATUSES = frozenset({'estimated', 'unpriced'})
_MICROS = Decimal('1000000')
_BUSY_TIMEOUT_MS = 5000
_ERROR_HALF_UP = ROUND_HALF_UP
_MISSING = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_calls (
    id TEXT PRIMARY KEY,
    at_utc TEXT NOT NULL,
    at_local TEXT NOT NULL,
    tz_offset_minutes INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    feature TEXT NOT NULL,
    task_name TEXT NOT NULL DEFAULT '',
    requested_model TEXT NOT NULL DEFAULT '',
    returned_model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('ok','error','timeout','cancelled','invalid')),
    error_summary TEXT NOT NULL DEFAULT '',
    elapsed_ms INTEGER CHECK(elapsed_ms IS NULL OR elapsed_ms >= 0),
    prompt_tokens INTEGER CHECK(prompt_tokens IS NULL OR prompt_tokens >= 0),
    completion_tokens INTEGER CHECK(completion_tokens IS NULL OR completion_tokens >= 0),
    total_tokens INTEGER CHECK(total_tokens IS NULL OR total_tokens >= 0),
    cache_hit_tokens INTEGER CHECK(cache_hit_tokens IS NULL OR cache_hit_tokens >= 0),
    cache_miss_tokens INTEGER CHECK(cache_miss_tokens IS NULL OR cache_miss_tokens >= 0),
    usage_known INTEGER NOT NULL CHECK(usage_known IN (0,1)),
    cache_state TEXT NOT NULL CHECK(cache_state IN ('known','split','unreported','unknown')),
    raw_usage_json TEXT NOT NULL DEFAULT '{}',
    price_version TEXT,
    currency TEXT,
    price_snapshot_json TEXT NOT NULL DEFAULT '{}',
    pricing_basis TEXT NOT NULL DEFAULT 'unpriced',
    input_cost_micros INTEGER CHECK(input_cost_micros IS NULL OR input_cost_micros >= 0),
    output_cost_micros INTEGER CHECK(output_cost_micros IS NULL OR output_cost_micros >= 0),
    cost_micros INTEGER CHECK(cost_micros IS NULL OR cost_micros >= 0),
    cost_status TEXT NOT NULL CHECK(cost_status IN ('estimated','unpriced')),
    estimated INTEGER NOT NULL CHECK(estimated IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_date ON llm_calls(local_date);
CREATE INDEX IF NOT EXISTS idx_llm_calls_date_feature ON llm_calls(local_date, feature);
CREATE TABLE IF NOT EXISTS price_versions (
    version TEXT PRIMARY KEY,
    currency TEXT NOT NULL CHECK(currency = 'CNY'),
    snapshot_json TEXT NOT NULL,
    registered_at TEXT NOT NULL
);
"""


def _read(obj: Any, key: str, default: Any = None) -> Any:
    """以 dict 或属性对象读取；坏对象/抛异常的属性视为缺失。"""
    if obj is None:
        return default
    try:
        if isinstance(obj, Mapping):
            return obj.get(key, default)
        return getattr(obj, key, default)
    except Exception:
        return default


def _token(value: Any) -> Optional[int]:
    """非负整数 token 计数；True/False、字符串、负数、NaN/inf/小数均不算。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and math.isfinite(value) and value >= 0 and value.is_integer():
        return int(value)
    return None


def _elapsed(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(value) and value >= 0:
            return int(round(value))
    return None


def _clean_text(value: Any, limit: int = 80) -> str:
    if value is None:
        return ''
    try:
        return str(value).replace('\x00', '').strip()[:limit]
    except Exception:
        return ''


def _short_error(value: Any) -> str:
    # 仅留短错误摘要，不落完整响应/请求；换行压成空格便于列表展示。
    text = _clean_text(value, 600)
    return re.sub(r'\s+', ' ', text)[:240]


def _first_token(*values: Any) -> Optional[int]:
    for value in values:
        got = _token(value)
        if got is not None:
            return got
    return None


def _nested_value(obj: Any, *path: str) -> Any:
    cur = obj
    for key in path:
        cur = _read(cur, key, _MISSING)
        if cur is _MISSING or cur is None:
            return None
    return cur


def normalize_usage(raw: Any) -> dict[str, Any]:
    """从宿主扁平响应或直接 provider 响应中提取用量；绝不改原对象。

    规范字段：prompt_tokens/completion_tokens/total_tokens/cache_hit_tokens/
    cache_miss_tokens 可为 None；prompt_cache_reported 可为 True/False/None。
    只有 total 已知时不反推输入/输出；仅当 prompt 与 completion 都已知才补和。
    cache_state：
      - split: 命中/未命中拆分可靠，且合计与已知 prompt 一致（或 prompt 未给但两侧均报）；
      - known: 确认没有命中（明确上报零命中，或 prompt 明确为 0，此时补零）；
      - unreported: prompt>0，但缓存缺失/均为零且无上报标志，命中率不可断言；
      - unknown: prompt 缺失，无法判定缓存。
    """
    usage = _read(raw, 'usage', _MISSING)
    if usage is _MISSING:
        usage = _read(raw, 'usageMetadata', _MISSING)
    if usage is _MISSING or not isinstance(usage, (Mapping, object)) or callable(usage):
        usage = None

    def top_or_usage(*names: str) -> Any:
        for name in names:
            value = _read(raw, name, _MISSING)
            if value is not _MISSING and value is not None:
                return value
        if usage is not None:
            for name in names:
                value = _read(usage, name, _MISSING)
                if value is not _MISSING and value is not None:
                    return value
        return None

    # 宿主扁平字段优先；嵌套 provider usage 的名称仅作为未来直连适配兼容。
    prompt = _first_token(top_or_usage('prompt_tokens', 'input_tokens', 'promptTokenCount'))
    completion = _first_token(top_or_usage('completion_tokens', 'output_tokens', 'candidatesTokenCount'))
    explicit_total = _first_token(top_or_usage('total_tokens', 'totalTokenCount'))
    total = explicit_total
    total_derived = False
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
        total_derived = True

    hit_raw = _first_token(top_or_usage('prompt_cache_hit_tokens'))
    miss_raw = _first_token(top_or_usage('prompt_cache_miss_tokens'))
    # 其他协议的缓存字段：只取确实代表缓存读取命中的值。
    if hit_raw is None:
        candidates = (
            _nested_value(raw, 'prompt_tokens_details', 'cached_tokens'),
            _nested_value(raw, 'input_tokens_details', 'cached_tokens'),
        )
        if usage is not None:
            candidates += (
                _nested_value(usage, 'prompt_tokens_details', 'cached_tokens'),
                _nested_value(usage, 'input_tokens_details', 'cached_tokens'),
                _read(usage, 'cachedContentTokenCount', None),
            )
        hit_raw = _first_token(top_or_usage('cache_read_input_tokens'), *candidates)
    # 明确布尔标志可把“全零”从歧义变成已上报零命中；未知不把字段出现本身当上报。
    report_flag = _read(raw, 'prompt_cache_reported', _MISSING)
    if report_flag is _MISSING and usage is not None:
        report_flag = _read(usage, 'prompt_cache_reported', _MISSING)
    cache_reported: Optional[bool] = report_flag if isinstance(report_flag, bool) else None

    raw_snapshot: dict[str, Any] = {}
    for name, value in (
        ('prompt_tokens', _first_token(top_or_usage('prompt_tokens', 'input_tokens'))),
        ('completion_tokens', _first_token(top_or_usage('completion_tokens', 'output_tokens'))),
        ('total_tokens', explicit_total),
        ('prompt_cache_hit_tokens', _read(raw, 'prompt_cache_hit_tokens', None)),
        ('prompt_cache_miss_tokens', _read(raw, 'prompt_cache_miss_tokens', None)),
    ):
        val = _token(value)
        if val is not None:
            raw_snapshot[name] = val
    if cache_reported is not None:
        raw_snapshot['prompt_cache_reported'] = cache_reported

    hit: Optional[int] = hit_raw
    miss: Optional[int] = miss_raw
    cache_state = 'unknown'

    reliable = cache_reported is True or (hit is not None and hit > 0) or (miss is not None and miss > 0)
    if reliable:
        if cache_reported is True and hit is None and miss is None:
            hit, miss = 0, 0
        elif hit is None and miss is not None:
            if prompt is not None and prompt >= miss:
                hit = prompt - miss
        elif miss is None and hit is not None:
            if prompt is not None and prompt >= hit:
                miss = prompt - hit
        if cache_reported is True and hit == 0 and miss == 0:
            # 上游显式确认零命中时，缓存计数不必等于全部 prompt（缓存未启用/未读取不等于拆分缺失）。
            cache_state = 'known'
        else:
            consistent = hit is not None and miss is not None and (prompt is None or hit + miss == prompt)
            if not consistent:
                # 原始数值留在 raw_usage_json 供排查；不把不一致拆分用于计价。
                hit = miss = None
                cache_state = 'unreported' if prompt is not None else 'unknown'
            elif hit + miss > 0:
                cache_state = 'split'
            elif prompt == 0 or cache_reported is True:
                cache_state = 'known'
            else:
                cache_state = 'unreported'
    elif prompt == 0:
        # prompt 明确为零时，命中与未命中都确定为 0；raw_usage_json 保留字段原貌。
        hit, miss, cache_state = 0, 0, 'known'
    elif prompt is not None:
        # 宿主总会同时返回两个默认 0；两者均零且无标志时保留未上报歧义。
        hit, miss, cache_state = None, None, 'unreported'
    else:
        hit = miss = None
        cache_state = 'unknown'

    # 宿主在没有 provider usage 时会把扁平 token 字段补成 0；有实际输出却所有计数都为零，
    # 在统计上应保守视为“用量未知”，避免把缺失误记成真实免费调用。
    response_preview = _read(raw, 'response', None)
    reasoning_preview = _read(raw, 'reasoning', None)
    has_output = bool(response_preview) or bool(reasoning_preview)
    normalized_counts = (prompt, completion, total, hit, miss)
    if (cache_reported is not True and has_output
            and any(v == 0 for v in normalized_counts)
            and all(v is None or v == 0 for v in normalized_counts)):
        prompt = completion = total = hit = miss = None
        total_derived = False
        cache_state = 'unknown'
        raw_snapshot['missing_usage_inferred'] = True

    any_count = any(v is not None for v in (prompt, completion, total, hit, miss))
    return {
        'prompt_tokens': prompt,
        'completion_tokens': completion,
        'total_tokens': total,
        'total_derived': total_derived,
        'cache_hit_tokens': hit,
        'cache_miss_tokens': miss,
        'cache_state': cache_state,
        'cache_reported': cache_reported,
        'usage_known': any_count,
        'raw_usage': raw_snapshot,
    }


def _decimal_rate(value: Any, field_name: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f'价目字段 {field_name} 必须是非负十进制数')
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f'价目字段 {field_name} 不是合法十进制数') from None
    if not dec.is_finite() or dec < 0:
        raise ValueError(f'价目字段 {field_name} 必须有限且非负')
    return dec


def _decimal_text(dec: Decimal) -> str:
    if dec == 0:
        return '0'
    text = format(dec.normalize(), 'f')
    return text


def _coerce_datetime(value: Any) -> datetime:
    """转成带时区的 datetime；naive 输入按系统本地时区解释，不静默当 UTC。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, tz=timezone.utc).astimezone()
    if isinstance(value, str):
        text = value.strip()
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        value = datetime.fromisoformat(text)
    if not isinstance(value, datetime):
        raise ValueError('需要 datetime、ISO 时间或 Unix 时间戳')
    if value.tzinfo is None or value.utcoffset() is None:
        return value.astimezone()
    return value


def _optional_datetime(value: Any) -> Optional[datetime]:
    if value is None or value == '':
        return None
    return _coerce_datetime(value)


@dataclass(frozen=True)
class _PriceRule:
    task: str
    model: str
    priority: int
    input_rate: Decimal
    cache_rate: Decimal
    output_rate: Decimal

    def specificity(self) -> tuple[int, int]:
        return (1 if self.task != '*' else 0, 1 if self.model != '*' else 0)


@dataclass(frozen=True)
class _PriceBook:
    version: str
    currency: str
    effective_from: Optional[datetime]
    effective_until: Optional[datetime]
    rules: tuple[_PriceRule, ...]
    snapshot_json: str

    def applies_at(self, at_utc: datetime) -> bool:
        if self.effective_from is not None and at_utc < self.effective_from:
            return False
        if self.effective_until is not None and at_utc >= self.effective_until:
            return False
        return True


def _parse_price_table(price_table: Any) -> tuple[_PriceBook, ...]:
    """把显式注入的价目转成冻结对象；不读任何外部配置。

    book: version, currency?='CNY', effective_from?, effective_until?, rules[]
    rule: task?='*', model?='*', priority?=0,
          input_per_million, cache_input_per_million, output_per_million
    价格单位均为 CNY / 百万 token；三档价格都必须显式写明（0 才是真免费）。
    """
    if price_table is None:
        return ()
    entries: Sequence[Any]
    if isinstance(price_table, Mapping):
        entries = [price_table]
    elif isinstance(price_table, Sequence) and not isinstance(price_table, (str, bytes, bytearray)):
        entries = price_table
    else:
        raise ValueError('price_table 必须为价目版本映射、其序列或 None')
    books: dict[str, _PriceBook] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError('每个价目版本必须是映射')
        version = entry.get('version', entry.get('id'))
        if not isinstance(version, str) or not version.strip():
            raise ValueError('价目版本必须有非空 version')
        version = version.strip()
        currency_raw = entry.get('currency', 'CNY')
        if not isinstance(currency_raw, str) or currency_raw.strip().upper() != 'CNY':
            raise ValueError('本地费用汇总目前只支持 CNY 币种')
        currency = 'CNY'
        try:
            effective_from = _optional_datetime(entry.get('effective_from'))
            effective_until = _optional_datetime(entry.get('effective_until'))
        except (ValueError, TypeError):
            raise ValueError(f'价目版本 {version} 的生效时间不是合法 ISO 时间') from None
        if effective_from is not None:
            effective_from = effective_from.astimezone(timezone.utc)
        if effective_until is not None:
            effective_until = effective_until.astimezone(timezone.utc)
        if effective_from is not None and effective_until is not None and effective_until <= effective_from:
            raise ValueError(f'价目版本 {version} 的 effective_until 必须晚于 effective_from')
        raw_rules = entry.get('rules')
        if not isinstance(raw_rules, (list, tuple)) or not raw_rules:
            raise ValueError(f'价目版本 {version} 必须提供非空 rules 列表')
        rules: list[_PriceRule] = []
        for raw_rule in raw_rules:
            if not isinstance(raw_rule, Mapping):
                raise ValueError(f'价目版本 {version} 的规则必须是映射')
            task = raw_rule.get('task', '*')
            model = raw_rule.get('model', '*')
            if not isinstance(task, str) or not isinstance(model, str):
                raise ValueError(f'价目版本 {version} 的 task/model 必须是字符串')
            task, model = task.strip() or '*', model.strip() or '*'
            priority = raw_rule.get('priority', 0)
            if isinstance(priority, bool) or not isinstance(priority, int):
                raise ValueError(f'价目版本 {version} 的 priority 必须是整数')
            def rate(*names: str) -> Decimal:
                present = [raw_rule[n] for n in names if n in raw_rule]
                if len(present) != 1:
                    raise ValueError(f'规则字段 {"/".join(names)} 必须且只能提供一个')
                return _decimal_rate(present[0], names[0])
            rules.append(_PriceRule(
                task=task, model=model, priority=priority,
                input_rate=rate('input_per_million', 'input_rate', 'input'),
                cache_rate=rate('cache_input_per_million', 'cache_input_rate', 'cache_input'),
                output_rate=rate('output_per_million', 'output_rate', 'output'),
            ))
        rules_sorted = tuple(sorted(rules, key=lambda r: (r.priority, r.task, r.model, _decimal_text(r.input_rate), _decimal_text(r.cache_rate), _decimal_text(r.output_rate)), reverse=True))
        snapshot = {
            'version': version, 'currency': currency,
            'effective_from': effective_from.isoformat() if effective_from else None,
            'effective_until': effective_until.isoformat() if effective_until else None,
            'rules': [
                {'task': r.task, 'model': r.model, 'priority': r.priority,
                 'input_per_million': _decimal_text(r.input_rate),
                 'cache_input_per_million': _decimal_text(r.cache_rate),
                 'output_per_million': _decimal_text(r.output_rate)}
                for r in rules_sorted
            ],
        }
        snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        book = _PriceBook(version, currency, effective_from, effective_until, rules_sorted, snapshot_json)
        prior = books.get(version)
        if prior is not None and prior.snapshot_json != snapshot_json:
            raise ValueError(f'价目版本 {version} 重复且内容不同；版本必须不可变')
        books[version] = book
    return tuple(books.values())


class UsageLedger:
    """学生插件自己的只增用量账本。db_path 由调用方给，导入不落盘。"""

    def __init__(self, db_path: str | Path, price_table: Any = None, now: Optional[Callable[[], Any]] = None) -> None:
        if db_path is None or not str(db_path).strip():
            raise ValueError('db_path 必须由调用方显式提供')
        self._db_path = str(db_path)
        self._now = now if now is not None else (lambda: datetime.now().astimezone())
        self._lock = threading.RLock()
        self._closed = False
        self._books = _parse_price_table(price_table)
        self._conn = self._connect()
        try:
            self._init_schema()
            self._register_price_versions()
        except Exception:
            self._conn.close()
            self._closed = True
            raise

    def _connect(self) -> sqlite3.Connection:
        if self._db_path != ':memory:':
            path = Path(self._db_path)
            if str(path.parent) not in ('', '.'):
                path.parent.mkdir(parents=True, exist_ok=True)
            db_target: str = str(path)
        else:
            db_target = ':memory:'
        conn = sqlite3.connect(db_target, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute(f'PRAGMA busy_timeout = {int(_BUSY_TIMEOUT_MS)}')
        conn.execute('PRAGMA journal_mode = WAL')
        conn.execute('PRAGMA synchronous = NORMAL')
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.execute('PRAGMA user_version = 1')

    def _register_price_versions(self) -> None:
        """价目版本首次登记后不可改；同版本同内容重载允许，不同内容抛 ValueError。"""
        if not self._books:
            return
        now_utc = self._current_time().astimezone(timezone.utc).isoformat()
        with self._lock:
            conn = self._conn
            conn.execute('BEGIN IMMEDIATE')
            try:
                for book in self._books:
                    existing = conn.execute('SELECT snapshot_json FROM price_versions WHERE version = ?', (book.version,)).fetchone()
                    if existing is not None:
                        if existing['snapshot_json'] != book.snapshot_json:
                            raise ValueError(f'价目版本 {book.version} 已登记且内容不同；版本必须不可变，请换新版本号')
                        continue
                    conn.execute(
                        'INSERT INTO price_versions(version, currency, snapshot_json, registered_at) VALUES (?,?,?,?)',
                        (book.version, book.currency, book.snapshot_json, now_utc),
                    )
                conn.execute('COMMIT')
            except Exception:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise

    def _current_time(self) -> datetime:
        value = self._now() if callable(self._now) else self._now
        return _coerce_datetime(value)

    @staticmethod
    def _resolve_status(raw: Any, status: Optional[str]) -> str:
        if status is not None:
            candidate = str(status).strip().lower()
            return candidate if candidate in _STATUSES else 'invalid'
        success = _read(raw, 'success', _MISSING)
        if success is True:
            return 'ok'
        if success is False:
            return 'error'
        if success is not _MISSING and success is not None:
            return 'error' if bool(success) is False else ('ok' if bool(success) else 'error')
        if _read(raw, 'error', None):
            return 'error'
        # raw=None 或缺 success 的未知形状：无法证明成功，记 invalid 而非虚构 ok。
        return 'invalid'

    @staticmethod
    def _match_rule(rule: _PriceRule, task: str, model: str) -> bool:
        task_ok = rule.task == '*' or (bool(task) and rule.task == task)
        model_ok = rule.model == '*' or (bool(model) and rule.model == model)
        return task_ok and model_ok

    def _select_price(self, at_utc: datetime, task: str, model: str) -> Optional[tuple[_PriceBook, _PriceRule]]:
        candidates: list[tuple[tuple[Any, ...], _PriceBook, _PriceRule]] = []
        for book in self._books:
            if not book.applies_at(at_utc):
                continue
            matching = [r for r in book.rules if self._match_rule(r, task, model)]
            if not matching:
                continue
            rule = max(matching, key=lambda r: (r.priority, r.specificity()))
            start_key = book.effective_from.timestamp() if book.effective_from is not None else float('-inf')
            # 新版本优先；同生效时刻优先级/精确匹配/版本号作稳定排序。
            rank = (start_key, rule.priority, rule.specificity(), book.version)
            candidates.append((rank, book, rule))
        if not candidates:
            return None
        _, book, rule = max(candidates, key=lambda item: item[0])
        return book, rule

    @staticmethod
    def _micros(value: Decimal) -> int:
        return int(value.quantize(Decimal('1'), rounding=_ERROR_HALF_UP))

    def _price_usage(self, at_utc: datetime, task: str, model: str, usage: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            'price_version': None, 'currency': None, 'price_snapshot_json': '{}',
            'pricing_basis': 'usage_missing', 'input_cost_micros': None,
            'output_cost_micros': None, 'cost_micros': None,
            'cost_status': 'unpriced', 'estimated': 0,
        }
        prompt = usage['prompt_tokens']
        completion = usage['completion_tokens']
        if prompt is None or completion is None:
            return out
        selected = self._select_price(at_utc, task, model)
        if selected is None:
            out['pricing_basis'] = 'no_price_rule'
            return out
        book, rule = selected
        cache_state = usage['cache_state']
        # 元/百万 token × token 的数值单位恰为微元（1e-6 元）。
        if cache_state == 'split':
            hit = usage['cache_hit_tokens']
            miss = usage['cache_miss_tokens']
            if hit is None or miss is None or hit + miss != prompt:
                # 正常 normalize 下不会到这里；不一致绝不编拆分。
                out['pricing_basis'] = 'usage_inconsistent_cache_split'
                return out
            input_raw = Decimal(hit) * rule.cache_rate + Decimal(miss) * rule.input_rate
            basis = 'reported_cache_split'
            bill_meta: dict[str, Any] = {'cache_hit_tokens': hit, 'cache_miss_tokens': miss}
        else:
            # unreported 或确认零命中：全部 prompt 按常规输入估算，并明示假设。
            input_raw = Decimal(prompt) * rule.input_rate
            basis = ('all_prompt_as_miss_cache_unreported' if cache_state == 'unreported'
                     else ('known_zero_prompt' if prompt == 0 else 'known_zero_cache_prompt_as_input'))
            bill_meta = {'cache_hit_tokens_assumed': 0, 'cache_miss_tokens_assumed': prompt}
        output_raw = Decimal(completion) * rule.output_rate
        input_cost = self._micros(input_raw)
        output_cost = self._micros(output_raw)
        snapshot = {
            'version': book.version, 'currency': book.currency,
            'rule': {'task': rule.task, 'model': rule.model, 'priority': rule.priority,
                     'input_per_million': _decimal_text(rule.input_rate),
                     'cache_input_per_million': _decimal_text(rule.cache_rate),
                     'output_per_million': _decimal_text(rule.output_rate)},
            'basis': basis, 'billing': bill_meta,
            'input_cost_micros': input_cost, 'output_cost_micros': output_cost,
            'cost_micros': input_cost + output_cost, 'rounding': 'ROUND_HALF_UP per input/output total',
        }
        out.update({
            'price_version': book.version, 'currency': book.currency,
            'price_snapshot_json': json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
            'pricing_basis': basis, 'input_cost_micros': input_cost,
            'output_cost_micros': output_cost, 'cost_micros': input_cost + output_cost,
            'cost_status': 'estimated', 'estimated': 1,
        })
        return out

    def record(self, raw: Any, feature: str = '', status: Optional[str] = None, elapsed_ms: Any = None,
               *, call_id: Optional[str] = None, task_name: Optional[str] = None,
               requested_model: Optional[str] = None) -> dict[str, Any]:
        """旁路写入一条实际模型调用；任何异常只记日志并返回 recorded=False，不抛给主流程。

        raw 可为 ctx.llm.generate 的 dict、getattr 对象，或超时/取消时的 None（须显式给 status）。
        feature 是学生业务功能；task_name 不传则尝试从 raw.task_name/requested_task 取。
        returned_model 永远只是响应里的配置显示名/别名，不是供应商真实模型声明。
        同一 call_id（或 raw.id/raw.call_id）重复调用幂等：保留第一次内容并返回 duplicate=True。
        """
        try:
            with self._lock:
                if self._closed or self._conn is None:
                    return {'recorded': False, 'duplicate': False, 'error': 'ledger_closed'}
                raw_id = _read(raw, 'call_id', None) or _read(raw, 'id', None)
                ident = (call_id if call_id is not None else raw_id)
                if not isinstance(ident, str) or not ident.strip():
                    ident = uuid.uuid4().hex
                ident = ident.strip()[:128]
                feature_clean = _clean_text(feature, 80) or 'other'
                task_raw = task_name if task_name is not None else _first_present(_read(raw, 'task_name', None), _read(raw, 'requested_task', None))
                task_clean = _clean_text(task_raw, 120)
                returned_model = _clean_text(_read(raw, 'model', None) or _read(raw, 'model_name', None), 160)
                req_model_raw = requested_model if requested_model is not None else _read(raw, 'requested_model', None)
                req_model = _clean_text(req_model_raw, 160)
                final_status = self._resolve_status(raw, status)
                error_value = _read(raw, 'error', None)
                error_summary = _short_error(error_value) if error_value else ''
                elapsed = _elapsed(elapsed_ms)
                local_dt = self._current_time()
                offset = local_dt.utcoffset() or timedelta(0)
                offset_minutes = int(offset.total_seconds() // 60)
                utc_dt = local_dt.astimezone(timezone.utc)
                at_utc = utc_dt.isoformat(timespec='microseconds')
                at_local = local_dt.isoformat(timespec='microseconds')
                local_date = local_dt.date().isoformat()
                usage = normalize_usage(raw)
                price = self._price_usage(utc_dt, task_clean or feature_clean, returned_model or req_model, usage)
                raw_json = json.dumps(usage['raw_usage'], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
                values = (
                    ident, at_utc, at_local, offset_minutes, local_date, feature_clean, task_clean, req_model, returned_model,
                    final_status, error_summary, elapsed,
                    usage['prompt_tokens'], usage['completion_tokens'], usage['total_tokens'],
                    usage['cache_hit_tokens'], usage['cache_miss_tokens'],
                    1 if usage['usage_known'] else 0, usage['cache_state'], raw_json,
                    price['price_version'], price['currency'], price['price_snapshot_json'], price['pricing_basis'],
                    price['input_cost_micros'], price['output_cost_micros'], price['cost_micros'],
                    price['cost_status'], price['estimated'],
                )
                conn = self._conn
                conn.execute('BEGIN IMMEDIATE')
                try:
                    cur = conn.execute(
                        'INSERT INTO llm_calls (id,at_utc,at_local,tz_offset_minutes,local_date,feature,task_name,requested_model,returned_model,'
                        'status,error_summary,elapsed_ms,prompt_tokens,completion_tokens,total_tokens,cache_hit_tokens,cache_miss_tokens,'
                        'usage_known,cache_state,raw_usage_json,price_version,currency,price_snapshot_json,pricing_basis,'
                        'input_cost_micros,output_cost_micros,cost_micros,cost_status,estimated) '
                        'VALUES (' + ','.join(['?'] * 29) + ') ON CONFLICT(id) DO NOTHING', values,
                    )
                    inserted = cur.rowcount == 1
                    row = conn.execute('SELECT * FROM llm_calls WHERE id = ?', (ident,)).fetchone()
                    conn.execute('COMMIT')
                except Exception:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                    raise
                result = self._row_to_public(row)
                result['recorded'] = bool(inserted)
                result['duplicate'] = not inserted
                return result
        except Exception as exc:
            logger.warning('LLM 用量账本写入失败（不影响模型业务）: %s: %s', type(exc).__name__, str(exc)[:180])
            return {'recorded': False, 'duplicate': False, 'error': f'{type(exc).__name__}: {str(exc)[:180]}'}

    @staticmethod
    def _row_to_public(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
        data = dict(row)
        data['usage_known'] = bool(data.get('usage_known'))
        data['estimated'] = bool(data.get('estimated'))
        try:
            data['raw_usage'] = json.loads(data.get('raw_usage_json') or '{}')
        except (ValueError, TypeError):
            data['raw_usage'] = {}
        try:
            data['price_snapshot'] = json.loads(data.get('price_snapshot_json') or '{}')
        except (ValueError, TypeError):
            data['price_snapshot'] = {}
        data.pop('raw_usage_json', None)
        data.pop('price_snapshot_json', None)
        micros = data.get('cost_micros')
        data['estimated_cost'] = (format((Decimal(int(micros)) / _MICROS).quantize(Decimal('0.000001')), 'f')
                                 if data.get('cost_status') == 'estimated' and micros is not None else None)
        return data

    @staticmethod
    def _coerce_day(value: Any, fallback: Callable[[], str]) -> str:
        if value is None:
            return fallback()
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, _date):
            return value.isoformat()
        if isinstance(value, str):
            text = value.strip()
            try:
                if len(text) == 10:
                    return _date.fromisoformat(text).isoformat()
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
                return parsed.date().isoformat()
            except ValueError:
                raise ValueError(f'日期格式应为 YYYY-MM-DD: {value!r}') from None
        raise ValueError('日期参数需要 date、datetime 或 YYYY-MM-DD 字符串')

    def _today(self) -> str:
        return self._current_time().date().isoformat()

    @staticmethod
    def _empty_totals() -> dict[str, Any]:
        return {
            'calls': 0, 'ok_calls': 0, 'error_calls': 0,
            'unknown_usage_calls': 0, 'known_calls': 0,
            'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0, 'cached_tokens': 0,
            'known_cache_calls': 0, 'known_cost_calls': 0, 'unpriced_calls': 0,
            'cost_micros': None, 'estimated_cost': None, 'currency': 'CNY',
        }

    @staticmethod
    def _fold_totals(acc: dict[str, Any], raw: Mapping[str, Any]) -> None:
        acc['calls'] += int(raw['calls'] or 0)
        acc['ok_calls'] += int(raw['ok_calls'] or 0)
        acc['error_calls'] += int(raw['error_calls'] or 0)
        acc['unknown_usage_calls'] += int(raw['unknown_usage_calls'] or 0)
        acc['known_calls'] += int(raw['known_calls'] or 0)
        for key, column in (('input_tokens', 'input_tokens'), ('output_tokens', 'output_tokens'),
                            ('total_tokens', 'total_tokens'), ('cached_tokens', 'cached_tokens'),
                            ('known_cache_calls', 'known_cache_calls'), ('known_cost_calls', 'known_cost_calls'),
                            ('unpriced_calls', 'unpriced_calls')):
            acc[key] += int(raw[column] or 0)
        if raw['cost_micros_known'] is not None:
            acc['cost_micros'] = int(acc['cost_micros'] or 0) + int(raw['cost_micros_known'])
            acc['known_cost_calls'] = int(acc['known_cost_calls'])  # already folded above

    @staticmethod
    def _finalize_totals(acc: dict[str, Any]) -> dict[str, Any]:
        result = dict(acc)
        if result['known_cost_calls'] > 0 and result['cost_micros'] is not None:
            result['estimated_cost'] = format((Decimal(int(result['cost_micros'])) / _MICROS).quantize(Decimal('0.000001')), 'f')
        else:
            result['cost_micros'] = None
            result['estimated_cost'] = None
        result['currency'] = 'CNY'
        return result

    def summary(self, days: Optional[int] = None, *, today: Any = None, date: Any = None,
                start_date: Any = None, end_date: Any = None, feature: Optional[str] = None) -> dict[str, Any]:
        """按本地日期闭区间聚合；未给范围参数时默认今天一天。

        用法：summary(days=7, today='2026-12-18')；summary(date='2026-12-18')；
        summary(start_date='2026-12-01', end_date='2026-12-18')；可另加 feature='polish'。
        返回顶层 totals 字段及 by_feature（feature -> totals）、by_day（YYYY-MM-DD -> totals）。
        全 range 未计价且没有任何估算时 cost_micros/estimated_cost 为 None，绝不冒充 0 元。
        """
        with self._lock:
            if self._closed or self._conn is None:
                raise RuntimeError('ledger_closed')
            if date is not None and (start_date is not None or end_date is not None):
                raise ValueError('date 与 start_date/end_date 不能同时使用')
            if (start_date is None) != (end_date is None):
                raise ValueError('start_date 与 end_date 必须成对提供')
            if start_date is not None and days is not None:
                raise ValueError('指定 start_date/end_date 时不再传 days')
            if date is not None and days is not None:
                raise ValueError('date 与 days 不能同时使用')
            default_today = lambda: self._today()
            if date is not None:
                first = last = self._coerce_day(date, default_today)
            elif start_date is not None:
                first = self._coerce_day(start_date, default_today)
                last = self._coerce_day(end_date, default_today)
                if first > last:
                    raise ValueError('start_date 不能晚于 end_date')
            else:
                span = 1 if days is None else days
                if isinstance(span, bool) or not isinstance(span, int) or span < 1 or span > 36600:
                    raise ValueError('days 必须是 1..36600 的整数')
                last = self._coerce_day(today, default_today)
                first = (_date.fromisoformat(last) - timedelta(days=span - 1)).isoformat()
            sql = (
                'SELECT feature, local_date, COUNT(*) AS calls, '
                "SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok_calls, "
                "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS error_calls, "
                "SUM(CASE WHEN usage_known = 0 THEN 1 ELSE 0 END) AS unknown_usage_calls, "
                "SUM(CASE WHEN usage_known = 1 THEN 1 ELSE 0 END) AS known_calls, "
                'COALESCE(SUM(prompt_tokens),0) AS input_tokens, COALESCE(SUM(completion_tokens),0) AS output_tokens, '
                'COALESCE(SUM(total_tokens),0) AS total_tokens, '
                "COALESCE(SUM(CASE WHEN cache_state IN ('known','split') THEN COALESCE(cache_hit_tokens,0) ELSE 0 END),0) AS cached_tokens, "
                "SUM(CASE WHEN cache_state IN ('known','split') THEN 1 ELSE 0 END) AS known_cache_calls, "
                "SUM(CASE WHEN cost_status = 'estimated' THEN 1 ELSE 0 END) AS known_cost_calls, "
                "SUM(CASE WHEN cost_status = 'unpriced' THEN 1 ELSE 0 END) AS unpriced_calls, "
                'SUM(CASE WHEN cost_status = \'estimated\' THEN COALESCE(cost_micros,0) ELSE 0 END) AS cost_micros_known '
                'FROM llm_calls WHERE local_date >= ? AND local_date <= ?'
            )
            params: list[Any] = [first, last]
            if feature is not None:
                sql += ' AND feature = ?'
                params.append(str(feature))
            sql += ' GROUP BY feature, local_date ORDER BY feature, local_date'
            rows = self._conn.execute(sql, params).fetchall()
            total = self._empty_totals()
            by_feature: dict[str, dict[str, Any]] = {}
            by_day: dict[str, dict[str, Any]] = {}
            for row in rows:
                fkey, dkey = row['feature'], row['local_date']
                if fkey not in by_feature:
                    by_feature[fkey] = self._empty_totals()
                if dkey not in by_day:
                    by_day[dkey] = self._empty_totals()
                self._fold_totals(total, row)
                self._fold_totals(by_feature[fkey], row)
                self._fold_totals(by_day[dkey], row)
            totals = self._finalize_totals(total)
            totals.update({
                'start_date': first, 'end_date': last,
                'by_feature': {k: self._finalize_totals(by_feature[k]) for k in sorted(by_feature)},
                'by_day': {k: self._finalize_totals(by_day[k]) for k in sorted(by_day)},
            })
            return totals

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """最近 limit 条调用（新到旧，最多 500）；供 UI 只读，不含请求正文或密钥。"""
        if isinstance(limit, bool):
            limit = 50
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 50
        count = max(0, min(500, count))
        if count == 0:
            return []
        with self._lock:
            if self._closed or self._conn is None:
                raise RuntimeError('ledger_closed')
            rows = self._conn.execute(
                'SELECT * FROM llm_calls ORDER BY at_utc DESC, rowid DESC LIMIT ?', (count,)
            ).fetchall()
            return [self._row_to_public(row) for row in rows]

    def price_versions(self) -> list[dict[str, Any]]:
        """只读列出已登记的不可变价目版本；只含注入过的价目，不读取宿主文件。"""
        with self._lock:
            if self._closed or self._conn is None:
                raise RuntimeError('ledger_closed')
            rows = self._conn.execute('SELECT version, currency, snapshot_json, registered_at FROM price_versions ORDER BY version').fetchall()
            result = []
            for row in rows:
                item = dict(row)
                try:
                    item['snapshot'] = json.loads(item.pop('snapshot_json'))
                except (ValueError, TypeError):
                    item['snapshot'] = {}
                result.append(item)
            return result

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._conn.close()
                except Exception:
                    pass

    def __enter__(self) -> 'UsageLedger':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _first_present(*values: Any) -> Any:
    for value in values:
        if value is not None and value != '':
            return value
    return ''
