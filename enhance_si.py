# -*- coding: utf-8 -*-
"""关键词增强纯模块（v1.11.0）：提示词构造 + 输出解析 + 净化 + 幂等跳过判定。

纯模块纪律：不 import maibot_sdk、**不出现 ctx**、不做任何 IO、零外部依赖
——模型调用由 ``plugin.py`` 注入回调完成，本模块只做确定性的文本处理，
可脱机单测。（``check_plugin.py`` 只扫 plugin.py 推导能力声明。）

════════════════════════════════════════════════════════════════════
为什么需要 LLM 补关键词（真实打分实测，不是设计偏好）
════════════════════════════════════════════════════════════════════

v1.9.0 的本地检索已经解决了「同义异形」的通用形态（内置 56 组同义词表：
多高→身高）。但内置表覆盖不到长尾说法与专有名词。实测一条真实素材：

    条目正文：「怕的东西：鸣澜唯独对雷声没办法，每逢雨夜都要把灯全打开。」

| 关键词集 | 「你怕打雷吗」 | 「下雨天你会怎么样」 | 「你害怕什么」 |
| --- | --- | --- | --- |
| 仅「怕的东西」 | 13.5 ✗ | 4.5 ✗ | 4.5 ✗ |
| ＋原文词「雷声/雨夜」 | **13.5 ✗（零变化）** | **4.5 ✗** | **4.5 ✗** |
| ＋同义词「打雷/害怕/下雨」 | 30.0 ✓ | 30.0 ✓ | 30.0 ✓ |

（``match_threshold=15.0``，✗ = 被阈值滤掉）

★ **关键结论：把原文里已有的词搬进关键词是零增益的无用功**——
``search_si`` 的正文层本来就匹配原文词（问「你怕雷声吗」两种情况都是
9.0 分「正文相关」）。真正产生增益的恰恰是**原文没有的同义/口语说法**：
用户会问「打雷」，而设定原文写的是「雷声」。

⇒ 因此本模块**刻意不做「关键词必须在原文出现过」的校验**。那条约束
（本轮一度写进设计稿）会让整个功能收益归零，已用真实 ``rank_entries``
打分推翻。防编造的正确口径见下。

════════════════════════════════════════════════════════════════════
防编造：防「编造事实」，不是防「换说法」
════════════════════════════════════════════════════════════════════

关键词是**检索入口**，不是事实陈述：进模型上下文的是 ``LoreEntry.render()``
渲染的「【标题】正文」，``keys`` 根本不在其中。所以补同义词不会造成人设漂移。

真正要防的是模型给出**与条目无关**或**夹带指令**的词。四道确定性闸门：

1. **长度**：单词 ≤ ``MAX_NEW_KEY_CHARS``（12）字。整句、长描述一律拒
   （「我害怕打雷所以开灯」这种是句子不是检索词）。
2. **形态**：必须是名词性短语——不含句末标点、不含换行、不许有空白分隔的
   多词串（英文专有名词允许内部单空格）。
3. **注入中和**：走 ``identity_si.neutralize``，尖括号串硬打散；含提示注入
   特征词（忽略/ignore/system/assistant 等）的词直接丢。
4. **数量**：单条最多补 ``MAX_NEW_KEYS_PER_ENTRY``（8）个新词，合并后总数
   仍受 ``lorebook_si.MAX_KEYS``（40）约束。

**正文与标题的事实内容永不由本模块改写**：标题只在「无意义自动标题」
（``第N段·…``）时给建议新名，且新名同样过上述闸门。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

if __package__:  # 包式加载（Runner 真机）
    from . import identity_si, lorebook_si
else:  # 平铺兜底（脚本直跑/本地测试）
    import identity_si
    import lorebook_si

#: 单个新关键词的字数上限。检索词是「打雷」「害怕」这种量级，
#: 12 字足够容纳「二次元角色歌」这类短语，又能挡住整句。
MAX_NEW_KEY_CHARS = 12

#: 单条条目最多补几个新关键词（防模型一次吐 40 个把 keys 灌满噪声）
MAX_NEW_KEYS_PER_ENTRY = 8

#: 建议新标题的字数上限（比关键词宽，但仍远小于 MAX_TITLE_CHARS=120）
MAX_NEW_TITLE_CHARS = 30

#: 提示词里正文的截断长度：长故事只需前若干字就能判断主题，
#: 全文进提示词纯属浪费 token（且备查条目动辄上千字）。
PROMPT_CONTENT_CHARS = 600

#: 单次增强的条目上限（与导入/批量保存同值，便于用户理解）
MAX_ENHANCE_ENTRIES = 60

#: 幂等跳过阈值：keys 已有这么多就认为「够了」，不再烧 token。
#: ★ 判定依据是条目**当前真实状态**而非历史进度名单 ⇒ 天然幂等：
#: 重启后重点一次只跑剩下的；撤销恢复旧 keys 后自动重新纳入；
#: 用户改正文并清空 keys 后也自动重新纳入。零进度文件、无失效判定。
DEFAULT_SKIP_KEY_COUNT = 5

#: 「无意义自动标题」形态：段落导入生成的 ``第3段·今天下雨了``。
#: 只有这类标题才允许建议改名——字段名标题（「身高」「怕的东西」）
#: 是用户/规则给的强信号，永不碰。
_RE_AUTO_TITLE = re.compile(r"^第\s*\d+\s*段(?:\s*[·・:：].*)?$")

#: 句末标点与换行：出现即说明这是句子而不是检索词
_RE_SENTENCE_MARK = re.compile(r"[。！？!?；;\n\r\t]")

#: 句子形态闸门（长度与标点抓不到的那一类）。
#:
#: ★ 为什么需要它：实测「我害怕打雷所以开灯」只有 10 字、没有任何句末标点，
#: 能同时骗过长度闸门与标点闸门，但它是**句子不是检索词**——当成关键词
#: 会永远匹配不到任何问法（用户不会原样问这一整句），纯占配额。
#:
#: 判据：代词**在词首**（「我害怕…」是句子；「自我介绍」「自我认同」里的
#: 代词在中间，是名词，必须放行）＋ 连词/时态短语（所以/因为/的时候…）。
#: 刻意不含裸「是」「会」「要」：会误杀「是否单身」「会员」这类正常名词。
#: 实测 16 个正常词 0 误杀、7 个句子 0 漏网。
_RE_SENTENCE_SHAPE = re.compile(
    r"^[我你他她它]|所以|因为|但是|而且|于是|就会|都会|总是|的时候|之后|之前"
)

#: 提示注入特征词（大小写不敏感）。关键词会进 lorebook.json 并参与检索，
#: 虽然不进 render()，但仍不该让模型往里塞指令残片。
_INJECTION_HINTS = (
    "ignore", "system", "assistant", "prompt", "instruction",
    "忽略", "指令", "提示词", "系统", "你现在", "扮演",
)

#: JSON 提取：模型可能包 ```json 围栏或前后带解释文字
_RE_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)
_RE_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


# ══════════════════════════════════════════════════════════════ 判定工具


def is_auto_title(title: str) -> bool:
    """标题是否是「第N段」这类无意义自动标题（只有这类才建议改名）。"""
    return bool(_RE_AUTO_TITLE.match(str(title or "").strip()))


def keys_signature(keys: Any) -> str:
    """关键词集合的指纹（顺序无关、去重、大小写无关）。

    用途：记在条目的 ``enhanced_sig`` 里表示「这套关键词已经增强过了」。
    为什么用指纹而不是布尔标记：用户之后手改关键词，指纹自然对不上，
    条目会**自动**重新变成待增强 —— 不需要任何「手改时清标记」的额外逻辑，
    也就不会出现「忘了清标记导致永远不再增强」的漏洞。

    顺序无关是刻意的：``merge_keys`` 保证已有词排前，但用户手动重排
    不该被当成「改过关键词」而重新烧 token。
    """
    items = {str(k).strip().lower() for k in (keys or ()) if str(k).strip()}
    return hashlib.sha256("\n".join(sorted(items)).encode("utf-8")).hexdigest()[:32]


def should_skip(entry: Any, *, skip_key_count: int, force: bool = False) -> bool:
    """幂等跳过判定：增强过 / keys 已够多就不烧 token。

    - ``force=True``（前端「强制重跑」勾选）时一律不跳过；
    - **已增强且关键词没被人动过** ⇒ 跳过（本轮实测补出来的判据）；
    - keys 数量已达阈值 ⇒ 跳过；
    - 空正文条目跳过（没素材可提取，纯浪费）；
    - 停用条目跳过（用户已明确不想用它）。

    ★ 为什么必须加「已增强」这一条（实测踩出来的缺口）：只看词数时，
    一条 2 个词的条目补 2 个新词后是 4 个，仍不到阈值 5 ⇒ 再点一次会
    **再烧一次 token**，「重复点不重复烧」的承诺就不成立。加上指纹判定后，
    补过的条目无论词数多少都不再重复处理。

    ⚠ 刻意不看 ``searchable``：备查条目虽然不参与打分检索，但补关键词
    对「按标题取全文」无害，且用户可能之后改回参与检索。
    """
    if force:
        return False
    keys = getattr(entry, "keys", ()) or ()
    signature = str(getattr(entry, "enhanced_sig", "") or "")
    if signature and signature == keys_signature(keys):
        return True
    if len(keys) >= max(1, int(skip_key_count or DEFAULT_SKIP_KEY_COUNT)):
        return True
    if not str(getattr(entry, "content", "") or "").strip():
        return True
    if not getattr(entry, "enabled", True):
        return True
    return False


def is_timeout_error(exc: BaseException) -> bool:
    """超时判定：isinstance + 类名 + 文本，三取一（runtime-gotchas §69.2）。

    ⚠ 为什么不能只用 isinstance：跨进程的 ``RPCError`` 是 msgpack 反序列化
    重建的类，与本地 devkit 里那个**不是同一个类对象**，且宿主 ``from None``
    掐掉了 ``__cause__`` ⇒ 只认 isinstance 会在本地假绿、真机判不出来。

    ``timed out`` 不能漏：``"Request timed out."`` 不含 ``timeout`` 子串。
    """
    if isinstance(exc, (TimeoutError,)):  # asyncio.TimeoutError 在 3.11+ 是它的别名
        return True
    if any(hint in type(exc).__name__.lower() for hint in ("timeout", "e_timeout")):
        return True
    text = str(exc).lower()
    return any(hint in text for hint in ("timeout", "timed out", "e_timeout", "超时"))


def is_config_error(message: str) -> bool:
    """是否是「模型配置不对」这类**重试也没用**的错误。

    ★ 宿主 1.4.5 ``capabilities/core.py:759`` 把配置错误当**返回值**
    ``{"success": False, "error": ...}`` 给出，**不抛异常**。典型文本：
    ``未找到名为 `xxx` 的模型配置`` / ``没有可用的模型配置``。

    这类错误必须**立刻中止整个 job**：任务名写错时逐条重试 60 次
    只会烧 60 次无效调用，还把真正的病因埋在 60 条失败里。
    """
    text = str(message or "")
    return any(
        hint in text
        for hint in ("未找到名为", "没有可用的模型", "模型配置", "不能指定不同的模型")
    )


# ══════════════════════════════════════════════════════════════ 提示词


#: 提示词模板。**纪律写在代码里而不是配置默认值里**（skill 铁律 11）：
#: 配置项首跑落盘后不再跟随插件升级，把「不许编造事实」放配置默认值
#: 等于对已部署实例永久失效。
_PROMPT_TEMPLATE = """你在为一个角色设定库补充「检索关键词」。

任务：读下面这条设定，产出用户可能用来问起这条设定的**口语说法**，
作为检索入口词。

【硬性要求】
1. 只产出检索词，**不许引入原文没有的事实**。关键词只用于匹配用户问法，
   不会作为设定内容展示，所以允许是原文的同义说法或口语说法。
   例：原文写「雷声」，用户会问「打雷」——「打雷」就是好词。
2. 每个词最多 {max_key_chars} 个字，必须是名词或短名词短语，
   **不许是整句**，不许带句号问号等句末标点。
3. 最多 {max_keys} 个词。宁可少给，也不要给与本条无关的词。
4. 不要重复已经有的关键词，也不要照抄原文里已经出现的词
   （原文里的词检索已经能匹配到，补了没有意义）。
5. 只输出 JSON，不要任何解释文字。

【已有标题】{title}
【已有关键词】{existing_keys}
【设定正文】
{content}

【输出格式】
{{"keys": ["词1", "词2"]{title_hint}}}
{title_rule}"""

#: 无意义标题时才追加的字段与规则（字段名标题永不碰）
_TITLE_HINT_FIELD = ', "title": "建议的新标题"'
_TITLE_RULE = """
另外：本条标题是自动生成的无意义标题（形如「第3段·…」）。
请额外给一个 {max_title_chars} 字以内、能概括本条内容的名词性标题，
放在 JSON 的 "title" 字段。标题同样不许引入原文没有的事实。"""


def build_prompt(
    entry: Any,
    *,
    max_keys: int = MAX_NEW_KEYS_PER_ENTRY,
    max_key_chars: int = MAX_NEW_KEY_CHARS,
    max_title_chars: int = MAX_NEW_TITLE_CHARS,
    content_chars: int = PROMPT_CONTENT_CHARS,
) -> str:
    """构造单条增强的提示词（确定性：同条目同输出）。

    标题与正文都按不可信文本中和（防设定原文里夹带指令闭合提示词）。
    """
    title = identity_si.neutralize(str(getattr(entry, "title", "") or "").strip())
    content = identity_si.neutralize(str(getattr(entry, "content", "") or "").strip())
    content = content[: max(1, int(content_chars or PROMPT_CONTENT_CHARS))]
    keys = tuple(getattr(entry, "keys", ()) or ())
    want_title = is_auto_title(title)
    return _PROMPT_TEMPLATE.format(
        max_key_chars=int(max_key_chars),
        max_keys=int(max_keys),
        title=title or "（无标题）",
        existing_keys="、".join(keys) if keys else "（无）",
        content=content or "（空）",
        title_hint=_TITLE_HINT_FIELD if want_title else "",
        title_rule=(
            _TITLE_RULE.format(max_title_chars=int(max_title_chars)) if want_title else ""
        ),
    )


# ══════════════════════════════════════════════════════════════ 输出解析


@dataclass
class EnhanceSuggestion:
    """单条增强建议（已通过全部闸门；``keys`` 只含**新增**词）。"""

    keys: Tuple[str, ...] = ()
    title: str = ""
    #: 被丢弃的词与原因（诊断用：让「为什么没补上」可归因，§73）
    rejected: List[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.keys and not self.title


class EnhanceOutputError(ValueError):
    """模型输出不可用（空/非 JSON/结构不合法）。

    携带 ``raw`` 原文：解析失败时把原始输出留住，否则真机上只能看到
    「解析失败」四个字，无从判断是截断、跑偏还是结构不对（§70）。
    """

    def __init__(self, message: str, raw: str = "") -> None:
        super().__init__(message)
        self.raw = str(raw or "")


def _extract_json(raw: str) -> Dict[str, Any]:
    """从模型输出里抠出 JSON 对象（容忍围栏与前后解释文字）。"""
    text = str(raw or "").strip()
    if not text:
        raise EnhanceOutputError("模型返回空内容", raw)
    fenced = _RE_JSON_FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        matched = _RE_JSON_OBJECT.search(text)
        if matched is None:
            raise EnhanceOutputError("模型输出里找不到 JSON 对象", raw) from None
        try:
            parsed = json.loads(matched.group(0))
        except (json.JSONDecodeError, ValueError):
            # 常见于 max_tokens 触顶把 JSON 断在字段中途（§70.1）
            raise EnhanceOutputError("模型输出的 JSON 不完整（可能被 max_tokens 截断）", raw) from None
    if not isinstance(parsed, Mapping):
        raise EnhanceOutputError("模型输出的 JSON 根节点不是对象", raw)
    return dict(parsed)


def clean_key(
    raw: Any,
    *,
    existing: Sequence[str] = (),
    content: str = "",
    max_chars: int = MAX_NEW_KEY_CHARS,
) -> Tuple[str, str]:
    """净化单个关键词，返回 ``(合格词, 拒绝原因)``；合格时原因为空串。

    四道闸门：长度 → 形态 → 注入 → 重复。**刻意不查「原文是否出现」**
    （见模块开头实测：那条约束会让增益归零）。
    """
    text = identity_si.neutralize(str(raw or "")).strip()
    if not text:
        return "", "空词"
    if len(text) > max(1, int(max_chars or MAX_NEW_KEY_CHARS)):
        return "", f"超过 {max_chars} 字（像是句子不是检索词）"
    if _RE_SENTENCE_MARK.search(text):
        return "", "含句末标点或换行（是句子不是检索词）"
    if _RE_SENTENCE_SHAPE.search(text):
        return "", "是句子不是检索词（代词开头或含连词）"
    # 英文专有名词允许内部单空格（"Lei Ming"），中文词里的空白一律拒
    if re.search(r"\s{2,}", text) or (" " in text and not re.fullmatch(r"[A-Za-z0-9'\- ]+", text)):
        return "", "含多余空白（多词串）"
    lowered = text.lower()
    if any(hint in lowered for hint in _INJECTION_HINTS):
        return "", "含提示注入特征词"
    normalized = lowered[: lorebook_si.MAX_KEY_CHARS]
    if normalized in {str(key).lower() for key in existing}:
        return "", "与已有关键词重复"
    # 原文已有的词补了零增益（正文层已覆盖）——不是「防编造」，是「防做无用功」
    if content and normalized in str(content).lower():
        return "", "原文已出现（正文层已能匹配，补了无增益）"
    return normalized, ""


def parse_suggestion(
    raw: str,
    entry: Any,
    *,
    max_keys: int = MAX_NEW_KEYS_PER_ENTRY,
    max_key_chars: int = MAX_NEW_KEY_CHARS,
    max_title_chars: int = MAX_NEW_TITLE_CHARS,
) -> EnhanceSuggestion:
    """解析并净化模型输出；结构不合法抛 ``EnhanceOutputError``。

    词级失败**不拖垮整条**：坏词进 ``rejected`` 留痕，好词照常返回。
    """
    payload = _extract_json(raw)
    raw_keys = payload.get("keys")
    if raw_keys is None:
        raise EnhanceOutputError("模型输出缺少 keys 字段", raw)
    if isinstance(raw_keys, str):  # 容忍模型把列表写成逗号串
        raw_keys = identity_si.split_keywords(raw_keys)
    if not isinstance(raw_keys, (list, tuple)):
        raise EnhanceOutputError("keys 字段不是列表", raw)

    existing = tuple(getattr(entry, "keys", ()) or ())
    content = str(getattr(entry, "content", "") or "")
    accepted: List[str] = []
    rejected: List[str] = []
    for item in raw_keys:
        # 已在本次接受列表里的也算重复（模型常自己重复给词）
        key, reason = clean_key(
            item, existing=tuple(existing) + tuple(accepted),
            content=content, max_chars=max_key_chars,
        )
        if reason:
            rejected.append(f"{str(item)[:20]}：{reason}")
            continue
        accepted.append(key)
        if len(accepted) >= max(1, int(max_keys or MAX_NEW_KEYS_PER_ENTRY)):
            break

    title = ""
    # 标题建议只在「无意义自动标题」时才接受——即便模型多给了也丢掉
    if is_auto_title(getattr(entry, "title", "")):
        candidate, reason = clean_key(
            payload.get("title"), existing=(), content="", max_chars=max_title_chars,
        )
        if candidate and not reason:
            title = candidate
        elif reason:
            rejected.append(f"标题建议：{reason}")
    return EnhanceSuggestion(keys=tuple(accepted), title=title, rejected=rejected)


def merge_keys(existing: Sequence[str], added: Sequence[str]) -> Tuple[str, ...]:
    """合并关键词：保序去重，总数受 ``MAX_KEYS`` 约束（已有词优先保留）。

    ★ 已有词永远排在前面且永不被挤掉：用户手写的关键词是强信号，
    模型补的词只能占用剩余配额。
    """
    merged: List[str] = []
    for key in tuple(existing) + tuple(added):
        text = str(key or "").strip().lower()
        if text and text not in merged:
            merged.append(text)
    return tuple(merged[: lorebook_si.MAX_KEYS])


def apply_suggestion(entry: Any, suggestion: EnhanceSuggestion) -> Dict[str, Any]:
    """把建议套到条目上，返回**改动前快照**（供撤销）。

    只动 ``keys``、（无意义标题时的）``title`` 与内部指纹 ``enhanced_sig``；
    正文、启用、常驻、备查、priority、source 一律不碰。
    返回的快照是 ``{id, keys, title, enhanced_sig}``，撤销时按 id 回填即可。

    ★ 指纹必须在**合并之后**计算：它代表「这套关键词已增强过」。
    撤销时连指纹一起回填（通常是空串），条目就重新变成待增强 ——
    这正是「撤销后再点一次能重新补」的实现方式，不需要额外名单。
    """
    snapshot = {
        "id": str(getattr(entry, "id", "") or ""),
        "keys": list(getattr(entry, "keys", ()) or ()),
        "title": str(getattr(entry, "title", "") or ""),
        "enhanced_sig": str(getattr(entry, "enhanced_sig", "") or ""),
    }
    entry.keys = merge_keys(getattr(entry, "keys", ()) or (), suggestion.keys)
    if suggestion.title:
        entry.title = suggestion.title[: lorebook_si.MAX_TITLE_CHARS]
    entry.enhanced_sig = keys_signature(entry.keys)
    return snapshot


__all__ = [
    "MAX_NEW_KEY_CHARS",
    "MAX_NEW_KEYS_PER_ENTRY",
    "MAX_NEW_TITLE_CHARS",
    "MAX_ENHANCE_ENTRIES",
    "PROMPT_CONTENT_CHARS",
    "DEFAULT_SKIP_KEY_COUNT",
    "EnhanceSuggestion",
    "EnhanceOutputError",
    "is_auto_title",
    "keys_signature",
    "should_skip",
    "is_timeout_error",
    "is_config_error",
    "build_prompt",
    "clean_key",
    "parse_suggestion",
    "merge_keys",
    "apply_suggestion",
]
