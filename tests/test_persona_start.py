# -*- coding: utf-8 -*-
"""独立验证新学生人设/项目播种与插件接入；只用合成资料、假宿主和假搜索。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import random
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import intent, persona_start, stages  # noqa: E402
from core.models import WorldState  # noqa: E402
from core.online_search import OnlineSearchClient, OnlineSearchConfig  # noqa: E402
from core.persona_bridge import InterestHint, PersonaProfile, ProjectHint  # noqa: E402

DAY = '2026-12-18'
NOW = DAY + 'T15:30:00'


def run(coro):
    return asyncio.run(coro)


def cfg(**over):
    base = dict(stage='auto', grade=1, major='', student_name='麦麦')
    base.update(over)
    return SimpleNamespace(**base)


def person(summary='', **over):
    return PersonaProfile(summary=summary, source='test', **over)


def apply(profile, **over):
    st = WorldState()
    result = persona_start.apply_new_student(st, cfg(**over), profile, seed=20261218, now_iso=NOW)
    return st, result


# ------------------------------------------------------------ 学段、专业

def test_major_auto_option_behaves_like_blank_and_explicit_wins():
    current = person('我在读大学，学软件工程。', major='软件工程', major_status='current')
    _, r1 = apply(current, stage='college', major='自动')
    assert r1['major'] == '软件工程'
    _, r2 = apply(person('我在读大学。'), stage='college', major='自动')
    assert r2['major'] in stages.MAJORS
    _, r3 = apply(person('我在读大学。'), stage='college', major='音乐学')
    assert r3['major'] == '音乐学'


def test_all_builtin_majors_have_dedicated_course_pools():
    from datetime import date, timedelta
    from sim import campus_runtime as cr

    pools = cr._MAJOR_COURSES
    assert set(stages.MAJORS) <= set(pools)
    for m in stages.MAJORS:
        assert len(pools[m]) >= 6, m

    slot = SimpleNamespace(id='period_1', kind=cr.clock.KIND_CLASS, period=1)
    for m in ('音乐学', '天文学'):
        st = WorldState()
        st.career.stage = st.meta.stage = 'college'
        st.career.major = st.meta.major = m
        seen = {cr.course_for(st, slot, stage='college', day=date(2026, 9, 1) + timedelta(days=i))
                for i in range(60)}
        assert seen & set(pools[m]), (m, seen)


@pytest.mark.parametrize('text, expected', [
    ('在电气工程学院读电气工程及其自动化', '电气工程及其自动化'),
    ('学土木工程，天天画结构图', '土木工程'),
    ('学自动控制，专业是自动化', '自动化'),
    ('做大数据分析方向的数据科学与大数据技术', '数据科学与大数据技术'),
    ('喜欢量子力学和物理学', '物理学'),
    ('在生物科学系养细胞', '生物科学'),
    ('读历史系的历史学', '历史学'),
    ('喜欢西方哲学史', '哲学'),
    ('日语系在读，准备考N1', '日语'),
    ('读教育学以后想当老师', '教育学'),
    ('学工商管理专业', '工商管理'),
    ('在中医药大学读中医学', '中医学'),
    ('数字媒体艺术专业做游戏UI', '数字媒体艺术'),
    ('环境工程专业做污水处理', '环境工程'),
    ('读统计学，天天跟概率统计打交道', '统计学'),
])
def test_expanded_major_keywords_hit_expected_major(text, expected):
    assert stages.major_for(42, 'college', 1, text) == expected


def test_explicit_stage_wins_and_grade_clamps():
    profile = person('我今年读初二。')
    st, result = apply(profile, stage='college', grade=9, major='软件工程')
    assert result['stage'] == 'college' and result['stage_source'] == 'config'
    assert result['grade'] == 4 and result['major'] == '软件工程'
    assert st.career.stage == st.meta.stage == 'college'
    assert st.career.major == st.meta.major == '软件工程'
    assert st.evolution['student_stage'] == {'stage': 'college', 'major': '软件工程', 'source': 'config'}

    st2, result2 = apply(person('我现在读大二。'), stage='初中', grade=9)
    assert result2['stage'] == 'junior' and result2['grade'] == 3 and result2['major'] == ''
    assert st2.career.major == '' and st2.meta.major == ''


def test_auto_stage_uses_clear_persona_otherwise_defaults_conservatively():
    for summary, want in [('我现在读初二，喜欢画画。', 'junior'), ('我是高中生，读高三。', 'senior'),
                          ('我是一名大学生，读大二。', 'college')]:
        st, result = apply(person(summary))
        assert result['stage'] == want and result['stage_source'] == 'persona', summary
        assert st.meta.stage == want and st.career.stage == want

    for summary in ('我是初中生，也是高中生。', '我向往大学生活，希望以后读大学。', '大学专业还没有想好。'):
        st, result = apply(person(summary))
        assert result['stage'] == 'senior' and result['stage_source'] == 'default', summary
        assert st.meta.stage == 'senior'
    # 无可用人设/无摘要也保持默认，不抛异常。
    assert apply(PersonaProfile())[1]['stage_source'] == 'default'
    assert apply(None)[1]['stage'] == 'senior'


def test_only_college_gets_major_and_current_persona_major_beats_keywords():
    current = person('我在读大学，喜欢画画和心理学。', major='软件工程', major_status='current')
    for stage in ('junior', 'senior'):
        st, result = apply(current, stage=stage, major='临床医学')
        assert result['major'] == '' and st.career.major == '' and st.meta.major == ''
    st, result = apply(current)
    assert result['stage'] == 'college' and result['stage_source'] == 'persona'
    assert result['major'] == '软件工程' and st.career.major == '软件工程'

    # 配置显式专业优先于人设；仅向往不能被当成现读声明。
    assert apply(current, stage='college', major='法学')[1]['major'] == '法学'
    asp = person('我是一名大学生，平时喜欢心理学。', major='软件工程', major_status='aspiration')
    got = apply(asp)[1]['major']
    assert got and got != '软件工程' and got == '心理学'
    assert apply(person('向往大学生活，喜欢心理学。'))[1]['major'] == ''


def test_college_major_is_stable_without_keywords_and_interests_influence_it():
    # 无专业关键词：同一种子必稳定；仅有非关键词兴趣不改变种子抽样。
    a = person('大学生，平时喜欢音乐和散步。')
    b = person('大学生，平时喜欢天文和集邮。')
    first = apply(a)[1]['major']
    assert first and apply(a)[1]['major'] == first
    assert apply(a)[1]['major'] == stages.major_for(20261218, 'college', 1, a.summary)
    # 不同兴趣带出的方向线索会真正影响专业；显式大学避免摘要仅用于学段识别。
    art = person('', interests=(InterestHint('画画', 0.9, 'often'),))
    code = person('', interests=(InterestHint('编程', 0.9, 'often'),))
    assert apply(art, stage='college')[1]['major'] == '视觉传达设计'
    assert apply(code, stage='college')[1]['major'] == '计算机科学与技术'


# ------------------------------------------------------------ 兴趣与项目播种

def test_persona_interests_strength_alias_cap_and_existing_preserved():
    hints = (
        InterestHint('拍照', 0.90, 'often'), InterestHint('摄影', 0.80, 'often'),
        InterestHint('做手工', 0.95, 'rarely'), InterestHint('阅读', 0.50, 'sometimes'),
        InterestHint('天文', 0.05, 'often'), InterestHint('烘焙', 0.80, 'unknown'),
        InterestHint('跑步', 0.80, 'often'),
    )
    profile = person('喜欢拍照、做手工和阅读。', interests=hints)
    st = WorldState()
    chosen = persona_start.seed_interests(st, profile, DAY)
    assert chosen == ['摄影', '折纸', '看小说', '天文', '烘焙']
    got = st.self_state.interests
    assert got['摄影'] == pytest.approx(0.88)
    assert got['折纸'] == pytest.approx(0.6688)
    assert got['看小说'] == pytest.approx(0.46)
    assert got['天文'] == pytest.approx(0.30)
    assert got['烘焙'] == pytest.approx(0.704)
    assert '跑步' not in got and len(got) == 5
    assert st.evolution['seeded'] is True
    assert set(st.evolution['interest_meta']) == set(got)
    assert st.evolution['interest_meta']['摄影']['born'] == DAY
    assert st.evolution['interest_meta']['摄影']['peak'] == pytest.approx(0.88)

    existing = WorldState()
    existing.self_state.interests = {'已有爱好': 0.77}
    assert persona_start.seed_interests(existing, profile, DAY) == ['已有爱好']
    assert existing.self_state.interests == {'已有爱好': 0.77}
    assert 'seeded' not in existing.evolution
    # evolution 已播种后不会再次灌入。
    blocked = WorldState(evolution={'seeded': True})
    assert persona_start.seed_interests(blocked, profile, DAY) == []
    assert blocked.self_state.interests == {}
    assert persona_start.seed_interests(WorldState(), PersonaProfile(interests=hints), DAY) == []


@pytest.mark.parametrize('status,minutes,progress,interrupted', [
    ('in_progress', 288, 0.32, False), ('paused', 468, 0.52, True),
])
def test_only_active_or_paused_projects_become_threads(status, minutes, progress, interrupted):
    assert persona_start._PROJECT_TARGETS['拼模型'] == 900
    hints = (
        ProjectHint('拼模型', status, '人设自述'),
        ProjectHint('烘焙', 'completed', '已经做好了'),
        ProjectHint('织围巾', 'planned', '打算学'),
    )
    profile = person('平时喜欢做手工。', project_hints=hints)
    st = WorldState()
    ids = persona_start.seed_projects(st, profile, DAY)
    assert ids == ['persona-拼模型-2026-12-18']
    rows = intent.threads(st)
    assert len(rows) == 1
    row = rows[0]
    assert row['id'] == ids[0] and row['status'] == 'active' and row['tag'] == 'hobby'
    assert row['interest'] == '拼模型' and row['title'] == intent.THREAD_TITLE['拼模型']
    assert row['progress'] == progress and row['target_minutes'] == 900
    assert row['minutes'] == minutes and row['segments'] == 2
    assert row['interrupted'] is interrupted and row['created'] == DAY and row['last'] == DAY
    assert row['enjoy'] == pytest.approx(0.58)
    # 仅正在做的拼模型可在兴趣表落地；已完成、计划中的手工不能伪造。
    assert st.self_state.interests == {'拼模型': pytest.approx(0.62 if status == 'in_progress' else 0.50)}
    assert '烘焙' not in st.self_state.interests and '织围巾' not in st.self_state.interests
    # 同档重播不新增重复线程。
    before = [dict(x) for x in rows]
    assert persona_start.seed_projects(st, profile, DAY) == []
    assert intent.threads(st) == before


@pytest.mark.parametrize('status,old_progress,target', [
    ('in_progress', 0.32, 900), ('paused', 0.52, 780),
])
def test_seeded_thread_decides_and_settles_with_real_minutes(status, old_progress, target):
    profile = person(interests=(InterestHint('拼乐高' if status == 'paused' else '拼模型', 0.95, 'often'),),
                     project_hints=(ProjectHint('拼乐高' if status == 'paused' else '拼模型', status),))
    st = WorldState()
    st.meta.seed = 20261212
    st.meta.difficulty = 'normal'
    st.career.semester_start = '2026-09-07'
    st.career.day_no, st.career.week_no = 1, 1
    st.meta.last_tick = '2026-12-17T23:00:00'
    persona_start.seed_interests(st, profile, DAY)
    ids = persona_start.seed_projects(st, profile, DAY)
    assert len(ids) == 1
    tid = ids[0]
    row0 = next(x for x in intent.threads(st) if x['id'] == tid)
    old_minutes = row0['minutes']
    assert row0['status'] == 'active' and old_minutes == int(round(target * old_progress))
    c = intent.Ctx(slot_id='free_afternoon', minutes=50, period=intent.PERIOD_AFTERNOON,
                   place='家', home=True, day=DAY, now_iso=NOW)
    picked = None
    picked_seed = 0
    for seed in range(400):
        decision = intent.decide(st, c, random.Random(seed))
        if decision.thread_id == tid:
            picked, picked_seed = decision, seed
            break
    assert picked is not None, '播种的在制线程没有被意图引擎接续'
    assert picked.tag == 'hobby' and picked.target_minutes == target
    assert not picked.gate and picked.progress > old_progress and not picked.completed
    low, high = 50 * .78 / target, 50 * 1.08 / target
    assert low - 1e-4 <= picked.progress_delta <= high + 1e-4
    intent.settle(st, picked, c, random.Random(picked_seed))
    assert intent.threads(st), '未做满的种子线程不应被结算掉'
    row = next(x for x in intent.threads(st) if x['id'] == tid)
    assert row['minutes'] == old_minutes + 50 and row['segments'] == 3
    assert row['progress'] == round(picked.progress, 3)
    assert low - 0.0006 <= row['progress'] - old_progress <= high + 0.0006


# ------------------------------------------------------------ 插件接线（离线替身）

def _load_plugin_module():
    if 'maibot_sdk' not in sys.modules:
        sdk = types.ModuleType('maibot_sdk')
        class PluginConfigBase: pass
        class MaiBotPlugin:
            def __init__(self):
                self.config = None
                self.ctx = None
        sdk.Field = lambda *a, **k: k.get('default')
        sdk.PluginConfigBase = PluginConfigBase
        sdk.MaiBotPlugin = MaiBotPlugin
        sdk.HookHandler = lambda *a, **k: (lambda fn: fn)
        sdk.API = lambda *a, **k: (lambda fn: fn)
        sdk_types = types.ModuleType('maibot_sdk.types')
        sdk_types.ErrorPolicy = SimpleNamespace(SKIP='skip')
        sdk_types.HookMode = SimpleNamespace(BLOCKING='blocking', OBSERVE='observe')
        sdk_types.HookOrder = SimpleNamespace(LATE='late')
        sdk.types = sdk_types
        sys.modules['maibot_sdk'] = sdk
        sys.modules['maibot_sdk.types'] = sdk_types
    name = 'maibot_student_life_persona_start_test'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
        assert spec and spec.loader
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[name] = pkg
        spec.loader.exec_module(pkg)
    return importlib.import_module(name + '.plugin')


plugin_mod = _load_plugin_module()


def blank_plugin():
    return object.__new__(plugin_mod.MaiStudentPlugin)


def test_online_settings_maps_minutes_to_seconds_and_keeps_enabled():
    for raw in (SimpleNamespace(enabled=True, cache_ttl_minutes=7, max_results=2),
                {'enabled': True, 'cache_ttl_minutes': 7, 'max_results': 2}):
        p = blank_plugin()
        p.config = SimpleNamespace(online=raw)
        got = p._online_settings()
        assert isinstance(got, plugin_mod.OnlineSearchConfig)
        assert got.enabled is True and got.cache_ttl_seconds == 420.0 and got.max_results == 2
    p = blank_plugin()
    p.config = SimpleNamespace(online=SimpleNamespace(enabled=False, cache_ttl_minutes=30))
    assert p._online_settings().enabled is False and p._online_settings().cache_ttl_seconds == 1800.0
    p.config = SimpleNamespace()
    assert p._online_settings().enabled is False


def test_online_request_picks_category_by_stage_meal_and_major():
    request = plugin_mod.MaiStudentPlugin._online_request
    cat, cx = request('中午大学食堂的水煮肉片和餐盘怎么样', 'college', '计算机科学与技术')
    assert cat == 'cafeteria' and cx == {'stage': 'college', 'cafeteria': '大学食堂', 'dish': '水煮肉片'}
    cat, cx = request('这个专业的专业课和实验课难吗', 'college', '计算机科学与技术')
    assert cat == 'major_study' and cx == {'stage': 'college', 'major': '计算机科学与技术'}
    cat, cx = request('今天下课以后想随便走走', 'college', '法学')
    assert cat == 'student_daily' and cx['stage'] == 'college' and '校园生活' in cx['topic']
    # 非大学仍保留中学的日常/食堂语境，不误送大学专业或大学食堂。
    cat, cx = request('食堂的酸菜鱼和饭菜价格', 'senior', '法学')
    assert cat == 'student_daily' and cx['stage'] == 'senior' and '学校食堂' in cx['topic']
    cat, cx = request('这个专业的专业课还有周末爱好', 'junior', '医学')
    assert cat == 'student_daily' and cx['stage'] == 'junior' and 'major' not in cx


def test_background_combines_persona_with_fake_host_web_results_and_degrades():
    p = blank_plugin()
    calls = []
    class FakeWeb:
        async def search(self, query, max_results=3):
            calls.append((query, max_results))
            return {'results': [{'title': '校园食堂本周菜单', 'url': 'https://example.test/menu',
                                 'snippet': '水煮肉片窗口周二中午供应，餐盘自取。'}]}
    p.ctx = SimpleNamespace(web=FakeWeb())
    p.world = SimpleNamespace(state=WorldState())
    p.world.state.career.stage = 'college'
    p.world.state.career.major = '计算机科学与技术'
    p._persona = PersonaProfile(source='test', summary='小满喜欢在雨夜拼模型，说话简短。',
                                speaking_style=('说话简短',))
    p._online = OnlineSearchClient(OnlineSearchConfig(enabled=True, use_installed_plugins=False, external_enabled=False), plugin=p)
    text = run(p._background_supplement('中午去大学食堂想吃水煮肉片，看看今天有什么。'))
    assert len(calls) == 1 and calls[0][1] == 3
    query, _ = calls[0]
    assert '食堂' in query and '水煮肉片' in query and '小满' not in query and '雨夜' not in query
    assert '小满喜欢在雨夜拼模型' in text and '说话简短' in text
    assert '校园食堂本周菜单' in text and '水煮肉片窗口周二中午供应' in text
    assert 'https://example.test/menu' in text and '大学阶段资料' in text
    assert '外部不可信' in text and '不是她亲历过的事' in text
    assert '口吻只用于写出她这个人' in text

    class BoomClient:
        async def prompt_supplement(self, *a, **k):
            raise RuntimeError('SENSITIVE_SEARCH_FAILURE')
    p._online = BoomClient()
    only_persona = run(p._background_supplement('中午吃什么'))
    assert '小满喜欢在雨夜拼模型' in only_persona
    assert '联网资料补充' not in only_persona and 'SENSITIVE_SEARCH_FAILURE' not in only_persona
    # 人设不可用、搜索抛错时只去掉这两个来源；文笔约束不依赖人设或联网。
    p._persona = PersonaProfile()
    degraded = run(p._background_supplement('中午吃什么'))
    assert degraded.startswith('【文笔约束｜')
    assert '小满' not in degraded and 'SENSITIVE_SEARCH_FAILURE' not in degraded and '联网资料补充' not in degraded


def test_llm_generate_passes_persona_and_online_supplement_to_host_llm():
    p = plugin_mod.MaiStudentPlugin()
    seen = []
    class FakeLLM:
        async def generate(self, prompt, **kwargs):
            seen.append((prompt, kwargs))
            return {'success': True, 'content': '  润色后的自然回复  '}
    async def fake_search(query, max_results=3):
        return {'results': [{'title': '中学生课间活动观察', 'url': 'https://example.test/school',
                             'snippet': '课间聊天和散步是不少学生放松的方式。'}]}
    p.ctx = SimpleNamespace(llm=FakeLLM(), web=SimpleNamespace(search=fake_search))
    p.world = SimpleNamespace(state=WorldState())
    p.world.state.career.stage = 'junior'
    p._persona = PersonaProfile(source='test', summary='阿禾性子慢热但熟悉后话多，喜欢收集树叶。',
                                speaking_style=('口语化，偶尔自嘲',))
    p._online = OnlineSearchClient(OnlineSearchConfig(enabled=True, use_installed_plugins=False, external_enabled=False), plugin=p)
    p.config = SimpleNamespace(llm=SimpleNamespace(daily_limit=10, timeout_seconds=2.0, task_for=lambda kind: 'planner'))
    p._llm_day = ''
    p._llm_used_today = 0
    out = run(p._llm_generate('把今天课间的经历说得自然一些。', task_name='planner'))
    assert out == '润色后的自然回复'
    assert p._llm_used_today == 1
    assert len(seen) == 1
    supplied, kwargs = seen[0]
    assert kwargs == {'task_name': 'planner'}
    assert supplied.startswith('把今天课间的经历说得自然一些。')
    assert '【生成参考｜不是事实清单】' in supplied
    assert '阿禾性子慢热但熟悉后话多' in supplied and '口语化，偶尔自嘲' in supplied
    assert '文笔约束｜从实际对话中学到的写法' in supplied
    assert '笑点让角色自己碰出来' in supplied and '收尾落在一件具体小破事上' in supplied
    assert '中学生课间活动观察' in supplied and '课间聊天和散步' in supplied
    assert '联网资料补充' in supplied
    assert '初中阶段资料' in supplied  # junior 人设对应的资料口径
