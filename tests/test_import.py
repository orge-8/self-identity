# -*- coding: utf-8 -*-
"""import_si 规则切分批量导入用例（v1.9.0）。

════════════════════════════════════════════════════════════════════
为什么从 LLM 拆解换成规则切分
════════════════════════════════════════════════════════════════════

v1.6.0~v1.8.3 用模型拆文档，真机连续三轮翻车：
「模型返回空内容」→「思考耗尽预算」→「思考碎片被当成答案」。
每一轮都在给「让模型输出结构化 JSON」这件事打补丁（防扩写校验、
段号溯源、重试、思考预算、reasoning 兜底、形态判定……），
而用户的真实痛点（**检索命中率**）一直没被碰到。

规则切分是确定性的：同输入同输出，不扩写、不编造、不漏字段。
⇒ 上面那一整套复杂度**在原理上不需要存在**。

本文件的核心断言是 ``test_split_is_deterministic`` 与
``test_no_fabrication_possible``：前者钉确定性，后者钉「产出必为原文子串」
——这两条正是 LLM 方案永远做不到、也是当初三轮翻车的根源。

素材口径来自两份真实文件（结构完全不同，所以必须给三种切法）：
- 档案体：前若干行「字段：值」，后面是大段叙事，**全篇没有空行**；
- 对话体：带「」引号，空行分隔，且空行里可能只有空格。
"""
# pylint: disable=missing-docstring

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import List

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG_NAME = "self_identity_import_under_test"


def _load_plugin_package() -> types.ModuleType:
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
import_si = MODULE.import_si
lorebook_si = MODULE.lorebook_si
search_si = MODULE.search_si


#: 档案体素材：7 个字段行 + 一段长叙事（**无空行**，复刻真实文件结构）
NARRATIVE = (
    "那天夜里下着雨，电台的信号塔第一次亮起灯。她把手放在调谐旋钮上，"
    "听见远处有人喊她的名字，声音穿过雨幕，像从另一个频率传来。"
)
#: ⚠ 叙事段必须**明显超过** REFERENCE_MIN_CHARS(200) 才会被标备查。
#: 单段 61 字 ×3 = 183 字够不到阈值（首版素材写错，导致「长叙事应备查」假红）。
#: ×5 = 305 字，同时也让段落模式能切出多条（目标 60 字时约 5~6 条）。
FIELD_DOC = (
    "姓名：鸣澜\n"
    "性别：女\n"
    "身高：168cm\n"
    "体重：52kg\n"
    "年龄：22 岁\n"
    "生日：8 月 13 日\n"
    "身份：共鸣电台的无线电技术员\n"
    + NARRATIVE * 5
)

#: 对话体素材：空行分隔，且空行里只有空格（真实文件里出现过）
DIALOG_DOC = (
    "「频率对上了吗」她问。\n"
    " \n"
    "「对上了。」耳机里传来回答。\n"
    "\n"
    "她笑了笑，把音量调低了一格。\n"
)


# ══════════════════════════════════════════════════════════════ 行切分


def test_split_lines_uses_nonempty_lines_not_blank_blocks():
    """★ 真实素材坑：档案体全篇无空行，按空行切会把整篇当 1 段。"""
    lines = import_si.split_lines(FIELD_DOC)
    assert len(lines) == 8, f"应切出 7 字段 + 1 叙事行，实际 {len(lines)}"
    assert lines[0] == "姓名：鸣澜"
    # 只有空格的行必须被当空行丢掉
    assert import_si.split_lines(DIALOG_DOC) == [
        "「频率对上了吗」她问。", "「对上了。」耳机里传来回答。", "她笑了笑，把音量调低了一格。",
    ]
    assert import_si.split_lines("") == []
    assert import_si.split_lines("   \n \n\t\n") == []
    assert import_si.split_lines(None) == []


# ══════════════════════════════════════════════════════════════ 字段模式


def test_field_mode_titles_are_field_names():
    result = import_si.import_field_mode(FIELD_DOC, max_entries=60)
    titles = [d.title for d in result.drafts]
    assert titles[:7] == ["姓名", "性别", "身高", "体重", "年龄", "生日", "身份"], titles
    # 字段条目的关键词就是字段名（配合 search_si 命中率最高）
    assert result.drafts[2].keys == ["身高"]
    assert result.drafts[2].content == "168cm"
    assert result.mode == "field"


def test_field_mode_narrative_becomes_reference():
    result = import_si.import_field_mode(FIELD_DOC, max_entries=60)
    narrative_drafts = [d for d in result.drafts if d.title == "设定正文"]
    assert narrative_drafts, "叙事段落没有被聚合成条目"
    assert all(not d.searchable for d in narrative_drafts), "长叙事应自动标备查"
    assert result.to_payload()["reference_count"] == len(narrative_drafts)
    # 短字段条目仍是命中层
    assert all(d.searchable for d in result.drafts if d.title in ("身高", "体重"))


def test_field_mode_does_not_mistake_dialogue_for_field():
    """★ 探针里真出现过：叙事行也含冒号，不限制就会误判成字段。"""
    doc = (
        "她说：「要袋子吗」\n"
        "他呢喃：太晚了\n"
        "她张了张嘴。一声几乎听不见的叹息：算了\n"
        + "这是一段很长的叙述文字，里面也有冒号：但它显然不是一个档案字段，因为字段名太长了。\n"
        "身高：168cm\n"
    )
    result = import_si.import_field_mode(doc, max_entries=60)
    titles = [d.title for d in result.drafts]
    assert "身高" in titles
    for bad in ("她说", "他呢喃"):
        assert bad not in titles, f"对话行被误判成字段：{titles}"
    # 字段名带句末标点 / 超长字段名都不算字段
    assert not any("。" in t for t in titles), titles
    assert all(len(t) <= import_si.MAX_FIELD_NAME_CHARS or t == "设定正文" for t in titles), titles


def test_field_mode_accepts_both_colon_widths():
    result = import_si.import_field_mode("身高:168cm\n体重：52kg", max_entries=10)
    assert {d.title for d in result.drafts} == {"身高", "体重"}


def test_field_mode_respects_max_entries_and_reports_truncation():
    result = import_si.import_field_mode(FIELD_DOC, max_entries=3)
    assert len(result.drafts) == 3
    assert result.truncated > 0, "被丢弃的条数必须外显，不能静默截断"


# ══════════════════════════════════════════════════════════════ 段落 / 整篇模式


def test_paragraph_mode_aggregates_to_target():
    # ⚠ 素材必须是**多行**：档案体的叙事是一整行 305 字，
    # 段落模式按行聚合、不拆行内句子 ⇒ 单行素材永远只出 1 条（首版假红根因）。
    multiline = "\n".join([NARRATIVE] * 5)
    result = import_si.import_paragraph_mode(multiline, max_entries=60, target_chars=60)
    assert result.mode == "paragraph"
    assert len(result.drafts) >= 2, [len(d.content) for d in result.drafts]
    assert all(d.title.startswith("第") and "段·" in d.title for d in result.drafts)
    # 每条聚合到目标字数附近（软目标：单行 61 字 ≥ 60 ⇒ 一行一条）
    assert all(len(d.content) >= 60 for d in result.drafts)
    # 段落模式不识别字段（与字段模式的本质区别）
    field_result = import_si.import_paragraph_mode(FIELD_DOC, max_entries=60, target_chars=60)
    assert "身高" not in [d.title for d in field_result.drafts]


def test_paragraph_mode_does_not_split_within_a_line():
    """已知边界（写进用例免得被当 bug）：段落模式不拆行内句子。

    一整行 305 字就是 1 条。要更细的粒度请用户把文档分行，
    或改用字段模式。**不在这里做句子切分**——那会引入标点歧义
    （「」引号、省略号、小数点），与「规则越少越好排查」的定位冲突。
    """
    single_line = NARRATIVE * 5
    result = import_si.import_paragraph_mode(single_line, max_entries=60, target_chars=60)
    assert len(result.drafts) == 1
    assert len(result.drafts[0].content) == len(single_line)


def test_paragraph_mode_handles_dialogue_doc():
    result = import_si.import_paragraph_mode(DIALOG_DOC, max_entries=60, target_chars=20)
    assert result.drafts
    joined = "\n".join(d.content for d in result.drafts)
    assert "频率对上了吗" in joined and "把音量调低了一格" in joined


def test_whole_mode_is_single_entry_with_given_title():
    result = import_si.import_whole_mode(FIELD_DOC, max_entries=60, title="鸣澜设定全文")
    assert result.mode == "whole" and len(result.drafts) == 1
    draft = result.drafts[0]
    assert draft.title == "鸣澜设定全文"
    assert draft.searchable is False, "整篇长文默认备查"
    assert "姓名：鸣澜" in draft.content and NARRATIVE[:10] in draft.content
    # 不给标题时取首行
    auto = import_si.import_whole_mode(FIELD_DOC, max_entries=60)
    assert auto.drafts[0].title == "姓名：鸣澜"


def test_whole_mode_short_doc_stays_searchable():
    result = import_si.import_whole_mode("身高：168cm", max_entries=60, title="短设定")
    assert result.drafts[0].searchable is True, "短文档不该被标备查"


def test_reference_threshold_is_configurable():
    """备查阈值可调：调大后原本备查的条目回到命中层。"""
    strict = import_si.import_whole_mode(FIELD_DOC, max_entries=60, reference_chars=200)
    loose = import_si.import_whole_mode(FIELD_DOC, max_entries=60, reference_chars=2000)
    assert strict.drafts[0].searchable is False
    assert loose.drafts[0].searchable is True


# ══════════════════════════════════════════════════════════════ 分派与边界


def test_import_document_dispatches_and_falls_back():
    for mode in import_si.IMPORT_MODES:
        result = import_si.import_document(FIELD_DOC, mode=mode, max_entries=60)
        assert result.mode == mode
    # 非法 mode 宽松回落字段模式（前端传错不该整个失败）
    assert import_si.import_document(FIELD_DOC, mode="不存在").mode == "field"
    assert import_si.import_document(FIELD_DOC, mode="").mode == "field"
    assert import_si.import_document(FIELD_DOC, mode="FIELD").mode == "field"  # 大小写不敏感


def test_import_document_empty_returns_skipped():
    for mode in import_si.IMPORT_MODES:
        result = import_si.import_document("   ", mode=mode)
        assert result.drafts == [] and result.skipped == 1
        assert result.to_payload()["count"] == 0


def test_payload_shape_matches_frontend_contract():
    payload = import_si.import_document(FIELD_DOC, mode="field", max_entries=60).to_payload()
    assert set(payload) == {"drafts", "count", "truncated", "skipped", "mode", "reference_count"}
    draft = payload["drafts"][0]
    # 与既有 save 口径对齐：新建态 id 空、constant False、enabled True
    assert set(draft) == {"title", "content", "keys", "searchable", "note", "id", "constant", "enabled"}
    assert draft["id"] == "" and draft["constant"] is False and draft["enabled"] is True


def test_every_draft_can_be_saved_as_entry():
    """★ 端到端：切出来的每条草稿都必须能直接存进世界书（含无关键词的）。"""
    for mode in import_si.IMPORT_MODES:
        result = import_si.import_document(FIELD_DOC, mode=mode, max_entries=60)
        for draft in result.drafts:
            entry = lorebook_si.make_entry(draft.to_dict())
            assert entry.title and entry.content
            assert entry.searchable == draft.searchable


def test_field_mode_output_actually_improves_recall():
    """★ 换方案的收益验证：字段切法 + 同义词检索，6 问法必须命中。

    这条是「为什么选 field 作推荐切法」的证据，不是形式断言。
    """
    result = import_si.import_document(FIELD_DOC, mode="field", max_entries=60)
    entries = [lorebook_si.make_entry(d.to_dict()) for d in result.drafts]
    table = search_si.build_synonym_table()
    cases = (
        ("澜姐，你多高？", "身高"), ("你多重啊", "体重"), ("你叫什么名字", "姓名"),
        ("你多大了", "年龄"), ("你是做什么工作的", "身份"), ("你的生日是哪天", "生日"),
    )
    for query, expected in cases:
        ranked = search_si.rank_entries(entries, query, table=table)
        assert ranked and ranked[0][2].title == expected, (
            f"「{query}」命中 {[e.title for _s, _r, e in ranked][:3]}，期望 {expected}"
        )
        assert ranked[0][0] >= 15.0


# ══════════════════════════════════════════════════════════════ 核心收益断言


def test_split_is_deterministic():
    """★ 确定性：同输入跑 10 次，产出逐字节相同（LLM 方案做不到）。"""
    for mode in import_si.IMPORT_MODES:
        baseline = import_si.import_document(FIELD_DOC, mode=mode, max_entries=60).to_payload()
        for _ in range(10):
            assert import_si.import_document(FIELD_DOC, mode=mode, max_entries=60).to_payload() == baseline


def test_no_fabrication_possible():
    """★ 不编造：每条草稿的正文必须是原文的子串（逐条校验，不是抽查）。

    这是规则切分相对 LLM 拆解的**结构性优势**：没有生成步骤，
    所以「防扩写校验」「段号溯源」那套东西不需要存在。
    """
    normalized_source = FIELD_DOC.replace("\r\n", "\n")
    for mode in import_si.IMPORT_MODES:
        result = import_si.import_document(FIELD_DOC, mode=mode, max_entries=60)
        for draft in result.drafts:
            for line in draft.content.splitlines():
                assert line in normalized_source, f"{mode} 产出了原文没有的内容：{line[:40]}"


def test_content_and_title_caps_are_enforced():
    huge = "字段：" + "长" * (import_si.MAX_CONTENT_CHARS + 500)
    result = import_si.import_document(huge, mode="whole", max_entries=60, title="标" * 200)
    draft = result.drafts[0]
    assert len(draft.content) <= import_si.MAX_CONTENT_CHARS
    assert len(draft.title) <= import_si.MAX_TITLE_CHARS
    # 截断后的正文仍必须是合法条目（能存）
    lorebook_si.make_entry(draft.to_dict())


def test_module_is_pure_no_sdk_no_io():
    """纯模块纪律（AST 判定：docstring 里会提到这些词，文本匹配会假红）。"""
    import ast

    tree = ast.parse((PLUGIN_DIR / "import_si.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "re", "dataclasses", "typing"}, imported
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    used |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not (used & {"ctx", "open", "requests", "httpx", "Path"}), sorted(used)


def test_llm_draft_module_is_gone():
    """反向验证：LLM 拆解模块与它的复杂度不该以任何形式回来。"""
    assert not (PLUGIN_DIR / "draft_si.py").exists()
    assert not hasattr(MODULE, "draft_si")
    source = (PLUGIN_DIR / "import_si.py").read_text(encoding="utf-8")
    import ast

    tree = ast.parse(source)
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    for dead in ("suggest_max_tokens", "suggest_entry_limit", "validate_drafts", "reasoning_fallback_text"):
        assert dead not in names, f"LLM 时代的辅助函数复活了：{dead}"