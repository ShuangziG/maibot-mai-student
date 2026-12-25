# -*- coding: utf-8 -*-
"""「此刻」卡片的状态标签：课堂短语只在正课显示。

直接取 overview.html 的原始脚本和 nowCard 渲染，不复制一份中文阈值到 Python 里。
需要 PATH 中有 Node.js；此处只跑纯函数，不启动浏览器或 MaiBot。
"""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from core import clock, engine as eng_mod, rhythm as rhythm_mod
from core.models import WorldState

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')
pytestmark = pytest.mark.skipif(NODE is None, reason='界面脚本回归需要 Node.js')

_RUNNER = r'''
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync('webui/overview.html', 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const helperEnd = script.indexOf('/* ============================================================ 宿主桥 */');
// 判定函数位于宿主桥注释之后，单独截取它到 nowCard 末尾，不能只取桥之前的工具函数。
const labelStart = script.indexOf('function classAttentionLabel(kind, focus){');
const nowEnd = script.indexOf('/* ============================================================ 她的想法 */', labelStart);
if (helperEnd < 0 || labelStart < 0 || nowEnd < 0) throw new Error('找不到界面脚本边界');
const source = script.slice(0, helperEnd) + '\n' + script.slice(labelStart, nowEnd);
const snapshots = JSON.parse(fs.readFileSync(0, 'utf8'));
const rendered = snapshots.map(snapshot => {
  const context = vm.createContext({snapshot});
  return vm.runInContext(source + '\nnowCard(snapshot);', context);
});
process.stdout.write(JSON.stringify(rendered));
'''

LABELS = ('还听得进去', '有点走神', '不太在状态')


def render_now(snapshots):
    """用真实前端函数渲染，返回每份快照对应的 HTML。"""
    payload = json.dumps(snapshots, ensure_ascii=False)
    done = subprocess.run([NODE, '-e', _RUNNER], input=payload, capture_output=True,
                          text=True, encoding='utf-8', cwd=str(ROOT), timeout=15)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


_INTENT_RUNNER = r'''
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync('webui/overview.html', 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const helperEnd = script.indexOf('/* ============================================================ 宿主桥 */');
const intentStart = script.indexOf('/* ============================================================ 她的想法 */');
const intentEnd = script.indexOf('/* ============================================================ 体征 */', intentStart);
if (helperEnd < 0 || intentStart < 0 || intentEnd < 0) throw new Error('找不到她的想法脚本边界');
const source = script.slice(0, helperEnd) + '\n' + script.slice(intentStart, intentEnd);
const snapshots = JSON.parse(fs.readFileSync(0, 'utf8'));
const rendered = snapshots.map(snapshot => {
  const context = vm.createContext({snapshot});
  return vm.runInContext(source + '\nintentCard(snapshot);', context);
});
process.stdout.write(JSON.stringify(rendered));
'''


def render_intent(snapshots):
    """直接运行 overview.html 的 intentCard，断言用户实际看到的偏好行。"""
    payload = json.dumps(snapshots, ensure_ascii=False)
    done = subprocess.run([NODE, '-e', _INTENT_RUNNER], input=payload, capture_output=True,
                          text=True, encoding='utf-8', cwd=str(ROOT), timeout=15)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def card(kind, focus, subject=None):
    return {
        'now': {'kind': kind, 'slot_name': '此刻', 'subject': subject, 'start': '08:00',
                'end': '08:45', 'left_minutes': 30, 'progress': 0.5, 'rhythm': {}},
        'needs': {'focus': focus},
        'today': {'timeline': []},
    }


# ---------------------------------------------------------------- 正课阈值

@pytest.mark.parametrize('focus, expected', [
    (1.0, '还听得进去'), (0.55, '还听得进去'),
    (0.54, '有点走神'), (0.38, '有点走神'),
    (0.37, '不太在状态'), (0.0, '不太在状态'),
])
def test_class_keeps_original_focus_thresholds(focus, expected):
    html = render_now([card('class', focus, '数学')])[0]
    assert '<span class="pill p2">' + expected + '</span>' in html
    assert html.count('class="pill p2"') == 1
    for label in LABELS:
        if label != expected:
            assert label not in html


# ---------------------------------------------------------------- 非课堂

@pytest.mark.parametrize('kind', ['sleep', 'free', 'break', 'meal', 'rest', 'study', '', 'unknown'])
def test_non_class_never_gets_classroom_attention_label(kind):
    snaps = [card(kind, focus) for focus in (0.9, 0.55, 0.45, 0.2, 0.0)]
    for snap, html in zip(snaps, render_now(snaps)):
        assert 'class="pill p1"' in html
        assert 'class="pill p2"' not in html
        assert all(label not in html for label in LABELS)
        # 只收起课堂短语，原始专注数值仍然可见，也不在渲染时被改写。
        focus_text = int(round(snap['needs']['focus'] * 100))
        assert f'专注 {focus_text}' in html


def test_rendering_does_not_mutate_snapshot_focus():
    snap = card('sleep', 0.45)
    before = copy.deepcopy(snap)
    html = render_now([snap])[0]
    assert '有点走神' not in html and '专注 45' in html
    assert snap == before and snap['needs']['focus'] == 0.45


# ---------------------------------------------------------------- 真引擎快照

@pytest.mark.parametrize('hour, minute, expected_kind, shows_label', [
    (0, 57, 'sleep', False),
    (8, 10, 'class', True),
    (12, 20, 'meal', False),
    (17, 20, 'free', False),
    (21, 35, 'study', False),
])
def test_real_snapshot_kinds_gate_attention_label(hour, minute, expected_kind, shows_label):
    start = datetime(2026, 9, 7, 6, 0)
    state = WorldState()
    state.meta.seed = 12345
    state.meta.difficulty = 'normal'
    state.career.semester_start = '2026-09-07'
    state.career.day_no = 1
    state.career.week_no = 1
    state.meta.last_tick = start.isoformat()
    rhythm_mod.record(state, start.date(), evening=clock.EVENING_SCHOOL)
    snap = eng_mod.Engine(state).snapshot(datetime(2026, 9, 7, hour, minute))
    assert snap['now']['kind'] == expected_kind
    snap['needs']['focus'] = 0.45       # 与截图相同的专注读数
    html = render_now([snap])[0]
    assert ('有点走神' in html) is shows_label
    assert ('class="pill p2"' in html) is shows_label
    assert '专注 45' in html


# ---------------------------------------------------------------- 她的想法：活动偏好

@pytest.mark.parametrize('key, label', [
    ('rest', '歇着'), ('scroll', '刷手机'), ('snack', '找点吃的'), ('hobby', '弄自己的爱好'),
    ('study', '补作业'), ('social', '找人说话'), ('chores', '顺手做点家务'), ('outdoors', '出门走走'),
])
def test_activity_preferences_use_chinese_labels(key, label):
    html = render_intent([{'ui': {'intent': {'pref': {key: 0.91}}}}])[0]
    assert '<b>' + label + '</b> 91%' in html
    if key.isascii():
        assert '</b> ' in html and ('<b>' + key + '</b>') not in html


def test_activity_preferences_sorted_and_unknown_key_falls_back_to_chinese():
    html = render_intent([{'ui': {'intent': {'pref': {
        'study': 0.60, 'outdoors': 0.58, 'hobby': 0.74, 'social': 0.20,
    }}}}])[0]
    row = html[html.index('做下来最舒服的：'):]
    assert row.index('<b>弄自己的爱好</b> 74%') < row.index('<b>补作业</b> 60%')
    assert row.index('<b>补作业</b> 60%') < row.index('<b>出门走走</b> 58%')
    assert '<b>找人说话</b>' not in row

    html = render_intent([{'ui': {'intent': {'pref': {'mystery': 0.88, 'study': 0.42}}}}])[0]
    assert '<b>其他活动</b> 88%' in html
    assert '<b>补作业</b> 42%' in html
    assert 'mystery' not in html

    html = render_intent([{'ui': {'intent': {'pref': {'<img src=x>': 0.95}}}}])[0]
    assert '<b>其他活动</b> 95%' in html
    assert '<img' not in html


@pytest.mark.parametrize('intent', [{}, {'pref': {}}, {'pref': None}, None])
def test_empty_or_missing_preferences_hide_comfort_row(intent):
    html = render_intent([{'ui': {'intent': intent}}])[0]
    assert '做下来最舒服的：' not in html
    assert 'class="kv"' not in html


def test_empty_thread_copy_does_not_hide_a_real_wish_list():
    html = render_intent([{'ui': {'intent': {
        'thread': None,
        'wishes': [{'text': '找人说说话', 'status': 'todo', 'note': '心里闷闷的，想找人说说话'}],
    }}}])[0]
    assert '暂时没有正在接着做的事。' in html
    assert '暂时没有特别想做的事。' not in html
    assert '找人说说话' in html and '心里闷闷的，想找人说说话' in html


def test_intent_card_uses_natural_heading_and_subtitle():
    html = render_intent([{'ui': {'intent': {}}}])[0]
    assert '她空闲时的小打算' in html
    assert '空闲时想做的事，以及最近更愿意做的事' in html
    assert '她自己在过的时间' not in html
    assert '她自己想在空闲的时候做的事' not in html


def test_intent_card_shows_estimated_total_segments_and_target_minutes():
    thread = {'title': '那个没拼完的模型', 'tag': 'hobby', 'segments': 2, 'est_segments': 6,
              'minutes': 165, 'target_minutes': 420, 'progress': 0.41}
    html = render_intent([{'ui': {'intent': {'thread': thread}}}])[0]
    assert '第 2 段 / 预计共 6 段' in html and '累计 165 / 约 420 分钟' in html

    legacy = {'title': '那个没拼完的模型', 'tag': 'hobby', 'segments': 2,
              'minutes': 165, 'progress': 0.41}
    html = render_intent([{'ui': {'intent': {'thread': legacy}}}])[0]
    assert '已经第 2 段' in html and '累计 165 分钟' in html
