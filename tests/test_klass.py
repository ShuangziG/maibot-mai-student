# -*- coding: utf-8 -*-
"""班级社会（sim/klass.py）单测：50 人、岗位、值日轮值、班会、大扫除、岗位事件

跑法（工作目录 = plugin/maibot-student-life）：

    python -B -m pytest tests/test_klass.py -q

约定同 tests/test_sim.py：
- 不依赖 MaiBot 宿主，纯 Python 3.12+；
- Slot 用本文件里的 FakeSlot（只有 id/name/kind/index），顺便证明鸭子类型够用；
- 所有随机都从 core.rng 的 rng_for 取，不看墙钟，所以断言可以写死。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.models import WorldState  # noqa: E402
from core.rng import rng_for  # noqa: E402
from sim import klass, relations  # noqa: E402


# ---------------------------------------------------------------- 夹具

@dataclass(frozen=True)
class FakeSlot:
    """clock.Slot 的替身：只保证合同允许的四个属性。"""

    id: str
    name: str
    kind: str
    index: int


#: 一天里会出班级事件的那几类时段（名字照 core/clock.py 的 _PLANS）
DAY_SLOTS = (
    FakeSlot("morning_study", "早读", "study", 0),
    FakeSlot("period_1", "第一节", "class", 1),
    FakeSlot("break_big", "大课间·跑操", "break", 2),
    FakeSlot("period_2", "第二节", "class", 3),
    FakeSlot("break_1", "课间", "break", 4),
    FakeSlot("period_3", "第三节", "class", 5),
    FakeSlot("period_4", "第四节", "class", 6),
    FakeSlot("lunch", "午餐", "meal", 7),
    FakeSlot("nap", "午休", "rest", 8),
    FakeSlot("period_5", "第五节", "class", 9),
    FakeSlot("period_6", "第六节", "class", 10),
    FakeSlot("period_7", "第七节", "class", 11),
    FakeSlot("study_1", "晚自习一", "study", 12),
    FakeSlot("study_2", "晚自习二", "study", 13),
)

#: 一周里给这些科目上课（科代表事件要认科目）
SUBJECT_ROTATION = ("数学", "语文", "英语", "物理", "历史", "地理", "信息")

T0 = datetime(2026, 3, 2, 7, 40)          # 一个周一
MONDAY = date(2026, 3, 2)


def _new_state(seed: int = 2026, difficulty: str = "normal", with_npc: bool = False) -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = difficulty
    st.meta.last_tick = T0.isoformat()
    st.vitae.ensure_all()
    if with_npc:
        relations.ensure_roster(st, seed)
    return st


def _simulate(seed: int, days: int = 10) -> list:
    """跑若干天，把班级事件摊平成可比较的纯 dict。"""
    st = _new_state(seed=seed)
    rows = []
    for offset in range(days):
        day = MONDAY + timedelta(days=offset)
        st.meta.last_tick = "%sT07:40:00" % day.isoformat()
        st.career.day_no = offset + 1
        for k, slot in enumerate(DAY_SLOTS):
            subject = SUBJECT_ROTATION[(offset + k) % len(SUBJECT_ROTATION)]
            r = rng_for(seed, day, slot.id, "klass")
            for ev in klass.maybe_event(st, slot, subject, r):
                rows.append(ev.to_dict())
        for ev in klass.cleaning_event(st, day, rng_for(seed, day, "clean")):
            rows.append(ev.to_dict())
        for ev in klass.class_meeting_event(st, day, rng_for(seed, day, "meeting")):
            rows.append(ev.to_dict())
    return rows


# ---------------------------------------------------------------- 1. 建班

def test_class_has_fifty_unique_seats():
    st = _new_state(seed=11)
    klass.ensure_class(st, st.meta.seed)
    people = klass.roster(st)

    assert len(people) == klass.CLASS_SIZE == 50
    seats = [c.seat_no for c in people]
    assert seats == list(range(1, 51)), "学号必须恰好是 1..50 且按序排列"
    assert len(set(seats)) == 50, "学号不能重复"
    assert [c.seat_no for c in st.klass] == seats, "klass 本身就要按学号存"
    names = [c.name for c in people]
    assert len(set(names)) == 50, "班上不能有重名：%s" % names
    for cm in people:
        assert cm.name and cm.note, "每个人都要有名字和人设"
        assert 0.0 <= cm.ability <= 1.0
        assert 0.0 <= cm.closeness <= 1.0
        assert cm.role in (klass.ROLE_MONITOR, klass.ROLE_STUDY, klass.ROLE_LIFE,
                           klass.ROLE_REP, klass.ROLE_NET, klass.ROLE_HUMOR,
                           klass.ROLE_NORMAL)


def test_seats_are_shuffled_not_creation_order():
    """学号是洗牌发的，不是按创建顺序——否则谁排前面谁先扫地，一眼看穿。"""
    seen = set()
    for seed in range(1, 13):
        st = _new_state(seed=seed)
        klass.ensure_class(st, seed)
        me = next(c for c in st.klass if klass.is_self(c))
        seen.add(me.seat_no)
        # 「我」的学号不该等于它的创建序号（概率 1/50 的巧合允许出现，但不能多）
    assert len(seen) >= 3, "十二个种子里我的学号几乎没变，说明没打乱"

    # 另一个角度：名字到学号的映射在两个种子之间必须大不一样
    a = {c.name: c.seat_no for c in klass.roster(_new_state(seed=3))}
    b = {c.name: c.seat_no for c in klass.roster(_new_state(seed=4))}
    shared = set(a) & set(b)
    if shared:                              # 名字池大，撞名极少；撞上了就要求号码不同
        diff = sum(1 for n in shared if a[n] != b[n])
        assert diff == len(shared)


def test_roles_are_exactly_one_each_and_nine_reps():
    st = _new_state(seed=23)
    people = klass.roster(st)

    assert [c.name for c in klass.by_role(st, klass.ROLE_MONITOR)] == \
           [c.name for c in people if c.role == klass.ROLE_MONITOR]
    assert len(klass.by_role(st, klass.ROLE_MONITOR)) == 1
    assert len(klass.by_role(st, klass.ROLE_STUDY)) == 1
    assert len(klass.by_role(st, klass.ROLE_LIFE)) == 1
    assert len(klass.by_role(st, klass.ROLE_NET)) == 1
    assert len(klass.by_role(st, klass.ROLE_HUMOR)) == 1

    reps = klass.by_role(st, klass.ROLE_REP)
    assert len(reps) == 9
    assert [c.subject for c in reps] == list(klass.REP_SUBJECTS), "九科各一个，顺序稳定"
    for cm in reps:
        assert cm.role == klass.ROLE_REP and cm.subject in klass.REP_SUBJECTS

    # 14 个岗位之外全是同学（含「我」）：50 - 14 = 36
    normal = [c for c in people if c.role == klass.ROLE_NORMAL]
    assert len(normal) == klass.CLASS_SIZE - 14 == 36
    assert sum(1 for c in normal if klass.is_self(c)) == 1, "「我」是普通同学，不是班干部"


def test_subject_reps_are_bipolar():
    """"各科代表可以是对应的科目很菜，也可以是偏科战神"——一半一半。"""
    for seed in (5, 77, 2026):
        st = _new_state(seed=seed)
        reps = klass.by_role(st, klass.ROLE_REP)
        weak = [c for c in reps if c.ability < 0.31]
        ace = [c for c in reps if c.ability > 0.84]
        assert len(weak) + len(ace) == 9, "九个科代表必须全部落在两极（没有中间值）"
        assert 3 <= len(ace) <= 6, "偏科战神要「一半左右」，实际 %d" % len(ace)
        assert 3 <= len(weak) <= 6, "很菜的也要「一半左右」，实际 %d" % len(weak)
        for cm in ace:
            assert 0.85 <= cm.ability <= 0.97
            assert "偏科" in cm.note or cm.subject in cm.note
        for cm in weak:
            assert 0.15 <= cm.ability <= 0.30
            assert cm.subject in cm.note

    # 同一门课在不同种子里可能偏科也可能很菜——不是写死的
    tier = {}
    for seed in range(1, 25):
        st = _new_state(seed=seed)
        cm = klass.rep_of(st, "数学")
        tier[seed] = cm.ability >= 0.7
    assert len(set(tier.values())) == 2, "数学科代表的水平应该随机两极，不能恒定"


def test_net_admin_style_is_stable_and_humor_has_style():
    st = _new_state(seed=8)
    net = klass.net_admin(st)
    assert net.style in (klass.NET_QUIET, klass.NET_SHOWOFF)
    assert klass.humor_leader(st).style == klass.HUMOR_STYLE

    # 人格建班时定死：再建一次（换一次 ensure 调用）不能变
    same = klass.net_admin(st)
    assert same.name == net.name and same.style == net.style
    klass.ensure_class(st, st.meta.seed)
    assert klass.net_admin(st).style == net.style

    # 两种风格在不同种子里都要出现过（不是恒定一种）
    styles = {klass.net_admin(_new_state(seed=s)).style for s in range(1, 13)}
    assert styles == {klass.NET_QUIET, klass.NET_SHOWOFF}


def test_class_names_do_not_collide_with_relations_roster():
    """撞名会让人分不清「这是同一个楼里的谁」。"""
    for seed in (1, 9, 42, 2026):
        st = _new_state(seed=seed, with_npc=True)
        npc_names = {n.name for n in st.npcs}
        people = klass.roster(st)
        names = {c.name for c in people}
        # 「我」的名字是 self.nickname（默认麦麦），本来就写死在预留名单里，不算撞名
        others = {c.name for c in people if not klass.is_self(c)}
        assert not (names & npc_names), "与关系网 NPC 撞名：%s" % sorted(names & npc_names)
        assert not (others & klass.RESERVED_NAMES), "撞上了预留名单"
        assert not (others & {"麦麦"}), "不能让同学跟我同名"


def test_building_is_deterministic_per_seed():
    a = _new_state(seed=321)
    b = _new_state(seed=321)
    klass.ensure_class(a, 321)
    klass.ensure_class(b, 321)
    assert json.dumps([c.to_dict() for c in a.klass], ensure_ascii=False) == \
           json.dumps([c.to_dict() for c in b.klass], ensure_ascii=False)

    c = _new_state(seed=322)
    klass.ensure_class(c, 322)
    assert json.dumps([x.to_dict() for x in a.klass], ensure_ascii=False) != \
           json.dumps([x.to_dict() for x in c.klass], ensure_ascii=False), "换种子应该换一个班"


def test_ensure_class_is_idempotent_and_keeps_seats():
    st = _new_state(seed=64)
    klass.ensure_class(st, 64)
    before = [(c.seat_no, c.name, c.role) for c in st.klass]
    for _ in range(3):
        klass.ensure_class(st, 64)
    assert [(c.seat_no, c.name, c.role) for c in st.klass] == before, "学号与职务永不变动"


def test_old_save_with_empty_klass_is_rebuilt_automatically():
    """老存档 klass 为空：任何入口都要能把它补出来，且与正常建班一致。"""
    ref = _new_state(seed=99)
    klass.ensure_class(ref, 99)
    expected = json.dumps([c.to_dict() for c in ref.klass], ensure_ascii=False)

    for entry in ("roster", "by_role", "duty_today", "maybe_event", "snapshot"):
        st = _new_state(seed=99)
        st.klass = []                                   # 老存档
        if entry == "roster":
            got = klass.roster(st)
            assert len(got) == 50
        elif entry == "by_role":
            assert len(klass.by_role(st, klass.ROLE_MONITOR)) == 1
        elif entry == "duty_today":
            assert klass.duty_today(st, MONDAY)
        elif entry == "maybe_event":
            assert klass.maybe_event(st, DAY_SLOTS[1], "数学", rng_for(99, "x")) is not None
        else:
            assert klass.snapshot(st)["size"] == 50
        assert json.dumps([c.to_dict() for c in st.klass], ensure_ascii=False) == expected, \
            "%s 入口补建出来的班与正常建班不一致" % entry

    # 残缺名单（半份）也要重建，而不是拿着残缺的一半去排值日
    broken = _new_state(seed=99)
    broken.klass = klass.roster(ref)[:12]
    klass.ensure_class(broken, 99)
    assert len(broken.klass) == 50
    assert json.dumps([c.to_dict() for c in broken.klass], ensure_ascii=False) == expected


# ---------------------------------------------------------------- 2. 值日轮值

def test_duty_rotates_by_seat_and_skips_friday():
    st = _new_state(seed=2026)
    start = MONDAY
    seen: dict = {}
    duty_days = 0
    for k in range(15):
        day = start + timedelta(days=k)
        crew = klass.duty_today(st, day)
        if day.weekday() <= 3:                       # 周一到周四
            assert len(crew) == klass.DUTY_PER_DAY == 2, "%s 应该有两个人值日" % day
            duty_days += 1
        else:                                        # 周五=大扫除全员，周末不值日
            assert crew == [], "%s 不该排值日" % day
        for cm in crew:
            assert cm.seat_no not in seen, "%s 与 %s 重复了同一个人" % (day, seen.get(cm.seat_no))
            seen[cm.seat_no] = day
    assert duty_days == 9, "15 天里（从周一起）应该有 9 个值班日，实际 %d" % duty_days
    assert len(seen) == 18, "9 天 × 2 人，15 天内不该有人重复"


def test_duty_goes_a_full_circle_over_25_duty_days():
    """轮值必须连续：25 个值班日正好把 50 个人各扫一次，不多不少。"""
    st = _new_state(seed=2026)
    seats = []
    day = MONDAY
    guard = 0
    while len(seats) < 50 and guard < 200:
        guard += 1
        if day.weekday() <= 3:
            seats.extend(c.seat_no for c in klass.duty_today(st, day))
        day += timedelta(days=1)
    assert sorted(seats) == list(range(1, 51)), "一整圈应该覆盖全部学号"

    # 跨周不断档：下周一的两个人不该和这周四的重复
    thursday = klass.duty_today(st, MONDAY + timedelta(days=3))
    next_monday = klass.duty_today(st, MONDAY + timedelta(days=7))
    assert {c.seat_no for c in thursday} & {c.seat_no for c in next_monday} == set()


def test_duty_is_pure_function_of_date():
    """不存游标：同一份存档问两次同一天，结果一致；乱序问也一样。"""
    st = _new_state(seed=7)
    days = [MONDAY + timedelta(days=k) for k in range(10)]
    forward = [[c.seat_no for c in klass.duty_today(st, d)] for d in days]
    backward = [[c.seat_no for c in klass.duty_today(st, d)] for d in reversed(days)]
    assert forward == list(reversed(backward))


def test_hard_mode_also_schedules_saturday():
    st = _new_state(seed=7, difficulty="hard")
    saturday = MONDAY + timedelta(days=5)
    assert saturday.weekday() == 5
    assert len(klass.duty_today(st, saturday)) == 2, "困难档周六上课，值日照排"
    assert klass.duty_today(_new_state(seed=7), saturday) == [], "普通档周六不上课，不排值日"


# ---------------------------------------------------------------- 3. 大扫除 / 班会

def test_friday_is_whole_class_cleaning():
    assert klass.is_big_cleaning(MONDAY + timedelta(days=4)) is True
    for k in (0, 1, 2, 3, 5, 6):
        assert klass.is_big_cleaning(MONDAY + timedelta(days=k)) is False
    assert klass.is_big_cleaning("2026-03-06") is True        # 周五，字符串也认
    assert klass.is_big_cleaning(None) is False


def test_big_cleaning_event_names_tasks_and_includes_me():
    st = _new_state(seed=31)
    friday = MONDAY + timedelta(days=4)
    events = klass.cleaning_event(st, friday, rng_for(31, "clean"))
    assert len(events) == 2
    text = events[0].text
    assert "大扫除" in text and "五十个人" in text
    assert "我被分到" in text, "所有人都要参加——必须出现我的分工：%s" % text
    tasks = events[0].meta["tasks"]
    assert len(tasks) == 5
    for task in tasks:
        assert task in klass._CLEAN_TASKS
    # 具体到人：除了我，至少四个不同的同学名字出现在句子里
    names = [c.name for c in klass.roster(st) if not klass.is_self(c)]
    assert sum(1 for n in names if n in text) >= 4, "分工必须落到具体的人：%s" % text
    assert events[0].meta["all_in"] is True
    assert events[0].weight >= 1.2, "大扫除值得单独记住"


def test_daily_cleaning_event_uses_todays_crew():
    st = _new_state(seed=32)
    crew = klass.duty_today(st, MONDAY)
    events = klass.cleaning_event(st, MONDAY, rng_for(32, "clean"))
    assert len(events) == 1
    ev = events[0]
    assert ev.meta["seats"] == [c.seat_no for c in crew]
    assert ev.meta["role"] == "值日", \
        "值日事件不该被标成值日生本人的职务（有人会把 meta.role 当岗位来分组）"
    for cm in crew:
        assert cm.name in ev.text, "值日名单里的人要在句子里出现：%s" % ev.text
    assert "值日" in ev.text
    # 周五走的是大扫除分支，不可能从这里再出一次值日
    assert klass.cleaning_event(st, MONDAY + timedelta(days=4), rng_for(32, "c2"))


def test_cleaning_event_fires_once_per_day_when_slot_given():
    """周五既有第七节大扫除又有 21:40 的值日时段：只认日期会把大扫除说两遍。"""
    st = _new_state(seed=61)
    friday = MONDAY + timedelta(days=4)
    period7 = FakeSlot("period_7", "第七节", "class", 11)
    duty_slot = FakeSlot("cleaning_daily", "值日扫除", "rest", 20)
    classroom = FakeSlot("period_3", "第三节", "class", 5)

    assert klass.cleaning_event(st, friday, rng_for(61, "a"), period7), "周五大扫除在第七节"
    assert klass.cleaning_event(st, friday, rng_for(61, "b"), duty_slot) == [], \
        "周五晚上不再排值日"
    assert klass.cleaning_event(st, MONDAY, rng_for(61, "c"), period7) == [], \
        "普通日第七节不扫除"
    assert klass.cleaning_event(st, MONDAY, rng_for(61, "d"), classroom) == []
    assert klass.cleaning_event(st, MONDAY, rng_for(61, "e"), duty_slot), "值日在晚自习后"
    # 不传 slot 时退回合同的三参行为（按日期判断）
    assert klass.cleaning_event(st, friday, rng_for(61, "f"))
    assert klass.cleaning_event(st, MONDAY, rng_for(61, "g"))


def test_cleaning_when_i_am_on_duty_is_heavier():
    """轮到我的那天，情绪更差、疲劳更多——值日是我自己的事。"""
    st = _new_state(seed=33)
    day = MONDAY
    for k in range(40):                       # 找出轮到我的那一天
        day = MONDAY + timedelta(days=k)
        crew = klass.duty_today(st, day)
        if any(klass.is_self(c) for c in crew):
            break
    assert any(klass.is_self(c) for c in klass.duty_today(st, day)), "50 人一圈里必然轮到我"
    ev = klass.cleaning_event(st, day, rng_for(33, "mine"))[0]
    assert "我" in ev.text and ev.meta["self_involved"] is True
    assert ev.meta["mood"] < 0


def test_class_meeting_only_on_monday():
    st = _new_state(seed=44, with_npc=True)
    monitor = klass.by_role(st, klass.ROLE_MONITOR)[0]
    teacher = next(n.name for n in st.npcs if n.role == "班主任")

    events = klass.class_meeting_event(st, MONDAY, rng_for(44, "meeting"))
    assert len(events) == 2
    assert events[0].kind == "制度"
    assert monitor.name in events[0].text, "班长主持班会"
    assert "本周" in events[0].text
    assert events[0].meta["topic"]
    assert teacher in events[1].text, "班主任在场"

    for k in (1, 2, 3, 4, 5, 6):
        assert klass.class_meeting_event(st, MONDAY + timedelta(days=k), rng_for(44, "m")) == []

    # 引擎逐时段调用：传了 slot 就只认第七节，不然一场班会被说三十遍
    assert klass.class_meeting_event(st, MONDAY, rng_for(44, "s7"),
                                     FakeSlot("period_7", "第七节", "class", 11))
    for sid, name, kind, idx in (("period_1", "第一节", "class", 1),
                                 ("break_1", "课间", "break", 4),
                                 ("cleaning_daily", "值日扫除", "rest", 20)):
        assert klass.class_meeting_event(st, MONDAY, rng_for(44, sid),
                                         FakeSlot(sid, name, kind, idx)) == []
    assert events[0].meta["role"] == "班会"


def test_meeting_quotes_real_numbers():
    st = _new_state(seed=45, with_npc=True)
    st.rules.late_count = 4
    st.rules.violation_count = 2
    text = klass.class_meeting_event(st, MONDAY, rng_for(45, "m"))[0].text
    assert "4 次迟到" in text and "2 条" in text, "班会要念真实数字：%s" % text


# ---------------------------------------------------------------- 4. 岗位事件

#: 每个岗位事件里必须出现的「岗位专属词」。没有这些词，就只是换了个名字。
ROLE_MARKS = {
    klass.ROLE_NET: ("投影", "屏幕", "课件", "机箱", "电脑", "机房", "驱动", "壁纸", "脚本", "讲台"),
    klass.ROLE_HUMOR: ("笑", "梗", "口头禅", "哄笑"),
    klass.ROLE_MONITOR: ("桌子", "纪律", "名单", "桌椅", "纸团", "安静", "坐好", "值日"),
    klass.ROLE_STUDY: ("排名", "分数", "错题", "作业", "卷子"),
    klass.ROLE_LIFE: ("班费", "钱", "矿泉水", "垃圾袋", "手套"),
}


def _collect_events(seed: int, days: int = 21):
    st = _new_state(seed=seed)
    out = []
    for offset in range(days):
        day = MONDAY + timedelta(days=offset)
        st.meta.last_tick = "%sT08:00:00" % day.isoformat()
        for k, slot in enumerate(DAY_SLOTS):
            subject = SUBJECT_ROTATION[(offset + k) % len(SUBJECT_ROTATION)]
            for ev in klass.maybe_event(st, slot, subject, rng_for(seed, day, slot.id, "k")):
                out.append((subject, ev))
    return out


def test_every_post_produces_its_own_kind_of_event():
    pairs = _collect_events(seed=1234, days=21)
    assert len(pairs) >= 40, "三周只出了 %d 条班级事件，太少" % len(pairs)

    by_role = {}
    for _subject, ev in pairs:
        by_role.setdefault(ev.meta["role"], []).append(ev)
    for role in (klass.ROLE_NET, klass.ROLE_HUMOR, klass.ROLE_MONITOR,
                 klass.ROLE_STUDY, klass.ROLE_LIFE, klass.ROLE_REP):
        assert role in by_role, "三周里 %s 一次都没出过事" % role
        for ev in by_role[role]:
            text = ev.text
            if role == klass.ROLE_REP:
                assert ev.meta["rep_subject"] in text, "科代表事件要提这一科：%s" % text
                continue
            assert any(mark in text for mark in ROLE_MARKS[role]), \
                "%s 的事件缺少岗位特色：%s" % (role, text)


def test_events_are_concrete_and_wired_into_my_numbers():
    pairs = _collect_events(seed=99, days=7)
    assert pairs
    for _subject, ev in pairs:
        assert ev.actors and ev.actors[0] == ev.meta["actor"], "事件必须点名到人"
        assert ev.meta["actor"] in ev.text, "句子里要出现这个人的名字：%s" % ev.text
        assert 1 <= ev.meta["seat"] <= 50
        assert -1.0 <= ev.valence <= 1.0
        assert ev.kind in ("课堂", "人际")
        assert ev.slot, "要能追到是哪一段时间"
        # 数值效果落在 meta 上（引擎统一应用），且必须真的有影响
        effects = {k: v for k, v in ev.meta.items()
                   if k in ("mood", "stress", "focus", "fatigue", "ability")}
        assert effects, "事件必须带数值效果：%s" % ev.to_dict()
        assert all(isinstance(v, float) for v in effects.values())
        json.dumps(ev.to_dict())          # 必须能直接落盘


def test_self_involved_events_hit_harder():
    """事件里出现「我」的时候全额生效，纯粹别人闹的一出打对折。"""
    pairs = _collect_events(seed=555, days=28)
    mine = [ev for _s, ev in pairs if ev.meta["self_involved"]]
    others = [ev for _s, ev in pairs if not ev.meta["self_involved"]]
    assert mine and others, "28 天里两种事件都该出现"
    self_name = next(c.name for c in klass.roster(_new_state(seed=555)) if klass.is_self(c))
    for ev in mine:
        assert "我" in ev.text
        assert self_name in ev.actors, "卷进我的事件要把我挂进 actors"
    for ev in others:
        assert "我" not in ev.text


def test_signature_events_show_up_within_a_month():
    """用户点名的两场戏必须真的会出现，不能只写在原型表里。"""
    seen = {}
    for seed in (2026, 101, 7):
        for _subject, ev in _collect_events(seed=seed, days=30):
            seen.setdefault(ev.meta["klass"], 0)
            seen[ev.meta["klass"]] += 1
    assert seen.get("net_showoff_crash"), "网管显摆把投影搞崩，一个月里一次都没有"
    assert seen.get("humor_class"), "搞笑担当课上接梗被罚站，一个月里一次都没有"
    assert seen.get("rep_weak_chase") or seen.get("rep_weak_scolded"), \
        "科代表收作业/挨批的事件没出现"
    assert seen.get("monitor_quiet_down"), "班长管纪律的事没出现"


def test_showoff_net_causes_equipment_failure_with_anomaly_cue():
    """安静的网管不会显摆：风格对不上就不该出显摆事件。"""
    quiet_seed = showoff_seed = None
    for seed in range(1, 41):
        style = klass.net_admin(_new_state(seed=seed)).style
        if style == klass.NET_QUIET and quiet_seed is None:
            quiet_seed = seed
        if style == klass.NET_SHOWOFF and showoff_seed is None:
            showoff_seed = seed
        if quiet_seed and showoff_seed:
            break
    assert quiet_seed and showoff_seed

    def crashes(seed, days=30):
        return [ev for _s, ev in _collect_events(seed=seed, days=days)
                if ev.meta["klass"] == "net_showoff_crash"]

    showed = crashes(showoff_seed)
    assert showed, "显摆型网管一个月一次设备故障都没有"
    for ev in showed:
        assert ev.meta["anomaly"] == "equipment_fail"
        assert klass.net_admin(_new_state(seed=showoff_seed)).name in ev.text
    assert not crashes(quiet_seed), "安静型网管不该出显摆事件"


def test_rep_events_prefer_the_subject_being_taught():
    """上数学课时出事的更可能是数学科代表，而不是历史科代表。"""
    st = _new_state(seed=808)
    hits = 0
    for k in range(120):
        day = MONDAY + timedelta(days=k % 28)
        st.meta.last_tick = "%sT10:00:00" % day.isoformat()
        for ev in klass.maybe_event(st, FakeSlot("period_3", "第三节", "class", 5), "数学",
                                    rng_for(808, "sub", k)):
            if ev.meta["role"] == klass.ROLE_REP:
                assert ev.meta["rep_subject"] == "数学"
                hits += 1
    assert hits > 0, "数学课上应该能等到数学科代表的事"


def test_no_rep_event_on_minor_subjects():
    """体育/信息没有科代表，硬塞就串味了。"""
    st = _new_state(seed=12)
    for k in range(160):
        day = MONDAY + timedelta(days=k % 28)
        st.meta.last_tick = "%sT15:00:00" % day.isoformat()
        for ev in klass.maybe_event(st, FakeSlot("period_5", "第五节", "class", 9), "体育",
                                    rng_for(12, "pe", k)):
            assert ev.meta["role"] != klass.ROLE_REP
            assert ev.meta["role"] != klass.ROLE_NET, "体育课电脑不在场，网管显摆不成立"


def test_event_texts_avoid_immediate_repeats():
    st = _new_state(seed=13)
    texts = []
    for k in range(60):
        day = MONDAY + timedelta(days=k)
        st.meta.last_tick = "%sT09:00:00" % day.isoformat()
        for ev in klass.maybe_event(st, DAY_SLOTS[1], "数学", rng_for(13, "rep", k)):
            texts.append(ev.text)
            st.push_recent(ev.to_dict())      # 引擎会这么干；近用避让靠它
    assert len(texts) >= 5
    assert len(set(texts)) >= len(texts) - 2, "同一个池子里不该连着复读"


def test_maybe_event_is_safe_on_weird_slots():
    st = _new_state(seed=14)
    st.klass = []
    weird = (
        FakeSlot("", "", "", 0),
        FakeSlot("mystery", "神秘时段", "mystery", 5),
        FakeSlot("sleep", "睡眠", "sleep", 99),
        FakeSlot("break_9", "课间", "", 4),
    )
    for slot in weird:
        events = klass.maybe_event(st, slot, None, rng_for(14, slot.id))
        assert isinstance(events, list)
        assert len(st.klass) == 50, "空名单必须被补建"
    # 睡眠时段不出班级事件
    assert klass.maybe_event(st, FakeSlot("sleep", "睡眠", "sleep", 0), None,
                             rng_for(14, "zz")) == []


def test_same_seed_gives_same_events():
    assert json.dumps(_simulate(seed=4242, days=10), ensure_ascii=False) == \
           json.dumps(_simulate(seed=4242, days=10), ensure_ascii=False)
    assert json.dumps(_simulate(seed=4242, days=10), ensure_ascii=False) != \
           json.dumps(_simulate(seed=4243, days=10), ensure_ascii=False)


def test_events_carry_beats_style_anomaly_cues():
    """给 core/beats.py 的异常类型：设备故障 / 哄笑 / 被老师点名 要能对上。"""
    pairs = _collect_events(seed=17, days=28)
    kinds = {ev.meta["anomaly"] for _s, ev in pairs}
    assert "none" in kinds
    assert kinds - {"none"}, "异常线索一个都没有，叙事层拿不到 cue"
    assert kinds <= {"none", "equipment_fail", "humor_break", "teacher_talk", "quiz"}


# ---------------------------------------------------------------- 5. 快照

def test_snapshot_is_json_ready_and_shows_the_week():
    st = _new_state(seed=55)
    snap = klass.snapshot(st)
    assert snap["size"] == 50
    assert snap["weekday"] == 0 and snap["today"] == MONDAY.isoformat()
    assert len(snap["roster"]) == 50
    assert snap["roles"][klass.ROLE_MONITOR] and len(snap["roles"][klass.ROLE_MONITOR]) == 1
    assert set(snap["roles"][klass.ROLE_REP]) == set(klass.REP_SUBJECTS)
    assert snap["net_style"] in (klass.NET_QUIET, klass.NET_SHOWOFF)
    assert len(snap["duties"]["week"]) == 7
    assert snap["duties"]["week"][4]["big_cleaning"] is True
    assert snap["duties"]["today"] == [c.name for c in klass.duty_today(st, MONDAY)]
    text = json.dumps(snap, ensure_ascii=False)
    assert "NaN" not in text and "Infinity" not in text
    assert "undefined" not in text


def test_snapshot_on_a_friday_marks_big_cleaning():
    st = _new_state(seed=56)
    st.meta.last_tick = (MONDAY + timedelta(days=4)).isoformat() + "T17:00:00"
    snap = klass.snapshot(st)
    assert snap["big_cleaning"] is True
    assert snap["duties"]["today"] == []
