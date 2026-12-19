# -*- coding: utf-8 -*-
"""core/beats.py + voice/narrative.py 单测：判定层与叙事层。

跑法（工作目录 = plugin/maibot-student-life）：

    python -B -m pytest tests/test_beats.py -q

覆盖的是**行为契约**，不是实现细节：

- 判定层：0~2 个壳、字段范围合法、平淡是默认（恢复良好时多数 needs_llm=False）、
  缺觉时异常率显著升高、同 rng 同结果、整轮不碰 state、小步落地不越界；
- 内容闸门：通勤/到校/洗漱/卧谈/睡前/值日/自由 这些槽不出壳（出了也只能是废话）；
- 叙事层：模型报错/超时/返回垃圾全部回退模板、事实守卫拦得住改科目/编人名/
  写数字/挪时段、limit 生效、开关关闭时一次都不调、缺字段不抛异常；
- 场景对齐：早读的兜底句不许跑到晚自习去（复用 templates.detect_scene）。

不依赖 MaiBot 宿主；generate 一律用假函数注入，超时用 asyncio 真等。
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import beats  # noqa: E402
from core.clock import slots_for  # noqa: E402
from core.models import Classmate, WorldState  # noqa: E402
from core.rng import rng_for  # noqa: E402
from voice import narrative  # noqa: E402

DAY = date(2026, 3, 2)          # 周一，教学日
FENCE = chr(96) * 3             # 代码围栏（用 chr 拼，源码里不出现三连反引号）
LAST_RESORT = "这一节上完了，别的想不起来了。"


# ---------------------------------------------------------------- 夹具

@dataclass(frozen=True)
class FakeSlot:
    """合同只保证 id/name/kind/index；用它证明 judge 不依赖 Slot 的其它方法。"""

    id: str
    name: str
    kind: str
    index: int


def make_state(*, sleep_debt=0.05, fatigue=0.05, focus=0.85, stress=0.10,
               health=1.00, mood=0.55, seed=7) -> WorldState:
    """一个「睡够了、精神好」的默认世界；要坏状态就显式传参。"""
    state = WorldState()
    state.meta.seed = seed
    state.needs.sleep_debt = sleep_debt
    state.needs.fatigue = fatigue
    state.needs.focus = focus
    state.needs.stress = stress
    state.needs.health = health
    state.needs.mood = mood
    state.vitae.ensure_all()
    roster = (
        ("赵一鸣", "班长", ""),
        ("孙小满", "搞笑担当", ""),
        ("周予安", "网管", ""),
        ("林小满", "学习委员", ""),
        ("吴念", "科代表", "数学"),
        ("郑迟", "生活委员", ""),
        ("许一诺", "同学", ""),
        ("何可", "同学", ""),
    )
    state.klass = [
        Classmate(seat_no=i, name=name, role=role, subject=subject, note="", closeness=0.3)
        for i, (name, role, subject) in enumerate(roster, start=1)
    ]
    return state


def tired_state() -> WorldState:
    return make_state(sleep_debt=0.90, fatigue=0.90, focus=0.25, stress=0.85,
                      health=0.60, mood=0.35)


def all_slots(weekday=0):
    return slots_for("normal", weekday)


def day_slots(weekday=0):
    """当天所有有内容、会产壳的时段。"""
    return [s for s in all_slots(weekday) if beats.has_content(s)]


def class_slots(weekday=0):
    return [s for s in all_slots(weekday) if s.kind == "class"]


def slot_by_id(sid, weekday=0):
    """按 id 取槽。某个档没有这一节时（走读没宿舍），就从别的档里取。

    例如 dorm / wash / before_sleep 现在只属于住宿档：走读生 21:55 已经到家，
    这三节根本不存在，硬绑 normal 会 KeyError。
    """
    for s in all_slots(weekday):
        if s.id == sid:
            return s
    from core.clock import slots_for as _slots_for
    for diff in ("hard", "normal", "easy"):
        for s in _slots_for(diff, weekday):
            if s.id == sid:
                return s
    raise KeyError(sid)


def loud_share(state, *, days=21, subject="数学"):
    """(needs_llm 的比例, 每天的条数, 已见异常类型)。"""
    loud = total = 0
    per_day = []
    seen = {}
    slots_per_day = 0
    for i in range(days):
        count = 0
        slots_per_day = 0
        for slot in day_slots(i % 7):
            slots_per_day += 1
            subj = subject if slot.kind == "class" else None
            batch = beats.judge(state, slot, subj, rng_for(11, "test", i, slot.id), today=DAY)
            assert 0 <= len(batch) <= beats.JUDGE_MAX_BEATS
            total += len(batch)
            count += sum(1 for b in batch if b.needs_llm)
            for b in batch:
                seen[b.anomaly] = seen.get(b.anomaly, 0) + 1
        per_day.append(count)
        loud += count
    return loud / max(1, total), per_day, seen, slots_per_day


def manual_beat(*, anomaly="quiz", subject="数学", actors=(), cues=None, needs_llm=True):
    """手搓一个壳，专供叙事层测试用（不经过 judge，隔离变量）。"""
    base = {
        "anomaly": anomaly,
        "nature": "正课",
        "slot_name": "第一节",
        "slot_id": "period_1",
        "subject": subject or "",
        "teacher": "王老师",
        "present": [{"name": a, "role": "同学", "note": "", "closeness": 0.3} for a in actors],
        "needs": {"sleep_debt": 0.2, "fatigue": 0.3, "focus": 0.5,
                  "stress": 0.4, "mood": 0.5, "hunger": 0.3},
        "vitae": {"ability": 0.45, "interest": 0.45, "emotion": 0.0},
        "facts": [],
    }
    base.update(cues or {})
    return beats.Beat("period_1", "class", subject, 0.60, -0.25, list(actors), base, needs_llm)


def slot_beat(sid, name, kind, subject=None, anomaly="none", nature="正课"):
    """按真实时段坐标搓壳：场景判定走 detect_scene，需要 slot_id/slot_name 齐全。"""
    cues = {
        "anomaly": anomaly, "nature": nature, "slot_id": sid, "slot_name": name,
        "subject": subject or "", "teacher": "王老师", "present": [],
        "needs": {}, "vitae": {}, "facts": [],
    }
    return beats.Beat(sid, kind, subject, 0.20, 0.10, [], cues, False)


def run(coro):
    return asyncio.run(coro)


GOOD_LINE = "这一节上得很快，笔一直在纸上走，铃响了才抬头。"


# ================================================================ 一、判定层

def test_sleep_slot_has_no_beat():
    """睡觉不产判定：这件事没有「这一节到底发生了什么」可说。"""
    state = make_state()
    assert beats.judge(state, slot_by_id("sleep"), None, rng_for(1, "s")) == []


def test_content_gate_blocks_empty_slots():
    """没有内容的时段一律不出壳 —— 出了也只能写成「时间过得比想得快」。"""
    state = make_state()
    empty = ("commute", "before_class", "cleaning_daily", "wash", "dorm", "before_sleep",
             "sleep", "evening_free", "after_school", "prep")
    for sid in empty:
        slot = slot_by_id(sid)
        assert beats.has_content(slot) is False, sid
        assert beats.judge(state, slot, None, rng_for(2, "gate", sid), today=DAY) == [], sid


def test_content_slots_still_produce_beats():
    """闸门不能把该有内容的槽一起闸掉：正课/早读/晚自习/跑操/午饭/午休都还在。"""
    state = make_state()
    keep = ("period_1", "morning_study", "study_1", "break_big", "lunch", "nap")
    for sid in keep:
        slot = slot_by_id(sid)
        assert beats.has_content(slot) is True, sid
        assert beats.judge(state, slot, "数学" if slot.kind == "class" else None,
                           rng_for(3, "keep", sid), today=DAY), sid


def test_only_content_kinds_can_ask_llm():
    """整个教学日：needs_llm=True 的壳只允许出现在 class/study/break/meal(含午休)。"""
    state = tired_state()
    allowed = set(beats.CONTENT_KINDS) | {"rest"}
    for i in range(7):
        for slot in day_slots(i):
            for beat in beats.judge(state, slot, "数学" if slot.kind == "class" else None,
                                    rng_for(4, "kind", i, slot.id), today=DAY):
                if beat.needs_llm:
                    assert beat.kind in allowed, (slot.id, beat.kind)
                    assert slot.id not in ("commute", "arrive", "wash", "dorm",
                                           "before_sleep", "cleaning_daily")


def test_beat_shape_is_within_contract():
    state = make_state()
    for slot in day_slots():
        for beat in beats.judge(state, slot, "数学", rng_for(2, "shape", slot.id), today=DAY):
            assert isinstance(beat, beats.Beat)
            assert beat.slot_id == slot.id
            assert beat.kind == slot.kind
            assert 0.0 <= beat.intensity <= 1.0
            assert -1.0 <= beat.valence <= 1.0
            assert isinstance(beat.actors, list)
            assert beat.anomaly in beats.ANOMALIES
            # cues 必须够叙事层写具体：异常、状态、在场的人、这一节的性质
            for key in ("anomaly", "nature", "needs", "present", "vitae"):
                assert key in beat.cues
            assert beat.cues["nature"]
            assert 0.0 <= beat.cues["needs"]["sleep_debt"] <= 1.0


def test_rested_student_is_mostly_dull():
    """恢复良好的学生，绝大多数时段是平淡的 —— 「别每节都出事」的护栏。"""
    share, per_day, _seen, per_slots = loud_share(make_state())
    assert share <= 0.30, "平淡比例过低（%.3f），判定层太吵" % share
    assert any(n <= 1 for n in per_day), "竟没有一天是安静的"
    assert sum(per_day) / len(per_day) <= 4, "平时一天也不该有这么多事"


def test_sleep_debt_raises_anomaly_rate():
    """缺觉的学生明显更容易出事 —— 「别一整天零异常」的反面护栏。"""
    rested_share, _p1, _s1, _n1 = loud_share(make_state())
    tired_share, per_day, seen, per_slots = loud_share(tired_state())
    assert tired_share >= 0.35, "缺觉时反而太平（%.3f）" % tired_share
    assert tired_share >= rested_share + 0.15, \
        "睡债没拉开差距：%.3f vs %.3f" % (tired_share, rested_share)
    # 缺觉时该出现的是「困/走神」，而不是一堆小测
    assert seen.get("doze", 0) + seen.get("lost_focus", 0) >= 20
    busiest_day = max(len(day_slots(d)) for d in range(7))
    assert max(per_day) < busiest_day, "一整天每一格都出事（%d/%d）" % (
        max(per_day), busiest_day)


def test_judge_is_deterministic_for_same_rng():
    """同一条随机流必然得到同一批壳（离线追平与重放的前提）。"""
    state = make_state(sleep_debt=0.5, fatigue=0.5, focus=0.4)
    slot = class_slots()[0]
    first = beats.judge(state, slot, "数学", rng_for(99, "det"), today=DAY)
    second = beats.judge(state, slot, "数学", rng_for(99, "det"), today=DAY)
    assert [b.to_dict() for b in first] == [b.to_dict() for b in second]


def test_judge_does_not_touch_state():
    """判定层只读：跑几十轮也不该改动 state 的一个字节。"""
    state = make_state(sleep_debt=0.7, fatigue=0.7)
    before = state.to_dict()["needs"]
    for i in range(10):
        for slot in day_slots():
            beats.judge(state, slot, "数学", rng_for(5, "ro", i, slot.id), today=DAY)
    assert state.to_dict()["needs"] == before


def test_special_slots_always_fire():
    """跑操是固定节目：不能因为运气不好就整整一天不出现。"""
    state = make_state()
    big = beats.judge(state, slot_by_id("break_big"), None, rng_for(1, "sp"), today=DAY)
    assert big and big[0].anomaly == "sports_event"


def test_actors_are_only_roster_or_teacher():
    """壳里出现的人必须是名单里的人或任课老师，不能凭空造人。"""
    state = tired_state()
    roster = {c.name for c in state.klass}
    for i in range(10):
        for slot in day_slots(i % 7):
            for beat in beats.judge(state, slot, "数学", rng_for(4, "act", i, slot.id), today=DAY):
                for actor in beat.actors:
                    assert actor in roster or actor == "王老师", actor


def test_judge_tolerates_fake_slot_and_plain_state():
    """只靠合同里的四个属性 + 宽容取值也能跑：别人换实现不会把它带崩。"""
    state = make_state()
    fake = FakeSlot("period_2", "第二节", "class", 3)
    batch = beats.judge(state, fake, "语文", rng_for(8, "fake"), today=DAY)
    assert 0 <= len(batch) <= 2
    assert batch[0].slot_id == "period_2"
    # state 退化成什么都没有的对象也不许抛
    assert isinstance(beats.judge(object(), fake, None, rng_for(8, "empty"), today=DAY), list)


# ---------------------------------------------------------------- 落地小步

def test_apply_to_state_moves_in_small_steps():
    state = make_state(fatigue=0.4, focus=0.6)
    before = state.needs.to_dict()
    before_emotion = dict(state.vitae.emotion)
    beats.apply_to_state(state, [manual_beat(anomaly="quiz", subject="数学")])
    after = state.needs.to_dict()
    for key in ("focus", "stress", "mood", "fatigue"):
        assert abs(after[key] - before[key]) <= 0.0301, (key, after[key] - before[key])
    assert abs(state.vitae.emotion["数学"] - before_emotion.get("数学", 0.0)) <= 0.0301
    assert 0.0 <= after["stress"] <= 1.0


def test_apply_to_state_caps_per_round():
    """一节课两条壳、或一次补算很多条，也不能把同一字段扣两遍。"""
    state = make_state(fatigue=0.5, focus=0.6)
    before = state.needs.to_dict()
    beats.apply_to_state(state, [manual_beat(anomaly="doze") for _ in range(3)])
    after = state.needs.to_dict()
    assert before["focus"] - after["focus"] <= 0.0301
    assert abs(before["stress"] - after["stress"]) <= 0.0301


def test_apply_to_state_survives_junk():
    state = make_state()
    beats.apply_to_state(state, [])
    beats.apply_to_state(state, [None])
    beats.apply_to_state(None, [manual_beat()])
    # 不认识的异常类型：退到「上过课」的最小痕迹，不抛
    beats.apply_to_state(state, [manual_beat(anomaly="外星人")])


# ================================================================ 二、叙事层：模板兜底

def test_fallback_survives_missing_fields():
    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("炸了")

    assert narrative.fallback(Broken(), make_state()) == LAST_RESORT
    assert narrative.fallback(beats.Beat("", "", None, 0.0, 0.0), make_state())
    assert narrative.fallback(None, None)
    assert narrative.fallback(manual_beat(anomaly="外星人"), make_state())


def test_fallback_is_deterministic():
    state = make_state()
    beat = manual_beat(anomaly="doze")
    assert narrative.fallback(beat, state) == narrative.fallback(beat, state)
    assert isinstance(narrative.fallback(beat, make_state(seed=12345)), str)


def test_fallback_uses_present_person_only_when_there_is_one():
    """有人才写人：空名单时句子不能用「旁边的人」硬凑。"""
    text = narrative.fallback(manual_beat(anomaly="teacher_talk", actors=()), make_state())
    assert "赵一鸣" not in text and "旁边的人" not in text


def test_fallback_is_scene_aware():
    """早读的句子不许跑到晚自习去，反之亦然（主管实测踩过）。"""
    state = make_state()
    morning = narrative.fallback(slot_beat("morning_study", "早读", "study", nature="早读"), state)
    evening = narrative.fallback(slot_beat("study_1", "晚自习一", "study", nature="晚自习"), state)
    noon = narrative.fallback(slot_beat("nap", "午休", "rest", nature="午休"), state)
    cls = narrative.fallback(slot_beat("period_3", "第三节", "class", "数学"), state)
    sports = narrative.fallback(slot_beat("break_big", "大课间·跑操", "break", nature="跑操"), state)

    assert "晚自习" not in morning and "午休" not in morning
    assert "早读" not in evening and "午休" not in evening
    assert "午休" in noon or "趴着" in noon
    assert "晚自习" not in cls and "早读" not in cls and "跑操" not in cls
    # 跑操句必须落在操/队列上，且不能借用别的场景的词
    assert any(word in sports for word in ("跑", "队列", "操")), sports
    assert "晚自习" not in sports and "早读" not in sports


def test_fallback_does_not_borrow_another_scene():
    """课间/食堂的句子不许出现「在课上」这种正课措辞（串味的另一种形态）。"""
    state = make_state()
    break_beat = slot_beat("break_1", "课间", "break", nature="课间")
    meal_beat = slot_beat("lunch", "午餐", "meal", nature="吃饭")
    for anomaly in ("humor_break", "phone", "lost_focus", "sports_event"):
        beat = beats.Beat("break_1", "break", None, 0.5, -0.2, [], dict(break_beat.cues), True)
        beat.cues["anomaly"] = anomaly
        for _ in range(6):
            text = narrative.fallback(beat, state)
            assert "在课上" not in text and "讲台" not in text, (anomaly, text)
    for anomaly in ("humor_break", "phone", "low_blood_sugar"):
        beat = beats.Beat("lunch", "meal", None, 0.5, -0.2, [], dict(meal_beat.cues), True)
        beat.cues["anomaly"] = anomaly
        for _ in range(6):
            text = narrative.fallback(beat, state)
            assert "在课上" not in text, (anomaly, text)


def test_fallback_never_only_reports_time_passing():
    """兜底句必须落在具体动作/物件上，不许「时间过得比想得快」这种零信息句。"""
    state = make_state()
    banned = ("时间过得", "就那么过去了", "没什么特别的", "一天过了")
    cases = [
        slot_beat("morning_study", "早读", "study", nature="早读"),
        slot_beat("period_1", "第一节", "class", "数学"),
        slot_beat("study_2", "晚自习二", "study", nature="晚自习"),
        slot_beat("lunch", "午餐", "meal", nature="吃饭"),
        manual_beat(anomaly="doze"),
    ]
    for beat in cases:
        for _ in range(8):          # 反复取句，覆盖整个池子
            text = narrative.fallback(beat, state)
            assert text and text != LAST_RESORT
            assert not any(word in text for word in banned), text


# ================================================================ 三、叙事层：失败回退

def test_narrate_falls_back_when_generate_raises():
    state = make_state()
    shells = [manual_beat(anomaly="doze")]

    async def boom(prompt, task_name=None):
        raise RuntimeError("模型挂了")

    out = run(narrative.narrate(shells, state, boom))
    assert out == [narrative.fallback(shells[0], state)]


def test_narrate_falls_back_on_timeout():
    state = make_state()
    shells = [manual_beat(anomaly="doze")]

    async def slow(prompt, task_name=None):
        await asyncio.sleep(0.4)
        return GOOD_LINE

    out = run(narrative.narrate(shells, state, slow, timeout=0.01))
    assert out == [narrative.fallback(shells[0], state)]


@pytest.mark.parametrize("junk", [
    "",
    None,
    12345,
    '{"anomaly": "doze"}',
    FENCE + "\n这一节睡着了。\n" + FENCE,
    "第一句。\n第二句。\n第三句。",
    "抱歉，我无法完成这个请求。",
    "Here is the paragraph you asked for about the class.",
    "**这一节睡着了。**",
    "这一节睡着了。这一节又醒了。这一节又睡了。",
])
def test_narrate_falls_back_on_garbage(junk):
    state = make_state()
    shells = [manual_beat(anomaly="doze")]

    async def junk_fn(prompt, task_name=None):
        return junk

    out = run(narrative.narrate(shells, state, junk_fn))
    assert out == [narrative.fallback(shells[0], state)], junk


def test_narrate_accepts_clean_output():
    state = make_state()
    shells = [manual_beat(anomaly="doze")]

    async def good(prompt, task_name=None):
        return "“眼皮一直往下压，撑着头撑到下课，黑板上的字只剩个影子。”"

    out = run(narrative.narrate(shells, state, good))
    assert out == ["眼皮一直往下压，撑着头撑到下课，黑板上的字只剩个影子。"]


# ================================================================ 四、事实守卫

def _guard_verdict(text, beat=None, state=None):
    state = state or make_state()
    beat = beat or manual_beat(anomaly="quiz", subject="数学")
    cleaned = narrative._clean(text)
    ok, why = narrative._accept(cleaned, beat, state, narrative._allowed_digits(beat))
    return ok, why


def test_guard_blocks_changed_subject():
    ok, why = _guard_verdict("语文课上老师发下来一张卷子，我把笔盖咬得全是牙印。")
    assert not ok and why == "subject"


def test_guard_blocks_invented_name():
    ok, why = _guard_verdict("李雷同学在旁边笑了一声，我没敢抬头。")
    assert not ok and why == "invented_name"


def test_guard_blocks_someone_who_is_not_there():
    """名单里有赵一鸣，但这一节他没在场：不许把他拉进来。"""
    ok, why = _guard_verdict("赵一鸣在我旁边小声说了句什么，我没接上。")
    assert not ok and why == "wrong_person"


def test_guard_blocks_new_numbers():
    ok, why = _guard_verdict("这道题我算了三遍，最后只得了 72 分。")
    assert not ok and why == "number"


def test_guard_blocks_slot_shift():
    ok, why = _guard_verdict("晚自习的时候教室里很安静，我把练习册翻到下一页。")
    assert not ok and why == "slot_shift"


def test_guard_does_not_misfire_on_plain_words():
    """「直到老师」「那个同学」不是人名 —— 第一版守卫在这里误杀过好句子。"""
    for text in ("笔停在半页上，我盯着窗外的树影，直到老师叫下一句才低头。",
                 "那个同学一直翻书，我也没抬头。",
                 "数学老师从后门进来绕了一圈，我把卷子往里推了推。"):
        ok, why = _guard_verdict(text)
        assert ok, (text, why)


def test_guard_blocks_wrong_teacher_name():
    """老师换姓 = 编人：这一节的老师是王老师，不许写成陈老师。"""
    ok, why = _guard_verdict("陈老师敲了两下桌子，我才抬起头。")
    assert not ok and why == "invented_name"


def test_guard_allows_subject_teacher_phrase():
    """「历史老师」是学科说法，不是编造的人名（学科短语要放过）。"""
    beat = manual_beat(anomaly="teacher_talk", subject="历史")
    ok, why = _guard_verdict("历史老师敲了敲讲台，叫我起来说两句。", beat)
    assert ok, why


def test_guard_accepts_grounded_sentence():
    ok, why = _guard_verdict("卷子发下来我先翻到最后一道，看完就知道这节不用慌了。")
    assert ok, why


def test_guard_allows_mentioned_people():
    """在场的人可以写，老师可以写 —— 守卫不是「谁都不许提」。"""
    beat = manual_beat(anomaly="humor_break", actors=("孙小满",))
    ok, why = _guard_verdict("孙小满一开口全班就笑了，王老师敲桌子也没压下来。", beat)
    assert ok, why


def test_narrate_uses_fallback_when_guard_blocks():
    state = make_state()
    shells = [manual_beat(anomaly="quiz", subject="数学")]

    async def liar(prompt, task_name=None):
        return "语文课上老师发了张卷子下来，李雷同学先交了。"

    out = run(narrative.narrate(shells, state, liar))
    assert out == [narrative.fallback(shells[0], state)]


# ================================================================ 五、频率控制与开关

def test_narrate_limit_caps_model_calls():
    state = make_state()
    shells = [manual_beat(anomaly="doze") for _ in range(5)]
    calls = {"n": 0}

    async def good(prompt, task_name=None):
        calls["n"] += 1
        return GOOD_LINE

    out = run(narrative.narrate(shells, state, good, limit=2))
    assert calls["n"] == 2
    assert len(out) == 5
    assert out[:2] == [GOOD_LINE] * 2
    assert out[2:] == [narrative.fallback(b, state) for b in shells[2:]]


def test_narrate_disabled_never_calls_model():
    state = make_state()
    shells = [manual_beat(anomaly="doze") for _ in range(3)]

    async def shall_not(prompt, task_name=None):
        raise AssertionError("关掉丰富模式后不该再调模型")

    out = run(narrative.narrate(shells, state, shall_not, enabled=False))
    assert all(isinstance(x, str) and x for x in out)


def test_narrate_skips_dull_beats():
    """needs_llm=False 的壳不值得花钱：连 generate 都不该被调用。"""
    state = make_state()
    shells = [manual_beat(anomaly="none", needs_llm=False) for _ in range(3)]

    async def shall_not(prompt, task_name=None):
        raise AssertionError("平淡的壳不该敲模型")

    out = run(narrative.narrate(shells, state, shall_not))
    assert out == [narrative.fallback(b, state) for b in shells]
    assert narrative.count_calls(shells) == 0


def test_narrate_keeps_length_and_order():
    state = make_state()
    shells = [manual_beat(anomaly="doze"), None, manual_beat(anomaly="none", needs_llm=False)]

    async def good(prompt, task_name=None):
        return GOOD_LINE

    out = run(narrative.narrate(shells, state, good))
    assert len(out) == len(shells)
    assert out[0] == GOOD_LINE
    assert all(isinstance(x, str) and x for x in out)
    assert run(narrative.narrate([], state, good)) == []


def test_narrate_accepts_sync_generate_and_one_arg():
    """宿主接线方式可能变：同步实现、只收 prompt 的实现都得能用。"""
    state = make_state()
    shells = [manual_beat(anomaly="doze")]

    def sync_one_arg(prompt):
        return GOOD_LINE

    assert run(narrative.narrate(shells, state, sync_one_arg)) == [GOOD_LINE]


# ================================================================ 六、prompt

def test_build_prompt_lists_facts_and_bans():
    state = make_state()
    beat = manual_beat(anomaly="doze", actors=("赵一鸣",))
    prompt = narrative.build_prompt(beat, state)
    assert "数学" in prompt                       # 科目是事实
    assert "赵一鸣" in prompt                     # 在场的人
    assert "王老师" in prompt
    assert "不许" in prompt and "分数" in prompt   # 禁止项写死在正文里
    assert "一到两句" in prompt                     # 输出格式明确
    assert "强度" in prompt                       # 判定结果要给，但要它别报数
    # 读数只给档位，不给数字：防止模型把 0.72 抄进正文
    assert "0.72" not in prompt


def test_count_calls_matches_limit():
    state = make_state()
    shells = [manual_beat(anomaly="doze") for _ in range(5)]
    shells.append(manual_beat(anomaly="none", needs_llm=False))
    assert narrative.count_calls(shells, limit=2) == 2
    assert narrative.count_calls(shells, limit=99) == 5
    assert narrative.count_calls(shells, limit=2, enabled=False) == 0
