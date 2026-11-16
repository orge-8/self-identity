# -*- coding: utf-8 -*-
"""身份档案纯模块：档案条目模型、profile 概览、声明校验、关键词与文本工具。

纯模块纪律：不 import maibot_sdk、不出现 ctx——可脱机单测。

本模块的职责（v1.9.3 收敛后）：
- ``IdentityInfo`` / ``collect_infos``：条目模型与宽松读入（空条目守卫）；
- ``split_keywords`` / ``neutralize``：关键词拆分与提示注入硬中和（runtime-gotchas §27）；
- ``profile_summary`` / ``build_recognition_guide``：profile 概览与识别指引；
- ``verify_claim`` / ``score_claim``：把一句话判成 符合 / 冲突 / 无记录（防人设漂移）。

**设定检索不在本模块**：v1.9.0 起由 ``search_si`` 承担（同义词 + 三层加权）。
旧的 ``search_infos`` / ``score_info_item`` / ``format_search_results`` 已随之删除，
只保留 ``score_claim`` 仍需的 ``_title_score`` / ``_keyword_score`` / ``_ratio``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable, List, Mapping, Tuple

#: 多关键词分隔符（中英文逗号/顿号/分号/斜杠/全角竖线/空白）
KEYWORD_SEPARATORS = r"[，,、；;/｜\s]+"

#: profile 节的字段（与 plugin.py 的 ProfileSectionConfig 一一对应）
PROFILE_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("name", "名字"),
    ("role", "身份定位"),
    ("appearance", "外貌"),
    ("personality", "性格"),
    ("speech_style", "说话风格"),
    ("taboos", "忌讳"),
    ("background", "背景"),
)


@dataclass(frozen=True)
class IdentityInfo:
    """单条自我信息。"""

    title: str = ""
    keywords: Tuple[str, ...] = field(default=())
    full_information: str = ""

    @property
    def is_blank(self) -> bool:
        """空条目守卫：三个字段全空即视为无效条目。"""
        return not self.title.strip() and not any(k.strip() for k in self.keywords) and not self.full_information.strip()

    def normalized_keywords(self) -> Tuple[str, ...]:
        """小写化、去空后的关键词元组。"""
        return tuple(k.strip().lower() for k in self.keywords if k.strip())


def collect_infos(payload: Iterable[Any], log=None) -> List[IdentityInfo]:
    """把配置里的 infos（dict 或 pydantic 对象）归一为 IdentityInfo 列表。

    空条目在此处即被过滤；解析失败的字段按空串处理并记日志。
    """
    infos: List[IdentityInfo] = []
    for raw_index, raw in enumerate(payload or (), start=1):
        title = str(_pick(raw, "title") or "").strip()
        raw_keywords = _pick(raw, "keywords") or []
        keywords: List[str] = []
        if isinstance(raw_keywords, str):
            keywords = split_keywords(raw_keywords)
        else:
            for entry in raw_keywords:
                text = str(entry or "").strip()
                if text:
                    keywords.extend(split_keywords(text))
        info = IdentityInfo(
            title=title,
            keywords=tuple(dict.fromkeys(keywords)),
            full_information=str(_pick(raw, "full_information") or "").strip(),
        )
        if info.is_blank:
            if log is not None:
                # v1.3.2：报**原始序号**（此前用已保留条数+1，连续空条目会打出重复的「第 1 条」）
                log("info", f"第 {raw_index} 条自我信息为空，已跳过")
            continue
        infos.append(info)
    return infos


def split_keywords(text: str) -> List[str]:
    """按分隔符拆多关键词，去空去重（保序）。"""
    parts = [p.strip() for p in re.split(KEYWORD_SEPARATORS, str(text or "")) if p.strip()]
    return list(dict.fromkeys(parts))


def profile_summary(profile: Any) -> str:
    """profile 填写概览：'身份档案已填 3/7（名字、外貌、背景）' 的紧凑文本。"""
    if profile is None:
        return f"身份档案未填写（0/{len(PROFILE_FIELDS)}）"
    filled = [label for key, label in PROFILE_FIELDS if str(_pick(profile, key) or "").strip()]
    if not filled:
        return f"身份档案未填写（0/{len(PROFILE_FIELDS)}）"
    if len(filled) == len(PROFILE_FIELDS):
        return f"身份档案已完整填写（{len(filled)}/{len(PROFILE_FIELDS)}）"
    return "身份档案已填 {n}/{total}（{names}）".format(
        n=len(filled), total=len(PROFILE_FIELDS), names="、".join(filled)
    )


def _pick(raw: Any, key: str) -> Any:
    """兼容 dict 与 pydantic 对象两种形态取字段。"""
    if isinstance(raw, Mapping):
        return raw.get(key)
    return getattr(raw, key, None)


def _norm(text: str) -> str:
    return (text or "").strip().lower()


def _ratio(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _title_score(item_title: str, title_part: str) -> float:
    """单个 title 子词的命中分。"""
    if not title_part:
        return 0.0
    if item_title == title_part:
        return 120.0
    if title_part in item_title:
        return 90.0
    return _ratio(title_part, item_title) * 70.0


def _keyword_score(item_keywords: Tuple[str, ...], keyword_part: str) -> float:
    """单个 keyword 子词的命中分（取该子词与全部关键词的最高分）。"""
    if not keyword_part:
        return 0.0
    best = 0.0
    for item_keyword in item_keywords:
        if item_keyword == keyword_part:
            score = 85.0
        elif keyword_part in item_keyword or item_keyword in keyword_part:
            score = 60.0
        else:
            score = _ratio(keyword_part, item_keyword) * 35.0
        best = max(best, score)
    return best


# ══════════════════════════════════════════════════════════════ v1.1.0


#: 提示注入硬中和：连续 2 个以上的尖括号一律打散（runtime-gotchas §27）
_RE_ANGLE_RUN = re.compile(r"<{2,}|>{2,}")


def neutralize(text: str) -> str:
    """把不可信文本里的分隔符硬中和，避免闭合段落伪造指令。"""
    return _RE_ANGLE_RUN.sub(lambda m: "‹" * len(m.group(0)) if m.group(0)[0] == "<" else "›" * len(m.group(0)), str(text or ""))


def build_recognition_guide(self_character: str) -> str:
    """生成「图像身份判定」指引段（v1.4.0：判定移交角色识别插件 char-recog）。

    两插件之间没有运行时互调通道（工具只能由宿主 planner 调用），联动只能在
    配置 + 提示词层做：``self_character`` 非空时，``/设定库状态`` 把本段作为
    「建议粘进宿主 behavior_style」的文本给出（v1.5.0 前由 /人设卡片 输出）。

    角色名来自管理员配置，仍按不可信文本中和（防配置里夹带指令）。
    空串返回空串 = 不联动（行为与旧版一致）。
    """
    character = neutralize(str(self_character or "").strip())
    if not character:
        return ""
    return (
        f"图像身份判定：收到的图片会由角色识别插件自动附上角色标注，"
        f"标注为「{character}」的图片就是你自己。"
        f"需要确认某张图时，调用 recognize_character_image(message_id=当前消息ID, character=\"{character}\")；"
        f"得分达到该角色阈值即命中。不要凭画面印象自行断定图中角色。"
    )


#: 状态常量（与 verify_self_claim 工具返回保持一致）
CLAIM_MATCH = "符合"
CLAIM_CONFLICT = "冲突"
CLAIM_NO_RECORD = "档案无记录"

#: 「我叫 X」这类**显式**自我命名（刻意不含「我是 X」：它会把「我是浅蓝长发的」
#: 误判成自称名字 ⇒ 假冲突，而假冲突比漏报更糟）
_NAME_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"我(?:的)?名字(?:是|叫)\s*(?P<name>[^\s，。,.！!？?、；;：:]{1,12})"),
    re.compile(r"我(?:叫|叫做|名为)\s*(?P<name>[^\s，。,.！!？?、；;：:]{1,12})"),
)

#: 明显不是名字的开头/结尾/包含物（防误判成冲突）
_NON_NAME_PREFIXES = ("一个", "一只", "一位", "一名", "个", "种", "谁", "不", "你", "他", "她", "它", "那种", "这样")
_NON_NAME_TAILS = ("的", "了", "吗", "呢", "吧", "啊", "哦", "嘛", "着", "过")
_NON_NAME_CONTAINS = ("的", "是", "很", "在", "有", "会", "能", "就", "都", "和", "与")


def _looks_like_name(value: str) -> bool:
    """名字形态校验：太短太长、带助词/连接词的都不算。"""
    text = str(value or "").strip()
    if not text or len(text) > 12:
        return False
    if any(text.startswith(prefix) for prefix in _NON_NAME_PREFIXES):
        return False
    if text.endswith(_NON_NAME_TAILS):
        return False
    return not any(token in text for token in _NON_NAME_CONTAINS)


@dataclass(frozen=True)
class ClaimVerdict:
    """一句话与档案的校验结果。"""

    state: str = CLAIM_NO_RECORD
    score: float = 0.0
    evidence: Tuple[Tuple[float, IdentityInfo], ...] = ()
    conflicts: Tuple[str, ...] = ()
    claim: str = ""

    def summary(self) -> str:
        """给模型看的一句话结论 + 依据。"""
        lines = [f"判定：{self.state}"]
        if self.evidence:
            lines.append("依据条目：")
            for index, (_score, info) in enumerate(self.evidence, start=1):
                detail = info.full_information or info.title or "（无正文）"
                lines.append(f"  {index}. {info.title or '未命名'}：{detail}")
        if self.conflicts:
            lines.append("冲突点：")
            lines.extend(f"  - {item}" for item in self.conflicts)
        if self.state == CLAIM_NO_RECORD and not self.conflicts:
            lines.append("设定库里没有相关内容；如需补充，请管理员在 WebUI 的「设定库」页新建条目。")
        return "\n".join(lines)


def extract_claim_name(claim: str) -> str:
    """从声明里抽「我叫 X」的 X；抽不到或不像名字时返回空串。"""
    text = str(claim or "").strip()
    if not text:
        return ""
    for pattern in _NAME_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        value = match.group("name").strip().strip("，。,.！!？?、；;：:")
        if _looks_like_name(value):
            return value
    return ""


def _content_phrases(text: str, limit: int = 20) -> List[str]:
    """把正文切成短语（声明校验用：正文里的一段出现在声明里即算命中）。"""
    parts = re.split(r"[，。,.、；;：:！!？?\s（）()\[\]【】]+", str(text or ""))
    return [part.strip().lower() for part in parts if len(part.strip()) >= 2][:limit]


def score_claim(info: IdentityInfo, claim: str, parts: List[str]) -> float:
    """声明校验用打分：以「声明里有没有档案内容」为主（OR 语义，不要求全命中）。"""
    claim_lower = _norm(claim)
    item_title = _norm(info.title)
    item_keywords = info.normalized_keywords()
    score = 0.0

    # ① 反向包含：档案的标题 / 关键词 / 正文短语出现在声明里
    if item_title and item_title in claim_lower:
        score += 90.0
    for keyword in item_keywords:
        if keyword in claim_lower:
            score += 70.0
    for phrase in _content_phrases(info.full_information):
        if phrase in claim_lower:
            score += 60.0

    # ② 正向模糊：声明拆出的子词与标题 / 关键词的相似度
    for part in parts:
        normalized = _norm(part)
        if not normalized:
            continue
        score += _title_score(item_title, normalized) * 0.5
        score += _keyword_score(item_keywords, normalized)
    return score


def verify_claim(
    infos: List[IdentityInfo],
    claim: str,
    *,
    profile: Any = None,
    threshold: float = 15.0,
    limit: int = 3,
) -> ClaimVerdict:
    """校验一句关于自己的声明：符合 / 冲突 / 档案无记录（防人设漂移）。

    冲突判定是**确定性规则**（不依赖模型）：
    1. 声明里出现档案登记的忌讳词；
    2. 声明自称的名字与 profile.name 不符（双向包含视为一致）。
    """
    raw_claim = str(claim or "").strip()
    if not raw_claim:
        return ClaimVerdict(state=CLAIM_NO_RECORD, claim="")

    safe_claim = neutralize(raw_claim)
    lowered = safe_claim.lower()
    conflicts: List[str] = []

    taboos = split_keywords(str(_pick(profile, "taboos") or "")) if profile is not None else []
    for taboo in taboos:
        if taboo.lower() in lowered:
            conflicts.append(f"这句话触及档案登记的忌讳「{taboo}」")

    configured_name = str(_pick(profile, "name") or "").strip() if profile is not None else ""
    claimed_name = extract_claim_name(safe_claim)
    if configured_name and claimed_name:
        left, right = configured_name.lower(), claimed_name.lower()
        if left not in right and right not in left:
            conflicts.append(f"档案里名字是「{configured_name}」，与这句话自称的「{claimed_name}」不符")

    parts = split_keywords(safe_claim)
    candidates: List[Tuple[float, IdentityInfo]] = []
    for info in infos:
        if info.is_blank:
            continue
        score = score_claim(info, safe_claim, parts)
        if score > 0.0:
            candidates.append((score, info))
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    best_score = candidates[0][0] if candidates else 0.0
    strong = [entry for entry in candidates if entry[0] >= threshold][: max(1, limit)]

    if conflicts:
        return ClaimVerdict(
            state=CLAIM_CONFLICT,
            score=best_score,
            evidence=tuple(strong),
            conflicts=tuple(conflicts),
            claim=safe_claim,
        )
    if strong:
        return ClaimVerdict(
            state=CLAIM_MATCH,
            score=best_score,
            evidence=tuple(strong),
            claim=safe_claim,
        )
    return ClaimVerdict(state=CLAIM_NO_RECORD, score=best_score, claim=safe_claim)
