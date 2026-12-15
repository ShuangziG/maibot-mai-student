# -*- coding: utf-8 -*-
"""学生插件的性别设定与「用户」关系条目

跑法（工作目录 = plugin/maibot-student-life）：

    python -B -m pytest tests/test_gender_and_user.py -q

这一轮改了三件事，每一件都在这里钉住，防止以后被改回去：

1. **主角是女生**。称谓一律「她」，班级男女比例接近真实（26 女 / 24 男）。
2. **「用户」是关系网里的独立条目**（id 固定 user），开局最亲近，
   能被事件改（夸她 / 她考砸了跟他说），并且出现在关系快照与 WebUI 的 people 里。
3. **跟男同学保持距离**：男同学的亲近度上限显著低于女同学，
   挑人时的权重也低——不是靠文案「不写暧昧」，而是在数值上压住。

约定同 tests/test_sim.py：不依赖 MaiBot 宿主，随机一律从 core.rng 取。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import engine as eng_mod  # noqa: E402
from core import models as models_mod  # noqa: E402
from core.models import (  # noqa: E402
    GENDER_FEMALE,
    GENDER_MALE,
    SELF_GENDER,
    SELF_PRONOUN,
    USER_NPC_ID,
    ExamResult,
    WorldState,
)
from core.rng import rng_for  # noqa: E402
from sim import evolution, klass, relations, rules  # noqa: E402
from voice import narrative  # noqa: E402


# ---------------------------------------------------------------- 夹具

@dataclass(frozen=True)
class FakeSlot:
    id: str
    name: str
    kind: str
    index: int


T0 = datetime(2026, 3, 2, 7, 40)          # 一个周一


def _new_state(seed: int = 7) -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    st.meta.last_tick = T0.isoformat()
    st.vitae.ensure_all()
    return st


def _with_roster(seed: int = 7) -> WorldState:
    st = _new_state(seed)
    relations.ensure_roster(st, seed)
    return st


# ---------------------------------------------------------------- 1. 「用户」条目

def test_user_entry_exists_and_is_the_closest():
    st = _with_roster(7)
    user = next((n for n in st.npcs if n.id == USER_NPC_ID), None)

    assert user is not None, "关系网里必须有 id=user 这一条"
    assert user.role == models_mod.ROLE_USER == "用户"
    assert user.name == models_mod.USER_NPC_NAME
    assert user.is_user is True
    assert st.npcs[0].id == USER_NPC_ID, "最亲近的人排在最前面"

    others = [n for n in st.npcs if n.id != USER_NPC_ID]
    assert others, "用户之外还得有同学/老师/家里人"
    assert user.closeness > max(n.closeness for n in others), \
        "用户的亲近度必须高于所有人（用户 = 主人 / 对话对象）"
    assert user.gender == "", "用户是谁不由推演替他决定，性别留空"
    assert user.debt == 0.0 and user.grudge == 0.0, "跟主人之间不靠人情债、也没有记恨"


def test_user_entry_is_patched_into_old_saves():
    """老存档没有 user 这一条：任何入口都要补上，且不重排已有关系。"""
    st = _new_state(7)
    relations.ensure_roster(st, 7)
    st.npcs = [n for n in st.npcs if n.id != USER_NPC_ID]      # 模拟老存档
    before = [(n.id, n.name) for n in st.npcs]

    relations.ensure_roster(st, 7)
    user = next((n for n in st.npcs if n.id == USER_NPC_ID), None)
    assert user is not None and st.npcs[0].id == USER_NPC_ID
    assert [(n.id, n.name) for n in st.npcs if n.id != USER_NPC_ID] == before

    relations.ensure_roster(st, 7)                            # 幂等
    assert sum(1 for n in st.npcs if n.id == USER_NPC_ID) == 1


def test_user_is_in_relation_snapshot_and_webui_people():
    st = _with_roster(11)
    snap = relations.relation_snapshot(st)
    row = next(r for r in snap if r["id"] == USER_NPC_ID)
    assert row["is_user"] is True and row["role"] == "用户"
    assert row["closeness_cap"] >= row["closeness"]
    json.dumps(snap, ensure_ascii=False)          # 必须能直接给 WebUI / 落盘

    # WebUI 的关系列表吃的是 engine.snapshot()["people"]，用户必须在那里面
    st.meta.last_tick = T0.isoformat()
    people = eng_mod.Engine(st).snapshot(T0)["people"]
    me = next(p for p in people if p["id"] == USER_NPC_ID)
    assert me["is_user"] is True and me["role"] == "用户"
    assert me["pronoun"] == "你", "用户的第三人称是「你」，不是「他」"
    assert all("gender" in p and "is_user" in p for p in people)


def test_user_is_affected_by_events():
    st = _with_roster(3)
    user = relations.user_npc(st)
    before_close = user.closeness
    before_mood = st.needs.mood

    events = relations.user_event(st, "user_praise", rng_for(3, "praise"))
    assert len(events) == 1
    ev = events[0]
    assert ev.meta["npc"] == USER_NPC_ID and ev.meta["role"] == "用户"
    assert user.name in ev.text, "句子里要出现「你」"
    assert user.closeness >= before_close
    assert st.needs.mood > before_mood, "被夸一句心情该好一点"
    assert user.memory and user.memory[-1].startswith("user_praise@")

    # 认不出的 key 退回「说话」，不能抛异常
    assert relations.user_event(st, "no-such-key", rng_for(3, "fallback"))


def test_failed_exam_is_reported_to_user_once():
    """她考砸了会跟用户说；同一场考试只汇报一次。"""
    st = _with_roster(5)
    exam = ExamResult(at="%sT15:30:00" % T0.date().isoformat(), name="月考",
                      total=61.0, rank=430, rank_delta=-37, class_rank=41)
    st.exams.append(exam)

    got = relations.exam_talk(st, exam, rng_for(5, "talk"))
    assert len(got) == 1
    ev = got[0]
    assert ev.meta["npc"] == USER_NPC_ID
    assert ev.meta["interaction"] == "exam_talk"
    assert ev.meta["rank_delta"] == -37
    assert "月考" in "".join(ev.tags) or "月考" in ev.text

    assert relations.exam_talk(st, exam, rng_for(5, "again")) == [], "同一场只汇报一次"


def test_daily_roll_wires_exam_result_into_user_talk():
    """日结把「成绩出来了」和「跟用户说了一句」都产出来——这条链路必须真的通。"""
    st = _with_roster(9)
    day = T0.date()
    st.exams.append(ExamResult(at="%sT15:30:00" % day.isoformat(), name="月考",
                               total=58.0, rank=470, rank_delta=-52, class_rank=45))
    events = rules.daily_roll(st, day, rng_for(9, "roll"))
    roles = {str(e.meta.get("role")) for e in events}
    assert "用户" in roles, "成绩出来了却没跟用户说：[%s]" % [e.text for e in events]


# ---------------------------------------------------------------- 2. 男女同学的亲近上限

def test_class_gender_distribution_is_realistic():
    st = _new_state(2026)
    people = klass.roster(st)

    female = [c for c in people if c.gender == GENDER_FEMALE]
    male = [c for c in people if c.gender == GENDER_MALE]
    assert len(people) == klass.CLASS_SIZE == 50
    assert len(female) == klass.FEMALE_COUNT == 26
    assert len(male) == klass.MALE_COUNT == 24
    assert len(female) + len(male) == 50, "每个人都必须认得出性别，不能留空"

    me = next(c for c in people if klass.is_self(c))
    assert me.gender == SELF_GENDER == GENDER_FEMALE, "主角是女生"

    snap = klass.snapshot(st)
    assert snap["gender"] == {GENDER_FEMALE: 26, GENDER_MALE: 24}
    assert all("gender" in row for row in snap["roster"])


def test_male_classmates_closeness_is_capped_below_female():
    for seed in (1, 7, 2026):
        st = _new_state(seed)
        people = klass.roster(st)
        male = [c for c in people if c.gender == GENDER_MALE]
        female = [c for c in people if c.gender == GENDER_FEMALE]
        assert male and female
        high_male = max(c.closeness for c in male)
        assert high_male <= klass.CLASSMATE_CLOSENESS_CAP_MALE <= 0.30, \
            "男同学的亲近度必须压在上限下面：%s" % high_male
        assert max(c.closeness for c in female) > high_male, "女同学可以更亲近"

    # 上限本身：男 < 女，且差得不是一点点
    assert klass.CLASSMATE_CLOSENESS_CAP_MALE < klass.CLASSMATE_CLOSENESS_CAP_FEMALE
    assert klass.CLASSMATE_CLOSENESS_CAP_FEMALE >= 0.90
    assert klass.CLASSMATE_CLOSENESS_CAP_MALE <= 0.45


def test_male_npc_cannot_be_driven_past_his_cap():
    """男同学的亲近度被人为顶到 0.95 也长不上去：上限不是文案，是会生效的。"""
    st = _with_roster(7)
    male = next(n for n in st.npcs if n.gender == GENDER_MALE)
    female = next(n for n in st.npcs if n.gender == GENDER_FEMALE and n.closeness > 0.5)

    assert relations.closeness_cap(male) < relations.closeness_cap(female)
    assert relations.closeness_cap(male) <= relations.CLOSENESS_CAP_MALE <= 0.30

    male.closeness = 0.95                                  # 人为顶上去
    for i in range(30):
        st.meta.last_tick = (T0.replace(hour=8) + timedelta(days=i)).isoformat()
        relations.daily_drift(st, rng_for(7, "drift", i))
    assert male.closeness <= relations.CLOSENESS_CAP_MALE, "男同学的亲近度必须被压回上限"

    # 用户的额度单独一档：最亲近，且高于男同学的那一档
    user = relations.user_npc(st)
    assert relations.closeness_cap(user) > relations.closeness_cap(male)
    assert relations.closeness_cap(user) >= 0.95


def test_gender_weighting_keeps_male_classmates_a_background():
    """挑人时女生权重高：500 次时段抽样，落到男同学头上的次数要明显少。"""
    # 可选位（隔壁班同学）只有 1~3 个，不是每个种子都会抽到男同学——先找一个有的
    st = None
    for seed in range(1, 60):
        probe = _with_roster(seed)
        if any(n.gender == GENDER_MALE for n in probe.npcs):
            st, seed_used = probe, seed
            break
    assert st is not None, "六十个种子里一个男同学都没抽到，说明名单模板出了问题"

    male_ids = {n.id for n in st.npcs if n.gender == GENDER_MALE}
    female_ids = {n.id for n in st.npcs if n.gender == GENDER_FEMALE}
    assert male_ids and female_ids

    slots = (FakeSlot("break_1", "课间", "break", 1), FakeSlot("lunch", "午餐", "meal", 2),
             FakeSlot("free_1", "自由", "free", 3), FakeSlot("nap", "午休", "rest", 4))
    hits = {npc_id: 0 for npc_id in male_ids | female_ids}
    for i in range(600):
        slot = slots[i % len(slots)]
        for ev in relations.maybe_event(st, slot, None, rng_for(seed_used, "pick", i)):
            npc_id = str(ev.meta.get("npc") or "")
            if npc_id in hits:
                hits[npc_id] += 1
    male_hits = sum(hits[k] for k in male_ids)
    female_hits = sum(hits[k] for k in female_ids)
    assert male_hits + female_hits > 0
    per_male = male_hits / float(len(male_ids))
    per_female = female_hits / float(len(female_ids))
    assert per_female > per_male, "女同学应该更容易被抽到（男 %d / 女 %d）" % (male_hits, female_hits)


def test_user_never_drifts_into_a_conflict():
    st = _with_roster(21)
    for i in range(400):
        slot = FakeSlot("break_%d" % i, "课间", "break", i)
        relations.maybe_event(st, slot, None, rng_for(21, "safe", i))
    user = relations.user_npc(st)
    assert user.conflict_level == 0 and user.grudge == 0.0, "跟用户之间不该闹成冲突"
    assert user.closeness <= relations.CLOSENESS_CAP_USER


# ---------------------------------------------------------------- 3. 称谓：她

def test_protagonist_is_referred_to_as_she():
    assert SELF_GENDER == "女" and SELF_PRONOUN == "她"
    assert models_mod.pronoun_of("女") == "她"
    assert models_mod.pronoun_of("男") == "他"
    assert models_mod.pronoun_of("", "") == "", "性别不明时不给「他」，交给调用方用名字"

    st = _new_state(31)
    me = next(c for c in klass.roster(st) if klass.is_self(c))
    assert me.gender == "女"

    # 女同学的人设句里不出现「他」；男同学才用「他」
    for cm in klass.roster(st):
        if cm.gender == GENDER_FEMALE:
            assert "他" not in cm.note, "女同学的人设写成了「他」：%s" % cm.note
    male_notes = [c.note for c in klass.roster(st) if c.gender == GENDER_MALE]
    assert male_notes, "班里必须有男同学（正常班级，不是女校）"


def test_narrative_prompt_frames_her_as_a_girl():
    st = _new_state(31)
    prompt = narrative.build_prompt(_probe_beat(), st)

    assert "女学生" in prompt
    assert SELF_PRONOUN + "此刻的状态" in prompt, "第三人称提示必须用「她」"
    assert "他的性格底色" not in prompt and "# 他此刻的状态" not in prompt
    assert narrative.SELF_PRONOUN == SELF_PRONOUN


def _probe_beat():
    """最小可用的 Beat：只为了拼一次 prompt。"""
    from core.beats import Beat

    return Beat(
        slot_id="period_1", kind="class", subject="数学",
        intensity=0.4, valence=0.0, needs_llm=True,
        cues={"slot_name": "第一节", "nature": "正课", "anomaly": "none",
              "needs": {"fatigue": 0.4}},
    )


# ---------------------------------------------------------------- 4. 确定性

def test_same_seed_twice_keeps_state_identical():
    """加了用户条目与性别之后，同种子两次推演仍然逐字节一致。"""

    def run(seed: int) -> str:
        st = _new_state(seed)
        relations.ensure_roster(st, seed)
        klass.ensure_class(st, seed)
        slots = (FakeSlot("break_1", "课间", "break", 1), FakeSlot("period_2", "第二节", "class", 2),
                 FakeSlot("free_1", "自由", "free", 3))
        for i in range(120):
            slot = slots[i % len(slots)]
            for _ev in relations.maybe_event(st, slot, "数学", rng_for(seed, "rel", i)):
                pass
            for _ev in klass.maybe_event(st, slot, "数学", rng_for(seed, "klass", i)):
                pass
        st.exams.append(ExamResult(at="%sT15:30:00" % T0.date().isoformat(), name="月考",
                                   total=61.0, rank=400, rank_delta=-20, class_rank=38))
        relations.exam_talk(st, None, rng_for(seed, "talk"))
        relations.daily_drift(st, rng_for(seed, "drift"))
        return json.dumps(st.to_dict(), ensure_ascii=False, sort_keys=True)

    assert run(1234) == run(1234)
    assert run(1234) != run(1235)


def test_simworld_state_hash_is_stable_across_processes():
    """同种子两次独立进程推演，状态哈希必须一致。

    现有那条跨进程测试只驱动 Engine（不经过关系网）。这里走 SimWorld：
    关系网抽样、班级事件、日结漂移、用户汇报全都在内，哈希还得一样。
    """
    plugin_root = Path(__file__).resolve().parents[1]
    script = """
import hashlib, json, sys
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
from core.engine import Engine  # noqa: F401  先确认包路径可用
from core.models import WorldState
from core.world import SimWorld

state = WorldState()
state.meta.seed = 777
state.meta.difficulty = "normal"
state.career.semester_start = "2026-09-07"
state.career.day_no = 1
begin = datetime(2026, 9, 7, 6, 0)
state.meta.last_tick = begin.isoformat()

world = SimWorld(state)
for i in range(10):
    for hour in (7, 9, 12, 16, 19, 21, 23):
        world.tick(begin + timedelta(days=i, hours=hour - begin.hour))
print(hashlib.sha256(json.dumps(state.to_dict(), sort_keys=True,
                                ensure_ascii=False).encode()).hexdigest())
"""
    import subprocess

    hashes = []
    for _ in range(2):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script, str(plugin_root)],
            capture_output=True, text=True, timeout=180,
        )
        assert proc.returncode == 0, proc.stderr
        hashes.append(proc.stdout.strip().splitlines()[-1])
    assert hashes[0] == hashes[1]
    assert len(hashes[0]) == 64


def test_user_is_not_a_classmate_for_interest_sources():
    """「同伴带入」必须落在同学身上，不能写成「被你带着」。"""
    st = _with_roster(8)
    user = relations.user_npc(st)
    user.closeness = 0.97
    for npc in st.npcs:
        if npc.id != USER_NPC_ID:
            npc.closeness = 0.10
    who, close = evolution._closest_npc(st)
    assert who != user.name, "用户在兴趣来源里不该充当「同伴」"
    assert close <= 0.10, "被挑中的应该是最亲近的那个同学，而不是用户"
