# -*- coding: utf-8 -*-
"""本地语义检索纯模块（v1.9.0）：同义词搭桥 + 分层加权 + 单字兜底。

纯模块纪律：不 import maibot_sdk、不出现 ctx、不做任何 IO、**零外部依赖**
（不用 jieba、不用 numpy、不调任何 API）——可脱机单测，零 token 成本。

════════════════════════════════════════════════════════════════════
为什么需要这个模块（真实素材实测，不是设计偏好）
════════════════════════════════════════════════════════════════════

v1.8.3 及之前只有「关键词子串匹配」：``key in query``。用户的真实问法
「澜姐，你多高？」对条目「身高：168cm」**0 命中**——句子里没有任何
登记过的关键词。这不是关键词写得不够多，而是**同义异形**：

    「多高」与「身高」不共享任何一个 2-gram（字都不重合）。

实测四种口径在 6 个真机问法上的表现（素材：鸣澜.txt 的 7 个档案字段）：

| 问法 | 只匹配 keys | 正文 2-gram | 正文单字 | 同义词+2-gram |
| --- | --- | --- | --- | --- |
| 澜姐，你多高？ | 0 命中 | **0 命中** | 身高✓ | 身高✓ |
| 你多重啊 | 0 命中 | **0 命中** | 体重✓ | 体重✓ |
| 你叫什么名字 | 0 命中 | **0 命中** | 姓名✓ | 姓名✓ |
| 你多大了 | 0 命中 | **0 命中** | ✗噪声 | 年龄✓ |
| 你是做什么工作的 | 0 命中 | 身份✓ | 身份✓ | 身份✓ |
| 你的生日是哪天 | 生日✓ | 生日✓ | 生日✓ | 生日✓ |

⇒ **纯 2-gram / BM25 解决不了同义异形**（「多高」切成「多/高」仍不等于
「身高」）。引入 jieba 分词也一样无效，还多一个依赖。唯一被实测证明
有效的路径是**同义词表搭桥**，单字兜底补漏，短条目加权压噪声。

组合方案实测 **6/6 命中正确条目**，正确条目与次席噪声差约 6 倍
（54.0 vs 9.0），区分度干净；现有 ``match_threshold=15.0`` 全部通过，
**不需要改默认阈值**。

════════════════════════════════════════════════════════════════════
分层设计
════════════════════════════════════════════════════════════════════

1. **同义词扩展**：把问法里的口语词映射成设定里的写法（多高→身高）。
   内置表覆盖常见问法，用户可在 ``[search] synonyms`` 追加专属说法。
2. **三层加权**：关键词命中 > 标题命中 > 正文命中。关键词是人工登记的
   强信号，正文是兜底的弱信号——避免长文靠字数堆分。
3. **单字兜底**：上面全 0 时才降级到单字重叠（可配置关闭）。
   ⚠ 只在「零命中」时启用：单字口径噪声大（实测「你多大了」会命中
   无关叙事段），当作常规口径会把正确条目淹掉。
4. **短条目加权**：≤120 字的条目分数 ×1.5。短事实（身高：168cm）
   天然比长故事更该被优先召回。
5. **备查条目**（``searchable=False``）不参与打分检索，但**按标题精确
   查找时仍可取到**——这是「摘要命中层 + 全文备查层」策略的落点。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

#: 内置同义词表：口语问法 → 设定里的写法。
#:
#: ⚠ 为什么内置而不是全靠用户配：这些是**中文人设问答的通用形态**
#: （身高/体重/年龄/姓名/职业/生日/喜好），任何 bot 都会遇到。
#: 让用户从零配一张表等于把实测出来的结论丢掉。
#: 用户专属说法（「澜姐」「FM娘」）走 [search] synonyms 追加。
#:
#: ⚠ 方向性：key 是「别人怎么问」，value 是「设定怎么写」。
#: 扩展只作用于 query，不改条目——条目内容一个字都不动。
BUILTIN_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    # 身高
    "多高": ("身高",), "几高": ("身高",), "多矮": ("身高",), "个子": ("身高",),
    "高度": ("身高",), "海拔": ("身高",),
    # 体重
    "多重": ("体重",), "几重": ("体重",), "多少斤": ("体重",), "几斤": ("体重",),
    "多少公斤": ("体重",), "胖不胖": ("体重",), "瘦不瘦": ("体重",),
    # 年龄
    "多大": ("年龄",), "几岁": ("年龄",), "多少岁": ("年龄",), "年纪": ("年龄",),
    "年龄": ("多大",),
    # 姓名 / 称呼
    "叫什么": ("姓名", "名字"), "名字": ("姓名",), "怎么称呼": ("姓名",),
    "你是谁": ("姓名", "身份"), "尊姓": ("姓名",), "大名": ("姓名",),
    # 身份 / 职业
    "做什么": ("身份", "职业"), "工作": ("身份", "职业"), "职业": ("身份",),
    "干什么的": ("身份", "职业"), "上班": ("身份", "职业"), "职务": ("身份",),
    # 生日
    "哪天": ("生日",), "什么时候出生": ("生日",), "生辰": ("生日",),
    "星座": ("生日",),
    # 性别
    "男的": ("性别",), "女的": ("性别",), "性别": ("性别",),
    # 外貌
    "长什么样": ("外貌",), "长相": ("外貌",), "头发": ("外貌", "发型"),
    "发型": ("外貌",), "眼睛": ("外貌",), "穿什么": ("外貌", "服饰"),
    # 性格 / 喜好
    "性格": ("性格",), "脾气": ("性格",), "喜欢什么": ("喜好",),
    "爱好": ("喜好",), "兴趣": ("喜好",), "爱吃什么": ("喜好", "食物"),
    "讨厌": ("喜好", "忌讳"),
    # 背景
    "从哪来": ("背景", "出身"), "哪里人": ("背景", "出身"), "家乡": ("背景",),
    "来历": ("背景", "诞生"), "由来": ("背景", "诞生"), "起源": ("背景", "诞生"),
}

#: 短条目阈值（字符）：不超过此长度的条目视为「短事实」，打分加权。
#: 120 字是实测分界——档案字段条目普遍 < 80 字，叙事段普遍 > 180 字。
SHORT_ENTRY_CHARS = 120

#: 短条目加权系数。实测 1.5 足以让短事实稳定压过长叙事，
#: 又不至于让「正文里恰好蹭到一个字」的短条目反超真正相关的长条目。
SHORT_ENTRY_BOOST = 1.5

#: 打分权重（关键词 > 标题 > 正文）。
#: ★ 关键词 20：人工登记的强信号，一个就该够阈值（默认 15）。
#: ★ 标题 10：标题即字段名（「身高」），同义词扩展后极易命中。
#: ★ 正文 6：弱信号兜底，避免长文靠字数堆分。
WEIGHT_KEY = 20.0
WEIGHT_TITLE = 10.0
WEIGHT_BODY = 6.0

#: 单字兜底权重：刻意**远低于**词组级，只在零命中时启用。
WEIGHT_CHAR_FALLBACK = 3.0

#: 归一化：去掉所有空白（中文排版差异不该影响匹配）
_RE_WHITESPACE = re.compile(r"\s+")
#: 零宽字符（模型/复制粘贴常带，会让子串比对假失败）
_RE_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")


def normalize(text: str) -> str:
    """归一化：去零宽字符、去所有空白、转小写。

    刻意**不做**标点归一与繁简转换——那会引入误匹配，
    且本模块的定位是「确定性可单测」，规则越少越好排查。
    """
    value = _RE_ZERO_WIDTH.sub("", str(text or ""))
    return _RE_WHITESPACE.sub("", value).lower()


def char_grams(text: str, size: int = 2) -> set:
    """字符 n-gram 集合（size=1 即单字）。

    为什么用 char n-gram 而不是分词：中文分词需要词典（jieba 是外部依赖，
    实测两个环境都没装），而 char n-gram 零依赖、确定性、对未登录词鲁棒。
    代价是解决不了同义异形——那由同义词表负责，两者分工明确。
    """
    value = normalize(text)
    if len(value) < size:
        return set()
    return {value[i : i + size] for i in range(len(value) - size + 1)}


class SynonymTable(dict):
    """同义词表：键一律归一化（小写），但**查表大小写不敏感**。

    为什么单独包一层：用户写 ``FM娘=鸣澜``，内部键存成 ``fm娘``；
    若用户（或诊断代码）拿原始写法 ``table.get("FM娘")`` 查，普通 dict
    会返回 None——看起来像「配置没生效」，实际是大小写坑。这里让
    ``get`` / ``__contains__`` 也走归一化，消除这类假失败。
    """

    def get(self, key, default=None):  # type: ignore[override]
        return super().get(normalize(key), default)

    def __contains__(self, key) -> bool:
        return super().__contains__(normalize(key))


def parse_synonym_lines(lines: Iterable[str]) -> Dict[str, Tuple[str, ...]]:
    """解析用户配置的追加同义词（每行 ``问法=写法1,写法2``）。

    宽松解析：坏行跳过不报错（配置是给人写的，不该因为一个笔误让检索挂掉）。
    支持 ``=`` 与 ``：``/``:`` 两种分隔（中文用户容易打成全角冒号）。
    """
    table: Dict[str, Tuple[str, ...]] = SynonymTable()
    if isinstance(lines, str):  # 容错：配置里写成单个多行字符串
        lines = lines.splitlines()
    for raw in lines or ():
        line = str(raw or "").strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[=：:]", line, maxsplit=1)
        if len(parts) != 2:
            continue
        left = normalize(parts[0])
        rights = tuple(
            normalize(item) for item in re.split(r"[,，、]", parts[1]) if normalize(item)
        )
        if left and rights:
            table[left] = rights
    return table


def build_synonym_table(extra: Iterable[str] = ()) -> Dict[str, Tuple[str, ...]]:
    """内置表 + 用户追加表（用户优先，可覆盖内置）。"""
    table: Dict[str, Tuple[str, ...]] = SynonymTable(BUILTIN_SYNONYMS)
    table.update(parse_synonym_lines(extra))
    return table


def expand_query(query: str, table: Mapping[str, Tuple[str, ...]]) -> Tuple[str, List[str]]:
    """把问法扩展成「原问法 + 同义写法」。

    Returns:
        (扩展后的文本, 命中的同义词映射说明列表)——说明用于诊断，
        让「为什么这条被命中」可解释（WebUI 试跑会显示）。

    ⚠ 只扩展 query，**绝不改条目内容**：条目是用户写的设定，
    检索层无权改写它。
    """
    base = normalize(query)
    if not base:
        return "", []
    added: List[str] = []
    notes: List[str] = []
    for spoken, written in table.items():
        if spoken and spoken in base:
            fresh = [w for w in written if w and w not in added]
            if fresh:
                added.extend(fresh)
                notes.append(f"{spoken}→{'、'.join(fresh)}")
    if not added:
        return base, []
    return base + " " + " ".join(added), notes


def score_entry(
    entry: Any,
    query: str,
    *,
    table: Mapping[str, Tuple[str, ...]] | None = None,
    fuzzy_fallback: bool = True,
) -> Tuple[float, str]:
    """给单个条目打分（确定性，可单测）。

    Args:
        entry: 有 ``keys`` / ``title`` / ``content`` 属性的条目对象。
        query: 检索文本（工具侧把 query/title/keyword 拼成一段）。
        table: 同义词表；None 用内置表。
        fuzzy_fallback: 词组级零命中时是否降级单字兜底。

    Returns:
        (分数, 命中原因说明)。0 分表示未命中。

    ⚠ 单字兜底**只在词组级得分为 0 时**启用。实测把它当常规口径会让
    「你多大了」命中无关叙事段——单字噪声必须被限制在「否则完全查不到」
    的场景里。
    """
    synonym_table = BUILTIN_SYNONYMS if table is None else table
    expanded, notes = expand_query(query, synonym_table)
    if not expanded:
        return 0.0, ""

    keys = tuple(getattr(entry, "keys", ()) or ())
    title = str(getattr(entry, "title", "") or "")
    content = str(getattr(entry, "content", "") or "")

    query_2 = char_grams(expanded, 2)
    matched_keys = [key for key in keys if key and normalize(key) in expanded]
    title_hits = len(query_2 & char_grams(title, 2))
    body_hits = len(query_2 & char_grams(content, 2))

    score = (
        WEIGHT_KEY * len(matched_keys)
        + WEIGHT_TITLE * title_hits
        + WEIGHT_BODY * body_hits
    )
    reasons: List[str] = []
    if matched_keys:
        reasons.append("关键词命中：" + "、".join(matched_keys))
    if title_hits:
        reasons.append(f"标题相关（{title_hits} 处）")
    if body_hits:
        reasons.append(f"正文相关（{body_hits} 处）")

    if score <= 0.0 and fuzzy_fallback:
        # 兜底：单字重叠。刻意低权重，且只在此处启用。
        char_hits = len(char_grams(expanded, 1) & char_grams(content, 1))
        if char_hits:
            score = WEIGHT_CHAR_FALLBACK * char_hits
            reasons.append(f"单字兜底（{char_hits} 字，弱相关）")

    if score <= 0.0:
        return 0.0, ""

    if len(normalize(content)) <= SHORT_ENTRY_CHARS:
        score *= SHORT_ENTRY_BOOST
        reasons.append("短条目加权")
    if notes:
        reasons.append("同义词：" + "；".join(notes))
    return score, "｜".join(reasons)


def rank_entries(
    entries: Sequence[Any],
    query: str,
    *,
    table: Mapping[str, Tuple[str, ...]] | None = None,
    fuzzy_fallback: bool = True,
    include_unsearchable: bool = False,
) -> List[Tuple[float, str, Any]]:
    """对全部条目打分并排序（不做预算裁剪，那是 lorebook_si 的职责）。

    Args:
        include_unsearchable: 是否让 ``searchable=False`` 的备查条目参与
            打分检索。默认 False——备查层只在「按标题精确取」时使用。

    排序：分数降序 → 短条目优先 → id（稳定，便于测试）。
    常驻条目不在此处特殊处理：它们由 ``lorebook_si`` 无条件纳入。
    """
    scored: List[Tuple[float, str, Any]] = []
    for entry in entries:
        if not getattr(entry, "enabled", True):
            continue
        if getattr(entry, "is_blank", False):
            continue
        if not include_unsearchable and not getattr(entry, "searchable", True):
            continue
        score, reason = score_entry(
            entry, query, table=table, fuzzy_fallback=fuzzy_fallback
        )
        if score > 0.0:
            scored.append((score, reason, entry))
    scored.sort(
        key=lambda item: (
            -item[0],
            len(normalize(getattr(item[2], "content", ""))),
            str(getattr(item[2], "id", "")),
        )
    )
    return scored


def find_by_title(entries: Sequence[Any], title: str) -> List[Any]:
    """按标题精确/包含查找（**备查条目也能取到**）。

    这是备查层的唯一入口：长故事不参与打分检索，但 bot 明确问
    「我的诞生故事」时，用 title 参数仍能拿到全文。
    """
    needle = normalize(title)
    if not needle:
        return []
    found = []
    for entry in entries:
        if not getattr(entry, "enabled", True) or getattr(entry, "is_blank", False):
            continue
        if needle in normalize(getattr(entry, "title", "")):
            found.append(entry)
    return found


__all__ = [
    "BUILTIN_SYNONYMS",
    "SHORT_ENTRY_CHARS",
    "SHORT_ENTRY_BOOST",
    "WEIGHT_KEY",
    "WEIGHT_TITLE",
    "WEIGHT_BODY",
    "WEIGHT_CHAR_FALLBACK",
    "normalize",
    "char_grams",
    "SynonymTable",
    "parse_synonym_lines",
    "build_synonym_table",
    "expand_query",
    "score_entry",
    "rank_entries",
    "find_by_title",
]