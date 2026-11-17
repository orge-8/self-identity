# -*- coding: utf-8 -*-
"""设定库纯模块：条目模型、JSON 原子读写、token 预算裁剪、一次性迁移。

纯模块纪律：不 import maibot_sdk、不出现 ctx——可脱机单测。
落盘目录由调用方注入（plugin.py 传 ``ctx.paths.data_dir``，在插件目录之外，
整目录替换真机时不会丢数据）。

════════════════════════════════════════════════════════════════════
设计边界（v1.5.0，宿主 1.4.5 源码核实，不是偏好而是能力边界）
════════════════════════════════════════════════════════════════════

1. **条目为什么必须落插件自有 JSON**：SDK 的 ``ConfigCapability`` 只有
   ``get`` / ``get_plugin`` / ``get_all``，宿主**没有** ``config.set``；
   ``database.save`` 只认宿主自有模型（``src/common/database/database_model.py``），
   插件不能建表；``config_widgets`` 的运行时控件「不参与 TOML 配置」。
   ⇒ 设定条目唯一的可写落点就是插件自己的文件。

2. **零 hook 的代价（明确保留）**：本插件不注册任何 hook，不改写模型请求。
   设定条目**只在 planner 主动调用 search_self_information 时才进入上下文**。
   模型不调工具时，条目等于不存在。对冲手段：工具描述里写强引导句 +
   ``/设定库状态`` 显式标注「工具检索（不自动注入）」+ README 写清边界。

3. **字段集（v1.9.0 精简后）**——编辑界面只剩 6 个用户可见字段：
   - title / content / keys → 标题、正文、关键词（检索的三层信号）；
   - enabled → 启用开关（停用条目不参与检索与声明校验）；
   - constant → 常驻条目（不依赖关键词，每次检索都参与）；
   - searchable → 是否参与打分检索（False = 备查层：长故事不制造
     召回噪声，但按标题精确查找时仍可取到全文）。
   内部保留 ``priority``（**自动化、不再暴露给用户**）：常驻自动最高，
   预算裁剪时大的先保留。``source`` 记录条目来源（profile/webui/迁移）。

   ★ v1.9.0 删掉的字段及原因（用户拍板「连同没用的字段一起精简」）：
   - group（分组）：只是展示标签，不参与匹配，删；
   - order（插入顺序）：输出顺序改为「分数高的在前」，人工排序无意义，删；
   - scan_depth（扫描深度）：零 hook 没有「最近 N 条消息」的注入时机，
     该字段从未真正生效过，删；
   - secondary_keys / secondary_logic（次要关键词及逻辑）：同义词检索
     （search_si）已覆盖其用途，双层过滤反而把真机问法挡在门外，删。
   旧 lorebook.json 里的这些字段**读盘时静默忽略**（parse_entry 宽松），
   下次保存自然消失——不迁移、不报错、不丢正文。

   检索打分本身在 ``search_si``（同义词搭桥 + 三层加权 + 单字兜底），
   本模块只负责存储、预算裁剪与渲染。刻意**不实现**：sticky / cooldown /
   delay / 递归扫描——它们全部依赖「每轮自动注入」这个本插件不具备的
   时机，实现了也无法生效（假功能）。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

if __package__:  # 包式加载（Runner 真机）
    from . import search_si
    from .identity_si import PROFILE_FIELDS, neutralize, split_keywords
else:  # 平铺兜底（脚本直跑/本地测试）
    import search_si
    from identity_si import PROFILE_FIELDS, neutralize, split_keywords

#: 设定库文件名（落 data_dir，与 config.toml 解耦）
LOREBOOK_FILENAME = "lorebook.json"

#: 存储 schema 版本（与插件版本无关，只在条目结构变更时递增）
LOREBOOK_SCHEMA_VERSION = 1

#: 文件大小上限：防御「文件被替换成巨型内容」把内存打爆
MAX_LOREBOOK_BYTES = 4 * 1024 * 1024

#: 单条目正文上限（字符）：超过即拒绝保存，避免一条吃掉整个上下文
MAX_ENTRY_CONTENT_CHARS = 20000

#: 条目数量上限
MAX_ENTRIES = 500

#: 标题 / 关键词长度上限
MAX_TITLE_CHARS = 120
MAX_KEY_CHARS = 60
MAX_KEYS = 40

#: 常驻身份条目的固定 id（迁移时生成，WebUI 可编辑但 id 不变；
#: 身份条目靠这个 id 认身份，不靠任何展示标签）
PROFILE_ENTRY_ID = "profile-identity"

#: priority 自动化（v1.9.0：不再暴露给用户编辑）：
#: 常驻条目自动最高——预算紧张时「我是谁」底座必须最后被牺牲；
#: 普通条目一律同权，保留顺序完全由检索分数决定。
PRIORITY_CONSTANT = 1000
PRIORITY_NORMAL = 100

#: 迁移标记：写在 lorebook.json 里，值是被迁移的插件版本
MIGRATED_FROM_VERSION = "1.4.0"

#: 条目 id 允许字符（WebUI 传 id 时按此校验，杜绝路径拼接）
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

#: 日志回调签名与 ``plugin._log`` 一致：``(level, message, *args)``（printf 风格）
LogFn = Callable[..., None]


# ══════════════════════════════════════════════════════════════ 条目模型


def estimate_tokens(text: str) -> int:
    """粗估 token 数：CJK 逐字 1 token，其余按 4 字符 1 token。

    刻意不引入 tiktoken：插件零额外依赖，且这里只需要「量级正确」用于预算裁剪。
    """
    value = str(text or "")
    if not value:
        return 0
    cjk = sum(1 for ch in value if "　" <= ch <= "鿿" or "＀" <= ch <= "￯")
    other = len(value) - cjk
    return cjk + (other + 3) // 4


def normalize_keys(raw: Any) -> Tuple[str, ...]:
    """把关键词归一为「小写、去空、去重、保序」的元组。

    接受列表或字符串；列表里的每一项还会再按分隔符拆一次
    （配置页里常见 ``["外貌,发型"]`` 这种写法）。
    """
    if raw is None:
        return ()
    items: List[str] = []
    if isinstance(raw, str):
        items = split_keywords(raw)
    elif isinstance(raw, (list, tuple)):
        for entry in raw:
            text = str(entry or "").strip()
            if text:
                items.extend(split_keywords(text))
    else:
        return ()
    cleaned = [item[:MAX_KEY_CHARS].lower() for item in items if item.strip()]
    return tuple(dict.fromkeys(cleaned))[:MAX_KEYS]


@dataclass
class LoreEntry:
    """设定库单条目。"""

    id: str = ""
    title: str = ""
    content: str = ""
    keys: Tuple[str, ...] = ()
    constant: bool = False
    #: 是否参与打分检索（False = 备查层，只按标题取；旧数据缺省 True）
    searchable: bool = True
    enabled: bool = True
    #: 内部字段：自动化，不接受用户输入（常驻 1000 / 普通 100）
    priority: int = PRIORITY_NORMAL
    source: str = "webui"
    #: v1.11.0 内部字段：关键词增强留下的「已增强」指纹，**不接受用户输入**。
    #: 存的是增强完成后 keys 的指纹，而不是一个布尔标记 —— 这样用户之后
    #: 手改关键词（指纹变了）会自动重新变成待增强，不需要额外清理逻辑。
    #: 空串 = 从未增强过（旧数据缺省即空，行为与升级前一致）。
    enhanced_sig: str = ""

    @property
    def token_estimate(self) -> int:
        """条目进上下文时的 token 估算（含标题行）。"""
        return estimate_tokens(self.render())

    @property
    def is_blank(self) -> bool:
        """空条目守卫：标题、正文、关键词全空即无效。"""
        return not self.title.strip() and not self.content.strip() and not self.keys

    def render(self) -> str:
        """渲染成给模型看的文本（不可信内容一律硬中和）。"""
        title = neutralize(self.title.strip()) or "未命名"
        body = neutralize(self.content.strip())
        return f"【{title}】{body}" if body else f"【{title}】"

    def to_dict(self) -> Dict[str, Any]:
        """序列化（token_estimate 是派生值，一并写出方便 WebUI 直接展示）。"""
        return {
            "id": self.id,
            "title": self.title,
            "content": self.content,
            "keys": list(self.keys),
            "constant": self.constant,
            "searchable": self.searchable,
            "enabled": self.enabled,
            "priority": self.priority,
            "source": self.source,
            "enhanced_sig": self.enhanced_sig,
            "token_estimate": self.token_estimate,
        }


class EntryValidationError(ValueError):
    """条目字段不合法（WebUI 保存时返回给前端可读原因）。"""


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(low, number), high)


def make_entry(raw: Mapping[str, Any], *, entry_id: str = "", source: str = "webui") -> LoreEntry:
    """把外部字典（WebUI 提交 / 迁移素材）构造成合法条目；不合法即抛错。

    读盘用 ``parse_entry``（宽松、坏字段降级），写盘用本函数（严格、拒绝脏数据）。

    v1.9.0 字段精简：
    - ``priority`` **不再接受用户输入**，按 constant 自动取值（常驻最高）；
    - 旧字段（group/order/scan_depth/secondary_*）传进来一律忽略，不报错——
      旧版前端/旧数据过渡期不能因为多传了字段就保存失败；
    - ``searchable`` 缺省 True（旧数据没有该字段 = 参与检索，行为不变）。
    """
    if not isinstance(raw, Mapping):
        raise EntryValidationError("条目必须是对象")
    title = str(raw.get("title") or "").strip()[:MAX_TITLE_CHARS]
    content = str(raw.get("content") or "").strip()
    if len(content) > MAX_ENTRY_CONTENT_CHARS:
        raise EntryValidationError(f"正文超过 {MAX_ENTRY_CONTENT_CHARS} 字符上限，请拆成多条")
    keys = normalize_keys(raw.get("keys"))
    constant = bool(raw.get("constant", False))
    if not title and not content and not keys:
        raise EntryValidationError("标题、正文、关键词不能全空")
    # v1.9.0：检索不再只靠关键词子串（同义词 + 标题/正文加权都能命中），
    # 因此不再强制「非常驻必须有关键词」——只填标题/正文的条目也能被查到。
    resolved_id = str(entry_id or raw.get("id") or "").strip()
    if resolved_id and not _ID_RE.match(resolved_id):
        raise EntryValidationError("条目 id 只能包含字母、数字、下划线和连字符（≤64 字符）")
    return LoreEntry(
        id=resolved_id or new_entry_id(),
        title=title,
        content=content,
        keys=keys,
        constant=constant,
        searchable=bool(raw.get("searchable", True)),
        enabled=bool(raw.get("enabled", True)),
        priority=PRIORITY_CONSTANT if constant else PRIORITY_NORMAL,
        source=str(raw.get("source") or source).strip()[:40] or source,
        # ⚠ 刻意**不**从 raw 读 enhanced_sig：它是内部字段，WebUI 提交一律不带。
        # 编辑已有条目时由 api_lorebook_save 显式决定是否保留（见那里的注释），
        # 否则前端随便传个值就能把「已增强」状态刷掉或伪造出来。
        enhanced_sig="",
    )


def new_entry_id() -> str:
    """生成条目 id（时间戳 + 随机后缀，不含路径分隔符）。"""
    return "e{}{:04x}".format(int(time.time() * 1000), int.from_bytes(os.urandom(2), "big"))


def parse_entry(raw: Any, log: Optional[LogFn] = None) -> Optional[LoreEntry]:
    """宽松解析磁盘条目：坏字段降级为默认值，整条不可用时跳过并记日志。"""
    if not isinstance(raw, Mapping):
        if log is not None:
            log("warning", "设定条目不是对象，已跳过")
        return None
    try:
        entry = make_entry(raw, source=str(raw.get("source") or "webui"))
        # ★ make_entry 刻意不认 enhanced_sig（防前端伪造），但**读盘**必须保留它，
        #   否则每次重启都把「已增强」状态清空 ⇒ 幂等跳过失效、重复烧 token。
        entry.enhanced_sig = str(raw.get("enhanced_sig") or "")[:64]
    except EntryValidationError:
        # 读盘容错：脏字段不该让整个设定库失效，退到最小可用形态。
        # v1.9.0：旧字段（group/order/scan_depth/secondary_*）在此静默忽略，
        # 旧文件照常加载，下次保存时自然消失。
        constant = bool(raw.get("constant", False))
        entry = LoreEntry(
            id=str(raw.get("id") or "").strip()[:64] or new_entry_id(),
            title=str(raw.get("title") or "").strip()[:MAX_TITLE_CHARS],
            content=str(raw.get("content") or "").strip()[:MAX_ENTRY_CONTENT_CHARS],
            keys=normalize_keys(raw.get("keys")),
            constant=constant,
            searchable=bool(raw.get("searchable", True)),
            enabled=bool(raw.get("enabled", True)),
            priority=PRIORITY_CONSTANT if constant else PRIORITY_NORMAL,
            source=str(raw.get("source") or "webui").strip()[:40] or "webui",
            enhanced_sig=str(raw.get("enhanced_sig") or "")[:64],
        )
        if not _ID_RE.match(entry.id):
            entry.id = new_entry_id()
        if log is not None:
            log("warning", "设定条目「%s」字段不合法，已按默认值降级加载", entry.title or entry.id)
    if entry.is_blank:
        if log is not None:
            log("info", "设定条目「%s」为空，已跳过", entry.id)
        return None
    return entry


# ══════════════════════════════════════════════════════════════ 存储（原子读写）


@dataclass
class LoreBook:
    """设定库全集。"""

    entries: List[LoreEntry] = field(default_factory=list)
    version: int = LOREBOOK_SCHEMA_VERSION
    migrated_from: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "migrated_from": self.migrated_from,
            "updated_at": self.updated_at,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    def find(self, entry_id: str) -> Optional[LoreEntry]:
        for entry in self.entries:
            if entry.id == entry_id:
                return entry
        return None


def load_lorebook(path: Path, log: Optional[LogFn] = None) -> Optional[LoreBook]:
    """读设定库；文件不存在返回 None（调用方据此决定是否迁移）。

    文件损坏时**不静默当成空**：抛 ValueError 让调用方保留原文件并告警，
    避免一次坏读把用户全部条目覆盖成空（不可逆数据丢失）。
    """
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"设定库文件不可读：{exc}") from exc
    if size > MAX_LOREBOOK_BYTES:
        raise ValueError(f"设定库文件超过 {MAX_LOREBOOK_BYTES // (1024 * 1024)} MB，拒绝加载")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"设定库 JSON 解析失败：{exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("设定库根节点必须是对象")
    entries: List[LoreEntry] = []
    seen: set = set()
    for item in raw.get("entries") or ():
        entry = parse_entry(item, log=log)
        if entry is None:
            continue
        if entry.id in seen:
            entry.id = new_entry_id()
            if log is not None:
                log("warning", "设定条目 id 重复，已为「%s」重新分配 id", entry.title)
        seen.add(entry.id)
        entries.append(entry)
        if len(entries) >= MAX_ENTRIES:
            if log is not None:
                log("warning", "设定条目超过 %d 条上限，其余已忽略", MAX_ENTRIES)
            break
    return LoreBook(
        entries=entries,
        version=_as_int(raw.get("version"), LOREBOOK_SCHEMA_VERSION, 1, 999),
        migrated_from=str(raw.get("migrated_from") or ""),
        updated_at=float(raw.get("updated_at") or 0.0),
    )


def save_lorebook(path: Path, book: LoreBook) -> None:
    """原子写：同目录临时文件 + ``os.replace``（Windows 上同为原子替换）。

    先写临时文件再替换，保证任何时刻磁盘上要么是旧全本、要么是新全本，
    不会出现「写了一半进程被杀」的空/残缺文件。
    """
    book.updated_at = time.time()
    payload = json.dumps(book.to_dict(), ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


# ══════════════════════════════════════════════════════════════ 匹配引擎


@dataclass
class MatchHit:
    """一次命中。"""

    entry: LoreEntry
    score: float
    reason: str = ""


def match_entries(
    entries: Sequence[LoreEntry],
    query: str = "",
    *,
    window: int = 0,
    include_constant: bool = True,
    threshold: float = 0.0,
    table: Optional[Mapping[str, Tuple[str, ...]]] = None,
    fuzzy_fallback: bool = True,
) -> List[MatchHit]:
    """本地语义检索（v1.9.0）：同义词搭桥 + 三层加权 + 单字兜底。

    打分逻辑全部在 ``search_si``（纯模块、零依赖、可脱机单测），
    本函数只负责：过滤停用/空条目 → 并入常驻 → 阈值过滤 → 稳定排序。

    Args:
        entries: 全部条目（含 disabled，内部会过滤）。
        query: 检索文本（工具侧把 query/title/keyword 拼成一段）。
        window: 最多返回几条命中（0 = 不限）。**v1.9.0 语义变更**：
            旧版是 scan_depth 扫描窗口，该字段已删；现在就是结果条数上限。
        include_constant: 是否把常驻条目一并纳入（检索场景 True）。
        threshold: 命中阈值（``[search] match_threshold``）；低于它的
            弱相关不返回。0 = 不过滤。常驻条目不受阈值约束。
        table: 同义词表；None 用内置表。
        fuzzy_fallback: 词组级零命中时是否降级单字兜底。

    排序：常驻优先 → score 降序 → 正文短的优先 → id（稳定，便于测试）。
    备查条目（searchable=False）不参与打分，只由调用方按标题另取。
    """
    text = str(query or "").strip()
    hits: List[MatchHit] = []
    if include_constant:
        for entry in entries:
            if entry.enabled and not entry.is_blank and entry.constant:
                hits.append(MatchHit(entry=entry, score=1000.0, reason="常驻条目"))
    if text:
        for score, reason, entry in search_si.rank_entries(
            entries, text, table=table, fuzzy_fallback=fuzzy_fallback
        ):
            if entry.constant:
                continue  # 常驻已按固定高分纳入，不重复打分
            if threshold > 0.0 and score < threshold:
                continue
            hits.append(MatchHit(entry=entry, score=score, reason=reason))
    hits.sort(
        key=lambda hit: (
            0 if hit.entry.constant else 1,
            -hit.score,
            len(hit.entry.content),
            hit.entry.id,
        )
    )
    if window > 0:
        # 常驻不占窗口名额：窗口约束的是「检索命中」，身份底座另算
        constants = [hit for hit in hits if hit.entry.constant]
        normals = [hit for hit in hits if not hit.entry.constant][:window]
        hits = constants + normals
    return hits


def apply_budget(
    hits: Sequence[MatchHit],
    token_budget: int,
) -> Tuple[List[MatchHit], List[MatchHit]]:
    """按 token 预算裁剪。

    规则（确定性，可单测）：
    1. **常驻条目先占位**（priority 自动化后常驻恒最高）；
    2. 剩余预算给命中条目，按 **priority 降序 → score 降序**（大的先保留）；
    3. 单条超剩余预算就跳过（不截断正文——半截人设比没有更危险）；
    4. ``token_budget <= 0`` 表示不限预算。

    Returns:
        (保留的命中, 被预算挤掉的命中)；保留列表最终按「常驻在前、
        分数高的在前」输出（v1.9.0：order 字段已删，不再按插入顺序）。
    """
    ordered = list(hits)
    if token_budget <= 0:
        return _sort_for_output(ordered), []

    constants = [hit for hit in ordered if hit.entry.constant]
    normals = [hit for hit in ordered if not hit.entry.constant]
    constants.sort(key=lambda hit: (-hit.entry.priority, -hit.score, hit.entry.id))
    normals.sort(key=lambda hit: (-hit.entry.priority, -hit.score, hit.entry.id))

    kept: List[MatchHit] = []
    dropped: List[MatchHit] = []
    used = 0
    for hit in constants + normals:
        cost = hit.entry.token_estimate
        if used + cost <= token_budget:
            kept.append(hit)
            used += cost
        else:
            dropped.append(hit)
    return _sort_for_output(kept), dropped


def _sort_for_output(hits: Sequence[MatchHit]) -> List[MatchHit]:
    """输出顺序：常驻在前，其余按 priority 降序 → score 降序（最相关的在前）。"""
    return sorted(
        hits,
        key=lambda hit: (0 if hit.entry.constant else 1, -hit.entry.priority, -hit.score, hit.entry.id),
    )


def render_hits(hits: Sequence[MatchHit], *, dropped: Sequence[MatchHit] = (), mode_note: str = "") -> str:
    """把命中渲染成工具返回文本。

    全部命中都被预算挤掉时也要说清「命中了但装不下」——否则用户看到的是
    「没有命中」，会误以为关键词写错了，而真实原因是预算太小。
    """
    if not hits and not dropped:
        return "设定库里没有命中的条目。"
    if not hits:
        titles = "、".join(hit.entry.title or hit.entry.id for hit in dropped[:6])
        return (
            f"设定库命中 {len(dropped)} 条，但全部超出 token 预算被省略（{titles}）。"
            "请调大 [search] token_budget，或把长条目拆短。"
        )
    lines: List[str] = [f"设定库命中 {len(hits)} 条（工具检索模式，不自动注入）："]
    for index, hit in enumerate(hits, start=1):
        marks: List[str] = []
        if hit.entry.constant:
            marks.append("常驻")
        if not hit.entry.searchable:
            marks.append("备查")
        suffix = f"（{'｜'.join(marks)}）" if marks else ""
        lines.append("")
        lines.append(f"{index}. {hit.entry.render()}{suffix}")
    if dropped:
        titles = "、".join(hit.entry.title or hit.entry.id for hit in dropped[:6])
        lines.append("")
        lines.append(
            f"另有 {len(dropped)} 条命中因 token 预算被省略（{titles}）；"
            "如需查看请缩小检索范围或调大预算。"
        )
    if mode_note:
        lines.append("")
        lines.append(mode_note)
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════ 一次性迁移


def build_profile_entry(profile: Any) -> Optional[LoreEntry]:
    """把 ``[profile]`` 渲染成**常驻条目**（设定库里的「我是谁」底座）。

    全空返回 None。名字进主关键词，其余字段进正文；``constant=True``
    保证它在任何一次检索里都参与（仍受 token 预算约束）。
    """
    lines: List[str] = []
    name = ""
    for key, label in PROFILE_FIELDS:
        value = str(_pick(profile, key) or "").strip()
        if not value:
            continue
        if key == "name":
            name = value
            lines.append(f"我是{value}。")
        else:
            lines.append(f"{label}：{value}")
    if not lines:
        return None
    keys = normalize_keys([name]) if name else ()
    return LoreEntry(
        id=PROFILE_ENTRY_ID,
        title="我是谁",
        content="\n".join(lines),
        keys=keys or ("我是谁",),
        constant=True,
        searchable=True,
        priority=PRIORITY_CONSTANT,
        enabled=True,
        source="profile",
    )


def _pick(raw: Any, key: str) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(key)
    return getattr(raw, key, None)


def migrate_from_config(
    *,
    infos: Iterable[Any],
    profile: Any = None,
    log: Optional[LogFn] = None,
) -> LoreBook:
    """从 ``config.general.infos`` + ``[profile]`` 生成初始设定库。

    - infos 的 title/keywords/full_information 一一映射为 title/keys/content；
    - 没有关键词的 infos 条目转成**常驻条目**（保守策略：旧数据宁可多带，
      不可静默丢——v1.9.0 检索虽不再依赖关键词，迁移口径仍保持不变）；
    - profile 生成固定 id 的常驻身份条目（priority 自动最高，输出恒在最前）；
    - 写 ``migrated_from`` 标记；**不动 config.toml**，可随时回滚到旧版本。
    """
    entries: List[LoreEntry] = []
    profile_entry = build_profile_entry(profile)
    if profile_entry is not None:
        entries.append(profile_entry)
    for index, raw in enumerate(infos or (), start=1):
        title = str(_pick(raw, "title") or "").strip()
        content = str(_pick(raw, "full_information") or "").strip()
        keys = normalize_keys(_pick(raw, "keywords"))
        if not title and not content and not keys:
            if log is not None:
                log("info", "迁移：第 %d 条自我信息为空，已跳过", index)
            continue
        entry = LoreEntry(
            id=f"info-{index:03d}",
            title=title[:MAX_TITLE_CHARS],
            content=content[:MAX_ENTRY_CONTENT_CHARS],
            keys=keys,
            constant=not keys,
            searchable=True,
            priority=PRIORITY_CONSTANT if not keys else PRIORITY_NORMAL,
            enabled=True,
            source="config.infos",
        )
        entries.append(entry)
        if len(entries) >= MAX_ENTRIES:
            break
    if log is not None:
        log(
            "info",
            "设定库首次初始化：从旧版配置导入 %d 条（含身份常驻条目 %d 条），"
            "旧 config.toml 未改动，可随时回滚",
            len(entries),
            1 if profile_entry is not None else 0,
        )
    return LoreBook(entries=entries, migrated_from=MIGRATED_FROM_VERSION, updated_at=time.time())
