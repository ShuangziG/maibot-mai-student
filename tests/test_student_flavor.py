# -*- coding: utf-8 -*-
"""学生非兴趣自由活动的原创生活句库：接口、覆盖与去模板化回归。"""

from __future__ import annotations

import inspect
import random
import re
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.intent import ACTIVITIES, Ctx, SCHOOL_WORDS, validate_activity
from sim import student_flavor as flavor

STAGES = ("junior", "senior", "college")
PLACES = ("家", "宿舍", "校园", "校外")
IDLE_ACTIVITIES = tuple(a for a in ACTIVITIES if a.tag != "hobby")


def _pick(stage, activity, period, place, seed=7, used=None):
    """始终通过冻结的公开接口取句，除了库存检查不依赖私有数据。"""
    tags = activity.pool_tags if hasattr(activity, "pool_tags") else activity
    recent = set() if used is None else used
    return flavor.pick_idle_line(stage, tags, period, place, random.Random(seed), recent)


def _all_lines():
    for stage_name, families in flavor._POOLS.items():
        for family_name, rows in families.items():
            for line in rows:
                yield stage_name, family_name, line


# ---------------------------------------------------------------- 接口与库存

def test_public_interface_is_frozen():
    parameters = list(inspect.signature(flavor.pick_idle_line).parameters)
    assert parameters == ["stage", "tags", "period", "place", "r", "used"]
    assert "pick_idle_line" in flavor.__all__
    assert flavor.ACTIVITY_PERIODS["snack"] == ("noon", "afternoon", "evening", "late")
    assert flavor.ACTIVITY_PERIODS["outdoors"][-1] == "evening"


def test_inventory_is_large_original_and_structurally_valid():
    pools = flavor._POOLS
    assert set(pools) == set(STAGES)
    allowed_periods = {k: set(v) for k, v in flavor.ACTIVITY_PERIODS.items()}
    total = 0
    texts = []
    for stage_name in STAGES:
        families = pools[stage_name]
        assert set(families) == set(allowed_periods)
        for family_name, rows in families.items():
            # 需求是三学段×每类主要活动至少 4～8 条；每种实际都有十几到二十余条。
            assert len(rows) >= 12, (stage_name, family_name, len(rows))
            for line in rows:
                assert line.periods and line.places
                assert set(line.periods) <= allowed_periods[family_name]
                assert set(line.places) <= set(PLACES)
                total += 1
                texts.append(line.text)
    assert total >= 400
    assert len(set(texts)) == len(texts), "学段或活动之间不重复搬运旧句"


# ---------------------------------------------------------------- 文风底线

_AI_CLICHES = (
    "今天真是", "充实的一天", "青春就是", "这就是成长", "这就是生活",
    "这就是青春", "成长的意义", "人生的意义", "很有意义", "今天过得真有",
    "让我懂得", "让我明白", "我明白了", "学会了珍惜", "收获满满", "元气满满",
    "未来可期", "不禁感叹", "不禁感慨", "感慨万千", "心满意足", "内心充满",
    "原来这就是", "仿佛在告诉我", "好像在诉说着", "值得铭记", "难忘的一天",
    "总结一下", "总而言之", "由此可见", "作为一个", "AI", "人工智能",
    "语言模型", "虚拟助手",
)
_OLD_CANNED = ("练听歌", "甜到心里", "兴趣小组", "卧谈会", "腹肌撕裂者", "马甲线",
               "我要小蛮腰", "每天做三遍")
_BAD_PUNCT = re.compile(r"[!！?？:：;；—–－…~～“”‘’()（）【】\[\]〈〉《》]")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")
_KAOMOJI = ("T_T", "TAT", "^_^", "OwO", "QAQ", "orz", ">_<", "-_-", "= =",
            ":-)", ":)", ":(", ":D", "XD", "> <")


def test_every_original_line_is_one_plain_human_scene():
    for stage_name, family_name, line in _all_lines():
        text = line.text
        where = (stage_name, family_name, text)
        assert isinstance(text, str) and text == text.strip(), where
        assert "\n" not in text and text.endswith("。"), where
        assert text.count("。") == 1, where
        assert 18 <= len(text) <= 72, where
        assert not _BAD_PUNCT.search(text), where
        assert not _EMOJI.search(text), where
        assert not any(marker in text for marker in _KAOMOJI), where


def test_no_ai_summary_slogan_or_old_pool_phrase():
    for stage_name, family_name, line in _all_lines():
        folded = line.text.casefold()
        for phrase in _AI_CLICHES + _OLD_CANNED:
            assert phrase.casefold() not in folded, (stage_name, family_name, phrase, line.text)


def test_no_louder_than_life_positive_slogans():
    # 个别字词不是禁词；这里只抓口号式整句，避免把「应该没什么分量」这类自语误杀。
    slogan = re.compile("努力就会|坚持就是胜利|越努力越幸运|加油吧|向前冲|为梦想拼搏|只要肯吃苦")
    for stage_name, family_name, line in _all_lines():
        assert not slogan.search(line.text), (stage_name, family_name, line.text)


# ---------------------------------------------------------------- 硬校验与三学段区分

def test_all_stages_activities_periods_and_places_have_a_valid_line():
    problems = []
    for stage_name in STAGES:
        for activity in IDLE_ACTIVITIES:
            for period in activity.periods:
                for place in PLACES:
                    text = _pick(stage_name, activity, period, place)
                    if not isinstance(text, str) or not text:
                        problems.append((stage_name, activity.tag, period, place, "空返回"))
                        continue
                    ctx = Ctx(minutes=activity.min_minutes, period=period, place=place,
                              home=(place == "家"), stage=stage_name)
                    why = validate_activity(activity.tag, text, ctx)
                    if why:
                        problems.append((stage_name, activity.tag, period, place, why, text))
    assert not problems, problems[:8]


def test_home_scoped_lines_never_leak_school_scene_words():
    for stage_name, family_name, line in _all_lines():
        if "家" in line.places:
            for word in SCHOOL_WORDS:
                assert word not in line.text, (stage_name, family_name, word, line.text)


def test_specific_nouns_are_not_thrown_into_wrong_places():
    for stage_name, family_name, line in _all_lines():
        if any(word in line.text for word in ("室友", "寝室")):
            assert line.places == ("宿舍",), (stage_name, family_name, line.text)
        if any(word in line.text for word in ("老板", "摊主", "店员")):
            assert "家" not in line.places and "宿舍" not in line.places, (
                stage_name, family_name, line.text)


def test_same_seed_replays_across_stages_and_styles_differ():
    samples = {}
    for stage_name in STAGES:
        outputs = []
        for activity in IDLE_ACTIVITIES:
            period = activity.periods[-1]
            first = _pick(stage_name, activity, period, "宿舍", seed=31415)
            second = _pick(stage_name, activity, period, "宿舍", seed=31415)
            assert first == second and first
            outputs.append(first)
        samples[stage_name] = outputs
    assert len(set(tuple(v) for v in samples.values())) == len(STAGES)
    assert set(samples["junior"]).isdisjoint(samples["senior"])
    assert set(samples["junior"]).isdisjoint(samples["college"])
    assert set(samples["senior"]).isdisjoint(samples["college"])


def test_same_seed_does_not_collapse_the_pool_to_one_line():
    for stage_name in STAGES:
        for activity in IDLE_ACTIVITIES:
            results = {_pick(stage_name, activity, "noon", "家", seed=seed) for seed in range(96)}
            assert len(results) >= 2, (stage_name, activity.tag)


def test_each_stage_keeps_its_own_age_specific_details():
    by_stage = {stage_name: "\n".join(line.text for s, _, line in _all_lines() if s == stage_name)
                for stage_name in STAGES}
    university_only = ("高数", "专业课", "辅导员", "早八", "社团招新", "论文",
                       "室友", "寝室", "图书馆")
    for stage_name in ("junior", "senior"):
        for word in university_only:
            assert word not in by_stage[stage_name], (stage_name, word)
    college_markers = ("室友", "寝室", "社团", "图书馆", "早八", "教学楼", "食堂",
                       "熄灯", "PPT", "论文")
    assert sum(marker in by_stage["college"] for marker in college_markers) >= 8
    # 大学有自主安排也有正常约束，不靠校规口号堆砌；初中保留具体学习生活物件。
    assert "断电" in by_stage["college"] or "熄灯" in by_stage["college"]
    for word in ("校服", "橡皮", "生字", "口算"):
        assert word in by_stage["junior"], word
    for word in ("题单", "错题", "自习", "文言文"):
        assert word in by_stage["senior"], word


# ---------------------------------------------------------------- 去重与纯函数行为

def test_recent_lines_are_avoided_until_allowed_pool_is_exhausted():
    for stage_name in STAGES:
        rng = random.Random(20261218)
        used = set()
        seen = set()
        for _ in range(128):
            activity = next(a for a in IDLE_ACTIVITIES if a.tag == "rest")
            before = set(used)
            text = flavor.pick_idle_line(stage_name, activity.pool_tags, "noon", "家", rng, used)
            assert used == before, "选句函数不替调用方记账"
            assert text
            if text in seen:
                break
            seen.add(text)
            used.add(text)
        assert len(seen) >= 8, (stage_name, len(seen))
        # 首回重复代表池中候选均已用过；此后允许复用，但不能断供或逃到别的活动。
        for _ in range(3):
            again = flavor.pick_idle_line(stage_name, activity.pool_tags, "noon", "家", rng, used)
            assert again in seen
            assert used == before


def test_whitespace_around_a_recent_line_is_still_recent():
    for stage_name, activity in zip(STAGES, IDLE_ACTIVITIES):
        rng = random.Random(88)
        first = flavor.pick_idle_line(stage_name, activity.pool_tags, "noon", "家", rng, set())
        recent = {"  " + first + "\n"}
        before = set(recent)
        second = flavor.pick_idle_line(stage_name, activity.pool_tags, "noon", "家", rng, recent)
        assert second and second != first
        assert recent == before


@pytest.mark.parametrize("tags,family", [
    (("phone", "late", "quiet"), "scroll"),
    (("quiet", "late", "phone"), "scroll"),
    (("tired", "low", "quiet", "noon", "late"), "rest"),
    (("hungry", "tired", "late"), "snack"),
    (("chat", "low", "good"), "social"),
    (("home", "tired"), "chores"),
    (("outdoors", "tired", "good"), "outdoors"),
    (("study", "tired", "low"), "study"),
])
def test_overlapping_tags_resolve_to_the_chosen_activity_and_ignore_order(tags, family):
    activity = next(a for a in IDLE_ACTIVITIES if a.tag == family)
    for stage_name in STAGES:
        got = flavor.pick_idle_line(stage_name, tags, "noon", "校园", random.Random(42), set())
        want = _pick(stage_name, activity, "noon", "校园", seed=42)
        assert got == want
        reversed_tags = list(reversed(tags))
        assert flavor.pick_idle_line(stage_name, reversed_tags, "noon", "校园",
                                     random.Random(42), set()) == want


@pytest.mark.parametrize("alias,canonical", [
    ("家里", "家"), ("宿舍楼", "宿舍"), ("学校", "校园"), ("校园及周边", "校园"),
    ("大学校园及周边", "校园"), ("校外的小巷", "校外"),
])
def test_place_aliases_resolve_like_their_canonical_place(alias, canonical):
    for stage_name, activity in zip(STAGES, IDLE_ACTIVITIES):
        a = flavor.pick_idle_line(stage_name, activity.pool_tags, "noon", alias,
                                  random.Random(19), set())
        b = _pick(stage_name, activity, "noon", canonical, seed=19)
        assert a == b and a


@pytest.mark.parametrize("stage_name,tags,period,place", [
    ("primary", ("tired",), "noon", "家"),
    ("", ("tired",), "noon", "家"),
    ("college", ("hobby",), "noon", "校园"),
    ("junior", (), "noon", "家"),
    ("senior", ("unrelated",), "noon", "家"),
    ("junior", ("hungry",), "morning", "家"),
    ("senior", ("chat",), "morning", "家"),
    ("college", ("home",), "late", "宿舍"),
    ("college", ("outdoors",), "late", "校外"),
    ("college", ("rest",), "midnight", "家"),
    ("college", ("rest",), "noon", ""),
    ("college", ("rest",), "noon", "火星"),
])
def test_unmatched_or_invalid_request_returns_empty_string_without_drawing(stage_name, tags, period, place):
    rng = random.Random(99)
    state_before = rng.getstate()
    assert flavor.pick_idle_line(stage_name, tags, period, place, rng, set()) == ""
    assert rng.getstate() == state_before


def test_empty_recent_collection_behaves_like_none():
    a = flavor.pick_idle_line("college", ("chat",), "evening", "宿舍", random.Random(3), set())
    b = _pick("college", "social", "evening", "宿舍", seed=3)
    assert a == b and a
