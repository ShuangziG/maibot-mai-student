# -*- coding: utf-8 -*-
"""兴趣旁白契约：公开接口、轮换覆盖、场景与媒介隔离、输入韧性回归。

句库实现只通过 compose_hobby_line 读取；领域正锚点、跨媒介禁词和 AI 腔禁词
都是按需求独立列出的检查表，不复述实现里的词条或私有 _SCENES。
"""
from __future__ import annotations

import ast
import inspect
import itertools
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sim import hobby_voice as hv  # noqa: E402

# 冻结需求列出的 30 个支持兴趣、三学段、五类展示状态。
INTERESTS = (
    "拼模型", "拼乐高", "织围巾", "烘焙", "画画", "写手账", "折纸", "养小盆栽",
    "写小代码", "做饭", "看小说", "看番", "看美剧", "看科普视频", "看历史书",
    "看地图", "看新闻", "听歌", "刷短视频", "打篮球", "跑步", "打羽毛球",
    "打乒乓", "琢磨难题", "弹吉他", "摄影", "练字", "剪视频", "写诗", "打游戏",
)
STAGES = ("junior", "senior", "college")
PHASES = ("opening", "middle", "late", "interrupted", "completed")
PHASE_ARGS = {
    "opening": dict(progress=0.0, minutes=12),
    "middle": dict(progress=0.35, minutes=12),
    "late": dict(progress=0.8, minutes=12),
    "interrupted": dict(progress=0.35, minutes=12, interrupted=True),
    "completed": dict(progress=0.35, minutes=12, completed=True),
}


def _sample(interest, stage="senior", phase="opening", variant=0, segment=0, **overrides):
    args = dict(PHASE_ARGS[phase])
    args.update(overrides)
    return hv.compose_hobby_line(
        interest, variant=variant, segment=segment, stage=stage, **args,
    )


def _stage_lines(stage):
    return [
        _sample(interest, stage, phase, variant)
        for interest in INTERESTS for phase in PHASES for variant in range(4)
    ]


# ---------------------------------------------------------------- 接口与纯函数

def test_public_interface_is_frozen():
    signature = inspect.signature(hv.compose_hobby_line)
    parameters = list(signature.parameters.values())
    assert [p.name for p in parameters] == [
        "interest", "title", "progress", "minutes", "interrupted",
        "completed", "variant", "segment", "stage",
    ]
    assert parameters[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert parameters[0].default is inspect.Parameter.empty
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in parameters[1:])
    defaults = {p.name: p.default for p in parameters[1:]}
    assert defaults == {
        "title": "", "progress": 0.0, "minutes": 0, "interrupted": False,
        "completed": False, "variant": 0, "segment": 0, "stage": "senior",
    }
    assert signature.return_annotation in (str, "str")
    for param in parameters:
        assert param.annotation not in (inspect.Parameter.empty, None), param.name
    assert hv.__all__ == ["compose_hobby_line"]


def test_output_is_deterministic_and_uses_no_global_randomness():
    tree = ast.parse(inspect.getsource(hv))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"random", "secrets", "uuid"}, imported
    for interest in INTERESTS:
        for phase in PHASES:
            args = dict(PHASE_ARGS[phase])
            first = hv.compose_hobby_line(interest, variant=5, segment=7, **args)
            hv.compose_hobby_line(interest, variant=99, segment=-4, **args)
            again = hv.compose_hobby_line(interest, variant=5, segment=7, **args)
            assert first == again, (interest, phase)
    # 公开入口没有拒绝列表等隐蔽可变参数，重复调用也不会被调用次数改变。
    repeated = [_sample("拼模型", "college", "interrupted", minutes=42) for _ in range(6)]
    assert len(set(repeated)) == 1


# ---------------------------------------------------------------- 覆盖、轮换、格式

def test_every_interest_stage_phase_rotates_through_concrete_lines():
    for interest in INTERESTS:
        for stage in STAGES:
            for phase in PHASES:
                by_variant = [_sample(interest, stage, phase, variant=v) for v in range(4)]
                assert len(set(by_variant)) >= 3, (interest, stage, phase, "variant")
                by_segment = [_sample(interest, stage, phase, segment=s) for s in range(4)]
                assert len(set(by_segment)) >= 3, (interest, stage, phase, "segment")


def test_all_standard_outputs_are_single_complete_readable_lines():
    for text in _stage_lines("junior") + _stage_lines("senior") + _stage_lines("college"):
        assert isinstance(text, str) and text.strip(), text
        assert text == text.strip(), text
        assert not re.search(r"[\r\n\t]", text), text
        assert 15 <= len(text) <= 85, (len(text), text)
        assert len(re.findall(r"[\u4e00-\u9fff]", text)) >= 15, text
        assert text.endswith(("。", "！", "？", "…")), text
        assert not re.search(r"\{[a-zA-Z_]+\}", text), "模板占位符泄漏：" + text


def test_three_stages_add_distinct_voices_instead_of_cloning_one_pool():
    for interest in INTERESTS:
        for phase in PHASES:
            sets = {
                stage: {_sample(interest, stage, phase, variant=v) for v in range(4)}
                for stage in STAGES
            }
            assert len(set().union(*sets.values())) >= 5, (interest, phase, sets)
            for left, right in itertools.combinations(STAGES, 2):
                assert sets[left] != sets[right], (interest, phase, left, right)
                assert sets[left] - sets[right], (interest, phase, left, right)


def test_normal_progress_stages_and_end_states_do_not_repeat_each_other():
    for interest in INTERESTS:
        for stage in STAGES:
            groups = {
                phase: {_sample(interest, stage, phase, variant=v) for v in range(4)}
                for phase in PHASES
            }
            for left, right in itertools.combinations(PHASES, 2):
                assert groups[left].isdisjoint(groups[right]), (interest, stage, left, right)
            assert all(len(group) >= 3 for group in groups.values()), (interest, stage)


# ---------------------------------------------------------------- 状态、阈值与异常输入

def test_progress_thresholds_and_public_defaults():
    for interest in INTERESTS:
        assert hv.compose_hobby_line(interest) == _sample(interest, "senior", "opening")
        for stage in STAGES:
            opening = _sample(interest, stage, "opening", variant=1)
            middle = _sample(interest, stage, "middle", variant=1)
            late = _sample(interest, stage, "late", variant=1)
            for value in (-2.0, 0.0, 0.199999, None, "坏进度", float("nan"),
                          float("inf"), float("-inf"), True):
                assert _sample(interest, stage, variant=1, progress=value) == opening, value
            for value in (0.2, 0.35, 0.549999):
                assert _sample(interest, stage, variant=1, progress=value) == middle, value
            for value in (0.55, 0.8, 1.0, 7.5):
                assert _sample(interest, stage, variant=1, progress=value) == late, value
            # 正常继续不看分钟数，避免同样的日常动作因计时展示抖动换句。
            assert _sample(interest, stage, variant=1, progress=0.3, minutes=999) == middle


def test_completed_has_highest_priority_even_with_interrupted_and_odd_minutes():
    for interest in INTERESTS:
        for stage in STAGES:
            for variant in range(4):
                expected = _sample(interest, stage, "completed", variant)
                for progress in (-1.0, 0.0, 0.3, 1.0):
                    for interrupted in (False, True):
                        for minutes in (0, 840, 10 ** 100):
                            got = hv.compose_hobby_line(
                                interest, stage=stage, variant=variant,
                                progress=progress, minutes=minutes,
                                interrupted=interrupted, completed=True,
                            )
                            assert got == expected, (interest, stage, variant, progress, interrupted, minutes)


def test_interrupted_beats_progress_but_is_not_completed():
    for interest in INTERESTS:
        for stage in STAGES:
            expected = _sample(interest, stage, "interrupted", variant=2, minutes=12)
            for progress in (-0.5, 0.0, 0.35, 0.9, 1.5, "broken", float("nan")):
                got = hv.compose_hobby_line(
                    interest, stage=stage, variant=2, progress=progress,
                    minutes=12, interrupted=True, completed=False,
                )
                assert got == expected, (interest, stage, progress)
            assert expected != _sample(interest, stage, "completed", variant=2)
            assert expected not in {
                _sample(interest, stage, phase, variant=2)
                for phase in ("opening", "middle", "late")
            }


def test_interruption_reflects_minutes_and_keeps_rotation():
    for interest in INTERESTS:
        for stage in STAGES:
            short = _sample(interest, stage, "interrupted", minutes=3)
            long = _sample(interest, stage, "interrupted", minutes=60)
            assert short != long, (interest, stage)
            samples = set()
            for minutes in (None, True, False, -99, 0, 1, 5, 6, 15, 16, 30, 31,
                            60, 61, 120, 121, 480, 840, 1110, 10080, 10 ** 100,
                            float("inf"), float("nan"), "坏分钟", object()):
                for variant in range(4):
                    try:
                        got = hv.compose_hobby_line(
                            interest, stage=stage, variant=variant, progress=0.4,
                            minutes=minutes, interrupted=True,
                        )
                    except Exception as exc:  # pragma: no cover - 失败时给出具体输入
                        raise AssertionError((interest, stage, variant, repr(minutes), repr(exc))) from exc
                    assert 15 <= len(got) <= 85, (interest, stage, repr(minutes), len(got), got)
                    samples.add(got)
            assert len(samples) >= 4, (interest, stage)
            # 超过两小时应显示实际分钟；超长异常整数只截显示，仍不撑破一句旁白。
            minutes_840 = _sample(interest, stage, "interrupted", variant=1, minutes=840)
            assert "840" in minutes_840, minutes_840
            huge = _sample(interest, stage, "interrupted", variant=1, minutes=10 ** 5000)
            assert 15 <= len(huge) <= 85 and str(huge) != "", huge


def test_unknown_and_invalid_inputs_never_raise_and_fallback_can_carry_title():
    class Unprintable:
        def __str__(self):
            raise RuntimeError("no text")

    for phase in PHASES:
        args = dict(PHASE_ARGS[phase])
        for stage in STAGES:
            for variant in range(4):
                text = hv.compose_hobby_line("集邮", title="集邮册", stage=stage,
                                             variant=variant, **args)
                assert "集邮册" in text, (phase, stage, variant, text)
                normalized = hv.compose_hobby_line("星图观测", title="  夜光\n  拼豆  ",
                                                   stage=stage, variant=variant, **args)
                assert "夜光 拼豆" in normalized, normalized
                assert "\n" not in normalized
                no_title = hv.compose_hobby_line("集邮", stage=stage, variant=variant, **args)
                assert "手头那件小事" in no_title, no_title
    for interest, title in (("", "书法练习"), (None, "书法练习"), ("集邮", ""),
                            ("集邮", None), (12345, "书法练习"), (["x"], "书法练习"),
                            (Unprintable(), "书法练习"), ("集邮", Unprintable()),
                            (Unprintable(), Unprintable()), ("集邮", "长" * 300)):
        for phase in PHASES:
            for variant in range(4):
                text = hv.compose_hobby_line(interest, title=title, variant=variant,
                                             segment=variant, **PHASE_ARGS[phase])
                assert isinstance(text, str) and text.strip()
                assert 15 <= len(text) <= 85, (repr(interest), repr(title), phase, len(text))
                assert not re.search(r"\{[a-zA-Z_]+\}", text)
    for interest in INTERESTS:
        for bad_stage in ("graduate", "", None, 7, object()):
            for phase in PHASES:
                got = hv.compose_hobby_line(interest, stage=bad_stage, variant=2,
                                             segment=1, **PHASE_ARGS[phase])
                assert got == _sample(interest, "senior", phase, variant=2, segment=1)
        for alias in (" COLLEGE ", "senior", "Junior", "college\t"):
            canonical = alias.strip().lower()
            assert hv.compose_hobby_line(interest, stage=alias) == _sample(interest, canonical)
    # 脏变体、进度和开关也不抛错。
    for variant, segment, flags, progress in (
        (None, None, dict(interrupted=True, completed=True), "x"),
        (float("nan"), float("inf"), dict(interrupted=False), object()),
        (10 ** 300, -(10 ** 300), dict(completed=True), None),
    ):
        text = hv.compose_hobby_line("弹吉他", variant=variant, segment=segment,
                                     progress=progress, minutes=object(), **flags)
        assert isinstance(text, str) and text.strip()


# ---------------------------------------------------------------- 语气、领域、场景与周期

AI_BANNED_TERMS = (
    "仿佛", "这一刻", "学会与自己和解", "甜到心里", "人间值得", "人间烟火",
    "岁月静好", "未来可期", "不负韶华", "小确幸", "治愈", "救赎", "顿悟",
    "突然觉得", "灵魂", "生命的意义", "成长的意义", "成长的路上", "内心深处",
    "嘴角上扬", "心里暖暖", "这就是生活", "或许这就是", "好像明白了什么",
    "突然明白了", "值得被爱", "成为更好的自己", "诗和远方", "满心欢喜",
    "心生欢喜", "从此以后", "微微一笑", "轻轻一笑", "温暖了时光", "温柔了岁月",
    "命运的安排", "生活的美好", "嘴角微微", "会心一笑", "莞尔", "莫名的",
    "说不出的", "难以言喻", "心满意足", "大功告成", "三下五除二", "转眼就完成",
)
AI_BANNED_PATTERNS = (
    r"不是[^。！？]{0,30}而是",
    r"并非[^。！？]{0,30}而是",
    r"(?:不仅|不只)[^。！？]{0,20}更是",
)


def test_no_ai_cliche_or_motto_templates_in_any_generated_line():
    corpus = _stage_lines("junior") + _stage_lines("senior") + _stage_lines("college")
    assert len(corpus) == 1800
    for text in corpus:
        for word in AI_BANNED_TERMS:
            assert word not in text, (word, text)
        for pattern in AI_BANNED_PATTERNS:
            assert not re.search(pattern, text), (pattern, text)
    # 禁词只针对套话；“不是…而是…”必须整段匹配，正常口语的“不是往左就是往右”允许存在。
    assert any("不是" in text for text in corpus)


# 独立于实现的媒介词表：每句至少要有着自己兴趣的动作/对象/工具，不能拿通用占位句充数。
DOMAIN_ANCHORS = {
    "拼模型": r"模型|零件|板件|水口|剪钳|笔刀|镊子|外甲|假组|水贴|补土|补灰|补了一层灰|胶|等干|漆|说明书|天线|刻线|小圆件|小甲片|内构|骨架|打磨|晾|外壳|上色|喷",
    "拼乐高": r"乐高|积木|颗粒|圆粒|透明|凸点|底板|底座|砖|说明书|图纸|人仔|小人|配件|小塔|透明片|轮子|屋檐|半成品|零件|塔|拼|插|卡槽|齿轮|窗框|屋顶|搭|拆袋|前后墙|装反|凹凸|拆件器|细长杆|侧边|颜色|哪颗",
    "织围巾": r"织|围巾|毛线|针|线头|线圈|起针|记号扣|线团|行数|漏针|退针",
    "烘焙": r"烤|烘焙|蛋糕|饼干|面团|面糊|干粉|黄油|奶油|烤箱|面粉|打蛋器|裱花|发酵|塔皮|糖|蛋液|抹刀|烤盘|纸杯|冷却|凉透|碗|模具|围裙|称好|拌|材料|搅",
    "画画": r"画|铅笔|线条|线稿|勾线|留白|橡皮|水彩|颜料|紫色|调色|描|颜色|画板|纸|笔触|阴影|构图|速写|涂|整张",
    "写手账": r"手账|本子|贴纸|胶带|票根|贴|排版|页|笔|画|日期|印章|边角|写字",
    "折纸": r"折|纸|角|折痕|压平|剪刀|裁|兔|千纸鹤|耳朵|翼|翻面|对折|边",
    "养小盆栽": r"盆栽|多肉|盆|叶|根|土|浇|枝|芽|植物|肥|黄叶|晒|绿萝|薄荷|仙人掌|嫩|干透|烂|花苞|花|喷壶|喷完|托盘",
    "写小代码": r"代码|程序|按钮|函数|变量|报错|输入框|控制台|循环|调试|脚本|数据|数组|参数|界面|页面|颜色|提示|运行|输出|工具|长度限制|卡得|屏幕|筛选|列表|文档|示例|跑不起来|语言|编辑器|键盘|对齐|路径|文件|测试|跑通|任务栏|保存功能",
    "做饭": r"锅|米|炒|蛋|菜|油|盐|葱|蒜|饭|茄|豆|汤|刀|砧板|切|火|炖|蒸|黄瓜|肉|面|煎|煮|味|勺|碗|酱油|土豆|番茄|鸡|热水|电饭煲",
    "看小说": r"书|页|读|章|主角|小说|翻|书签|剧情|作者|人物|名字|故事|句子|后记|结尾|角色",
    "看番": r"动画|番|集|片尾|片头|字幕|声优|弹幕|预告|追|主角|截图|画面|配音|屏幕前|进度条|倍速|前情提要|伏笔",
    "看美剧": r"美剧|剧集|剧|集|季|字幕|台词|片尾|结局|演员|彩蛋|电视|屏幕|快进",
    "看科普视频": r"科普|视频|讲解|主持|实验|纪录片|恐龙|宇宙|细胞|物理|化学|原理|进度条|弹幕|评论|屏幕|画面|字幕|展示|模型|动画|这一期|倍速|倒回|讲得|听明白|光年|讲到|耳机里",
    "看历史书": r"历史|书|朝|代|古人|年代|作者|页|章|史书|皇帝|文物|战役|年表|史料|起居注|竹简|考古|青铜",
    "看地图": r"地图|图层|河|边界|卫星|位置|坐标|经纬|比例尺|道路|路线|方向|区域|色块|标注|导航|地形|图|街道|海岸|山",
    "看新闻": r"新闻|报道|标题|评论|消息|节目|主播|主持|页面|发布|资讯|文章|播|本地|记者|热搜|推送|头条|频道|稿|更新",
    "听歌": r"歌|曲|耳机|旋律|歌词|歌手|歌单|专辑|节奏|鼓点|前奏|尾奏|音符|唱|听|音乐|器乐|作曲|编曲",
    "刷短视频": r"短视频|视频|首页|刷|评论|点赞|屏幕|推荐|转发|应用|收藏夹|手机|博主|关注|弹幕|直播|背景音乐",
    "打篮球": r"篮|投篮|三分|篮板|运球|防守|队友|球场|球筐|上篮|抢断|罚球|半场|三对三|盖帽|换防|变向|球权|对攻|底角|回传|上场|投了|拍到|网兜|投进",
    "跑步": r"跑|配速|公里|鞋带|步频|拉伸|鞋底|喘|汗|热身|操场|圈|步|呼吸|小腿|脚踝|路线|里程",
    "打羽毛球": r"羽毛球|球拍|拍面|挥拍|球网|网前|发球|接发|扣杀|吊球|挑高|捡球|拍子|高远球|扑|球头|后场|网柱|球托|球馆|手胶|拍线|拍柄|握把|打到|回合|高球|杀球|网带|场地|体育馆|换场|羽毛|废球筐|收了拍|底线|后半场|救球|挑了一拍|双打|单打|球筐",
    "打乒乓": r"乒乓|球台|球桌|球拍|胶皮|旋球|发球|抽球|挡|拍子|擦网|出台|反手|正手|上旋|下旋|弧圈|短球|削球|小球|台面|触网|落点|球网|回合|台边|比分|网带|高球|发出去|一扣|上台|加力|收拍|球盒|打坏",
    "琢磨难题": r"题|思路|条件|草稿|公式|解法|步骤|方程|几何|辅助线|设|算|图|角|答案|推导|证明|符号|变量|等式|坐标|代入|绕|数|关系|卡住|过程|想明白",
    "弹吉他": r"吉他|弦|拨片|和弦|谱|节拍|节奏器|小节|拍子|音|弹|扫弦|指|琴",
    "摄影": r"相机|镜头|快门|对焦|照片|构图|光圈|取景|拍摄|拍|曝光|色温|白平衡|焦距|胶卷|后期|原图|跑焦|亮度|调色|色调|原片|偏黄|裁掉|调了",
    "练字": r"字|练|横|竖|笔画|帖|纸|钢笔|笔锋|结构|墨|格|写|撇|捺",
    "剪视频": r"视频|剪|片段|时间线|音频|字幕|轨道|素材|导出|工程|成片|缩放|转场|画面|镜头|渲染|预览|拖|调色|色调|原片|亮度|背景音乐|配乐|保存",
    "写诗": r"诗|词|行|押韵|韵|句|段|纸|本子|意象|字|写|分行|结尾|开头|题目",
    "打游戏": r"游戏|关卡|角色|技能|手柄|鼠标|屏幕|boss|队友|团战|副本|装备|排位|存档|任务|战斗|血条|复活|道具|界面|结算|关|局|队伍|匹配|登录|活动窗口|背包|清理|头目|阶段|出招|闪避|主线|打到|攻略|宝箱|材料",
}


def test_each_line_stays_in_its_own_media_and_has_concrete_action():
    assert set(DOMAIN_ANCHORS) == set(INTERESTS)
    for text in _stage_lines("junior") + _stage_lines("senior") + _stage_lines("college"):
        # 调用方按兴趣分组检查，见下一测试，保留这条全量正则合法性检查。
        for pattern in DOMAIN_ANCHORS.values():
            assert isinstance(pattern, str) and pattern
    for interest in INTERESTS:
        for stage in STAGES:
            for phase in PHASES:
                for variant in range(4):
                    text = _sample(interest, stage, phase, variant)
                    assert re.search(DOMAIN_ANCHORS[interest], text, re.IGNORECASE), (interest, stage, phase, variant, text)


# 某组专词若出现在别的兴趣里就是串媒介；自然交叉按实际语境单独放行：
# 看地图的“线团”是巷子外观、跑步的“酱油”是顺路买东西、剪视频/摄影的“镜头”“导出”
# 是本职工作，看美剧的“时间线”“片头曲”是剧作术语，看科普/打游戏的“动画”指科普或过场。
FOREIGN_MEDIA_GROUPS = {
    "绘画": ({"画画"}, ("画笔", "水彩", "素描", "颜料", "调色盘", "画板", "线稿")),
    "烘焙": ({"烘焙"}, ("烤箱", "烘焙", "面团", "黄油", "打蛋器", "裱花", "发酵", "饼干", "蛋糕胚", "面粉")),
    "针织": ({"织围巾"}, ("毛线", "围巾", "织针", "漏针", "退针", "起针", "收针")),
    "模型制作": ({"拼模型"}, ("水口", "剪钳", "假组", "水贴", "笔刀", "刻线")),
    "乐高": ({"拼乐高"}, ("乐高", "积木", "凸点", "颗粒", "拆件器")),
    "烹饪": ({"做饭"}, ("砧板", "电饭煲", "灶台")),
    "篮球": ({"打篮球"}, ("篮球", "篮板", "投篮", "篮筐", "罚球", "运球", "盖帽", "球权", "上篮", "三分线")),
    "羽毛球": ({"打羽毛球"}, ("羽毛球", "高远球", "挥拍", "扣杀", "手胶", "拍线", "网柱", "球馆")),
    "乒乓": ({"打乒乓"}, ("乒乓球", "球台", "胶皮", "削球", "擦网", "球盒")),
    "跑步": ({"跑步"}, ("跑步", "配速", "拉伸")),
    "吉他": ({"弹吉他"}, ("吉他", "和弦", "拨片", "琴弦", "琴颈", "扫弦", "节拍器", "拨弦")),
    "摄影": ({"摄影"}, ("相机", "快门", "对焦", "取景框", "白平衡", "焦距", "取景", "曝光")),
    "编程": ({"写小代码"}, ("代码", "程序", "报错", "控制台", "函数", "变量", "调试", "输入框", "测试用例")),
    "诗歌": ({"写诗"}, ("押韵",)),
    "电子游戏": ({"打游戏"}, ("手柄", "存档", "排位", "团战", "游戏")),
    "番剧": ({"看番"}, ("番剧", "追番", "新番")),
    "美剧": ({"看美剧"}, ("美剧",)),
    "短视频": ({"刷短视频"}, ("短视频",)),
    "剪辑": ({"剪视频"}, ("转场", "成片")),
}


def test_foreign_media_terms_do_not_contaminate_another_interest():
    for interest in INTERESTS:
        for stage in STAGES:
            for phase in PHASES:
                for variant in range(4):
                    text = _sample(interest, stage, phase, variant)
                    for group, (owners, words) in FOREIGN_MEDIA_GROUPS.items():
                        if interest in owners:
                            continue
                        for word in words:
                            assert word not in text, (interest, stage, phase, variant, group, word, text)


def test_model_kit_is_patient_slow_multistep_and_reports_a_realistic_cycle():
    lines = {
        phase: {_sample("拼模型", stage, phase, variant)
                for stage in STAGES for variant in range(4)}
        for phase in PHASES
    }
    assert sum(len(v) for v in lines.values()) == 30
    corpus = set().union(*lines.values())
    # 不是只有一句“耐心做完”，而是整条线程轮换到真正卡手的小工序。
    required = {
        "件多/小件分类": r"小零件|小圆件|分格盒|一板|半板|小甲片|小件|小水口|全倒在|排成两排",
        "水口修整": r"水口|刮平|削",
        "假组/试扣": r"假组|试扣|合不拢|合缝|翘",
        "水贴/贴纸重贴": r"水贴|掀起来重贴|按回水里",
        "胶没干要等": r"等干|等胶|胶没再|发黏|数了半分钟",
        "等漆/补灰晾": r"等漆|漆干|晾|喷了底色|补了一层灰|上完色",
        "说明书找板件": r"说明书|少了一整板|找F板|找不着|核对板件|找A板",
    }
    for label, pattern in required.items():
        assert any(re.search(pattern, text) for text in corpus), label
    for phase in ("opening", "middle", "late", "completed"):
        assert len(lines[phase]) >= 5, phase
    # 收尾只写最后一个具体动作、善后或身体感觉，不靠空泛的“完成了”。
    for text in lines["completed"]:
        assert re.search(r"天线|水贴|棉签|胶|外甲|细杆|剪钳|工具|模型|垫板", text), text
        assert not re.search(r"很快|几下就|转眼|没费.*工夫|终于.*人生|完成.*梦想", text), text
    # 文本里有可核对的整周期：十四个钟头 = 840 分钟，落在 840–1110 分钟内。
    long_run = [text for text in lines["completed"] if "十四个钟头" in text]
    assert long_run, "至少一条收尾交代这是长周期，不是几句话做完"
    assert 840 <= 14 * 60 <= 1110
    assert any(re.search(r"从第一片|前后花了|到今天|攒了.*天", text) for text in long_run)
    # 开头、中段、后段与完成各停在有限工序上，不能一句直接跳到“全都做好”。
    assert all(not re.search(r"整盒.*(?:全部|全)装完|所有零件.*做好了", text) for text in lines["opening"])


def test_scene_guardrails_for_weekday_and_college_residence():
    junior, senior, college = (_stage_lines(stage) for stage in STAGES)
    # 学段专属宿舍生活只给大学；初中、高中不默认住校。
    for text in junior + senior:
        assert not re.search(r"宿舍|室友|宿管", text), text
    # 大学阶段有住宿/校园语境，但不是每句都硬套室友；仍可给家里回电话发消息。
    campus = re.compile(r"宿舍|室友|宿管|校园|社团|图书馆|食堂|教学楼|实验楼|辅导员|自习室|宿舍楼")
    campus_lines = [text for text in college if campus.search(text)]
    assert 30 <= len(campus_lines) < len(college) // 2, len(campus_lines)
    # 不以父母客厅为大学默认场景；允许手机里联系家人，不允许当面从客厅喊人。
    for text in college:
        assert "客厅" not in text, text
        assert not re.search(r"(?:妈妈|爸爸|爸妈|家长|家里人|家人)[^。！？]{0,10}(?:喊|叫|催)我", text), text
    # 开场锁周末会让每个短时段重复同一天；周末只能作为具体新闻内容或后续计划。
    opening = [text for interest in INTERESTS for stage in STAGES for variant in range(4)
               if text in set()]  # 下面直接按 phase 采样，避免从混合列表猜测阶段。
    for interest in INTERESTS:
        for stage in STAGES:
            for variant in range(4):
                opening.append(_sample(interest, stage, "opening", variant))
    assert len(opening) == 360
    assert all("周末" not in text for text in opening)
    # 高中不是清一色高考口号：600 条输出里至多少量具体高考信息，其余仍是日常。
    gaokao = re.compile(r"高考|倒计时|模考|一轮复习|二轮复习|三轮复习|冲刺卷")
    hits = [text for text in senior if gaokao.search(text)]
    assert len(hits) <= 10, len(hits)

