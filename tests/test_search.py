# -*- coding: utf-8 -*-
"""search_si 本地语义检索用例（v1.9.0）。

════════════════════════════════════════════════════════════════════
本文件为什么存在：一条被实测推翻的建议
════════════════════════════════════════════════════════════════════

设计阶段我曾建议「BM25 + 2-gram 就能解决大半召回问题」。用真实素材
（鸣澜.txt 的 7 个档案字段）跑 6 个真机问法后，这个建议被数据推翻：

| 问法 | 只匹配 keys | 正文 2-gram | 正文单字 | 同义词+分层加权 |
| --- | --- | --- | --- | --- |
| 澜姐，你多高？ | 0 | **0** | ✓ | ✓ |
| 你多重啊 | 0 | **0** | ✓ | ✓ |
| 你叫什么名字 | 0 | **0** | ✓ | ✓ |
| 你多大了 | 0 | **0** | ✗噪声 | ✓ |
| 你是做什么工作的 | 0 | ✓ | ✓ | ✓ |
| 你的生日是哪天 | ✓ | ✓ | ✓ | ✓ |

根因：「多高」与「身高」**不共享任何一个 2-gram**（字都不重合），
所以任何纯 n-gram / BM25 口径都必然是 0 命中。jieba 分词也救不了
（「多高」切成「多/高」仍不等于「身高」），而且两个环境都没装 jieba。

⇒ 唯一被实测证明有效的路径是**同义词表搭桥**。本文件把这条结论钉死：
``test_pure_bigram_cannot_bridge_synonyms`` 是反向验证——它断言
「关掉同义词表后必然查不到」，如果哪天这条突然通过了，说明有人
偷偷改了打分口径，需要重新评估。
"""
# pylint: disable=missing-docstring

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG_NAME = "self_identity_search_under_test"


def _load_plugin_package() -> types.ModuleType:
    """复刻 Runner 的包式加载（与 test_self_identity 同口径）。"""
    plugin_dir_str = str(PLUGIN_DIR)
    while plugin_dir_str in sys.path:
        sys.path.remove(plugin_dir_str)
    spec = importlib.util.spec_from_file_location(
        PKG_NAME, PLUGIN_DIR / "plugin.py",
        submodule_search_locations=[plugin_dir_str],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


MODULE = _load_plugin_package()
search_si = MODULE.search_si
lorebook_si = MODULE.lorebook_si


#: 真实素材口径的档案字段（标题=字段名，与 import_si field 模式产出一致）
PROFILE_FIELDS = (
    ("姓名", "鸣澜"),
    ("性别", "女"),
    ("身高", "168cm"),
    ("体重", "52kg"),
    ("年龄", "22 岁"),
    ("生日", "8 月 13 日"),
    ("身份", "共鸣电台的无线电技术员"),
)

#: 真机问法 → 期望命中的字段标题（实测 6/6）
SPOKEN_CASES = (
    ("澜姐，你多高？", "身高"),
    ("你多重啊", "体重"),
    ("你叫什么名字", "姓名"),
    ("你多大了", "年龄"),
    ("你是做什么工作的", "身份"),
    ("你的生日是哪天", "生日"),
)


def _entries() -> List[Any]:
    return [
        lorebook_si.make_entry({"id": f"f{i}", "title": title, "content": content, "keys": [title]})
        for i, (title, content) in enumerate(PROFILE_FIELDS)
    ]


def _long_story() -> Any:
    """长叙事条目（备查层素材）：字数远超短条目阈值。"""
    return lorebook_si.make_entry({
        "id": "story", "title": "诞生故事",
        "content": "那天夜里下着雨，电台的信号塔第一次亮起灯。" * 12,
        "keys": ["诞生"], "searchable": False,
    })


# ══════════════════════════════════════════════════════════════ 归一化与 n-gram


def test_normalize_strips_zero_width_and_whitespace():
    assert search_si.normalize(" 身 高 ") == "身高"
    assert search_si.normalize("FM娘") == "fm娘"
    # 零宽字符（复制粘贴常带）必须去掉，否则子串比对假失败
    assert search_si.normalize("身​高‍") == "身高"
    assert search_si.normalize(None) == ""


def test_char_grams_edge_cases():
    assert search_si.char_grams("身高") == {"身高"}
    assert search_si.char_grams("身") == set()  # 短于 size → 空集
    assert search_si.char_grams("身高体重") == {"身高", "高体", "体重"}
    assert search_si.char_grams("身高", 1) == {"身", "高"}
    assert search_si.char_grams("") == set()


def test_pure_bigram_cannot_bridge_synonyms():
    """★ 反向验证（本文件的核心证据）：纯 2-gram 口径对同义异形必然 0 命中。

    这条断言的作用是**防止有人把同义词表当成多余复杂度删掉**。
    如果哪天它失败了（2-gram 突然能 bridging），说明打分口径变了，
    必须重新跑 6 问法实测再决定。
    """
    assert search_si.char_grams("多高") & search_si.char_grams("身高") == set()
    assert search_si.char_grams("多重") & search_si.char_grams("体重") == set()
    assert search_si.char_grams("叫什么") & search_si.char_grams("姓名") == set()
    # 关掉同义词表（空表）+ 关掉单字兜底 ⇒ 这三问法必须查不到
    empty_table: Dict[str, Any] = {}
    for query, title in (("你多高", "身高"), ("你多重", "体重"), ("你叫什么名字", "姓名")):
        ranked = search_si.rank_entries(
            _entries(), query, table=empty_table, fuzzy_fallback=False
        )
        assert title not in [e.title for _s, _r, e in ranked], (
            f"空同义词表下「{query}」竟命中「{title}」——打分口径已变，需重测"
        )


# ══════════════════════════════════════════════════════════════ 同义词表


def test_builtin_synonyms_cover_all_spoken_cases():
    """6 个真机问法全部命中正确字段，且分数明显高于次席（实测 6/6）。"""
    entries = _entries()
    table = search_si.build_synonym_table()
    for query, expected in SPOKEN_CASES:
        ranked = search_si.rank_entries(entries, query, table=table)
        assert ranked, f"「{query}」零命中"
        top_score, _reason, top = ranked[0]
        assert top.title == expected, f"「{query}」命中 {top.title}，期望 {expected}"
        assert top_score >= 15.0, f"「{query}」正确条目仅 {top_score} 分，过不了默认阈值"
        if len(ranked) > 1:
            assert top_score > ranked[1][0] * 2, (
                f"「{query}」区分度不足：{top_score} vs {ranked[1][0]}"
            )


def test_synonym_table_lookup_is_case_insensitive():
    """★ 本轮实测坑：``FM娘=鸣澜`` 解析后键是 ``fm娘``，原始写法查普通 dict 会 None。

    看起来像「配置没生效」，实际是大小写坑。SynonymTable 让 get/__contains__
    也走归一化，消除这类假失败。
    """
    table = search_si.parse_synonym_lines(["FM娘=鸣澜"])
    assert table.get("FM娘") == ("鸣澜",), "原始大写写法查不到（大小写坑回归）"
    assert table.get("fm娘") == ("鸣澜",)
    assert table.get(" FM娘 ") == ("鸣澜",)
    assert "FM娘" in table and "fm娘" in table
    assert "别的词" not in table
    # 真实扩展效果（不只是查表成功）
    expanded, notes = search_si.expand_query("FM娘是谁", table)
    assert "鸣澜" in expanded and notes


def test_parse_synonym_lines_tolerates_bad_lines():
    lines = [
        "多高=身高",            # 半角等号
        "镜酱：姓名,名字",       # 全角冒号 + 半角逗号
        "澜姐:鸣澜、共鸣",       # 半角冒号 + 顿号
        "# 这是注释",
        "",
        "   ",
        "没有分隔符的行",        # 坏行：跳过不报错
        "=只有右边",            # 坏行：左边空
        "只有左边=",            # 坏行：右边空
    ]
    table = search_si.parse_synonym_lines(lines)
    assert table.get("多高") == ("身高",)
    assert table.get("镜酱") == ("姓名", "名字")
    assert table.get("澜姐") == ("鸣澜", "共鸣")
    assert len(table) == 3, f"坏行没被跳过：{dict(table)}"
    # 单个多行字符串也要能解析（配置里容易写成这样）
    assert search_si.parse_synonym_lines("甲=乙\n丙=丁").get("甲") == ("乙",)
    assert search_si.parse_synonym_lines(None) == {}


def test_user_synonyms_override_builtin():
    table = search_si.build_synonym_table(["多高=海拔高度"])
    assert table.get("多高") == ("海拔高度",), "用户表应覆盖内置表"
    # 内置的其它条目仍在
    assert table.get("多重") == ("体重",)


def test_expand_query_never_rewrites_entries():
    """扩展只作用于 query：条目内容一个字都不许动。"""
    entries = _entries()
    before = [(e.title, e.content, e.keys) for e in entries]
    search_si.rank_entries(entries, "你多高", table=search_si.build_synonym_table())
    assert [(e.title, e.content, e.keys) for e in entries] == before


def test_expand_query_empty_and_no_match():
    table = search_si.build_synonym_table()
    assert search_si.expand_query("", table) == ("", [])
    assert search_si.expand_query("   ", table) == ("", [])
    expanded, notes = search_si.expand_query("今天天气不错", table)
    assert expanded == "今天天气不错" and notes == []


# ══════════════════════════════════════════════════════════════ 分层加权


def test_weight_order_key_gt_title_gt_body():
    """关键词 > 标题 > 正文：人工登记的强信号必须压过正文蹭字。"""
    assert search_si.WEIGHT_KEY > search_si.WEIGHT_TITLE > search_si.WEIGHT_BODY
    assert search_si.WEIGHT_CHAR_FALLBACK < search_si.WEIGHT_BODY
    query = "身高"
    # 三种命中方式各造一条，正文字数相同以排除短条目加权干扰
    key_entry = lorebook_si.make_entry({"title": "甲", "content": "无关内容", "keys": ["身高"]})
    title_entry = lorebook_si.make_entry({"title": "身高", "content": "无关内容"})
    body_entry = lorebook_si.make_entry({"title": "丙", "content": "身高无关"})
    scores = {
        name: search_si.score_entry(entry, query)[0]
        for name, entry in (("key", key_entry), ("title", title_entry), ("body", body_entry))
    }
    assert scores["key"] > scores["title"] > scores["body"], scores


def test_short_entry_boost_applies_only_to_short():
    short = lorebook_si.make_entry({"title": "身高", "content": "168cm"})
    long = lorebook_si.make_entry({"title": "身高", "content": "168cm" + "补" * 200})
    short_score, short_reason = search_si.score_entry(short, "身高")
    long_score, long_reason = search_si.score_entry(long, "身高")
    assert short_score > long_score
    assert "短条目加权" in short_reason and "短条目加权" not in long_reason
    assert search_si.SHORT_ENTRY_CHARS == 120 and search_si.SHORT_ENTRY_BOOST == 1.5


def test_char_fallback_only_when_phrase_score_is_zero():
    """★ 单字兜底只在词组级零命中时启用（当常规口径会淹掉正确条目）。"""
    entry = lorebook_si.make_entry({"title": "杂谈", "content": "今天出门买菜"})
    # ⚠ 素材必须「共享单字但零 2-gram 重叠」：
    # 「买了什么东西」含 2-gram「买了」，而「买了菜」也含「买了」⇒ 会走词组级，
    # 首版素材写错导致假红。改用「买的啥」：单字「买」重合，2-gram 全不重合。
    query = "买的啥"
    assert search_si.char_grams(query) & search_si.char_grams(entry.content) == set()
    assert search_si.char_grams(query, 1) & search_si.char_grams(entry.content, 1)
    score, reason = search_si.score_entry(entry, query)
    assert score > 0 and "单字兜底" in reason, reason
    # 关掉兜底 ⇒ 同一条目必须 0 分
    assert search_si.score_entry(entry, query, fuzzy_fallback=False)[0] == 0.0
    # 词组级已命中时，reason 里绝不该出现兜底
    phrase = lorebook_si.make_entry({"title": "身高", "content": "168cm"})
    _score, phrase_reason = search_si.score_entry(phrase, "你多高")
    assert "单字兜底" not in phrase_reason


def test_score_entry_zero_for_unrelated_and_blank_query():
    entry = lorebook_si.make_entry({"title": "身高", "content": "168cm"})
    assert search_si.score_entry(entry, "") == (0.0, "")
    assert search_si.score_entry(entry, "zzzzqqqq")[0] == 0.0


def test_rank_entries_skips_disabled_blank_and_reference():
    enabled = lorebook_si.make_entry({"id": "a", "title": "身高", "content": "168cm"})
    disabled = lorebook_si.make_entry({"id": "b", "title": "身高", "content": "170cm", "enabled": False})
    reference = lorebook_si.make_entry({"id": "c", "title": "身高故事", "content": "168cm 的来历", "searchable": False})
    ranked = search_si.rank_entries([enabled, disabled, reference], "身高")
    assert [e.id for _s, _r, e in ranked] == ["a"]
    # 显式允许备查参与时它才出现（证明隔离是开关生效）
    with_ref = search_si.rank_entries([enabled, reference], "身高", include_unsearchable=True)
    assert {e.id for _s, _r, e in with_ref} == {"a", "c"}


def test_rank_entries_is_deterministic():
    entries = _entries()
    first = search_si.rank_entries(entries, "你多高")
    for _ in range(5):
        assert [(s, e.id) for s, _r, e in search_si.rank_entries(entries, "你多高")] == [
            (s, e.id) for s, _r, e in first
        ]


def test_find_by_title_includes_reference_but_not_disabled():
    story = _long_story()
    fact = lorebook_si.make_entry({"id": "f", "title": "诞生", "content": "2024 年"})
    assert [e.id for e in search_si.find_by_title([fact, story], "诞生故事")] == ["story"]
    assert {e.id for e in search_si.find_by_title([fact, story], "诞生")} == {"f", "story"}
    assert search_si.find_by_title([fact, story], "") == []
    assert search_si.find_by_title([fact, story], "不存在") == []
    off = lorebook_si.make_entry({"id": "off", "title": "诞生故事", "content": "x", "enabled": False})
    assert search_si.find_by_title([off], "诞生故事") == []


def test_reference_story_does_not_outrank_short_fact():
    """长故事即使参与打分也不该压过短事实（短条目加权的意义）。"""
    fact = lorebook_si.make_entry({"id": "f", "title": "身高", "content": "168cm", "keys": ["身高"]})
    story = lorebook_si.make_entry({
        "id": "s", "title": "身高", "content": "身高这件事说来话长。" * 40, "keys": ["身高"],
    })
    ranked = search_si.rank_entries([story, fact], "身高")
    assert ranked[0][2].id == "f", [(s, e.id) for s, _r, e in ranked]


def test_module_is_pure_no_sdk_no_io():
    """纯模块纪律：不 import sdk、不出现 ctx、不做 IO、零外部依赖。

    ⚠ 必须用 AST 判定而不是文本匹配：模块 docstring 本身就写着
    「不 import maibot_sdk、不出现 ctx」，文本包含判定会把自己的纪律
    声明当成违规（首版就这么假红了）。
    """
    import ast

    source = (PLUGIN_DIR / "search_si.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "re", "typing"}, f"引入了非标准库依赖：{imported}"

    # 名字层面：不许出现 ctx / open / 网络库调用
    banned_names = {"ctx", "open", "requests", "httpx", "jieba", "numpy", "Path"}
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    used |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not (used & banned_names), f"出现非纯模块用法：{sorted(used & banned_names)}"