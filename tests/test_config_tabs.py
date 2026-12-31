# -*- coding: utf-8 -*-
"""配置页麦织同款分页（layout.type=tabs）：分组不重不漏、保存键仍指原 TOML 节、新字段兜底不丢。"""
from __future__ import annotations

import importlib

import test_stuff as ts_mod

plugin_mod = ts_mod.plugin_mod
cfg_mod = importlib.import_module(plugin_mod.__package__ + ".config")

_SECTION_CLASSES = {
    "plugin": cfg_mod.PluginSection,
    "world": cfg_mod.WorldSection,
    "online": cfg_mod.OnlineSection,
    "engine": cfg_mod.EngineSection,
    "rhythm": cfg_mod.RhythmSection,
    "body": cfg_mod.BodySection,
    "llm": cfg_mod.LLMSection,
    "voice": cfg_mod.VoiceSection,
    "wake": cfg_mod.WakeSection,
    "photo": cfg_mod.PhotoSection,
    "stuff": cfg_mod.StuffSection,
    "wardrobe": cfg_mod.WardrobeSection,
}


def _all_fields_by_section() -> dict:
    out = {}
    for sec, cls in _SECTION_CLASSES.items():
        out[sec] = [k for k in vars(cls)
                    if not k.startswith("__") and not callable(getattr(cls, k))]
    return out


def _fixture_schema() -> dict:
    fmap = _all_fields_by_section()
    return {
        "plugin_info": {"name": "麦麦生活-可能是学生", "version": "1.7.0"},
        "layout": {"type": "auto", "tabs": []},
        "sections": {
            sec: {
                "name": sec, "title": sec, "description": "原文档\n- **长段落**", "collapsed": False,
                "fields": {f: {"type": "string", "label": f} for f in fields},
            }
            for sec, fields in fmap.items()
        },
    }


def _paths(schema: dict) -> list:
    return [(s["name"], k) for s in schema["sections"].values() for k in s["fields"]]


def test_tabs_cover_every_field_once_and_keep_toml_names(monkeypatch):
    raw = _fixture_schema()
    monkeypatch.setattr(plugin_mod.MaiBotPlugin, "build_config_schema",
                        classmethod(lambda cls, **kw: _fixture_schema()), raising=False)
    schema = plugin_mod.MaiStudentPlugin.build_config_schema()

    assert schema["layout"]["type"] == "tabs"
    tabs = schema["layout"]["tabs"]
    assert [t["title"] for t in tabs] == [
        "基础设定", "作息与睡觉", "主动说话与要钱",
        "小书桌与衣柜", "联动与扩展", "模型与高级", "群聊功能",
    ]
    # 每个分组卡片恰好出现在一个 tab 里，且 schema["sections"] 没有孤儿分组
    shown = [s for t in tabs for s in t["sections"]]
    assert len(shown) == len(set(shown)) and set(shown) == set(schema["sections"])

    # (原 TOML 节名, 字段名) 与原始配置全部字段一一对应，保存不会写出新节或丢字段
    expected_pairs = {(sec, f) for sec, fields in _all_fields_by_section().items() for f in fields}
    paths = _paths(schema)
    assert len(paths) == len(set(paths)) == len(expected_pairs)
    assert set(paths) == expected_pairs
    for t in tabs:
        for skey in t["sections"]:
            assert schema["sections"][skey]["name"] in _SECTION_CLASSES

    # rhythm 原本冗长的 markdown 类 docstring 不再整段贴到页面上；小衣柜归到对应分组
    assert "**" not in schema["sections"]["rhythm"]["description"]
    assert "wardrobe" in [s for t in tabs if t["id"] == "desk_wardrobe" for s in t["sections"]]
    # 常用卡展开，进阶外部接口/推进参数/版本号默认折叠让页面更短
    for key in ("online_external", "engine", "plugin"):
        assert schema["sections"][key]["collapsed"] is True
    for key in ("world", "wardrobe", "stuff", "voice_basic", "voice_money"):
        assert schema["sections"][key]["collapsed"] is False
    assert schema["plugin_info"]["version"] == "1.7.0"
    assert raw["layout"]["type"] == "auto"


def test_tabs_future_fields_and_missing_sections_never_lost():
    schema = _fixture_schema()
    # 模拟以后新加字段和新配置节没同步到分组表，以及旧版部署缺 wardrobe 节
    schema["sections"]["voice"]["fields"]["brand_new_option"] = {"type": "string"}
    schema["sections"]["future_sec"] = {
        "name": "future_sec", "title": "未来新节", "fields": {"x": {"type": "int"}},
    }
    del schema["sections"]["wardrobe"]

    out = plugin_mod.MaiStudentPlugin._apply_config_tabs(schema)
    tabs = out["layout"]["tabs"]
    shown = [s for t in tabs for s in t["sections"]]
    # 双向核对：每张展示的卡都在 sections 里，且 sections 里的每张卡（含新配置节）都在且只在一个 tab 里展示
    assert all(s in out["sections"] for s in shown)
    assert len(shown) == len(set(shown))
    assert set(shown) == set(out["sections"])

    paths = _paths(out)
    assert len(paths) == len(set(paths))
    expected = {(sec, f) for sec, fields in _all_fields_by_section().items() if sec != "wardrobe" for f in fields}
    expected.add(("voice", "brand_new_option"))
    expected.add(("future_sec", "x"))
    assert set(paths) == expected
    # 新加的 voice 字段回到 voice 原节名下
    voice_groups = [s for s in out["sections"].values() if s["name"] == "voice"]
    assert any("brand_new_option" in g["fields"] for g in voice_groups)
    assert out["sections"]["future_sec"]["name"] == "future_sec"


def test_world_major_is_select_with_auto_and_36_majors(monkeypatch):
    from core import stages

    monkeypatch.setattr(plugin_mod.MaiBotPlugin, "build_config_schema",
                        classmethod(lambda cls, **kw: _fixture_schema()), raising=False)
    out = plugin_mod.MaiStudentPlugin.build_config_schema()
    world_groups = [s for s in out["sections"].values() if s["name"] == "world"]
    assert len(world_groups) == 1
    f = world_groups[0]["fields"]["major"]
    assert f["type"] == "select" and f["ui_type"] == "select"
    assert f["choices"] == ["自动", *stages.MAJORS] and len(f["choices"]) == 37
    assert f["default"] == "自动"
    # 底层仍是 str，不在 choices 里的旧手填专业不会触发 Pydantic Literal 校验失败
    assert cfg_mod.WorldSection.major == "自动"
