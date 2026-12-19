# -*- coding: utf-8 -*-
"""用量小账本的只读回归：真实页面脚本 + 假宿主桥，不启动浏览器或 MaiBot。

Node.js 只负责提供最小 DOM 桩。查询 Promise 由测试手动兑现，因而可以观察
加载中、空账本、失败后保留上次账本、再次刷新成功，以及缺价/未知不当 0。
"""
from __future__ import annotations

import copy
import html as html_mod
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / 'webui' / 'usage.html'
NODE = shutil.which('node')
pytestmark = pytest.mark.skipif(NODE is None, reason='用量页脚本回归需要 Node.js')


_RUNNER = r'''
const fs = require('fs');
const vm = require('vm');
const page = fs.readFileSync('webui/usage.html', 'utf8');
const found = page.match(/<script>([\s\S]*?)<\/script>/);
if (!found) throw new Error('页面里找不到内联脚本');
const source = found[1];
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));

function fakeEl(init) {
  const el = {
    disabled: false, hidden: false, textContent: '', innerHTML: '', attrs: {},
    getAttribute: function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    setAttribute: function (k, v) { this.attrs[k] = String(v); }
  };
  Object.keys(init || {}).forEach(function (k) {
    if (k === 'attrs') Object.assign(el.attrs, init.attrs);
    else el[k] = init[k];
  });
  return el;
}

function makeHarness(c) {
  const els = {
    view: fakeEl({innerHTML: c.initialView || ''}),
    refreshBtn: fakeEl({disabled: true, textContent: '重新查账', attrs: {'data-act': 'refresh'}}),
    backBtn: fakeEl({hidden: true, textContent: '← 回校园手帐', attrs: {'data-act': 'back'}}),
    meta: fakeEl({textContent: '初始等待文案'})
  };
  const st = {els: els, pending: [], calls: [], actions: [], nav: [], timers: new Map(), nextTimer: 1, readyHandlers: []};
  function query(name, args) {
    const idx = st.calls.length;
    st.calls.push({name: name, args: args});
    const spec = (c.responses || [])[idx];
    if (!spec) throw new Error('未配置的查询 #' + (idx + 1));
    if (Object.prototype.hasOwnProperty.call(spec, 'throw')) throw new Error(String(spec.throw));
    return new Promise(function (resolve, reject) { st.pending.push({resolve: resolve, reject: reject}); });
  }
  const win = {
    addEventListener: function (name, fn) { if (name === 'maibot:ready') st.readyHandlers.push(fn); }
  };
  if (c.bridge) {
    win.maibot = {
      query: query,
      action: function (name, args) { st.actions.push({name: name, args: args}); return Promise.resolve({}); }
    };
    if (c.navigate !== false) win.maibot.navigate = function (id) { st.nav.push(id); return Promise.resolve({}); };
  }
  const doc = {
    getElementById: function (id) { return els[id] || null; },
    addEventListener: function (name, fn) { if (name === 'click') st.clickHandler = fn; }
  };
  const sandbox = {
    window: win, document: doc,
    setInterval: function (fn, ms) { const id = st.nextTimer++; st.timers.set(id, {fn: fn, ms: ms}); return id; },
    clearInterval: function (id) { st.timers.delete(id); }
  };
  st.ctx = vm.createContext(sandbox);
  st.win = win;
  return st;
}

function readState(st, expr) { return vm.runInContext(expr, st.ctx); }
function snapshot(st) {
  return {
    view: st.els.view.innerHTML,
    meta: st.els.meta.textContent,
    refreshDisabled: st.els.refreshBtn.disabled,
    refreshText: st.els.refreshBtn.textContent,
    refreshBusy: st.els.refreshBtn.getAttribute('aria-busy'),
    backHidden: st.els.backBtn.hidden,
    phase: readState(st, 'STATE.phase'),
    metric: readState(st, 'STATE.metric'),
    error: readState(st, 'STATE.error'),
    calls: st.calls.map(function (c) { return {name: c.name, args: JSON.parse(JSON.stringify(c.args))}; }),
    actions: st.actions.slice(),
    nav: st.nav.slice(),
    pending: st.pending.length,
    timers: st.timers.size
  };
}
async function flush() {
  await new Promise(function (resolve) { setImmediate(resolve); });
  await new Promise(function (resolve) { setImmediate(resolve); });
}
async function deliver(st, spec) {
  if (!Object.prototype.hasOwnProperty.call(spec, 'throw')) {
    if (!st.pending.length) throw new Error('查询没有处于等待状态');
    const slot = st.pending.shift();
    if (Object.prototype.hasOwnProperty.call(spec, 'reject')) slot.reject(new Error(String(spec.reject)));
    else slot.resolve(spec.value);
  }
  await flush();
}

async function runCase(c) {
  const st = makeHarness(c);
  vm.runInContext(source, st.ctx);
  const out = {afterStart: snapshot(st)};
  if (c.pure) {
    out.pure = vm.runInContext('(' + c.pure + ')', st.ctx);
    return out;
  }
  if (!c.bridge) return out;
  const responses = c.responses || [];
  const snaps = [];
  if (responses.length) {
    await deliver(st, responses[0]);
    snaps.push(snapshot(st));
  }
  for (let i = 1; i < responses.length; i++) {
    st.clickHandler({target: st.els.refreshBtn});
    snaps.push(Object.assign({duringRefresh: true}, snapshot(st)));
    await deliver(st, responses[i]);
    snaps.push(snapshot(st));
  }
  out.snapshots = snaps;
  if (c.after) {
    out.afters = [];
    for (const action of c.after) {
      let dataAct, extra = null;
      if (action === 'metricCost') { dataAct = 'metric'; extra = 'cost'; }
      else if (action === 'metricTokens') { dataAct = 'metric'; extra = 'tokens'; }
      else if (action === 'back') { dataAct = 'back'; }
      else throw new Error('未知测试动作 ' + action);
      const attrs = {'data-act': dataAct};
      if (extra) attrs['data-metric'] = extra;
      const fake = {
        attrs: attrs,
        getAttribute: function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
        parentNode: null
      };
      st.clickHandler({target: fake});
      await flush();
      out.afters.push(snapshot(st));
    }
  }
  return out;
}

(async function () {
  const results = [];
  for (const c of payload.cases) results.push(await runCase(c));
  process.stdout.write(JSON.stringify(results));
})().catch(function (err) {
  process.stderr.write(String((err && err.stack) || err));
  process.exit(1);
});
'''


def run_usage(cases):
    """每个 case 使用全新页面上下文；返回真实脚本的 DOM 状态快照。"""
    done = subprocess.run(
        [NODE, '-e', _RUNNER],
        input=json.dumps({'cases': cases}, ensure_ascii=False),
        capture_output=True, text=True, encoding='utf-8', cwd=str(ROOT), timeout=25,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def good_response():
    return {
        'generated_at': '2026-12-18T20:17:00+08:00',
        'summary': {
            'calls': 12, 'ok_calls': 11, 'error_calls': 1,
            'known_calls': 10, 'unknown_usage_calls': 2,
            'input_tokens': 12000, 'output_tokens': 3000, 'total_tokens': 15000,
            'cached_tokens': 4200, 'known_cache_calls': 10,
            'cost_micros': 12345, 'estimated_cost_yuan': '0.012345', 'currency': 'CNY',
            'pricing_version': '2026-12-18 本地价目 v1',
            'known_cost_calls': 7, 'unpriced_calls': 5,
        },
        'by_feature': [
            {'feature': 'planner', 'label': '校园叙事', 'calls': 7, 'total_tokens': 9000,
             'estimated_cost_yuan': '0.012345', 'cost_state': 'estimated'},
            {'feature': 'polish', 'label': '表达润色', 'calls': 5, 'total_tokens': 6000,
             'estimated_cost_yuan': '0.000000', 'cost_state': 'unpriced'},
        ],
        'by_day': [
            {'date': '2026-12-16', 'total_tokens': 0, 'cost_micros': 0},
            {'date': '2026-12-17', 'total_tokens': 4500, 'cost_micros': 3000},
            {'date': '2026-12-18', 'total_tokens': 10500, 'cost_micros': 9345},
        ],
        'recent': [
            {'at': '2026-12-18T20:15:00+08:00', 'feature': 'planner', 'label': '校园叙事',
             'status': 'ok', 'model': 'test-model-a', 'prompt_tokens': 1000,
             'completion_tokens': 250, 'total_tokens': 1250, 'cache_hit_tokens': 400,
             'estimated_cost_yuan': '0.000987', 'cost_state': 'estimated'},
            {'at': '2026-12-18T20:16:00+08:00', 'feature': 'polish', 'label': '表达润色',
             'status': 'error', 'model': 'test-model-b', 'prompt_tokens': None,
             'completion_tokens': None, 'total_tokens': None, 'cache_hit_tokens': None,
             'estimated_cost_yuan': None, 'cost_state': 'unpriced'},
            {'at': '2026-12-18T20:16:30+08:00', 'feature': 'memory', 'label': '记忆整理',
             'status': 'ok', 'model': 'test-model-c', 'prompt_tokens': 0,
             'completion_tokens': 0, 'total_tokens': 0, 'cache_hit_tokens': 0,
             'estimated_cost_yuan': '0.000000', 'cost_state': 'unknown_usage'},
        ],
    }


def full_zero_response():
    return {
        'generated_at': '2026-12-18T20:20:00+08:00',
        'summary': {
            'calls': 2, 'ok_calls': 2, 'error_calls': 0,
            'known_calls': 2, 'unknown_usage_calls': 0,
            'input_tokens': 200, 'output_tokens': 0, 'total_tokens': 200,
            'cached_tokens': 0, 'known_cache_calls': 2,
            'cost_micros': 0, 'estimated_cost_yuan': '0.000000', 'currency': 'CNY',
            'pricing_version': '免费测试价目', 'known_cost_calls': 2, 'unpriced_calls': 0,
        },
        'by_feature': [
            {'feature': 'free', 'label': '免费小任务', 'calls': 2, 'total_tokens': 200,
             'estimated_cost_yuan': '0.000000', 'cost_state': 'estimated'},
        ],
        'by_day': [
            {'date': '2026-12-17', 'total_tokens': 0, 'cost_micros': 0},
            {'date': '2026-12-18', 'total_tokens': 200, 'cost_micros': 0},
        ],
        'recent': [
            {'at': '2026-12-18T20:19:00+08:00', 'feature': 'free', 'label': '免费小任务',
             'status': 'ok', 'model': 'local-free', 'prompt_tokens': 200,
             'completion_tokens': 0, 'total_tokens': 200, 'cache_hit_tokens': 0,
             'estimated_cost_yuan': '0.000000', 'cost_state': 'estimated'},
        ],
    }


def all_unknown_response():
    return {
        'generated_at': '2026-12-18T20:22:00+08:00',
        'summary': {
            'calls': 3, 'ok_calls': 1, 'error_calls': 2,
            'known_calls': 0, 'unknown_usage_calls': 3,
            'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0,
            'cached_tokens': 0, 'known_cache_calls': 0,
            'cost_micros': 0, 'estimated_cost_yuan': None, 'currency': 'CNY',
            'pricing_version': None, 'known_cost_calls': 0, 'unpriced_calls': 3,
        },
        'by_feature': [
            {'feature': 'planner', 'label': '校园叙事', 'calls': 3, 'total_tokens': 0,
             'estimated_cost_yuan': '0.000000', 'cost_state': 'unknown_usage'},
        ],
        'by_day': [{'date': '2026-12-18', 'total_tokens': 0, 'cost_micros': 0}],
        'recent': [
            {'at': '2026-12-18T20:21:00+08:00', 'feature': 'planner', 'label': '校园叙事',
             'status': 'error', 'model': 'failed-model', 'prompt_tokens': 0,
             'completion_tokens': 0, 'total_tokens': 0, 'cache_hit_tokens': 0,
             'estimated_cost_yuan': '0.000000', 'cost_state': 'unknown_usage'},
        ],
    }


def updated_response():
    return {
        'generated_at': '2026-12-18T20:30:00+08:00',
        'summary': {
            'calls': 4, 'ok_calls': 4, 'error_calls': 0,
            'known_calls': 4, 'unknown_usage_calls': 0,
            'input_tokens': 500, 'output_tokens': 100, 'total_tokens': 600,
            'cached_tokens': None, 'known_cache_calls': 0,
            'cost_micros': None, 'estimated_cost_yuan': None, 'currency': 'CNY',
            'pricing_version': None, 'known_cost_calls': 0, 'unpriced_calls': 0,
        },
        'by_feature': [], 'by_day': [], 'recent': [],
    }


def value(response):
    return {'value': response}


def ok_bridge(response):
    return {'bridge': True, 'responses': [value(response)], 'navigate': True}


_TAG = re.compile(r'<[^>]+>')


def text_only(fragment):
    return re.sub(r'\s+', ' ', html_mod.unescape(_TAG.sub('', fragment))).strip()


def visible(rendered):
    return re.sub(r'\s+', ' ', html_mod.unescape(_TAG.sub(' ', rendered))).strip()


def kpi(rendered, key):
    match = re.search(
        r'<article class="kpi [^"]+" data-kpi="' + re.escape(key) +
        r'"><div class="kpi-head">.*?</div><div class="kpi-value">(.*?)</div><div class="kpi-sub">(.*?)</div></article>',
        rendered, re.S,
    )
    assert match, '找不到摘要格 ' + key
    return text_only(match.group(1)), text_only(match.group(2))


def block(rendered, start_class, end_marker='</section>'):
    start = rendered.index(start_class)
    end = rendered.index(end_marker, start)
    return rendered[start:end + len(end_marker)]


def assert_clean(rendered):
    for residue in ('undefined', 'NaN', '[object Object]', '[object Array]',
                    'Infinity', '{{', '}}', '__USAGE', '__RAW__', '<script', '</script>'):
        assert residue not in rendered, residue


def weekday(date_text):
    return '周' + '一二三四五六日'[datetime.strptime(date_text, '%Y-%m-%d').weekday()]


# ---------------------------------------------------------------- 页面本身与纯格式化

def test_page_is_self_contained_warm_paper_page():
    source = PAGE.read_text(encoding='utf-8')
    assert '<!DOCTYPE html>' in source
    assert source.count('<script>') == 1 and source.count('</script>') == 1
    assert 'window.maibot.query("usage", {})' in source
    assert 'ui_refresh' not in source and '.action(' not in source
    assert '__USAGE' not in source and 'suddenly' not in source
    # 复用 overview 的暖纸/暗色变量与手绘圆角语言，而不是外链主题或通用大紫卡。
    for token in ('--paper:#FBF8F1', '--yellow:#F6D46A', '--mint:#8FD9C0', '--pink:#F7A8B8',
                  '--blue:#8EC5E8', '--ink:#3A332A', '--paper:#2A2620', '--card:#332E26',
                  '--hand:"KaiTi"', '255px 15px 225px 15px/15px 225px 15px 255px',
                  '.dark{', '.card{', '.reading-guide', '.tbl', '.stamp', '.tape', '.state.ok'):
        assert token in source, token
    assert not re.search(r'https?://|@import|<link\b|<img\b|<iframe\b|<script\s+src|fetch\(|XMLHttpRequest|WebSocket|url\(', source, re.I)
    # 无脚本/尚未收到响应时的初始区：先说明是什么、为什么空、未知不当 0。
    initial = source.split('<div id="view">', 1)[1].split('<script>', 1)[0]
    assert '账本刚翻开，还没开始记数' in initial
    assert '不是已经花了 0' in initial
    assert 'Token' in initial and '费用只是本地估算' in initial and '供应商账单' in initial
    assert '缓存命中' in initial and '缺价' in initial
    assert '还没有' in initial and '重新查账' not in initial  # 初始只解释，不假装已有查询结果
    assert '<svg' not in initial and 'NaN' not in initial and '{{' not in initial


def test_formatters_keep_unknown_zero_and_partial_cost_distinct():
    pure = r'''({
      tokens0: fmtTokens(0), tokensNull: fmtTokens(null), tokensEmpty: fmtTokens(""),
      tokensBad: fmtTokens(-1), tokensStr: fmtTokens("15000"), tokensGroup: fmtTokens(1500000),
      rate: fmtRate(4200, 12000), rateZero: fmtRate(0, 200), rateFull: fmtRate(100, 100),
      rateNoInput: fmtRate(0, 0), rateMoreCached: fmtRate(201, 200),
      rateTiny: fmtRate(1, 100000), rateAlmostFull: fmtRate(99999, 100000),
      rateRepeat: fmtRate(1, 3),
      yuanRaw: fmtYuan("0.012345"), yuanZero: fmtYuan("0.000000", 0),
      yuanMicros: fmtYuan(null, 1), yuanMicrosZero: fmtYuan(null, 0),
      yuanFallback: fmtYuan("", 12345678), yuanTrailing: fmtYuan("12.500000"),
      yuanBad: fmtYuan("<img src=x>", 0), yuanExp: fmtYuan("1.2e-4", 0),
      yuanMissing: fmtYuan(null, null), yuanNegative: fmtYuan("-1.00", 0),
      weekday: dateParts("2026-12-18").weekday, unnamedLabel: featureLabel({feature:"", label:""}),
      badDate: dateParts("2026-02-30") === null,
      badTime: fmtDateTime("<img src=x onerror=alert(1)>"),
      unpricedZero: costInfo({estimated_cost_yuan:"0.000000", cost_state:"unpriced"}),
      unknownUsage: costInfo({estimated_cost_yuan:"0.000000", cost_state:"unknown_usage"}),
      estimatedZero: costInfo({estimated_cost_yuan:"0.000000", cost_state:"estimated"}),
      partialFeature: costInfo({estimated_cost_yuan:"0.010000", cost_state:"partial_estimated"}),
      noRaw: costInfo({estimated_cost_yuan:"not-a-number", cost_state:"estimated"}),
      summaryUnpriced: summaryCost({calls:2, known_cost_calls:0, unpriced_calls:2, estimated_cost_yuan:"0.000000", cost_micros:0}),
      summaryPartial: summaryCost({calls:2, known_cost_calls:1, unpriced_calls:1, estimated_cost_yuan:"0.010000"}),
      summaryZeroKnown: summaryCost({calls:2, known_cost_calls:2, unpriced_calls:0, estimated_cost_yuan:"0.000000"}),
      allUnknown: coverageInfo({calls:3, known_calls:0}),
      partialCoverage: coverageInfo({calls:3, known_calls:2}),
      fullCoverage: coverageInfo({calls:3, known_calls:3}),
      partialCache: kpiCache({calls:12, known_cache_calls:4, cached_tokens:400, input_tokens:12000}, {calls:12, known:10, complete:false}),
      noInputCache: kpiCache({calls:3, known_cache_calls:3, cached_tokens:0, input_tokens:0}, {calls:3, known:3, complete:true}),
      oddCache: kpiCache({calls:3, known_cache_calls:3, cached_tokens:22, input_tokens:20}, {calls:3, known:3, complete:true})
    })'''
    out = run_usage([{'bridge': False, 'pure': pure}])[0]['pure']
    assert out['tokens0'] == '0' and out['tokensStr'] == '15,000' and out['tokensGroup'] == '1,500,000'
    assert out['tokensNull'] == out['tokensEmpty'] == out['tokensBad'] == '—'
    assert out['rate'] == '35%' and out['rateZero'] == '0%' and out['rateFull'] == '100%'
    assert out['rateNoInput'] == '—' and out['rateMoreCached'] == '—'
    assert out['rateTiny'] == '<0.01%' and out['rateAlmostFull'] == '<100%' and out['rateRepeat'] == '33.33%'
    assert out['yuanRaw'] == '¥0.012345' and out['yuanTrailing'] == '¥12.50'
    assert out['yuanZero'] == '¥0.00' and out['yuanMicros'] == '¥0.000001' and out['yuanMicrosZero'] == '¥0.00'
    assert out['yuanFallback'] == '¥12.345678'
    assert out['yuanBad'] == out['yuanExp'] == out['yuanMissing'] == out['yuanNegative'] == '—'
    assert out['weekday'] == '周五' and out['badDate'] is True and out['badTime'] == '—'
    assert out['unnamedLabel'] == '未命名功能'
    assert out['unpricedZero']['available'] is False and out['unpricedZero']['text'] == '—'
    assert out['unknownUsage']['available'] is False and out['unknownUsage']['text'] == '—'
    assert out['estimatedZero']['available'] is True and out['estimatedZero']['text'] == '¥0.00'
    assert out['partialFeature']['available'] is True and out['partialFeature']['partial'] is True
    assert out['partialFeature']['text'] == '¥0.01'
    assert out['noRaw']['available'] is False and out['noRaw']['text'] == '—'
    assert out['summaryUnpriced']['available'] is False and out['summaryUnpriced']['text'] == '—'
    assert out['summaryPartial']['available'] is True and out['summaryPartial']['partial'] is True
    assert out['summaryZeroKnown']['available'] is True and out['summaryZeroKnown']['partial'] is False
    assert out['summaryZeroKnown']['text'] == '¥0.00'
    assert out['allUnknown'] == {'calls': 3, 'known': 0, 'complete': False, 'allUnknown': True}
    assert out['partialCoverage']['allUnknown'] is False and out['partialCoverage']['complete'] is False
    assert out['fullCoverage']['complete'] is True
    partial_cache = out['partialCache']
    assert 'data-kpi="cache"' in partial_cache
    assert '<div class="kpi-value">400</div>' in partial_cache
    assert '命中率 —' in visible(partial_cache) and '4 / 10' in visible(partial_cache)
    assert '%' not in visible(partial_cache)
    assert '命中 0 / 输入 0' in visible(out['noInputCache']) and '不计算命中率' in visible(out['noInputCache'])
    assert '超过输入' in visible(out['oddCache']) and '未计算' in visible(out['oddCache'])
    assert '<div class="kpi-value">—</div>' in out['noInputCache'] and '<div class="kpi-value">—</div>' in out['oddCache']


# ---------------------------------------------------------------- 查询生命周期

def test_boot_queries_usage_and_shows_meaningful_loading_state():
    out = run_usage([ok_bridge(good_response())])[0]
    starting = out['afterStart']
    assert starting['phase'] == 'loading'
    assert starting['refreshDisabled'] is True and starting['refreshText'] == '正在查账…'
    assert starting['refreshBusy'] == 'true'
    assert starting['backHidden'] is False
    assert starting['pending'] == 1 and starting['timers'] == 0
    assert starting['calls'] == [{'name': 'usage', 'args': {}}]
    assert starting['actions'] == [] and starting['nav'] == []
    assert starting['meta'] == '正在翻开用量小账本……'
    assert '正在翻开用量小账本……' in starting['view']
    assert '不会触发新的模型调用' in starting['view']
    assert 'aria-busy="true"' in starting['view']
    assert_clean(starting['view'])

    done = out['snapshots'][0]
    assert done['phase'] == 'ready' and done['pending'] == 0
    assert done['refreshDisabled'] is False and done['refreshText'] == '重新查账'
    assert done['refreshBusy'] == 'false'
    assert done['calls'] == [{'name': 'usage', 'args': {}}]
    assert done['actions'] == [] and done['nav'] == []
    assert '更新于 12-18' in done['meta'] and '共 12 次调用' in done['meta']


def test_partial_report_renders_summary_charts_features_and_missing_values():
    out = run_usage([ok_bridge(good_response())])[0]
    done = out['snapshots'][0]
    rendered = done['view']
    assert_clean(rendered)
    assert done['phase'] == 'ready'
    text = visible(rendered)

    # 顶部说明：覆盖不完整、本地估算与供应商账单降级，不隐藏也不冒充完整。
    assert '本地估算 · 非供应商账单' not in text  # 那在静态抬头，不在 #view 动态区
    notice = block(rendered, '<div class="ledger-alert warm"')
    assert '10 / 12' in visible(notice) and '不按 0 计' in visible(notice)
    assert back_visible(out) is True

    tokens_val, tokens_sub = kpi(rendered, 'tokens')
    assert tokens_val == '15,000' and tokens_sub == '输入 12,000 · 输出 3,000'
    assert '已记录 Token' in rendered
    calls_val, calls_sub = kpi(rendered, 'calls')
    assert calls_val == '12' and '成功 11' in calls_sub and '失败 1' in calls_sub
    cache_val, cache_sub = kpi(rendered, 'cache')
    assert cache_val == '35%' and cache_sub == '命中 4,200 / 输入 12,000'
    cost_val, cost_sub = kpi(rendered, 'cost')
    assert cost_val == '¥0.012345' and '部分计价' in cost_sub
    assert '仅含 7 次已计价' in cost_sub and '5 次缺价未计' in cost_sub and '非账单' in cost_sub

    # 趋势图：真实 SVG、零日写 0、最新一天高亮、覆盖不全时不出费用切换。
    trend = block(rendered, '<section class="card alt trend-card"')
    assert '<svg class="trend-svg"' in trend and 'role="img"' in trend and 'viewBox="0 0 ' in trend
    assert '2026-12-18 周五：10,500 Token' in trend
    assert '2026-12-17 周四：4,500 Token' in trend
    assert '<rect class="usage-bar is-latest"' in trend
    assert 'class="bar-zero"' in trend and '>0</text>' in trend
    assert trend.count('class="usage-bar') == 2
    assert 'aria-label="每日 Token 用量柱状图，共 3 天，已上报最高 10,500"' in trend
    assert 'data-act="metric"' not in trend and 'data-metric="cost"' not in trend
    assert '覆盖不完整' in visible(trend)
    daybook = block(trend, '<details class="day-book">')
    assert '12-16 ' + weekday('2026-12-16') in visible(daybook)
    assert '>0</td><td>—</td>' in daybook  # 全覆盖不足：按日费用不冒充满额或零元
    assert '4,500' in visible(daybook) and '10,500' in visible(daybook)
    assert '¥' not in visible(daybook)

    # 功能分组：有价与缺价同屏并列；缺价虽有零字符串仍为 —。
    feature = block(rendered, '<section class="card alt feature-card"')
    rows = re.findall(r'<div class="feature-row">.*?</div></div>', feature, re.S)
    assert len(rows) == 2
    first, second = visible(rows[0]), visible(rows[1])
    assert '校园叙事' in first and '7 次' in first and 'Token 9,000' in first
    assert '本地估算' in first and '¥0.012345' in first and '部分计价' not in first
    assert '表达润色' in second and '5 次' in second and 'Token 6,000' in second
    assert '费用 —' in second and '缺价' in second and '¥' not in second
    assert 'style="width:100%"' in rows[0] and 'style="width:66.67%"' in rows[1]
    assert 'planner' not in text and 'polish' not in text

    # 逐笔：可用估算显示精确小数；缺价、未知用量都不用零掩盖；状态是中文。
    recent = block(rendered, '<section class="card alt recent-card"')
    recent_rows = re.findall(r'<tr><td class="when">.*?</tr>', recent, re.S)
    assert len(recent_rows) == 3
    row1, row2, row3 = (visible(row) for row in recent_rows)
    assert 'test-model-a' in row1 and '校园叙事' in row1 and '成功' in row1
    assert '1,000' in row1 and '250' in row1 and '400' in row1 and '1,250' in row1
    assert '¥0.000987' in row1 and '本地估算' in row1
    assert '表达润色' in row2 and 'test-model-b' in row2 and '失败' in row2
    assert row2.count('—') >= 5 and '缺价' in row2 and '¥' not in row2 and '0.00' not in row2
    assert '记忆整理' in row3 and 'test-model-c' in row3 and '用量未知' in row3
    assert row3.count('—') == 5 and row3.endswith('— 用量未知')  # 输入/输出/缓存/总 Token/费用 全部未知，状态成功不代填用量
    assert '¥' not in row3 and '0.00' not in row3
    assert 'estimated' not in text and 'unpriced' not in text and 'unknown_usage' not in text
    assert 'cost_state' not in text and 'estimated_cost' not in text

    # 读账便签：费用口径、计价版本、币种与缓存口径都出现在页面上。
    guide = block(rendered, '<section class="reading-guide"')
    guide_text = visible(guide)
    assert '2026-12-18 本地价目 v1' in guide_text and 'CNY' in guide_text
    assert '不是供应商账单' in guide_text and '缺价或用量未知显示“—”，不按 0 元处理' in guide_text
    assert '缓存命中 Token 是已上报输入的一部分' in guide_text and '不再加到总 Token' in guide_text
    assert '¥0.012345' in rendered and '¥0.000987' in rendered
    # 这组数据有零 Token，但没有任何已确认的零费用；¥0.000987 是有效非零估算，不算零金额。
    assert re.search(r'¥0\.00(?![\d.])', rendered) is None


def back_visible(out):
    return out['snapshots'][0]['backHidden'] is False and out['afterStart']['backHidden'] is False


def test_full_coverage_shows_true_zero_and_refresh_metric_switches_only_rerender():
    out = run_usage([dict(ok_bridge(full_zero_response()), after=['metricCost', 'metricTokens', 'back'])])[0]
    done = out['snapshots'][0]
    rendered = done['view']
    assert_clean(rendered)
    assert 'ledger-alert' not in rendered
    tokens_val, tokens_sub = kpi(rendered, 'tokens')
    assert tokens_val == '200' and tokens_sub == '输入 200 · 输出 0' and '总 Token' in rendered
    calls_val, calls_sub = kpi(rendered, 'calls')
    assert calls_val == '2' and '成功 2' in calls_sub and '失败 0' in calls_sub
    cache_val, cache_sub = kpi(rendered, 'cache')
    assert cache_val == '0%' and cache_sub == '命中 0 / 输入 200'
    cost_val, cost_sub = kpi(rendered, 'cost')
    assert cost_val == '¥0.00' and cost_sub == '本地估算 · 非供应商账单'

    trend = block(rendered, '<section class="card alt trend-card"')
    assert 'aria-pressed="true"' in trend and 'data-metric="tokens"' in trend and 'data-metric="cost"' in trend
    assert '<rect class="usage-bar is-latest"' in trend and 'class="bar-zero"' in trend
    assert '已上报最高 200' in trend
    feature = block(rendered, '<section class="card alt feature-card"')
    feature_text = visible(feature)
    assert '免费小任务' in feature_text and 'Token 200' in feature_text and '本地估算 ¥0.00' in feature_text
    assert 'style="width:100%"' in feature
    recent = block(rendered, '<section class="card alt recent-card"')
    assert recent.count('num-cell zero">0</td>') == 2 and recent.count('num-cell">200</td>') == 2
    assert 'cost-value">¥0.00</span><span class="cost-note">本地估算' in recent
    daybook = block(trend, '<details class="day-book">')
    assert '>0</td><td>¥0.00</td>' in daybook and '>200</td><td>¥0.00</td>' in daybook

    # 切到费用：只重画当前页，不查询宿主、不调用 action/navigate。
    cost_view = out['afters'][0]
    assert cost_view['metric'] == 'cost' and cost_view['phase'] == 'ready'
    assert cost_view['calls'] == [{'name': 'usage', 'args': {}}] and cost_view['actions'] == [] and cost_view['nav'] == []
    cost_html = cost_view['view']
    assert_clean(cost_html)
    assert 'data-metric="cost" aria-pressed="true"' in cost_html
    assert 'data-metric="tokens" aria-pressed="false"' in cost_html
    cost_trend = block(cost_html, '<section class="card alt trend-card"')
    assert 'aria-label="每日估算费用柱状图，共 2 天，已上报最高 ¥0.00"' in cost_trend
    assert '每日估算' in visible(cost_trend) and '本地估算，非供应商账单' in visible(cost_trend)
    assert blocked_zero_in_text(cost_trend) is False
    assert '>¥0.00</text>' in cost_trend
    assert '>200</td><td>¥0.00</td>' in block(cost_trend, '<details class="day-book">')
    # 摘要格仍是同一组值，切换不应更改数字口径。
    assert kpi(cost_html, 'tokens') == (tokens_val, tokens_sub)
    assert kpi(cost_html, 'cost') == (cost_val, cost_sub)

    tokens_view = out['afters'][1]
    assert tokens_view['metric'] == 'tokens' and 'aria-label="每日 Token 用量柱状图，共 2 天，已上报最高 200"' in tokens_view['view']
    assert 'data-metric="tokens" aria-pressed="true"' in tokens_view['view']
    assert tokens_view['calls'] == [{'name': 'usage', 'args': {}}] and tokens_view['actions'] == []
    back_view = out['afters'][2]
    assert back_view['nav'] == ['overview'] and back_view['calls'] == [{'name': 'usage', 'args': {}}]
    assert back_view['actions'] == []


def blocked_zero_in_text(fragment):
    return '费用未知' in fragment


def test_all_unknown_calls_never_show_fake_zero_or_svg():
    out = run_usage([ok_bridge(all_unknown_response())])[0]
    done = out['snapshots'][0]
    rendered = done['view']
    assert_clean(rendered)
    assert done['phase'] == 'ready'
    notice = block(rendered, '<div class="ledger-alert"')
    assert '3' in visible(notice) and '不会当成 0' in visible(notice)
    assert kpi(rendered, 'tokens')[0] == '—'
    assert kpi(rendered, 'cache')[0] == '—'
    cost_val, cost_sub = kpi(rendered, 'cost')
    assert cost_val == '—' and '不按 0 元算' in cost_sub
    assert kpi(rendered, 'calls')[0] == '3'
    trend = block(rendered, '<section class="card alt trend-card"')
    assert '<svg' not in trend and 'class="chart-empty"' in trend
    assert '还没有上报' in visible(trend) and '不把未知画成 0' in visible(trend)
    assert 'data-act="metric"' not in trend
    assert '>—</td><td>—</td>' in block(trend, '<details class="day-book">')
    feature = block(rendered, '<section class="card alt feature-card"')
    assert 'feature-meter is-unknown' in feature and '<i class=' not in feature
    assert 'Token —' in visible(feature) and '费用 —' in visible(feature) and '用量未知' in visible(feature)
    recent = block(rendered, '<section class="card alt recent-card"')
    assert recent.count('num-cell unknown">—</td>') == 4
    assert 'cost-value is-unknown">—</span><span class="cost-note">用量未知' in recent
    assert '¥0.00' not in rendered and '<rect class="usage-bar' not in rendered
    assert 'num-cell zero' not in rendered
    assert_clean(visible(rendered))


# ---------------------------------------------------------------- 空、失败与刷新

def test_empty_ledger_explains_what_will_appear():
    empty = updated_response()
    empty['summary'].update(calls=0, ok_calls=0, error_calls=0, known_calls=0,
                            unknown_usage_calls=0, input_tokens=0, output_tokens=0,
                            total_tokens=0, cached_tokens=0, known_cache_calls=0)
    out = run_usage([ok_bridge(empty)])[0]
    assert out['afterStart']['phase'] == 'loading' and '正在翻开用量小账本' in out['afterStart']['view']
    done = out['snapshots'][0]
    assert done['phase'] == 'empty' and done['refreshDisabled'] is False
    assert '共 0 次调用' in done['meta']
    txt = visible(done['view'])
    assert '账本还是没有记下调用' in txt and '还没有用到模型' in txt
    assert '现在没有调用记录' in txt and '不是已经花了 0' in txt
    assert 'Token' in txt and '费用不凭空填零' in txt and '供应商账单' in txt
    assert 'kpi' not in done['view'] and '<svg' not in done['view']
    assert '仍然没有' not in txt
    assert_clean(done['view'])


@pytest.mark.parametrize('spec, expected', [
    ({'reject': '桥暂时没回话'}, '桥暂时没回话'),
    ({'value': {'error': '读取账本失败'}}, '读取账本失败'),
    ({'value': {'summary': None}}, '账本内容不完整（缺少调用摘要）'),
    ({'value': 'not-an-object'}, '账本内容不完整'),
    ({'value': {'summary': {'calls': 'NaN'}}}, '账本内容不完整（缺少调用摘要）'),
    ({'throw': '桥调用同步抛错'}, '桥调用同步抛错'),
])
def test_initial_query_failure_shows_error_and_retry(spec, expected):
    out = run_usage([{'bridge': True, 'navigate': False, 'responses': [spec]}])[0]
    done = out['snapshots'][0]
    assert done['phase'] == 'error' and done['refreshDisabled'] is False
    assert done['refreshText'] == '重新查账' and done['refreshBusy'] == 'false'
    assert done['pending'] == 0 and len(done['calls']) == 1 and done['calls'][0]['name'] == 'usage'
    assert done['actions'] == [] and done['nav'] == []
    assert done['backHidden'] is True
    rendered = done['view']
    assert_clean(rendered)
    txt = visible(rendered)
    assert '这次没翻到用量' in txt and expected in txt
    assert 'data-act="refresh"' in rendered and '再查一次' in txt
    assert '不会触动模型调用' in txt
    assert '这次没翻到用量' in done['meta']
    assert 'undefined' not in txt and 'null' not in txt


def test_refresh_keeps_old_page_while_busy_then_keeps_stale_on_error_and_replaces_on_success():
    initial = good_response()
    updated = updated_response()
    out = run_usage([{'bridge': True, 'navigate': True,
                      'responses': [value(initial), {'reject': '桥暂时没回话'}, value(updated)]}])[0]
    snaps = out['snapshots']
    assert len(snaps) == 5
    loaded, busy1, stale, busy2, fresh = snaps
    assert loaded['phase'] == 'ready' and kpi(loaded['view'], 'tokens')[0] == '15,000'

    # 刷新在途：旧内容完全保留，按钮明确忙碌；不是整页闪回加载态。
    assert busy1['phase'] == 'ready' and busy1['refreshDisabled'] is True and busy1['refreshText'] == '正在查账…'
    assert busy1['view'] == loaded['view'] and '正在翻开用量小账本' not in busy1['view']
    assert busy1['pending'] == 1 and len(busy1['calls']) == 2

    # 刷新失败：不清空账本，不把旧数据算作更新，明确标注旧；仍可重试。
    assert stale['phase'] == 'ready' and stale['refreshDisabled'] is False and stale['refreshText'] == '重新查账'
    assert stale['error'] == '桥暂时没回话'
    assert '刷新没成功' in stale['view'] and '桥暂时没回话' in stale['view']
    assert '下面仍是上一次翻到的账本' in stale['view'] and '当前显示上次结果' in stale['meta']
    assert stale['view'].startswith('<div class="refresh-warning" role="alert">')
    assert kpi(stale['view'], 'tokens')[0] == '15,000'
    assert '校园叙事' in stale['view'] and stale['pending'] == 0
    assert_clean(stale['view'])

    # 第二次刷新同样保留旧内容（含旧提示）直到新结果到达。
    assert busy2['phase'] == 'ready' and busy2['refreshDisabled'] is True and busy2['refreshText'] == '正在查账…'
    assert kpi(busy2['view'], 'tokens')[0] == '15,000' and busy2['pending'] == 1

    # 成功后整体替换：旧数字、旧错误一起消失，不残留“刷新没成功”。
    assert fresh['phase'] == 'ready' and fresh['error'] == '' and fresh['refreshDisabled'] is False
    assert fresh['pending'] == 0 and fresh['refreshText'] == '重新查账'
    assert kpi(fresh['view'], 'tokens')[0] == '600'
    assert kpi(fresh['view'], 'calls')[0] == '4'
    assert '15,000' not in fresh['view'] and '校园叙事' not in fresh['view']
    assert '刷新没成功' not in fresh['view'] and 'refresh-warning' not in fresh['view']
    assert '当前显示上次结果' not in fresh['meta'] and '更新于 12-18' in fresh['meta']
    assert '还没有按天的记录' in visible(fresh['view'])
    assert '这次没拿到逐笔明细' in visible(fresh['view'])
    assert_clean(fresh['view'])
    assert len(fresh['calls']) == 3
    assert all(call == {'name': 'usage', 'args': {}} for call in fresh['calls'])
    assert out['afterStart']['actions'] == [] and fresh['actions'] == []
    assert fresh['nav'] == [] and fresh['timers'] == 0


def test_no_bridge_keeps_explanation_and_polls_only_until_timeout():
    marker = '<section>初始说明还在</section>'
    out = run_usage([{'bridge': False, 'initialView': marker, 'navigate': False}])[0]
    start = out['afterStart']
    assert start['phase'] == 'boot' and start['view'] == marker
    assert start['refreshDisabled'] is True and start['refreshText'] == '重新查账'
    assert start['backHidden'] is True and start['timers'] == 1
    assert start['meta'].startswith('正在等小账本连上宿主桥')
    assert start['calls'] == [] and start['actions'] == []


# ---------------------------------------------------------------- 脏字段、转义与边界

def test_untrusted_labels_models_prices_are_escaped_or_rejected_not_executed():
    tricky = good_response()
    s = tricky['summary']
    s.update(calls=2, ok_calls=2, error_calls=0, known_calls=2, unknown_usage_calls=0,
             total_tokens='<img src=x onerror=alert(1)>', input_tokens='0<script>',
             output_tokens=-5, cached_tokens='NaN', known_cache_calls=2,
             estimated_cost_yuan='<img src=x onerror=alert(2)>', cost_micros=0,
             known_cost_calls=2, unpriced_calls=0,
             currency='CNY<script>window.__xss=1</script>',
             pricing_version='v1 <img src=x onerror=alert(3)>')
    tricky['by_feature'] = [
        {'feature': '<b>raw</b>', 'label': '<img src=x onerror=alert(4)>故事',
         'calls': 2, 'total_tokens': 777,
         'estimated_cost_yuan': '<script>window.__xss=2</script>', 'cost_state': 'estimated'},
        {'feature': '<svg onload=alert(5)>', 'label': '', 'calls': '<svg>', 'total_tokens': 'NaN',
         'estimated_cost_yuan': '0.010000', 'cost_state': 'partial_estimated'},
    ]
    tricky['by_day'] = [
        {'date': '<img src=x onerror=alert(6)>', 'total_tokens': 100, 'cost_micros': 0},
        {'date': '2026-12-18', 'total_tokens': '<svg onload=alert(7)>', 'cost_micros': '<img>'},
    ]
    tricky['recent'] = [
        {'at': '<img src=x onerror=alert(8)>', 'label': '</span><script>window.__xss=3</script>',
         'feature': '', 'status': '<img src=x onerror=alert(9)>', 'model': '<svg onload=alert(10)>',
         'prompt_tokens': '100<img>', 'completion_tokens': -2, 'total_tokens': '<script>',
         'cache_hit_tokens': 'NaN', 'estimated_cost_yuan': '<img src=x onerror=alert(11)>',
         'cost_state': '<img>' },
    ]
    out = run_usage([ok_bridge(tricky)])[0]
    done = out['snapshots'][0]
    rendered = done['view']
    assert done['phase'] == 'ready' and done['error'] == ''
    assert_clean(rendered)
    for raw_tag in ('<img src=x', '<svg onload', '<svg>', '<b>raw</b>', 'CNY<script>', 'v1 <img', '100<img', '</span><script>'):
        assert raw_tag not in rendered, raw_tag
    # 被当作文字展示的字段确实转义；非法金额和数字不能变成 ¥0 / 0。
    assert '&lt;img src=x onerror=alert(4)&gt;故事' in rendered
    assert 'v1 &lt;img src=x onerror=alert(3)&gt;' in rendered
    assert 'CNY&lt;script&gt;window.__xss=1&lt;/script&gt;' in rendered
    assert '&lt;svg onload=alert(10)&gt;' in rendered
    assert '模型：&lt;svg onload=alert(10)&gt;' in rendered
    assert '&lt;script&gt;window.__xss=3&lt;/script&gt;' in rendered
    visible_text = visible(rendered)
    for shown in ('alert(3)', 'alert(4)', 'alert(5)', 'alert(10)'):
        assert shown in visible_text, shown
    # 非法数字/金额直接丢弃；状态枚举和日期不原样回显。
    for rejected in ('alert(1)', 'alert(2)', 'alert(6)', 'alert(7)', 'alert(8)', 'alert(9)', 'alert(11)'):
        assert rejected not in visible_text, rejected
    assert 'alert(8)' not in visible(rendered)  # 非法时间丢弃，不回显恶意原文
    assert kpi(rendered, 'tokens')[0] == '—' and kpi(rendered, 'cost')[0] == '—'
    cache_val, cache_sub = kpi(rendered, 'cache')
    assert cache_val == '—' and cache_sub == '模型服务未上报缓存明细' and '%' not in cache_sub
    feature = block(rendered, '<section class="card alt feature-card"')
    assert '故事' in visible(feature) and 'Token 777' in visible(feature)
    assert '费用 —' in visible(feature) and '<svg onload=alert(5)>' in visible(feature)
    assert '&lt;svg onload=alert(5)&gt;' in rendered  # feature 兜底标签只作为文字显示，仍转义
    recent = block(rendered, '<section class="card alt recent-card"')
    txt_recent = visible(recent)
    assert '模型：&lt;svg onload=alert(10)&gt;' in recent
    assert '未知' in txt_recent and '成功' not in txt_recent and '失败' not in txt_recent
    assert recent.count('num-cell unknown">—</td>') == 4
    assert '>—<span' in recent or 'cost-value is-unknown">—' in recent
    assert 'error' not in txt_recent and '<img>' not in txt_recent and 'alert(9)' not in txt_recent
    trend = block(rendered, '<section class="card alt trend-card"')
    # 唯一合法日期的 Token 也是非法类型：不能画成 0，整张图留白，逐日数字写 —。
    assert '<svg class="trend-svg"' not in trend and '还没有上报' in visible(trend)
    assert 'alert(7)' not in trend and 'alert(6)' not in trend
    bad_daybook = block(trend, '<details class="day-book">')
    assert '12-18 周五' in visible(bad_daybook) and '>—</td><td>—</td>' in bad_daybook
    assert 'alert(6)' not in rendered and 'alert(7)' not in rendered  # 非法日期被丢弃，合法日期仍可校验后展示
    # 非法费用字符串即使有微元整数也不能被当成合法金额显示。
    assert re.search(r'¥0\.00(?![\d.])', rendered) is None
    assert '<script' not in rendered and '<img' not in rendered and '<svg onload' not in rendered
    assert rendered.count('&lt;script&gt;window.__xss') == 2  # 成本文本与明细标签是纯文字，仅转义回显


def test_recent_rows_are_capped_and_rounded_count_display_is_safe():
    many = good_response()
    many['summary'].update(calls=35, ok_calls=35, error_calls=0, known_calls=35,
                           unknown_usage_calls=0)
    one = many['recent'][0]
    many['recent'] = [dict(one, at='2026-12-18T20:15:%02d+08:00' % (i % 60), label='任务 %02d' % i) for i in range(35)]
    out = run_usage([ok_bridge(many)])[0]
    rendered = out['snapshots'][0]['view']
    recent = block(rendered, '<section class="card alt recent-card"')
    assert recent.count('<tr><td class="when">') == 30
    assert '共 35 笔' in visible(recent) and '只展开最近 30 笔' in visible(recent)
    assert '任务 00' in visible(recent) and '任务 29' in visible(recent) and '任务 30' not in visible(recent)
    assert_clean(rendered)


def test_refresh_from_empty_can_transition_to_ready_and_failure_keeps_empty_shell():
    empty = updated_response()
    empty['summary']['calls'] = 0
    out = run_usage([{'bridge': True, 'responses': [value(empty), {'reject': '又断开了'}, value(full_zero_response())]}])[0]
    loaded, _, broken, _, fresh = out['snapshots']
    assert loaded['phase'] == 'empty' and '账本还是没有记下调用' in loaded['view']
    assert broken['phase'] == 'empty' and '刷新没成功' in broken['view'] and '又断开了' in broken['view']
    assert '账本还是没有记下调用' in broken['view']
    assert fresh['phase'] == 'ready' and '还没有用到模型' not in fresh['view'] and '刷新没成功' not in fresh['view']
    assert kpi(fresh['view'], 'tokens')[0] == '200'
    assert all(call == {'name': 'usage', 'args': {}} for call in fresh['calls'])
