# -*- coding: utf-8 -*-
"""小衣柜：校服 / 常服 / 睡衣，分夏季与冬季。

边界与小书桌一致：
- 衣柜固定在她的收纳地：大学/中学住宿生放**宿舍衣柜**，中学走读生放**家里衣柜**。
  只有人回到收纳地且醒着（`at_spot=True` 且 `slot_kind != "sleep"`）才能翻衣柜换装、
  买新衣收进柜、拆你送的衣服包裹；人睡着后保持身上睡衣，不会睡着一秒换装。
- **身上穿着的衣服跟身走**：在教室/路上也能知道自己穿的是校服还是常服，
  `summary_text` 只按当前穿着陈述事实，不要求人必须在衣柜旁。
- 学段与季节口径（用户拍板）：
  - 初高中上课/自习/考试与教学日白天在校时穿校服（寒暑假/节假日不穿）；大学不强制校服，日常穿常服；
    放学/周末/假期回到宿舍或家里休息时换常服，晚上 21 点后回到收纳地换睡衣（入睡后保持睡衣）。
  - 季节分夏/冬：5–9 月夏装，11–3 月冬装；4 月和 10 月为换季过渡月（4 月目标季备夏装、
    10 月目标季备冬装，但身上正在穿的当季衣服不强切，避免换季月来回抖衣服）。
- 钱与心愿复用 `stuff.py` 的零花钱账本与预算硬闸：买衣服走 `quote_purchase` / `pay_for`，
  `danger` 只进 `stuff.wants` 与「只是想买没下单」趋势，绝不扣款；你答应给她买的衣服
  也走 `stuff` 的承诺账本，到期且她回到收纳地时收进衣柜并标 `source="user_gift"`。

本模块纯逻辑，不直接 await 任何 RPC。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

try:
    from ..core.stages import stage_of_state
    from . import stuff as stuff_mod
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core.stages import stage_of_state
    from sim import stuff as stuff_mod

__all__ = [
    "WARDROBE_KEY", "CATEGORIES", "CATEGORY_LABELS", "SEASON_LABELS",
    "CLOTHES", "CLOTH_BY_KEY", "STARTER_KEYS", "ClothItem",
    "season_for_date", "target_season_for_date", "is_transition_month",
    "wardrobe", "expected_category", "sync_outfit",
    "plan_buy", "commit_buy", "commit_gift", "summary_text",
]

WARDROBE_KEY = "wardrobe"
CATEGORIES = ("uniform", "casual", "sleepwear")
CATEGORY_LABELS = {"uniform": "校服", "casual": "常服", "sleepwear": "睡衣"}
SEASON_LABELS = {"summer": "夏季", "winter": "冬季"}

WARDROBE_CAP = 24           # 衣柜总件数上限，满了把最旧的非你送同类叠进箱底
RETIRED_KEEP = 10
CAT_SOFT_CAP = 5            # 单类别超过这个数不再主动买该类
BUY_MIN_GAP_DAYS = 5        # 自己买新衣至少隔 5 天
BUY_WEEKLY_CAP = 1          # 每周最多自己买 1 件衣服（送礼不占用）
SLEEP_HOUR = 21             # 在收纳地 21 点后换睡衣


@dataclass(frozen=True)
class ClothItem:
    key: str
    name: str
    short: str
    category: str      # uniform / casual / sleepwear
    season: str        # summer / winter
    keywords: Tuple[str, ...]
    price: float


CLOTHES: Tuple[ClothItem, ...] = (
    # 校服（夏季 3 款，冬季 3 款；初高中有换洗备用需求）
    ClothItem("uni_s_pants", "短袖校服配运动长裤", "短袖校服", "uniform", "summer",
              ("短袖校服", "夏校服", "夏季校服", "校服"), 58.0),
    ClothItem("uni_s_skirt", "短袖校服配校服裙", "校服裙套装", "uniform", "summer",
              ("校服裙", "夏季校服裙"), 58.0),
    ClothItem("uni_s_sport", "夏季速干运动校服套装", "速干校服", "uniform", "summer",
              ("速干校服", "运动校服"), 62.0),
    ClothItem("uni_w_jacket", "长袖校服外套配长裤", "长袖校服", "uniform", "winter",
              ("长袖校服", "冬校服", "冬季校服", "校服外套"), 68.0),
    ClothItem("uni_w_fleece", "加绒校服厚外套", "加绒校服外套", "uniform", "winter",
              ("加绒校服", "厚校服"), 78.0),
    ClothItem("uni_w_inner", "校服内胆保暖棉衣", "校服保暖内胆", "uniform", "winter",
              ("校服内胆", "保暖棉衣内胆"), 65.0),

    # 常服（夏冬各 5 款）
    ClothItem("cas_s_white_t", "白棉T恤配牛仔短裤", "白T牛仔短裤", "casual", "summer",
              ("白T恤", "牛仔短裤", "短袖T恤"), 49.0),
    ClothItem("cas_s_stripe", "条纹宽松短袖配休闲长裤", "条纹短袖长裤", "casual", "summer",
              ("条纹短袖", "条纹T恤"), 59.0),
    ClothItem("cas_s_dress", "浅色系带连衣裙", "夏季连衣裙", "casual", "summer",
              ("连衣裙", "碎花裙", "夏裙"), 79.0),
    ClothItem("cas_s_shirt", "宽松短袖衬衫配直筒裤", "短袖衬衫套装", "casual", "summer",
              ("短袖衬衫", "宽松衬衫"), 69.0),
    ClothItem("cas_s_vest", "针织小背心配直筒长裤", "小背心直筒裤", "casual", "summer",
              ("针织背心", "小背心"), 55.0),

    ClothItem("cas_w_hoodie", "加绒卫衣配加绒长裤", "加绒卫衣裤", "casual", "winter",
              ("加绒卫衣", "卫衣"), 79.0),
    ClothItem("cas_w_knit", "软糯毛衣配直筒裤", "软糯毛衣套装", "casual", "winter",
              ("毛衣", "针织衫"), 85.0),
    ClothItem("cas_w_puffer", "短款羽绒服配保暖裤", "短款羽绒服", "casual", "winter",
              ("羽绒服",), 139.0),
    ClothItem("cas_w_cardigan", "针织开衫配半身裙", "针织开衫半裙", "casual", "winter",
              ("针织开衫", "开衫"), 92.0),
    ClothItem("cas_w_coat", "呢子大衣配围巾套装", "呢子大衣", "casual", "winter",
              ("呢子大衣", "大衣"), 128.0),

    # 睡衣（夏季 3 款，冬季 4 款）
    ClothItem("sl_s_cotton", "纯棉短袖薄睡衣套装", "纯棉短袖睡衣", "sleepwear", "summer",
              ("薄睡衣", "短袖睡衣", "睡衣"), 36.0),
    ClothItem("sl_s_ice", "冰丝宽松家居睡衣", "冰丝睡衣", "sleepwear", "summer",
              ("冰丝睡衣", "冰丝家居服"), 45.0),
    ClothItem("sl_s_shorts", "短袖短裤居家睡衣", "短袖短裤睡衣", "sleepwear", "summer",
              ("短裤睡衣", "居家睡衣"), 32.0),

    ClothItem("sl_w_coral", "珊瑚绒加厚睡衣套装", "珊瑚绒睡衣", "sleepwear", "winter",
              ("珊瑚绒睡衣", "厚睡衣", "睡衣"), 52.0),
    ClothItem("sl_w_flannel", "法兰绒长袖厚睡衣", "法兰绒睡衣", "sleepwear", "winter",
              ("法兰绒睡衣",), 58.0),
    ClothItem("sl_w_quilt", "夹棉保暖家居睡衣", "夹棉睡衣", "sleepwear", "winter",
              ("夹棉睡衣", "厚家居服"), 65.0),
    ClothItem("sl_w_long", "纯棉长袖保暖睡衣套装", "长袖棉睡衣", "sleepwear", "winter",
              ("长袖睡衣",), 48.0),
)

CLOTH_BY_KEY: Dict[str, ClothItem] = {c.key: c for c in CLOTHES}

# 初始衣柜：夏冬三季类各 1 件，共 6 件（校服初始只有 1 套/季，容易自然生出「换洗备用」需求）
STARTER_KEYS: Tuple[str, ...] = (
    "uni_s_pants", "uni_w_jacket",
    "cas_s_white_t", "cas_w_hoodie",
    "sl_s_cotton", "sl_w_coral",
)


# ---------------------------------------------------------------- 季节与学段

def season_for_date(d: date) -> str:
    """当季身上该穿的季节：5–9 月 summer；11–3 月 winter；4 月延续冬装、10 月延续夏装（过渡月不强切）。"""
    return "summer" if 5 <= int(d.month) <= 10 else "winter"


def target_season_for_date(d: date) -> str:
    """换季备衣的目标季节：4 月备夏装，5–9 月夏装，10 月备冬装，11–3 月冬装。"""
    return "summer" if 4 <= int(d.month) <= 9 else "winter"


def is_transition_month(d: date) -> bool:
    """4 月和 10 月为换季过渡月：身上继续穿上一季衣服，只按目标季补新衣挂进衣柜。"""
    return int(d.month) in (4, 10)


def _stage(state: Any) -> str:
    try:
        return str(stage_of_state(state) or "")
    except Exception:  # noqa: BLE001
        return str(getattr(getattr(state, "career", None), "stage", "") or "")


def _place_kind(state: Any, place_label: str = "") -> str:
    if place_label:
        return "宿舍" if str(place_label) == "宿舍" else "家"
    try:
        return "宿舍" if stuff_mod.desk_place_kind(state) == "dorm" else "家"
    except Exception:  # noqa: BLE001
        return "宿舍" if _stage(state) == "college" else "家"


def _cabinet_name(state: Any, place_label: str = "") -> str:
    return "宿舍衣柜" if _place_kind(state, place_label) == "宿舍" else "家里衣柜"


# ---------------------------------------------------------------- 衣柜账本

def wardrobe(state: Any, create: bool = False, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    evo = getattr(state, "evolution", None)
    if not isinstance(evo, dict):
        return None
    box = evo.get(WARDROBE_KEY)
    if not isinstance(box, dict):
        if not create:
            return None
        day_iso = (now or datetime.now()).date().isoformat()
        box = {
            "version": 1,
            "items": [],
            "retired": [],
            "wearing": None,
            "last_buy_day": "",
            "buy_week": "",
            "buy_week_count": 0,
        }
        for key in STARTER_KEYS:
            spec = CLOTH_BY_KEY[key]
            box["items"].append(_item_row(spec, day_iso, source="self", source_label="本来就有"))
        evo[WARDROBE_KEY] = box
    if not isinstance(box.get("items"), list):
        box["items"] = []
    if not isinstance(box.get("retired"), list):
        box["retired"] = []
    return box


def _item_row(spec: ClothItem, day_iso: str, *, source: str, source_label: str) -> Dict[str, Any]:
    return {
        "key": spec.key,
        "name": spec.name,
        "short": spec.short,
        "category": spec.category,
        "season": spec.season,
        "price": float(spec.price),
        "day": str(day_iso),
        "source": str(source),
        "source_label": str(source_label),
    }


def _put_in_wardrobe(state: Any, spec: ClothItem, now: datetime, *,
                     source: str, source_label: str,
                     allow_extra: bool = False) -> Dict[str, Any]:
    """把一件衣服挂进衣柜；同款已有默认不重复挂（你送的优先替换同款普通版），礼物可额外收一件。"""
    box = wardrobe(state, create=True, now=now)
    assert box is not None
    items: List[Dict[str, Any]] = box["items"]
    replaced = False
    for i, row in enumerate(list(items)):
        if str(row.get("key")) != spec.key:
            continue
        if source == "user_gift" and str(row.get("source") or "self") != "user_gift":
            items[i] = _item_row(spec, now.date().isoformat(), source=source, source_label=source_label)
            replaced = True
            break
        if not allow_extra:
            return {"stored": False, "duplicated": True, "evicted_short": ""}

    evicted_short = ""
    same_cat = [r for r in items if str(r.get("category")) == spec.category]
    if len(same_cat) >= CAT_SOFT_CAP or len(items) >= WARDROBE_CAP:
        # 优先腾同类别里最旧的非用户礼物，其次全柜最旧的非用户礼物
        pool = [r for r in same_cat if str(r.get("source")) != "user_gift"] or [
            r for r in items if str(r.get("source")) != "user_gift"]
        if pool:
            victim = pool[0]
            items.remove(victim)
            box["retired"].append({
                "name": str(victim.get("name") or ""),
                "short": str(victim.get("short") or ""),
                "reason": "衣柜满了，把穿旧的旧款叠好收进箱底",
            })
            box["retired"] = box["retired"][-RETIRED_KEEP:]
            evicted_short = str(victim.get("short") or "")
            w = box.get("wearing")
            if isinstance(w, dict) and str(w.get("key")) == str(victim.get("key")):
                box["wearing"] = None

    items.append(_item_row(spec, now.date().isoformat(), source=source, source_label=source_label))
    stuff_mod._drop_want(stuff_mod.ledger(state, create=True), spec.key)
    return {"stored": True, "duplicated": False, "evicted_short": evicted_short, "replaced": replaced}


# ---------------------------------------------------------------- 场景换装

def _is_teaching_day(state: Any, day: date) -> bool:
    """今天是否教学日（排除寒暑假/节假日/学期外，含困难档周六补课）；判不出退回非周末。"""
    try:
        from ..core import clock
        from . import campus_runtime
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        try:
            from core import clock
            from sim import campus_runtime
        except ImportError:
            return day.weekday() < 5
    try:
        return campus_runtime.plan_kind_for(state, day) == clock.PLAN_TEACHING
    except Exception:  # noqa: BLE001 - 日历异常时按普通周一到周五保守判断
        return day.weekday() < 5


def expected_category(state: Any, now: datetime, *, slot_kind: str,
                      at_spot: bool) -> str:
    """按当前时段与所处位置算「现在该穿哪类」：uniform / casual / sleepwear。

    - 睡着（sleep）：睡衣；
    - 已回到收纳地（宿舍/家）且晚上 21 点后：睡前换睡衣；
    - 上课/自习/考试（class/study/exam）：初高中校服，大学常服；
    - 初高中教学日 16 点前（早晨在收纳地准备上学、白天在校外通勤/食堂）：校服；
      寒暑假、节假日、学期外的工作日在家不按上学日穿校服；
    - 其余（放学回收纳地、周末、假期空闲）：常服。
    """
    kind = str(slot_kind or "")
    if kind == "sleep":
        return "sleepwear"
    stage = _stage(state)
    if at_spot and (now.hour >= SLEEP_HOUR or now.hour < 5):
        return "sleepwear"
    if kind in ("class", "study", "exam"):
        return "casual" if stage == "college" else "uniform"
    if stage in ("junior", "senior") and _is_teaching_day(state, now.date()):
        if not at_spot or now.hour < 16:
            return "uniform"
    return "casual"


def _pick_for_wear(box: Dict[str, Any], category: str, season: str,
                   current_key: str, now: datetime) -> Optional[Dict[str, Any]]:
    items = [r for r in box["items"] if str(r.get("category")) == category]
    if not items:
        return None
    # 换季过渡月身上若已是目标类别且季节在 4/10 月可保留；这里由调用方先判是否换季
    pool = [r for r in items if str(r.get("season")) == season] or items
    others = [r for r in pool if str(r.get("key")) != str(current_key or "")]
    use = others if others else pool
    # 确定性按天轮换：同一天同类不每拍乱跳，隔天换一套穿
    idx = (now.toordinal() + len(box["items"])) % len(use)
    return use[idx]


def sync_outfit(state: Any, now: datetime, *, slot_kind: str,
                at_spot: bool, place_label: str = "家") -> Dict[str, Any]:
    """在收纳地且醒着时把穿着对齐到场景与季节；只更新穿着状态，不刷主动分享。

    例外：刚建账或 `wearing` 为空时，即使人不在收纳地也先按当前时段补一套「身上本来穿着的衣服」；
    一旦身上已有衣服，人不在收纳地绝不换装。
    返回 {'changed': bool, ...}。
    """
    box = wardrobe(state, create=True, now=now)
    if box is None or slot_kind == "sleep":
        return {"changed": False}

    target_cat = expected_category(state, now, slot_kind=slot_kind, at_spot=at_spot)
    wear_season = season_for_date(now.date())
    wearing = box.get("wearing") if isinstance(box.get("wearing"), dict) else {}
    cur_cat = str(wearing.get("category") or "")
    cur_season = str(wearing.get("season") or "")

    if not at_spot and str(wearing.get("key") or ""):
        return {"changed": False}

    if cur_cat == target_cat and cur_season == wear_season:
        return {"changed": False}

    chosen = _pick_for_wear(box, target_cat, wear_season, str(wearing.get("key") or ""), now)
    if not chosen:
        return {"changed": False}
    if (str(chosen.get("key")) == str(wearing.get("key") or "")
            and cur_cat == target_cat and cur_season == wear_season):
        return {"changed": False}

    box["wearing"] = {
        "key": chosen["key"],
        "name": chosen["name"],
        "short": chosen["short"],
        "category": chosen["category"],
        "season": chosen["season"],
        "source": chosen.get("source", "self"),
        "source_label": chosen.get("source_label", "自己买的"),
        "at": now.replace(microsecond=0).isoformat(),
    }
    return {"changed": True, "wearing": dict(box["wearing"])}


# ---------------------------------------------------------------- 自己买新衣

def _promised_cloth_keys(state: Any) -> set:
    sbox = stuff_mod.ledger(state, create=False)
    out = set()
    for p in (sbox.get("promises") if sbox else []) or []:
        if not p.get("done") and str(p.get("kind")) == "clothes":
            out.add(str(p.get("key") or ""))
    return out


def plan_buy(state: Any, now: datetime, rng: Any, *,
             min_gap_days: int = BUY_MIN_GAP_DAYS,
             weekly_cap: int = BUY_WEEKLY_CAP) -> Optional[ClothItem]:
    """挑一件当季可买的新衣服（纯计划不改账）：换季补货 > 校服换洗备用 > 换季添新/零花钱宽裕尝鲜。"""
    box = wardrobe(state, create=False)
    if box is None:
        return None
    sbox = stuff_mod.ledger(state, create=False)
    if sbox is None or not sbox.get("split_done"):
        return None

    today = now.date()
    last_buy = str(box.get("last_buy_day") or "")
    if last_buy:
        try:
            if (today - date.fromisoformat(last_buy)).days < int(min_gap_days):
                return None
        except ValueError:
            pass
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    if str(box.get("buy_week") or "") == week_start and int(box.get("buy_week_count") or 0) >= int(weekly_cap):
        return None

    owned_keys = {str(r.get("key")) for r in box["items"]}
    skip_keys = owned_keys | _promised_cloth_keys(state)
    season = target_season_for_date(today)
    stage = _stage(state)

    def _cat_count(cat: str, s: str) -> int:
        return sum(1 for r in box["items"]
                   if str(r.get("category")) == cat and str(r.get("season")) == s)

    def _pool(cat: str) -> List[ClothItem]:
        return [c for c in CLOTHES if c.category == cat and c.season == season and c.key not in skip_keys]

    # 1) 当季某刚需类别空了：最优先补（大学不算校服刚需）
    urgent_cats = ["sleepwear", "casual"] + (["uniform"] if stage in ("junior", "senior") else [])
    for cat in urgent_cats:
        if _cat_count(cat, season) == 0 and _pool(cat):
            return _pick_random(_pool(cat), rng)

    # 2) 初高中当季校服只有 1 套：怕洗了不干，优先添换洗备用（买过的季节款池空了就不强求）
    if stage in ("junior", "senior") and _cat_count("uniform", season) < 2 and _pool("uniform"):
        if float(getattr(rng, "random", lambda: 0.5)()) < 0.45:
            return _pick_random(_pool("uniform"), rng)

    # 3) 换季过渡月添新衣（4 月备夏装、10 月备冬装），概率温和
    pocket = stuff_mod.pocket_of(state)
    if is_transition_month(today) and _pool("casual") and _cat_count("casual", season) < CAT_SOFT_CAP:
        if float(getattr(rng, "random", lambda: 0.5)()) < 0.4:
            return _pick_random(_pool("casual"), rng)

    # 4) 零花钱宽裕时偶尔添一件当季睡衣或常服新款
    if pocket >= 150.0 and _pool("sleepwear") and _cat_count("sleepwear", season) < 3:
        if float(getattr(rng, "random", lambda: 0.5)()) < 0.2:
            return _pick_random(_pool("sleepwear"), rng)
    if pocket >= 140.0 and _pool("casual") and _cat_count("casual", season) < CAT_SOFT_CAP:
        return _pick_random(_pool("casual"), rng)
    return None


def _pick_random(pool: List[ClothItem], rng: Any) -> ClothItem:
    if hasattr(rng, "choice"):
        return rng.choice(pool)
    return pool[int(rng.randrange(len(pool)))]  # pragma: no cover


def commit_buy(state: Any, item: ClothItem, now: datetime, *,
               quote: Dict[str, Any], used_meal_note: bool = False,
               place_label: str = "家") -> bool:
    """扣款已在 pay_for 做完；这里挂进衣柜、记冷却、写事件与分享事实。"""
    res = _put_in_wardrobe(state, item, now, source="self", source_label="自己买的")
    if not res.get("stored"):
        # 未入柜（如同款兜底拦截）返回 False，由调用方退回已扣款项，绝不吞钱
        return False
    box = wardrobe(state, create=False, now=now)
    assert box is not None
    today_iso = now.date().isoformat()
    box["last_buy_day"] = today_iso
    week_start = (now.date() - timedelta(days=now.date().weekday())).isoformat()
    if str(box.get("buy_week") or "") != week_start:
        box["buy_week"] = week_start
        box["buy_week_count"] = 0
    box["buy_week_count"] = int(box.get("buy_week_count") or 0) + 1

    cab = _cabinet_name(state, place_label)
    in_spot = "在宿舍" if cab == "宿舍衣柜" else "在家"
    src_fact = "动了一点饭钱才买下，接下来得省着点花" if used_meal_note else "花零花钱买的"
    fact = "刚%s拆了快递，把新买的%s挂进了%s（%s）" % (in_spot, item.short, cab, src_fact)
    if res.get("evicted_short"):
        fact = "刚在%s衣柜里添了%s，把穿旧的%s收进了箱底" % (place_label, item.short, res["evicted_short"])
        if used_meal_note:
            fact += "，这次动了一点饭钱"
    ev_txt = "%s买了新衣服%s，挂进了%s" % (in_spot, item.short, cab)
    if used_meal_note:
        ev_txt += "（动用了一点饭钱）"
    if res.get("evicted_short"):
        ev_txt += "，旧的%s收进箱底" % res["evicted_short"]

    needs = state.needs
    needs.mood = max(0.0, min(1.0, float(getattr(needs, "mood", 0.5)) + 0.05))
    sbox = stuff_mod.ledger(state, create=True)
    tid = "done_cl_" + stuff_mod._next_id(sbox)
    stuff_mod._queue_talk(
        state, now, tid, fact[:90],
        "给自己买了件新衣服（%s），想随口跟你说说" % CATEGORY_LABELS.get(item.category, "衣服"),
        0.74)
    stuff_mod._push_event(state, now, ev_txt, 0.4, 1.2,
                          {"clothes_key": item.key, "category": item.category})
    return True


def commit_gift(state: Any, spec: ClothItem, now: datetime, *,
                place_label: str = "家") -> Tuple[bool, str, str]:
    """把「你答应给她买的」衣服挂进衣柜：不扣她的钱，同款也不丢件，返回 (ok, fact, ev_txt)。"""
    res = _put_in_wardrobe(state, spec, now, source="user_gift",
                           source_label="你答应给我买的", allow_extra=True)
    cab = _cabinet_name(state, place_label)
    in_spot = "在宿舍" if cab == "宿舍衣柜" else "在家"
    if res.get("replaced"):
        fact = "收到了你答应给我买的%s，挂进%s了，正好能换上你送的这件" % (spec.short, cab)
    else:
        # allow_extra=True 下礼物必定入柜（replaced 或直接挂入，满柜全是礼物时也硬收下不丢件）
        fact = "收到了你答应给我买的%s，已经挂进%s里了" % (spec.short, cab)
    ev_txt = "%s把你给她买的%s收进了%s" % (in_spot, spec.short, cab)
    if res.get("evicted_short"):
        ev_txt += "，腾出了旧的%s" % res["evicted_short"]
    return True, fact, ev_txt


# ---------------------------------------------------------------- 对话注入摘要

def summary_text(state: Any, now: datetime, *, slot_kind: str = "") -> str:
    """身上穿着的短标签（供趋势拼成「穿着：…」）；跟人走，不要求在衣柜旁。未初始化返回空串。"""
    box = wardrobe(state, create=False)
    if box is None:
        return ""
    w = box.get("wearing") if isinstance(box.get("wearing"), dict) else {}
    short = str(w.get("short") or "").strip()
    if not short:
        return ""
    label = CATEGORY_LABELS.get(str(w.get("category") or ""), "衣服")
    season_label = SEASON_LABELS.get(str(w.get("season") or ""), "")
    if str(w.get("source") or "") == "user_gift":
        return "你送的%s（%s）" % (short, label)
    return "%s（%s%s）" % (short, season_label, label)
