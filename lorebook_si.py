# -*- coding: utf-8 -*-
"""世界书纯模块：条目模型、JSON 原子读写、关键词匹配引擎、token 预算裁剪、一次性迁移。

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
   ⇒ 世界书条目唯一的可写落点就是插件自己的文件。

2. **零 hook 的代价（明确保留）**：本插件不注册任何 hook，不改写模型请求。
   世界书条目**只在 planner 主动调用 search_self_information 时才进入上下文**。
   模型不调工具时，条目等于不存在。对冲手段：工具描述里写强引导句 +
   ``/世界书状态`` 显式标注「工具检索（不自动注入）」+ README 写清边界。

3. **与 SillyTavern World Info 的对应关系**（保留语义、去掉注入相关的字段）：
   - 主关键词 keys → OR 命中；
   - 次要关键词 secondary_keys + secondary_logic(and/or/not) → 二次过滤；
   - constant → 常驻条目（不依赖关键词，总是参与）；
   - order → 插入顺序（小的在前）；
   - priority → 预算裁剪时的保留优先级（**大的先保留**，与 order 相互独立）；
   - group → 分组（WebUI 归类展示，不参与匹配）；
   - scan_depth → 扫描深度：本插件没有「最近 N 条消息」的注入时机，
     语义落为**该条目允许被多大的检索窗口命中**，工具侧由 limit 控制，
     条目侧 scan_depth 用于「窗口外的条目不参与」（0 = 不限）；
   - token_estimate → 自动估算，供预算裁剪。
   刻意**不实现**：sticky / cooldown / delay / 递归扫描——它们全部依赖
   「每轮自动注入」这个本插件不具备的时机，实现了也无法生效（假功能）。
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
    from .identity_si import PROFILE_FIELDS, neutralize, split_keywords
else:  # 平铺兜底（脚本直跑/本地测试）
    from identity_si import PROFILE_FIELDS, neutralize, split_keywords

#: 世界书文件名（落 data_dir，与 config.toml 解耦）
LOREBOOK_FILENAME = "lorebook.json"

#: 存储 schema 版本（与插件版本无关，只在条目结构变更时递增）
LOREBOOK_SCHEMA_VERSION = 1

#: 文件大小上限：防御「文件被替换成巨型内容」把内存打爆
MAX_LOREBOOK_BYTES = 4 * 1024 * 1024

#: 单条目正文上限（字符）：超过即拒绝保存，避免一条吃掉整个上下文
MAX_ENTRY_CONTENT_CHARS = 20000

#: 条目数量上限
MAX_ENTRIES = 500

#: 标题 / 关键词 / 分组长度上限
MAX_TITLE_CHARS = 120
MAX_KEY_CHARS = 60
MAX_KEYS = 40
MAX_GROUP_CHARS = 40

#: 次要关键词逻辑
SECONDARY_LOGICS = ("and", "or", "not")

#: 常驻身份条目的固定 id / 分组（迁移时生成，WebUI 可编辑但 id 不变）
PROFILE_ENTRY_ID = "profile-identity"
PROFILE_GROUP = "身份"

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
    """世界书单条目。"""

    id: str = ""
    title: str = ""
    content: str = ""
    keys: Tuple[str, ...] = ()
    secondary_keys: Tuple[str, ...] = ()
    secondary_logic: str = "and"
    constant: bool = False
    priority: int = 100
    order: int = 100
    group: str = ""
    scan_depth: int = 0
    enabled: bool = True
    source: str = "webui"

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
            "secondary_keys": list(self.secondary_keys),
            "secondary_logic": self.secondary_logic,
            "constant": self.constant,
            "priority": self.priority,
            "order": self.order,
            "group": self.group,
            "scan_depth": self.scan_depth,
            "enabled": self.enabled,
            "source": self.source,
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
    """
    if not isinstance(raw, Mapping):
        raise EntryValidationError("条目必须是对象")
    title = str(raw.get("title") or "").strip()[:MAX_TITLE_CHARS]
    content = str(raw.get("content") or "").strip()
    if len(content) > MAX_ENTRY_CONTENT_CHARS:
        raise EntryValidationError(f"正文超过 {MAX_ENTRY_CONTENT_CHARS} 字符上限，请拆成多条")
    keys = normalize_keys(raw.get("keys"))
    secondary = normalize_keys(raw.get("secondary_keys"))
    logic = str(raw.get("secondary_logic") or "and").strip().lower()
    if logic not in SECONDARY_LOGICS:
        raise EntryValidationError(f"次要关键词逻辑只能是 {'/'.join(SECONDARY_LOGICS)}")
    constant = bool(raw.get("constant", False))
    if not title and not content and not keys:
        raise EntryValidationError("标题、正文、主关键词不能全空")
    if not constant and not keys:
        raise EntryValidationError("非常驻条目必须至少有一个主关键词，否则永远不会被命中")
    resolved_id = str(entry_id or raw.get("id") or "").strip()
    if resolved_id and not _ID_RE.match(resolved_id):
        raise EntryValidationError("条目 id 只能包含字母、数字、下划线和连字符（≤64 字符）")
    return LoreEntry(
        id=resolved_id or new_entry_id(),
        title=title,
        content=content,
        keys=keys,
        secondary_keys=secondary,
        secondary_logic=logic,
        constant=constant,
        priority=_as_int(raw.get("priority"), 100, 0, 10000),
        order=_as_int(raw.get("order"), 100, 0, 10000),
        group=str(raw.get("group") or "").strip()[:MAX_GROUP_CHARS],
        scan_depth=_as_int(raw.get("scan_depth"), 0, 0, 1000),
        enabled=bool(raw.get("enabled", True)),
        source=str(raw.get("source") or source).strip()[:40] or source,
    )


def new_entry_id() -> str:
    """生成条目 id（时间戳 + 随机后缀，不含路径分隔符）。"""
    return "e{}{:04x}".format(int(time.time() * 1000), int.from_bytes(os.urandom(2), "big"))


def parse_entry(raw: Any, log: Optional[LogFn] = None) -> Optional[LoreEntry]:
    """宽松解析磁盘条目：坏字段降级为默认值，整条不可用时跳过并记日志。"""
    if not isinstance(raw, Mapping):
        if log is not None:
            log("warning", "世界书条目不是对象，已跳过")
        return None
    try:
        entry = make_entry(raw, source=str(raw.get("source") or "webui"))
    except EntryValidationError:
        # 读盘容错：脏字段不该让整本世界书失效，退到最小可用形态
        entry = LoreEntry(
            id=str(raw.get("id") or "").strip()[:64] or new_entry_id(),
            title=str(raw.get("title") or "").strip()[:MAX_TITLE_CHARS],
            content=str(raw.get("content") or "").strip()[:MAX_ENTRY_CONTENT_CHARS],
            keys=normalize_keys(raw.get("keys")),
            secondary_keys=normalize_keys(raw.get("secondary_keys")),
            secondary_logic=str(raw.get("secondary_logic") or "and").lower()
            if str(raw.get("secondary_logic") or "and").lower() in SECONDARY_LOGICS
            else "and",
            constant=bool(raw.get("constant", False)),
            priority=_as_int(raw.get("priority"), 100, 0, 10000),
            order=_as_int(raw.get("order"), 100, 0, 10000),
            group=str(raw.get("group") or "").strip()[:MAX_GROUP_CHARS],
            scan_depth=_as_int(raw.get("scan_depth"), 0, 0, 1000),
            enabled=bool(raw.get("enabled", True)),
            source=str(raw.get("source") or "webui").strip()[:40] or "webui",
        )
        if not _ID_RE.match(entry.id):
            entry.id = new_entry_id()
        if log is not None:
            log("warning", "世界书条目「%s」字段不合法，已按默认值降级加载", entry.title or entry.id)
    if entry.is_blank:
        if log is not None:
            log("info", "世界书条目「%s」为空，已跳过", entry.id)
        return None
    return entry


# ══════════════════════════════════════════════════════════════ 存储（原子读写）


@dataclass
class LoreBook:
    """世界书全集。"""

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

    def groups(self) -> List[str]:
        """分组清单（去重保序，空分组归到「未分组」）。"""
        names: List[str] = []
        for entry in self.entries:
            label = entry.group or "未分组"
            if label not in names:
                names.append(label)
        return names


def load_lorebook(path: Path, log: Optional[LogFn] = None) -> Optional[LoreBook]:
    """读世界书；文件不存在返回 None（调用方据此决定是否迁移）。

    文件损坏时**不静默当成空**：抛 ValueError 让调用方保留原文件并告警，
    避免一次坏读把用户全部条目覆盖成空（不可逆数据丢失）。
    """
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"世界书文件不可读：{exc}") from exc
    if size > MAX_LOREBOOK_BYTES:
        raise ValueError(f"世界书文件超过 {MAX_LOREBOOK_BYTES // (1024 * 1024)} MB，拒绝加载")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"世界书 JSON 解析失败：{exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("世界书根节点必须是对象")
    entries: List[LoreEntry] = []
    seen: set = set()
    for item in raw.get("entries") or ():
        entry = parse_entry(item, log=log)
        if entry is None:
            continue
        if entry.id in seen:
            entry.id = new_entry_id()
            if log is not None:
                log("warning", "世界书条目 id 重复，已为「%s」重新分配 id", entry.title)
        seen.add(entry.id)
        entries.append(entry)
        if len(entries) >= MAX_ENTRIES:
            if log is not None:
                log("warning", "世界书条目超过 %d 条上限，其余已忽略", MAX_ENTRIES)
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


def _haystack(entry: LoreEntry) -> str:
    return " ".join((entry.title, entry.content, " ".join(entry.keys))).lower()


def _secondary_ok(entry: LoreEntry, text: str) -> Tuple[bool, str]:
    """次要关键词过滤：and 全含 / or 任一含 / not 全不含。

    没有次要关键词时恒通过（与 SillyTavern 一致）。
    """
    if not entry.secondary_keys:
        return True, ""
    present = [key for key in entry.secondary_keys if key in text]
    logic = entry.secondary_logic
    if logic == "and":
        missing = [key for key in entry.secondary_keys if key not in text]
        if missing:
            return False, "次要关键词未全部出现：" + "、".join(missing)
        return True, "次要关键词 AND 全命中"
    if logic == "or":
        if not present:
            return False, "次要关键词一个也没出现"
        return True, "次要关键词 OR 命中：" + "、".join(present)
    # not：出现任何一个即排除
    if present:
        return False, "命中排除词：" + "、".join(present)
    return True, "未命中排除词"


def match_entries(
    entries: Sequence[LoreEntry],
    query: str = "",
    *,
    window: int = 0,
    include_constant: bool = True,
) -> List[MatchHit]:
    """关键词匹配：主关键词 OR → 次要逻辑过滤 → 打分排序。

    Args:
        entries: 全部条目（含 disabled，内部会过滤）。
        query: 检索文本（工具侧把 query/title/keyword 拼成一段）。
        window: 检索窗口大小；条目 ``scan_depth > 0`` 且 ``window > scan_depth``
            时不参与（0 = 不限）。``window=0`` 表示调用方不限窗口。
        include_constant: 是否把常驻条目一并纳入（检索场景 True）。

    排序：常驻优先 → score 降序 → order 升序 → id（稳定，便于测试）。
    """
    text = str(query or "").strip().lower()
    hits: List[MatchHit] = []
    for entry in entries:
        if not entry.enabled or entry.is_blank:
            continue
        if window > 0 and entry.scan_depth > 0 and window > entry.scan_depth:
            continue
        if entry.constant:
            if include_constant:
                hits.append(MatchHit(entry=entry, score=1000.0, reason="常驻条目"))
            continue
        if not text:
            continue
        matched = [key for key in entry.keys if key in text]
        if not matched:
            continue
        ok, note = _secondary_ok(entry, text)
        if not ok:
            continue
        # 命中越长越具体：长关键词权重更高；标题命中额外加分
        score = sum(20.0 + 4.0 * len(key) for key in matched)
        if entry.title and entry.title.lower() in text:
            score += 30.0
        reason = "主关键词命中：" + "、".join(matched)
        if note:
            reason += f"（{note}）"
        hits.append(MatchHit(entry=entry, score=score, reason=reason))
    hits.sort(key=lambda hit: (0 if hit.entry.constant else 1, -hit.score, hit.entry.order, hit.entry.id))
    return hits


def apply_budget(
    hits: Sequence[MatchHit],
    token_budget: int,
) -> Tuple[List[MatchHit], List[MatchHit]]:
    """按 token 预算裁剪。

    规则（确定性，可单测）：
    1. **常驻条目先占位**，按 order 升序；常驻超预算时按 priority 降序保留能装下的；
    2. 剩余预算给命中条目，按 **priority 降序**（大的先保留）→ score 降序 → order 升序；
    3. 单条超剩余预算就跳过（不截断正文——半截人设比没有更危险）；
    4. ``token_budget <= 0`` 表示不限预算。

    Returns:
        (保留的命中, 被预算挤掉的命中)；保留列表最终按 order 升序输出（插入顺序）。
    """
    ordered = list(hits)
    if token_budget <= 0:
        return _sort_for_output(ordered), []

    constants = [hit for hit in ordered if hit.entry.constant]
    normals = [hit for hit in ordered if not hit.entry.constant]
    constants.sort(key=lambda hit: (-hit.entry.priority, hit.entry.order, hit.entry.id))
    normals.sort(key=lambda hit: (-hit.entry.priority, -hit.score, hit.entry.order, hit.entry.id))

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
    """输出顺序：常驻在前，其余按 order 升序（同 order 按 priority 降序）。"""
    return sorted(
        hits,
        key=lambda hit: (0 if hit.entry.constant else 1, hit.entry.order, -hit.entry.priority, hit.entry.id),
    )


def render_hits(hits: Sequence[MatchHit], *, dropped: Sequence[MatchHit] = (), mode_note: str = "") -> str:
    """把命中渲染成工具返回文本。

    全部命中都被预算挤掉时也要说清「命中了但装不下」——否则用户看到的是
    「没有命中」，会误以为关键词写错了，而真实原因是预算太小。
    """
    if not hits and not dropped:
        return "世界书里没有命中的条目。"
    if not hits:
        titles = "、".join(hit.entry.title or hit.entry.id for hit in dropped[:6])
        return (
            f"世界书命中 {len(dropped)} 条，但全部超出 token 预算被省略（{titles}）。"
            "请调大 [search] token_budget，或把长条目拆短。"
        )
    lines: List[str] = [f"世界书命中 {len(hits)} 条（工具检索模式，不自动注入）："]
    for index, hit in enumerate(hits, start=1):
        marks: List[str] = []
        if hit.entry.constant:
            marks.append("常驻")
        if hit.entry.group:
            marks.append(hit.entry.group)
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
    """把 ``[profile]`` 渲染成**常驻条目**（世界书里的「我是谁」底座）。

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
        priority=1000,
        order=0,
        group=PROFILE_GROUP,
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
    """从 ``config.general.infos`` + ``[profile]`` 生成初始世界书。

    - infos 的 title/keywords/full_information 一一映射为 title/keys/content；
    - 没有关键词的 infos 条目转成**常驻条目**（否则永远命不中，等于静默丢数据）；
    - profile 生成固定 id 的常驻身份条目，排在最前（order=0）；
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
            priority=100,
            order=100 + index,
            group="档案",
            enabled=True,
            source="config.infos",
        )
        entries.append(entry)
        if len(entries) >= MAX_ENTRIES:
            break
    if log is not None:
        log(
            "info",
            "世界书首次初始化：从旧版配置导入 %d 条（含身份常驻条目 %d 条），"
            "旧 config.toml 未改动，可随时回滚",
            len(entries),
            1 if profile_entry is not None else 0,
        )
    return LoreBook(entries=entries, migrated_from=MIGRATED_FROM_VERSION, updated_at=time.time())


def config_infos_fingerprint(infos: Iterable[Any]) -> str:
    """给 config.infos 算指纹：迁移后检测「用户还在改旧配置」并告警。"""
    import hashlib

    parts: List[str] = []
    for raw in infos or ():
        parts.append(
            "|".join(
                (
                    str(_pick(raw, "title") or ""),
                    ",".join(normalize_keys(_pick(raw, "keywords"))),
                    str(_pick(raw, "full_information") or ""),
                )
            )
        )
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]