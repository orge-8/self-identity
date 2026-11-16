# -*- coding: utf-8 -*-
"""规则切分批量导入纯模块（v1.9.0）：把整篇设定文档切成条目草稿。

纯模块纪律：不 import maibot_sdk、不出现 ctx、不做 IO、**零 LLM**。

════════════════════════════════════════════════════════════════════
为什么用规则切分替代 LLM 拆解
════════════════════════════════════════════════════════════════════

v1.6.0~v1.8.3 用模型拆文档，真机连续三轮翻车：
「模型返回空内容」→「思考耗尽预算」→「思考碎片被当成答案」。
每一轮都在给「让模型输出结构化 JSON」这件事打补丁，而用户的真实痛点
（检索命中率）一直没被碰到。

规则切分是**确定性**的：同样的输入永远得到同样的条目，不会扩写、
不会编造、不会漏字段。因此**不需要**防扩写校验、不需要段号溯源、
不需要重试与思考预算——那一整套复杂度直接消失。

════════════════════════════════════════════════════════════════════
三种切法（用户在导入界面选，实测素材不同构）
════════════════════════════════════════════════════════════════════

实测两份真实素材结构完全不同：
- ``鸣澜.txt``：前 7 行是「字段：值」（姓名/性别/身高/体重/年龄/生日/身份），
  后面是大段诞生叙事（最长单段 385 字）；
- ``鸣澜上班记.txt``：对话体，带「」引号，空行分隔。

所以不能只给一种切法：

1. ``field``  字段模式：识别「字段：值」行 → 一条目（标题=字段名，
   关键词=字段名）。**这是命中率最高的切法**——标题直接是「身高」，
   配合 search_si 的同义词表，「多高」能精确命中。
   非字段行按段落聚合成备查条目。
2. ``paragraph`` 段落模式：按非空行聚合到目标字数，适合叙事/对话体。
3. ``whole``   整篇模式：整篇存 1 条，适合「就是要全文备查」。

**长条目自动标备查**：超过 ``REFERENCE_MIN_CHARS`` 的条目
``searchable=False``——不参与打分检索（避免长文噪声），但可按标题取。
用户导入后仍可逐条改。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence, Tuple

#: 切分模式
MODE_FIELD = "field"
MODE_PARAGRAPH = "paragraph"
MODE_WHOLE = "whole"
IMPORT_MODES = (MODE_FIELD, MODE_PARAGRAPH, MODE_WHOLE)

#: 超过多少字的条目自动标为「备查」（不参与打分检索）。
#: 200 字是实测分界：档案字段条目普遍 < 80 字，叙事段普遍 > 180 字。
REFERENCE_MIN_CHARS = 200

#: 段落模式的目标聚合字数（软目标：累加到超过它就收一条）
PARAGRAPH_TARGET_CHARS = 200

#: 字段名最大长度：超过它就不认为是「字段：值」，而是正文里的冒号。
#: 实测「她张了张嘴。一声几乎听不见的…：」这种叙事行也含冒号，
#: 不限制字段名长度会把叙事误判成字段条目（探针里真出现过）。
MAX_FIELD_NAME_CHARS = 6

#: 字段行的最大长度：太长的行即使有冒号也不是档案字段
MAX_FIELD_LINE_CHARS = 120

#: 单条正文上限（与设定库条目上限一致，超出截断并标记）
MAX_CONTENT_CHARS = 20000

#: 标题上限
MAX_TITLE_CHARS = 60

#: 「字段：值」的分隔符（半角/全角冒号都要认）
_RE_FIELD = re.compile(r"^\s*([^：:]{1,%d})\s*[：:]\s*(.+)$" % MAX_FIELD_NAME_CHARS)

#: 叙事/对话行里常见的「说：」形态——不是档案字段，排除掉
_NON_FIELD_SUFFIX = ("说", "道", "问", "答", "喊", "叫", "想", "呢喃", "开口")


@dataclass
class DraftEntry:
    """一条导入草稿（未落盘，交给前端过目后一键入库或逐条保存）。"""

    title: str = ""
    content: str = ""
    keys: List[str] = field(default_factory=list)
    #: 是否参与打分检索（长条目自动 False = 备查）
    searchable: bool = True
    #: 切分来源说明，供审阅时判断「这条怎么来的」
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "content": self.content,
            "keys": list(self.keys),
            "searchable": self.searchable,
            "note": self.note,
            # 与既有草稿消费口径对齐：新建态 id 为空，保存时分配
            "id": "",
            "constant": False,
            "enabled": True,
        }


@dataclass
class ImportResult:
    """一次导入的切分结果。"""

    drafts: List[DraftEntry] = field(default_factory=list)
    #: 因超出条数上限被丢弃的条数
    truncated: int = 0
    #: 跳过的空行/无效行数
    skipped: int = 0
    mode: str = MODE_FIELD

    def to_payload(self) -> Dict[str, Any]:
        return {
            "drafts": [draft.to_dict() for draft in self.drafts],
            "count": len(self.drafts),
            "truncated": self.truncated,
            "skipped": self.skipped,
            "mode": self.mode,
            "reference_count": sum(1 for d in self.drafts if not d.searchable),
        }


def split_lines(document: str) -> List[str]:
    """按**非空行**切分（去首尾空白）。

    ★ 为什么按非空行而不是空行：实测 ``鸣澜.txt`` 全篇 35 行**没有空行**，
    按空行切会把整篇当 1 段，字段与叙事混在一起。
    ``鸣澜上班记.txt`` 的空行里还有孤立空格（``" "``），
    必须先 strip 再判空，否则会把空格行当内容。
    """
    lines: List[str] = []
    for raw in str(document or "").splitlines():
        line = raw.strip()
        if line:
            lines.append(line)
    return lines


def _is_field_line(line: str) -> Tuple[str, str] | None:
    """判断是否「字段：值」行，返回 (字段名, 值) 或 None。

    排除叙事里的「她说：」「呢喃：」——它们语法上像字段，语义上不是。
    """
    matched = _RE_FIELD.match(line)
    if not matched:
        return None
    if len(line) > MAX_FIELD_LINE_CHARS:
        return None
    name = matched.group(1).strip()
    value = matched.group(2).strip()
    if not name or not value:
        return None
    if any(name.endswith(suffix) for suffix in _NON_FIELD_SUFFIX):
        return None
    # 字段名里带句末标点 ⇒ 是叙事句子，不是字段
    if any(mark in name for mark in "。！？，、；"):
        return None
    return name, value


def _make_draft(
    title: str,
    content: str,
    keys: Sequence[str],
    *,
    reference_chars: int,
    note: str,
) -> DraftEntry:
    """构造草稿并按长度决定是否备查。"""
    body = str(content or "").strip()[:MAX_CONTENT_CHARS]
    return DraftEntry(
        title=str(title or "").strip()[:MAX_TITLE_CHARS] or "未命名",
        content=body,
        keys=[str(k).strip() for k in keys if str(k).strip()],
        searchable=len(body) <= max(1, int(reference_chars or REFERENCE_MIN_CHARS)),
        note=note,
    )


def import_field_mode(
    document: str,
    *,
    max_entries: int,
    reference_chars: int = REFERENCE_MIN_CHARS,
) -> ImportResult:
    """字段模式：「字段：值」→ 一条目；其余按段落聚合成备查条目。

    这是**推荐切法**：档案字段切出来的条目标题就是「身高」「体重」，
    配合 search_si 同义词表命中率最高（实测 6/6）。
    """
    result = ImportResult(mode=MODE_FIELD)
    buffer: List[str] = []

    def flush_buffer() -> None:
        if not buffer:
            return
        text = "\n".join(buffer)
        buffer.clear()
        if len(result.drafts) >= max_entries:
            result.truncated += 1
            return
        result.drafts.append(
            _make_draft(
                "设定正文",
                text,
                ("设定",),
                reference_chars=reference_chars,
                note="非字段段落聚合（长文自动备查）",
            )
        )

    for line in split_lines(document):
        parsed = _is_field_line(line)
        if parsed is None:
            buffer.append(line)
            # 叙事段落累积到目标字数就收一条，避免攒成超长条目
            if sum(len(x) for x in buffer) >= PARAGRAPH_TARGET_CHARS:
                flush_buffer()
            continue
        flush_buffer()
        name, value = parsed
        if len(result.drafts) >= max_entries:
            result.truncated += 1
            continue
        result.drafts.append(
            _make_draft(
                name,
                value,
                (name,),
                reference_chars=reference_chars,
                note="字段行（标题=字段名，检索命中率最高）",
            )
        )
    flush_buffer()
    return result


def import_paragraph_mode(
    document: str,
    *,
    max_entries: int,
    reference_chars: int = REFERENCE_MIN_CHARS,
    target_chars: int = PARAGRAPH_TARGET_CHARS,
) -> ImportResult:
    """段落模式：按非空行聚合到目标字数，适合叙事/对话体。"""
    result = ImportResult(mode=MODE_PARAGRAPH)
    target = max(20, int(target_chars or PARAGRAPH_TARGET_CHARS))
    buffer: List[str] = []
    index = 0

    def flush() -> None:
        nonlocal index
        if not buffer:
            return
        text = "\n".join(buffer)
        buffer.clear()
        if len(result.drafts) >= max_entries:
            result.truncated += 1
            return
        index += 1
        # 标题取首行前若干字，便于审阅时认出这是哪一段
        head = text.splitlines()[0][:20]
        result.drafts.append(
            _make_draft(
                f"第{index}段·{head}",
                text,
                ("设定",),
                reference_chars=reference_chars,
                note=f"段落聚合（目标 {target} 字）",
            )
        )

    for line in split_lines(document):
        buffer.append(line)
        if sum(len(x) for x in buffer) >= target:
            flush()
    flush()
    return result


def import_whole_mode(
    document: str,
    *,
    max_entries: int,
    reference_chars: int = REFERENCE_MIN_CHARS,
    title: str = "",
) -> ImportResult:
    """整篇模式：整篇存 1 条（默认备查，供按标题取全文）。"""
    del max_entries  # 整篇模式恒 1 条，上限不适用
    result = ImportResult(mode=MODE_WHOLE)
    lines = split_lines(document)
    if not lines:
        result.skipped = 1
        return result
    text = "\n".join(lines)
    # 标题优先用调用方给的；否则取首行（常见是《标题》或第一个字段）
    guess = title.strip() or lines[0][:MAX_TITLE_CHARS]
    result.drafts.append(
        _make_draft(
            guess,
            text,
            ("设定", "全文"),
            reference_chars=reference_chars,
            note="整篇导入（长文默认备查，可按标题取全文）",
        )
    )
    return result


def import_document(
    document: str,
    *,
    mode: str = MODE_FIELD,
    max_entries: int = 60,
    reference_chars: int = REFERENCE_MIN_CHARS,
    title: str = "",
) -> ImportResult:
    """切分入口：按 mode 分派到三种切法。

    非法 mode 回落到字段模式（宽松，不因为前端传错就整个失败）。
    """
    text = str(document or "").strip()
    normalized_mode = str(mode or MODE_FIELD).strip().lower()
    if normalized_mode not in IMPORT_MODES:
        normalized_mode = MODE_FIELD
    limit = max(1, int(max_entries or 1))
    if not text:
        result = ImportResult(mode=normalized_mode)
        result.skipped = 1
        return result
    if normalized_mode == MODE_PARAGRAPH:
        return import_paragraph_mode(
            text, max_entries=limit, reference_chars=reference_chars
        )
    if normalized_mode == MODE_WHOLE:
        return import_whole_mode(
            text, max_entries=limit, reference_chars=reference_chars, title=title
        )
    return import_field_mode(text, max_entries=limit, reference_chars=reference_chars)


__all__ = [
    "MODE_FIELD",
    "MODE_PARAGRAPH",
    "MODE_WHOLE",
    "IMPORT_MODES",
    "REFERENCE_MIN_CHARS",
    "PARAGRAPH_TARGET_CHARS",
    "MAX_FIELD_NAME_CHARS",
    "DraftEntry",
    "ImportResult",
    "split_lines",
    "import_field_mode",
    "import_paragraph_mode",
    "import_whole_mode",
    "import_document",
]