# -*- coding: utf-8 -*-
"""self-identity：自我设定库插件入口（显示名「自我设定库」，v1.9.1 起；v1.9.2 统一术语为「设定库」；v1.9.3 删净中间版本兼容层）。

⚠ 插件 ID 与目录名仍是 ``org.mai-mai.self-identity`` / ``self-identity``，
**刻意不随显示名改**：宿主 ``plugin_runtime/runner/plugin_paths.py`` 按
``data/plugins/<plugin_id>/`` 分配 data_dir，改 ID 会让真机 lorebook.json
变成空库（设定全丢）。代码内部标识符沿用 lorebook 同理不动。

本文件是唯一允许出现 ``self.ctx`` 的地方（check_plugin.py 只扫本文件推导
能力声明）。plugin.py 只做装配：生命周期、Tool/Command 注册、依赖注入；
纯逻辑全在 ``*_si`` 模块里，经回调注入、可脱机单测。

⚠ 入口文件禁止 ``from __future__ import annotations``（pydantic 配置模型
解析需要运行时可解析的注解）。
"""

import asyncio
import copy
import json
import logging
import os
import time
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from maibot_sdk import API, Command, Field, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType
from pydantic import field_validator

if __package__:  # 包式加载（Runner 真机）
    from . import (
        enhance_si, fetch_si, gallery_si, identity_si, imageio_si, import_si, lorebook_si, search_si,
    )
else:  # 平铺兜底（脚本直跑/本地测试）
    import enhance_si
    import fetch_si
    import gallery_si
    import identity_si
    import imageio_si
    import import_si
    import lorebook_si
    import search_si

#: 插件 ID（与 _manifest.json 一致）
PLUGIN_ID = "org.mai-mai.self-identity"

#: 配置版本（1.2.3+ 硬性要求；与 PluginSectionConfig.config_version 同步）
SUPPORTED_CONFIG_VERSION = "1.12.0"

#: 人设图目录默认值（插件目录相对路径）
DEFAULT_IMAGE_DIR = "self_image"
DEFAULT_THUMB_DIR = "image_thumbup"

#: 头像缓存：24 小时磁盘缓存（runtime 目录，可重建）
AVATAR_CACHE_TTL_SECONDS = 24 * 3600.0
AVATAR_CACHE_DIR_NAME = "avatar_cache"

#: 工具返回条数上限（防 LLM 传超大 limit）
MAX_SEARCH_LIMIT = 20

#: 设定库默认 token 预算（一次检索最多带回多少 token 的条目）
DEFAULT_TOKEN_BUDGET = 1200

#: WebUI 单页最多返回几张图（返回体总量上限 512 KiB，必须自己先收敛）
WEBUI_GALLERY_PAGE_SIZE = 12

#: ★ v1.7.0 修复「图库全是无缩略图」：按**返回体预算**算每张缩略图的字符配额。
#:
#: 旧实现用 ``WEBUI_THUMB_DATA_URL_LIMIT = 24000``，注释说「宿主声明式 image 节点同口径」。
#: 这个借用是**错的**（1.4.5 源码核实）：那个 24000 在
#: ``dashboard/src/components/plugin-webui-renderer.tsx::imageSource()``，
#: 只校验**声明式渲染器**的 image 节点；本插件三页都是 ``mode: custom``，
#: ``plugin-custom-page.tsx`` 把 API 结果直接 ``postMessage`` 给 iframe，
#: **根本不经过 imageSource()**。custom 页的真实约束只有后端
#: ``webui_schema.MAX_REGISTRATION_BYTES = 512 KiB``（整个返回体）。
#:
#: 后果：实测 4/4 张代表性人设图的 512px PNG 缩略图 data URL 长 34 万~45 万字符，
#: 全部 > 24000 被 ``if len(url) <= LIMIT`` **静默丢弃** ⇒ 真机每张都显示「无缩略图」，
#: 且顶部还写着「缩略图引擎就绪」，用户完全无从判断。
#:
#: 现在：512 KiB 预算先扣掉元数据余量，再按单页张数均分给每张图。
#: 写成乘法而不是十进制字面量：既表明「512 KiB」的来历，
#: 也避免 6 位数字被「硬编码 QQ 号」门禁误判（那条正则匹配 6~12 位数字）
WEBUI_PAYLOAD_BUDGET_BYTES = 512 * 1024
#: 留给条目元数据 / 标签 / 目录路径的余量（实测 12 条元数据约 3.5 KB，给足冗余）
WEBUI_PAYLOAD_META_RESERVE = 32 * 1024
#: 单张缩略图字符配额的上下限：太低糊得没法认人，太高会挤掉同页其它图
WEBUI_THUMB_MIN_CHARS = 4000
WEBUI_THUMB_MAX_CHARS = 40000
#: 缩略图内存缓存条数上限（纯内存、重启即丢；避免每次翻页都重编码 12 张图）
WEBUI_THUMB_CACHE_ENTRIES = 48


def webui_thumb_char_budget(page_size: int = WEBUI_GALLERY_PAGE_SIZE) -> int:
    """算出单张缩略图的 data URL 字符配额（含前缀）。

    data URL 是 ASCII，1 字符 = 1 字节，故可直接用字节预算除张数。
    """
    count = max(1, int(page_size or 1))
    usable = max(0, WEBUI_PAYLOAD_BUDGET_BYTES - WEBUI_PAYLOAD_META_RESERVE)
    return max(WEBUI_THUMB_MIN_CHARS, min(WEBUI_THUMB_MAX_CHARS, usable // count))

#: ★ v1.9.0：**LLM 辅助拆解/摘要已整体移除**（那次删的是「让模型拆文档」）。
#:
#: 为什么删：真机连续三轮报错（空回复 → 思考耗尽预算 → 思考碎片被当答案）
#: 都源自「让模型把文档拆成条目」这件事本身不可靠；而用户的真实痛点是
#: **检索命中率**（「澜姐，你多高？」0 命中），拆解根本没解决它。
#: 现在改为：规则切分导入（确定性、零 token）+ 本地语义检索（同义词 +
#: 分层加权 + 单字兜底，实测 6/6 命中）。
#:
#: ★ v1.11.0：**LLM 以「关键词增强」的身份回来了，但与拆解是两件事**：
#: - 拆解（已删）：让模型**生成条目正文** ⇒ 会编造事实、不可靠；
#: - 增强（本版）：条目正文**已由规则切分/用户写好且永不改写**，
#:   模型只补 ``keys`` 检索入口词（同义/口语说法）。正文不动 ⇒ 不会人设漂移。
#:
#: 为什么值得引入（真实 rank_entries 打分实测）：内置 56 组同义词表覆盖不到
#: 长尾说法。「怕的东西/雷声」条目问「你怕打雷吗」只有 13.5 分（阈值 15 被滤），
#: 补「打雷/害怕/下雨」后三问全 30 分命中。**注意：补原文已有的词零增益**
#: （正文层本来就匹配原文词），有效性全在「原文没有的说法」上。
#:
#: 因此本版恢复 ``llm.generate`` 能力（caps 4→5），但严格限定：
#: 只有 ``enhance_si`` 相关的增强函数可以碰 ctx.llm（AST 守卫按
#: **文件+函数**双限定，见 tests/test_audit.py），检索/导入/命令全链路仍零 LLM。
#: 增强走**后台 job + 轮询**：宿主 WebUI action 有 10s 硬墙
#: （``webui_extensions.py:230`` timeout_ms=10000），同步调模型必然超时。
#:
#: 单次导入的文档字数上限（纯规则切分，无 token 成本，只防超大粘贴）
MAX_IMPORT_CHARS = 20000

#: 单次导入最多产出几条草稿（防一次粘贴切出上百条淹没审阅列表）
MAX_IMPORT_ENTRIES = 60

# ── 关键词增强（v1.11.0）────────────────────────────────────────
#: 单条模型调用的 RPC 超时默认值。
#:
#: ⚠ 这个预算覆盖宿主**整条模型回退链**（模型数 × Provider超时 × 重试次数），
#: 不是单个模型的超时（runtime-gotchas §69.1）。调大它治不了 Provider 不可达，
#: 治本在宿主模型配置里。默认 30s：增强提示词短、输出只要几个词，
#: 正常几秒就回；给 30s 是给抖动留余量，不是给长思考留余量。
DEFAULT_ENHANCE_TIMEOUT_SECONDS = 30

#: job 总时长上限默认值（0 = 不限，靠用户手动取消）。
#: 单次 ≤60 条、正常每条几秒 ⇒ 几分钟跑完，默认不设硬上限。
DEFAULT_ENHANCE_BUDGET_SECONDS = 0

#: 增强 job 结果的内存保留时长（秒）。job 不做持久化/断点续跑：
#: 已增强的条目**逐条原子落盘**，重启不丢数据；重启后重点一次按钮，
#: 「幂等跳过」会自动只跑剩下的（效果等同续跑，且零进度文件、无失效判定）。
ENHANCE_JOB_TTL_SECONDS = 600

#: 撤销快照文件名（落 data_dir，只留最近 1 次；重启后仍可撤销）
ENHANCE_UNDO_FILENAME = "enhance_undo.json"

#: 增强默认使用的宿主模型任务名。宿主 ``_DEFAULT_PLUGIN_LLM_TASK = "utils"``
#: （capabilities/core.py:12），留空也走它；显式写出来便于用户改。
DEFAULT_ENHANCE_TASK = "utils"

logger = logging.getLogger(f"plugin.{PLUGIN_ID}")


def _parse_qq_id(value: Any) -> str:
    """``qq:123`` / ``123`` → ``123``（与 qzone-feeds 同口径）。"""
    text = str(value or "").strip()
    if text.lower().startswith("qq:"):
        text = text[3:]
    return text


def _tool_param(name: str, param_type: ToolParamType, description: str, required: bool) -> ToolParameterInfo:
    """构造工具参数声明。"""
    return ToolParameterInfo(name=name, param_type=param_type, description=description, required=required)


def _unavailable_result(reason: str, **extra: Any) -> Dict[str, Any]:
    """工具不可用/失败时的兜底返回（给模型可读的原因，不抛堆栈）。"""
    result: Dict[str, Any] = {"success": False, "content": str(reason or "功能暂时不可用。")}
    result.update(extra)
    return result


def _write_json_atomic(path: Path, payload: Any) -> None:
    """原子写 JSON（与 ``lorebook_si.save_lorebook`` 同口径：tmp + os.replace）。

    撤销快照也必须是原子写：写一半被杀会留下坏文件，而坏快照意味着
    「用户以为能撤销，实际撤不了」。
    """
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _move_file(source: Path, destination: Path) -> None:
    """跨盘搬文件（上传暂存目录与图库可能不同盘，``Path.rename`` 会失败）。"""
    import shutil

    shutil.move(str(source), str(destination))


# ══════════════════════════════════════════════════════════════ 配置模型


class PluginSectionConfig(PluginConfigBase):
    """插件基础配置。"""

    __ui_label__ = "插件"
    __ui_icon__ = "user-round"
    __ui_order__ = 0

    enabled: bool = Field(default=True, description="是否启用自我身份档案插件")
    config_version: str = Field(default=SUPPORTED_CONFIG_VERSION, description="配置版本")
    debug: bool = Field(default=False, description="输出详细诊断日志")


class IdentityImageConfig(PluginConfigBase):
    """人设图库配置。"""

    __ui_label__ = "人设图库"
    __ui_icon__ = "image"
    __ui_order__ = 1

    image_dir: str = Field(
        default=DEFAULT_IMAGE_DIR,
        description="人设原图目录：插件目录相对路径或绝对路径（把人设图放进去即可）",
    )
    thumbnail_dir: str = Field(
        default=DEFAULT_THUMB_DIR,
        description="缩略图缓存目录：插件目录相对路径或绝对路径（可整体删除，会按需重建）",
    )
    thumbnail_max_px: int = Field(
        default=512, ge=128, le=1024, description="缩略图最长边像素（等比缩放）"
    )
    page_size: int = Field(
        default=10, ge=1, le=50, description="view_all_image 每页显示几张"
    )
    context_max_edge: int = Field(
        default=imageio_si.DEFAULT_CONTEXT_MAX_EDGE, ge=0, le=8192,
        description=(
            "原图进模型上下文前的长边上限像素（等比压缩，0 = 不压缩）。"
            "只影响送给模型的图，不改磁盘原图，也不改 15 MB 读取上限；"
            "Pillow 缺失时自动跳过压缩"
        ),
    )
    default_reference_tag: str = Field(
        default="默认",
        description=(
            "标记「基准参考图」的标签名：多张人设图时，带该标签的那张作为默认参考图"
            "（文件名里写 #默认 即可，如「小镜#默认,制服.jpg」）"
        ),
    )


class SearchConfig(PluginConfigBase):
    """检索配置（v1.5.0 起作用于设定条目）。"""

    __ui_label__ = "检索"
    __ui_icon__ = "search"
    __ui_order__ = 2

    default_limit: int = Field(default=5, ge=1, le=MAX_SEARCH_LIMIT, description="默认返回条数")
    match_threshold: float = Field(
        default=15.0, ge=0.0, le=200.0,
        description="命中阈值：条目总分须不低于该值才算匹配（调低更宽松，调高更严格）",
    )
    token_budget: int = Field(
        default=DEFAULT_TOKEN_BUDGET, ge=0, le=32000,
        description=(
            "一次设定检索的 token 预算（0 = 不限）。常驻条目先占位，"
            "其余按检索分数高的先保留；装不下的整条省略，不截断正文"
        ),
    )
    synonyms: List[str] = Field(
        default_factory=list,
        description=(
            "追加同义词（每行一组，用 = 连接，如「多高=身高」或「澜姐=鸣澜」）。"
            "内置表已覆盖身高/体重/年龄/姓名/职业/生日等常见问法；这里只加你的专属说法"
        ),
        json_schema_extra={
            "label": "追加同义词",
            "hint": (
                "一行一组：左边是别人可能的问法，右边是设定里的写法，多个用逗号分隔。"
                "例：多高=身高 ｜ 澜姐=鸣澜,名字 ｜ 多重=体重。"
                "这是「澜姐你多高」能查到「身高：168cm」的关键——两者字面不重合，"
                "靠同义词搭桥。留空则只用内置表。"
            ),
        },
    )
    fuzzy_fallback: bool = Field(
        default=True,
        description=(
            "同义词与词组都没命中时，降级到单字匹配兜底（能捞到「多高」的「高」）。"
            "关掉则更严格：只有词组级命中才算，召回少但噪声也少"
        ),
    )


class AdminSectionConfig(PluginConfigBase):
    """管理员鉴权（v1.5.0：4 个命令全部 fail-closed）。

    为什么必须加：``/人设状态`` 会回完整档案摘要、``/人设刷新`` 会触发全量重扫，
    v1.4.0 之前**任何群友**都能触发（零鉴权，本地已复现）。

    判定顺序：``is_local_operator``（控制台/本机操作者）直接过 →
    否则比对 ``admin_ids``。**空名单 = 只有本机操作者可用**（fail-closed，
    绝不「没配就放行」）。
    """

    __ui_label__ = "权限"
    __ui_icon__ = "shield"
    __ui_order__ = 5

    admin_ids: List[str] = Field(
        default_factory=list,
        description="允许使用本插件命令的管理员 QQ（可写纯数字 QQ 号，或带 qq: 前缀的形式）",
        json_schema_extra={
            "label": "管理员 QQ 列表",
            "hint": "留空 = 只有本机操作者能用这些命令（fail-closed）。设定库 WebUI 走宿主登录态，不受此名单影响。",
        },
    )


class LorebookSectionConfig(PluginConfigBase):
    """设定库运行参数（条目本体在 data_dir/lorebook.json，由 WebUI 编辑）。

    ⚠ 条目为什么不放 config.toml（宿主 1.4.5 源码核实的能力边界）：
    SDK 的 ConfigCapability 只有 get/get_plugin/get_all，宿主没有 config.set；
    database.save 只认宿主自有模型，插件不能建表。⇒ 插件唯一的可写落点是自有文件。
    """

    __ui_label__ = "设定库"
    __ui_icon__ = "book-open"
    __ui_order__ = 6

    auto_migrate: bool = Field(
        default=True,
        description=(
            "首次启动时把 [general] infos 与 [profile] 一次性导入设定库"
            "（幂等：lorebook.json 已存在就不再导入；旧配置不删除，可回滚）"
        ),
    )


class ImportSectionConfig(PluginConfigBase):
    """批量导入（v1.9.0，**纯规则切分、零 LLM**）。

    替代 v1.6.0~v1.8.3 的 LLM 辅助拆解：粘贴整篇设定文档 → 按规则切成
    多条草稿 → 过目后一键入库（v1.10.0 批量保存）或逐条改后保存。
    切分是确定性的，不会扩写、不会编造，因此**不需要**防扩写校验那一整套复杂度。
    """

    __ui_label__ = "批量导入"
    __ui_icon__ = "file-input"
    __ui_order__ = 7

    max_input_chars: int = Field(
        default=MAX_IMPORT_CHARS,
        ge=200,
        le=MAX_IMPORT_CHARS,
        description="单次导入的文档字数上限（纯规则切分，无 token 成本，只防超大粘贴）",
    )
    max_entries: int = Field(
        default=MAX_IMPORT_ENTRIES,
        ge=1,
        le=MAX_IMPORT_ENTRIES,
        description="单次最多产出几条草稿（防一次切出上百条淹没审阅列表）",
    )
    reference_chars: int = Field(
        default=import_si.REFERENCE_MIN_CHARS,
        ge=40,
        le=2000,
        description=(
            "超过多少字的条目自动标为「备查」（不参与打分检索，只按标题取）。"
            "短事实（身高、生日）应保持可检索；长故事（诞生叙事、日常）默认备查，"
            "避免长文在召回里制造噪声。导入后仍可在条目编辑里逐条改"
        ),
    )


class EnhanceSectionConfig(PluginConfigBase):
    """关键词增强（v1.11.0，**唯一用到模型的功能**）。

    给已入库条目补「检索入口词」：用户会问「打雷」而设定原文写「雷声」，
    内置同义词表覆盖不到这类长尾说法，交给模型补。
    **正文永不改写**，标题只在「第N段」这类无意义自动标题时建议新名。

    执行方式：WebUI 点按钮 → 后台 job 逐条串行 → 前端轮询进度。
    为什么不放在按钮里同步做：宿主 WebUI action 有 10s 硬墙
    （``webui_extensions.py:230``），同步调模型必然超时。
    """

    __ui_label__ = "关键词增强"
    __ui_icon__ = "sparkles"
    __ui_order__ = 8

    task_name: str = Field(
        default=DEFAULT_ENHANCE_TASK,
        description=(
            "增强使用的宿主模型**任务名**（不是具体模型名）。"
            "必须是宿主模型配置里已存在的任务名，否则整个 job 会立即中止并提示"
            "「未找到名为 xxx 的模型配置」。留空 = 用宿主默认任务（utils）"
        ),
    )
    timeout_seconds: int = Field(
        default=DEFAULT_ENHANCE_TIMEOUT_SECONDS,
        ge=5,
        le=300,
        description=(
            "单条调用的超时秒数。⚠ 这是宿主**整条模型回退链**的总预算"
            "（模型数 × 每模型超时 × 重试次数），不是单个模型的超时。"
            "超时的条目记为失败并跳过，不影响后面的条目。"
            "Provider 本身不可达时调大这里没用，要改宿主的模型配置"
        ),
    )
    budget_seconds: int = Field(
        default=DEFAULT_ENHANCE_BUDGET_SECONDS,
        ge=0,
        le=7200,
        description=(
            "整个增强任务的总时长上限（秒），0 = 不限（靠手动取消）。"
            "到点主动停手，已完成的条目保留"
        ),
    )
    max_entries: int = Field(
        default=enhance_si.MAX_ENHANCE_ENTRIES,
        ge=1,
        le=enhance_si.MAX_ENHANCE_ENTRIES,
        description=(
            "单次增强最多处理几条（与单次导入上限同值）。"
            "全库更多条目时分多次点——已增强的会被自动跳过，不会重复烧 token"
        ),
    )
    skip_key_count: int = Field(
        default=enhance_si.DEFAULT_SKIP_KEY_COUNT,
        ge=1,
        le=lorebook_si.MAX_KEYS,
        description=(
            "幂等跳过阈值：条目已有这么多关键词就不再增强（省 token）。"
            "★ 这是「重启后接着跑」的实现方式：判定看条目**当前状态**，"
            "所以撤销后、改正文清空关键词后都会自动重新纳入。"
            "想强制重跑可在 WebUI 勾「强制重跑」"
        ),
    )
    max_new_keys: int = Field(
        default=enhance_si.MAX_NEW_KEYS_PER_ENTRY,
        ge=1,
        le=enhance_si.MAX_NEW_KEYS_PER_ENTRY,
        description="单条最多补几个新关键词（防模型一次吐几十个把关键词灌满噪声）",
    )


class ProfileSectionConfig(PluginConfigBase):
    """身份档案（v1.5.0：作为设定库的**常驻条目**来源，不再渲染人设卡片）。

    填写后由 ``lorebook_si.build_profile_entry`` 生成固定 id ``profile-identity``
    的常驻条目（priority 自动最高），每次检索都参与、输出恒在最前。
    """

    __ui_label__ = "身份档案"
    __ui_icon__ = "id-card"
    __ui_order__ = 3

    name: str = Field(default="", description="名字")
    role: str = Field(default="", description="身份定位")
    appearance: str = Field(default="", description="外貌")
    personality: str = Field(default="", description="性格")
    speech_style: str = Field(default="", description="说话风格")
    taboos: str = Field(default="", description="忌讳")
    background: str = Field(default="", description="背景")
    self_character: str = Field(
        default="",
        description=(
            "角色识别插件（char-recog）里代表 Bot 自己的角色名（如「鸣澜」）。"
            "填写后 /设定库状态 会给出识别指引文本（图片标注为该角色即是你，"
            "需要确认时调用 recognize_character_image）。留空 = 不联动，行为与旧版一致。"
            "名字必须与 char-recog 的 characters 配置完全一致，且该角色模型已训练启用"
        ),
    )


class IdentityInfoItem(PluginConfigBase):
    """单条自我信息。"""

    title: str = Field(default="", description="信息标题，如「喜欢的食物」")
    keywords: List[str] = Field(default_factory=list, description="关键词列表，如 [\"食物\",\"喜好\"]")
    full_information: str = Field(default="", description="全量信息")

    @field_validator("keywords", mode="before")
    @classmethod
    def _split_keyword_string(cls, value: Any) -> Any:
        """容忍关键词写成字符串：按分隔符拆成列表（"a,b" → ["a","b"]）。"""
        if isinstance(value, str):
            return identity_si.split_keywords(value)
        return value


class GeneralSectionConfig(PluginConfigBase):
    """自我信息（配置页的「自我信息」节；config.toml 里是 ``[general]``）。

    ⚠ 为什么必须是一节、而不是根级字段（v1.3.0 真机缺陷的根因，宿主 1.3.2 源码核实）：

    - 宿主的插件配置页按「节名 = 点号路径」读写配置
      （dashboard `routes/plugin-config/utils.ts` 的 `getNestedRecord` / `setNestedField`）；
    - 而 SDK 会把**根级字段**塞进一个合成的 ``general`` 节
      （`maibot_sdk/config.py::generate_plugin_config_schema`）。

    于是根级 ``infos`` 在配置页里读的是 ``config.general.infos``（永远 undefined ⇒ 已有条目看不见），
    保存时写成 ``{"general": {"infos": [...]}}``，再被根模型的 ``extra="ignore"`` 丢掉 ——
    用户在配置页加满条目，插件始终读到 0 条（复现见 `tests/test_self_identity.py`）。
    把 ``infos`` 声明在名为 ``general`` 的真实节里，读写两侧就对上了。
    """

    __ui_label__ = "自我信息（建库素材·只读）"
    __ui_icon__ = "list"
    __ui_order__ = 4

    infos: List[IdentityInfoItem] = Field(
        default_factory=list,
        description="首次启动的建库素材：一次性导入设定库后本节只读，请在设定库 WebUI 编辑条目",
        json_schema_extra={
            "label": "自我信息条目（建库素材）",
            # webui 的可视化模式只渲染 label/hint/placeholder，不渲染 description（webui 契约）
            "hint": (
                "⚠ 条目本体在设定库（侧栏「设定库」页编辑）。"
                "本节只在首次建库时读一次：lorebook.json 存在时这里改了也不生效。"
            ),
        },
    )


class SelfIdentityConfig(PluginConfigBase):
    """插件配置模型。"""

    plugin: PluginSectionConfig = Field(default_factory=PluginSectionConfig)
    identity_image: IdentityImageConfig = Field(default_factory=IdentityImageConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    profile: ProfileSectionConfig = Field(default_factory=ProfileSectionConfig)
    general: GeneralSectionConfig = Field(default_factory=GeneralSectionConfig)
    admin: AdminSectionConfig = Field(default_factory=AdminSectionConfig)
    lorebook: LorebookSectionConfig = Field(default_factory=LorebookSectionConfig)
    #: ⚠ 节名刻意叫 import_ 而不是 import：import 是 Python 关键字，不能做字段名。
    #: 宿主 1.4.5 源码核实（webui/routers/plugin/config_routes.py）：配置页按
    #: **schema 节名 = 模型字段名**读写 config[section][field]，SDK dump 也不带
    #: alias——若加 alias="import" 反而造成 schema/TOML/模型三方不一致。
    #: 统一 import_ 后读、写、校验全链路一致；用户在配置页看到的是中文标签
    #: 「批量导入」，不会接触到这个内部节名。
    import_: ImportSectionConfig = Field(default_factory=ImportSectionConfig)
    enhance: EnhanceSectionConfig = Field(default_factory=EnhanceSectionConfig)



# ══════════════════════════════════════════════════════════════ 插件主体


class SelfIdentityPlugin(MaiBotPlugin):
    """自我设定库插件：条目检索 + 人设图库 + 头像获取 + 声明自检 + 管理 WebUI。

    v1.5.0 定位变更：从「人设卡片」转向**工具式设定库**——
    条目落 ``data_dir/lorebook.json``，由 custom WebUI 全功能管理；
    **保持零 hook**：不改写任何模型请求，条目只在 planner 调工具时进上下文。
    图像身份判定仍由角色识别插件（char-recog）承担，本插件零 LLM 依赖。
    """

    config_model = SelfIdentityConfig

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # 基类 __init__ 不接受参数：收下但不转发（runtime-gotchas §61.4）
        super().__init__()
        del args, kwargs
        self._gallery: List[gallery_si.SelfImageRecord] = []
        self._gallery_stats: Dict[str, Any] = {}
        self._last_refresh_ts: float = 0.0
        self._avatar_cache: Optional[fetch_si.DiskCache] = None
        self._fallback_config_instance: Optional[SelfIdentityConfig] = None
        # ── 设定库状态（v1.5.0）
        self._book: Optional[lorebook_si.LoreBook] = None
        self._book_error: str = ""
        self._book_lock = asyncio.Lock()
        # ── WebUI 缩略图缓存（v1.7.0，**仅内存**，重启即丢）
        #: (image_id, mtime, 字符配额) → data URL；OrderedDict 做 LRU 淘汰
        self._thumb_cache: "OrderedDict[Tuple[str, float, int], str]" = OrderedDict()
        # ── 关键词增强 job（v1.11.0，**仅内存**，不持久化、不做断点续跑）
        #: 当前 job（同一时刻只允许一个：重复点直接拒绝，防并发烧 token）。
        #: 已增强的条目逐条原子落盘 ⇒ 重启不丢数据；重启后重点一次按钮，
        #: 「幂等跳过」自动只跑剩下的（效果等同续跑，零进度文件）。
        self._enhance_job: Optional[Dict[str, Any]] = None
        self._enhance_task: Optional[asyncio.Task] = None

    # ---------------------------------------------------------- 配置注入防御

    @staticmethod
    def _sanitize_config(config: Any) -> Any:
        """交给 SDK 之前补齐 [plugin].config_version——版本检查排在合并默认值之前。"""
        if not isinstance(config, Mapping):
            return config  # 非 Mapping 原样透传，交给 SDK 的默认值分支
        data = dict(config)
        raw = data.get("plugin")
        section = dict(raw) if isinstance(raw, Mapping) else {}
        if not str(section.get("config_version") or "").strip():
            section["config_version"] = SUPPORTED_CONFIG_VERSION
        data["plugin"] = section
        return data

    def normalize_plugin_config(self, config_data: Any) -> Tuple[Dict[str, Any], bool]:
        """归一化配置：把**根级** ``infos`` 归拢进 ``[general]`` 节，再交给 SDK。

        宿主的插件配置页把 SDK 合成出来的 ``general`` 节当普通节读写，所以
        v1.3.0 里那个根级 ``infos`` 会被配置页静默丢弃（根因见 ``GeneralSectionConfig``
        的文档字符串）。v1.3.1 起 ``infos`` 落在真实的 ``[general]`` 节里。

        这里只做一件事：老 ``config.toml`` 的根级 ``[[infos]]`` 仍然可用 ——
        只要 ``[general] infos`` 还是空的，就把根级那批条目搬进去
        （两处都有值时以 ``[general]`` 为准并告警，绝不静默覆盖配置页里的内容）。
        """
        raw = config_data if isinstance(config_data, Mapping) else {}
        data = dict(raw)
        legacy = data.pop("infos", None)
        section = data.get("general")
        section = dict(section) if isinstance(section, Mapping) else {}
        if isinstance(legacy, list) and legacy:
            if section.get("infos"):
                self._log(
                    "warning",
                    "根级 infos（%d 条）与 [general] infos（%d 条）同时存在，按 [general] 为准；"
                    "根级那批请手工合并后删除",
                    len(legacy),
                    len(section.get("infos") or []),
                )
            else:
                section["infos"] = legacy
                self._log(
                    "info",
                    "检测到根级 infos（%d 条），已归拢进 [general] 节（下次保存后落盘为该节）",
                    len(legacy),
                )
        elif legacy:
            # 根级 infos 存在但不是列表：不能静默丢掉（审计第 12 项）
            self._log(
                "warning",
                "根级 infos 不是列表（实际为 %s），已忽略；请把条目写进 [general] 节",
                type(legacy).__name__,
            )
        if section:
            data["general"] = section
        return super().normalize_plugin_config(self._sanitize_config(data))

    def set_plugin_config(self, config: Dict[str, Any]) -> None:
        """宿主注入配置的唯一入口：先走 SDK 主路，失败再「默认配置 + 用户已有值」逐字段修复。

        真机配置异常的报错会汇总成「插件初始化失败」且插件代码零执行，
        这里是唯一能拦住它并留下真因日志的位置（runtime-gotchas §7.1）。
        """
        sanitized = self._sanitize_config(config)
        try:
            super().set_plugin_config(sanitized)
            return
        except Exception as exc:  # noqa: BLE001 - 必须兜住，否则整个插件注册失败
            self._log(
                "error",
                "插件配置注入失败，已回退「默认配置 + 用户已有值」。真因：%s: %s",
                type(exc).__name__,
                exc,
            )
        defaults = type(self).build_default_config()
        merged = self._merge_with_defaults(
            defaults, sanitized if isinstance(sanitized, Mapping) else {}
        )
        instance = self._repair_config(type(self).get_config_model(), merged, defaults)
        if instance is None:
            self._log("error", "配置兜底修复失败，self.config 将回退默认配置")
            instance = self._build_default_instance()
        if instance is not None:
            self._plugin_config_instance = instance
            try:
                self._plugin_config_data = instance.model_dump(mode="python")
            except Exception:
                pass

    @property
    def config(self) -> SelfIdentityConfig:
        """下游保险：配置实例缺失时回退默认配置（不抛 RuntimeError 拖垮生命周期）。

        ⚠ SDK 的 ``collect_components`` 会 ``getattr`` 遍历实例的全部属性
        （``maibot_sdk/components.py`` 的 ``dir(instance)`` 循环），所以这里必须
        **安静且不改动 SDK 状态**：真因由 ``set_plugin_config`` 记 error 日志，
        本兜底只在 debug 级别留痕，且不写 ``_plugin_config_instance``。
        """
        try:
            return super().config
        except RuntimeError:
            instance = self._fallback_config_instance
            if instance is None:
                instance = self._build_default_instance()
                self._fallback_config_instance = instance
                self._log("debug", "配置实例尚未注入，config 属性回退默认配置（组件枚举阶段属正常）")
            if instance is None:
                raise
            return instance

    # ---------------------------------------------------------- 生命周期

    async def on_load(self) -> None:
        """插件加载：设定库（含首启建库）→ 图库。单点失败不阻断启动。"""
        try:
            await self._ensure_lorebook()
            count, _stats = await self._refresh_gallery()
            book = self._book
            self._log(
                "info",
                "自我设定库已加载：条目 %d（常驻 %d），人设图 %d 张，缩略图引擎=%s"
                "（零 hook：不改写模型请求，条目靠工具检索进上下文）",
                len(book.entries) if book else 0,
                sum(1 for entry in book.entries if entry.constant) if book else 0,
                count,
                "Pillow" if gallery_si.PIL_AVAILABLE else "缺失（图库降级为纯文本）",
            )
        except Exception as exc:  # noqa: BLE001 - on_load 抛异常即插件加载失败
            self._log("error", "on_load 执行异常（插件继续运行）：%s: %s", type(exc).__name__, exc)

    async def on_unload(self) -> None:
        """插件卸载：先取消增强 job，再清空内存状态。

        v1.11.0：增强 job 回来了 ⇒ 卸载**必须取消它**，否则任务会留成僵尸
        继续占宿主模型配额（runtime-gotchas §70.2）。已完成的条目已逐条
        落盘，取消不丢数据；撤销快照也在磁盘上，重启后仍可撤销。
        """
        await self._cancel_enhance_job("插件卸载")
        self._gallery = []
        self._avatar_cache = None
        self._book = None
        self._thumb_cache.clear()
        self._enhance_job = None
        self._log("info", "自我设定库已卸载")

    async def on_config_update(self, scope: str, config_data: Dict[str, Any], version: str) -> None:
        """配置热重载：真重载 infos 与图库目录（参考插件的空函数已修正）。

        WebUI 保存配置后 Runner 会先注入新配置再回调本方法，
        此时 ``self.config`` 已是最新值，直接重建派生状态即可。
        """
        del config_data, version
        try:
            await self._sync_profile_entry()
            count, stats = await self._refresh_gallery()
            self._avatar_cache = None  # 运行时目录可能变化，下次用时惰性重建
            # 图库目录可能换了：旧目录的 image_id 不该继续占着缓存
            self._thumb_cache.clear()
            book = self._book
            self._log(
                "info",
                "配置已更新（scope=%s）：设定条目 %d，人设图 %d 张（缩略图生成 %d 张）",
                scope,
                len(book.entries) if book else 0,
                count,
                stats.get("generated", 0),
            )
        except Exception as exc:  # noqa: BLE001 - 配置回调失败不能拖垮 Runner
            self._log("error", "on_config_update 执行异常：%s: %s", type(exc).__name__, exc)

    # ---------------------------------------------------------- 基础设施

    def _log(self, level: str, message: str, *args: Any) -> None:
        """统一日志入口：无 ctx 时回退模块级 logger，日志失败不拖垮业务。"""
        try:
            text = message % args if args else message
            log = self._get_logger()
            method = getattr(log, level if level in {"debug", "info", "warning", "error"} else "info")
            method(text)
        except Exception:  # noqa: BLE001
            pass

    def _plugin_dir(self) -> Path:
        """插件目录。"""
        return Path(__file__).resolve().parent

    def _resolve_configured_dir(self, configured_path: str, default_name: str) -> Path:
        """解析配置目录：空值回默认；相对路径以插件目录为基准。"""
        normalized = str(configured_path or "").strip() or default_name
        path = Path(normalized)
        if not path.is_absolute():
            path = self._plugin_dir() / normalized
        return path

    def _runtime_dir(self) -> Optional[Path]:
        """运行时可重建目录（ctx.paths.runtime_dir，拿不到时返回 None）。"""
        try:
            runtime_dir = Path(self.ctx.paths.runtime_dir)
            runtime_dir.mkdir(parents=True, exist_ok=True)
            return runtime_dir
        except Exception:  # noqa: BLE001 - FakeHost/旧 SDK 可能没有 paths
            return None

    def _data_dir(self) -> Path:
        """持久数据目录（``ctx.paths.data_dir``）。

        宿主 1.4.5 ``plugin_paths.build_plugin_paths``：
        ``<MaiBot根>/data/plugins/<plugin_id>/`` —— **在插件目录之外**，
        所以「整目录替换 + 完整重启」的真机部署流程不会丢设定库。
        FakeHost / 旧 SDK 没有 paths 时退回插件目录下 data/（仅测试路径）。
        """
        try:
            data_dir = Path(self.ctx.paths.data_dir)
            data_dir.mkdir(parents=True, exist_ok=True)
            return data_dir
        except Exception:  # noqa: BLE001
            fallback = self._plugin_dir() / "data"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback

    def _lorebook_path(self) -> Path:
        return self._data_dir() / lorebook_si.LOREBOOK_FILENAME

    # ---------------------------------------------------------- 设定库：加载 / 迁移 / 保存

    async def _ensure_lorebook(self) -> Optional[lorebook_si.LoreBook]:
        """确保设定库已加载；文件不存在时执行一次性迁移（幂等）。

        并发保护：WebUI 保存与 on_load / on_config_update 可能交叠，
        统一走 ``_book_lock``，避免两个协程同时判「文件不存在」而各写一份。
        """
        async with self._book_lock:
            return await asyncio.to_thread(self._ensure_lorebook_sync)

    def _ensure_lorebook_sync(self) -> Optional[lorebook_si.LoreBook]:
        """``_ensure_lorebook`` 的同步实现（磁盘 IO，调用方放线程池）。"""
        path = self._lorebook_path()
        try:
            book = lorebook_si.load_lorebook(path, log=self._log)
        except ValueError as exc:
            # 关键：**不覆盖坏文件**。保留原文件让用户能手工救回，插件降级运行。
            self._book_error = str(exc)
            self._log("error", "设定库加载失败（原文件已保留，未覆盖）：%s", exc)
            return self._book
        if book is None:
            if not bool(getattr(self.config.lorebook, "auto_migrate", True)):
                self._book = lorebook_si.LoreBook()
                self._log("info", "设定库为空且已关闭自动迁移；请在 WebUI 新建条目")
            else:
                self._book = lorebook_si.migrate_from_config(
                    infos=self._raw_infos(), profile=self.config.profile, log=self._log
                )
            try:
                lorebook_si.save_lorebook(path, self._book)
                self._book_error = ""
            except OSError as exc:
                self._book_error = f"设定库写盘失败：{exc}"
                self._log("error", "%s（条目仅在内存中生效，重启会丢失）", self._book_error)
        else:
            self._book = book
            self._book_error = ""
        return self._book

    def _raw_infos(self) -> List[Any]:
        section = getattr(self.config, "general", None)
        return list(getattr(section, "infos", None) or ()) if section is not None else []

    async def _save_book(self) -> Tuple[bool, str]:
        """把内存设定库原子落盘（调用方须持锁）。"""
        if self._book is None:
            return False, "设定库尚未初始化"
        try:
            await asyncio.to_thread(lorebook_si.save_lorebook, self._lorebook_path(), self._book)
        except OSError as exc:
            self._book_error = f"设定库写盘失败：{exc}"
            self._log("error", self._book_error)
            return False, self._book_error
        self._book_error = ""
        return True, ""

    async def _sync_profile_entry(self) -> None:
        """``[profile]`` 改动后同步常驻身份条目（只覆盖 source=profile 的那一条）。

        用户在 WebUI 手改过该条目（source 变成 webui）时**不覆盖**，
        避免配置热重载把 WebUI 的编辑冲掉。
        """
        async with self._book_lock:
            book = self._book
            if book is None:
                return
            existing = book.find(lorebook_si.PROFILE_ENTRY_ID)
            if existing is not None and existing.source != "profile":
                return
            fresh = lorebook_si.build_profile_entry(self.config.profile)
            if fresh is None:
                if existing is not None:
                    book.entries = [entry for entry in book.entries if entry.id != lorebook_si.PROFILE_ENTRY_ID]
                    await self._save_book()
                return
            if existing is not None and existing.to_dict() == fresh.to_dict():
                return
            book.entries = [entry for entry in book.entries if entry.id != lorebook_si.PROFILE_ENTRY_ID]
            book.entries.insert(0, fresh)
            await self._save_book()

    def _entries(self) -> List[lorebook_si.LoreEntry]:
        """当前设定条目（未初始化时给空列表，绝不抛异常）。"""
        return list(self._book.entries) if self._book is not None else []

    def _entries_as_infos(self) -> List[identity_si.IdentityInfo]:
        """把设定条目投影成 IdentityInfo，供 verify_claim 复用（零重复实现）。"""
        return [
            identity_si.IdentityInfo(
                title=entry.title,
                keywords=entry.keys,
                full_information=entry.content,
            )
            for entry in self._entries()
            if entry.enabled and not entry.is_blank
        ]

    # ---------------------------------------------------------- 鉴权（fail-closed）

    def _is_admin(self, kwargs: Mapping[str, Any]) -> bool:
        """``is_local_operator`` 直接过；否则比对 ``admin_ids``（兼容 qq:123 / 123）。

        空名单 = 只有本机操作者可用。**任何异常都判否**（fail-closed）。
        """
        try:
            if kwargs.get("is_local_operator"):
                return True
            user_id = _parse_qq_id(kwargs.get("user_id", ""))
            if not user_id:
                return False
            admin_ids = getattr(self.config.admin, "admin_ids", None) or []
            return any(_parse_qq_id(item) == user_id for item in admin_ids)
        except Exception:  # noqa: BLE001 - 鉴权失败一律拒绝
            return False

    async def _deny(self, kwargs: Dict[str, Any]) -> Tuple[bool, str, int]:
        """拒绝非管理员：回一句提示并拦截（不让 bot 自由发挥补话）。"""
        text = "该命令仅管理员可用（可在插件配置的「权限」节添加管理员 QQ）。"
        stream_id = self._stream_id(kwargs)
        sent = False
        if stream_id:
            try:
                sent = bool(await self.ctx.send.text(text, stream_id))
            except Exception as exc:  # noqa: BLE001
                self._log("error", "鉴权拒绝提示发送失败：%s: %s", type(exc).__name__, exc)
        return True, text, 2 if sent else 0

    def _get_avatar_cache(self) -> Optional[fetch_si.DiskCache]:
        """头像磁盘缓存（惰性创建，目录不可用时返回 None）。"""
        if self._avatar_cache is None:
            base_dir = self._runtime_dir()
            if base_dir is None:
                base_dir = self._plugin_dir() / "cache"
            self._avatar_cache = fetch_si.DiskCache(
                base_dir / AVATAR_CACHE_DIR_NAME,
                AVATAR_CACHE_TTL_SECONDS,
                log=self._log,
            )
        return self._avatar_cache

    async def _refresh_gallery(self) -> Tuple[int, Dict[str, Any]]:
        """按当前配置重扫图库并惰性生成缩略图。

        扫描要读整张原图算内容哈希、还要跑 PIL 缩放（CPU + 磁盘），
        一律 `asyncio.to_thread` —— 同步跑会阻塞事件循环（审计第 13 项）。
        """
        image_cfg = self.config.identity_image
        image_dir = self._resolve_configured_dir(image_cfg.image_dir, DEFAULT_IMAGE_DIR)
        thumb_dir = self._resolve_configured_dir(image_cfg.thumbnail_dir, DEFAULT_THUMB_DIR)
        records, stats = await asyncio.to_thread(
            gallery_si.scan_gallery,
            image_dir,
            thumb_dir,
            max_px=image_cfg.thumbnail_max_px,
            ensure_dirs=True,
            log=self._log,
            default_tag=str(image_cfg.default_reference_tag or gallery_si.DEFAULT_TAG),
        )
        self._gallery = records
        self._gallery_stats = stats
        self._last_refresh_ts = time.time()
        return len(records), stats

    async def _scan_gallery_now(self) -> List[gallery_si.SelfImageRecord]:
        """实时扫描（工具/命令每次调用都扫，保证新放入的图片立即可见）。"""
        await self._refresh_gallery()
        return self._gallery

    def _stream_id(self, kwargs: Dict[str, Any]) -> str:
        """从命令载荷稳健提取会话 ID（字段名随版本浮动，多路径兜底）。"""
        for key in ("stream_id", "chat_id", "session_id", "stream"):
            value = kwargs.get(key)
            if value:
                return str(value)
        message = kwargs.get("message")
        if isinstance(message, dict):
            return str(message.get("session_id") or message.get("stream_id") or "")
        return ""

    async def _reply(self, kwargs: Dict[str, Any], text: str) -> Tuple[bool, str, int]:
        """命令回复：发得出去就拦截（2），发不出去放行让 bot 补话（0）。"""
        stream_id = self._stream_id(kwargs)
        sent = False
        if stream_id:
            try:
                sent = bool(await self.ctx.send.text(text, stream_id))
            except Exception as exc:  # noqa: BLE001
                self._log("error", "命令回复发送失败：%s: %s", type(exc).__name__, exc)
        else:
            self._log("error", "命令载荷里没有 stream_id，无法回复（字段=%s）", sorted(kwargs))
        return True, text, 2 if sent else 0

    @staticmethod
    def _format_ts(ts: float) -> str:
        """时间戳 → 紧凑可读文本。"""
        if ts <= 0:
            return "尚未刷新"
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))

    # ---------------------------------------------------------- 图像判定联动（配置层）

    def _self_character(self) -> str:
        """char-recog 里代表 Bot 自己的角色名（未配置返回空串 = 不联动）。"""
        return str(getattr(self.config.profile, "self_character", "") or "").strip()

    async def _resolve_self_image_bytes(
        self, image_index: int = 0, image_name: str = "", tag: str = ""
    ) -> Tuple[Optional[gallery_si.SelfImageRecord], Optional[bytes], str, str]:
        """取人设参考图（读盘 + 编解码走线程池）。

        Returns:
            (记录, 字节, MIME, 失败原因)；成功时失败原因为空串。
        """
        records = await self._scan_gallery_now()
        record, resolve_error = gallery_si.resolve_image(
            records,
            image_index=image_index,
            image_name=str(image_name or ""),
            tag=str(tag or ""),
            default_tag=str(self.config.identity_image.default_reference_tag or gallery_si.DEFAULT_TAG),
        )
        if record is None:
            return None, None, "", resolve_error
        # v1.3.3（插件中心审核建议①）：原图读取加体积上限——先 stat 预检（不把巨型文件
        # 整个读进内存），读取后再兜底校验一次；超限给可读压缩提示，而不是把巨图
        # base64 进模型上下文。缩略图侧早有 max_px 兜底，原图侧此前没有。
        try:
            size_bytes = record.path.stat().st_size
        except OSError as exc:
            return record, None, "", f"人设图读取失败：{record.name}（{type(exc).__name__}）"
        if size_bytes > imageio_si.MAX_IMAGE_BYTES:
            return record, None, "", (
                f"人设图超过体积上限（{imageio_si.MAX_IMAGE_BYTES // (1024 * 1024)} MB）：{record.name}"
                f"（实际 {size_bytes / (1024 * 1024):.1f} MB）。原图会整份进模型上下文，请压缩后再放入图库。"
            )
        try:
            data = await asyncio.to_thread(record.path.read_bytes)
        except OSError as exc:
            return record, None, "", f"人设图读取失败：{record.name}（{type(exc).__name__}）"
        if len(data) > imageio_si.MAX_IMAGE_BYTES:  # 兜底：stat 与读取之间文件被替换
            return record, None, "", (
                f"人设图超过体积上限（{imageio_si.MAX_IMAGE_BYTES // (1024 * 1024)} MB）：{record.name}。"
                "原图会整份进模型上下文，请压缩后再放入图库。"
            )
        if not data:
            return record, None, "", f"人设图为空文件：{record.name}"
        original_format = imageio_si.sniff_format(data, imageio_si.format_from_name(record.name))
        # v1.5.0：进上下文前按长边压缩（只改送给模型的字节，磁盘原图不动）
        max_edge = int(getattr(self.config.identity_image, "context_max_edge", 0) or 0)
        data, image_format, resized = await asyncio.to_thread(
            imageio_si.downscale_for_context, data, max_edge, image_format=original_format
        )
        if resized:
            self._log(
                "info", "人设图已按长边 %d 压缩后进上下文：%s（%s → %s）",
                max_edge, record.name, original_format, image_format,
            )
        return record, data, imageio_si.mime_type(image_format), ""

    # ---------------------------------------------------------- Tool：档案检索

    @Tool(
        "search_self_information",
        description=(
            "【回答任何关于你自己的问题前必须先调用本工具】"
            "查询 Bot 自己的设定库（名字、外貌、性格、喜好、背景、人际关系、口癖等）。"
            "设定条目不会自动出现在上下文里——不调用本工具，你就等于不知道这些设定，"
            "凭印象作答会出现人设漂移。"
            "当有人问“你是谁 / 你多大了 / 你喜欢什么 / 你从哪来”，"
            "或你要描述自己的形象、经历、偏好时，先调用本工具再回答。"
            "query 传对方的原话或你要确认的话题（如“喜欢的食物”）；"
            "title 按条目标题精确找；keyword 按关键词找。三者可组合，留空则只返回常驻身份条目。"
        ),
        parameters=[
            _tool_param("query", ToolParamType.STRING, "检索文本，如“你喜欢吃什么”，可为空（只取常驻条目）", False),
            _tool_param("title", ToolParamType.STRING, "按条目标题匹配，可为空", False),
            _tool_param("keyword", ToolParamType.STRING, "按关键词匹配，多个用逗号分隔，可为空", False),
            _tool_param("limit", ToolParamType.INTEGER, "最多返回几条，默认 5", False),
        ],
    )
    async def search_self_information(
        self,
        query: str = "",
        title: str = "",
        keyword: str = "",
        limit: int = 0,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """设定检索（v1.9.0 本地语义检索）：同义词搭桥 + 三层加权 + 预算裁剪。

        相对 v1.8.x 的关键词子串匹配：
        - 「澜姐，你多高？」这类**同义异形**问法现在能命中「身高」条目
          （内置同义词表 + [search] synonyms 追加，实测 6/6）；
        - 备查条目（searchable=False 的长故事）不参与打分，但 **title
          参数按标题取时仍能拿到全文**——「摘要命中层 + 全文备查层」；
        - 空条件返回常驻条目（「我是谁」底座）；
        - 命中受 ``match_threshold`` 与 ``token_budget`` 约束，装不下的整条省略。
        """
        del kwargs
        try:
            if self._book is None:
                await self._ensure_lorebook()
            entries = self._entries()
            if not entries:
                return _unavailable_result(
                    "设定库还没有任何条目。请管理员在侧栏「设定库」页新建条目，"
                    "或在插件配置的「身份档案」节填写 profile（会生成常驻身份条目）。"
                )

            search_cfg = self.config.search
            try:
                normalized_limit = int(limit) if limit else 0
            except (TypeError, ValueError):
                normalized_limit = 0
            normalized_limit = min(max(1, normalized_limit or search_cfg.default_limit), MAX_SEARCH_LIMIT)

            text = " ".join(
                part for part in (str(query or ""), str(title or ""), str(keyword or "")) if part.strip()
            )
            table = search_si.build_synonym_table(getattr(search_cfg, "synonyms", ()) or ())
            hits = lorebook_si.match_entries(
                entries,
                text,
                window=normalized_limit,
                threshold=float(search_cfg.match_threshold or 0.0),
                table=table,
                fuzzy_fallback=bool(getattr(search_cfg, "fuzzy_fallback", True)),
            )
            # 标题查找补充：title 是「按标题找」的精确入口，
            # **备查条目也能取到**（长故事不参与打分，但点名要全文时给）。
            title_query = str(title or "").strip()
            if title_query:
                known = {hit.entry.id for hit in hits}
                for entry in search_si.find_by_title(entries, title_query):
                    if entry.id in known:
                        continue
                    reason = "标题匹配" if entry.searchable else "标题匹配（备查条目全文）"
                    hits.append(lorebook_si.MatchHit(entry=entry, score=90.0, reason=reason))
            kept, dropped = lorebook_si.apply_budget(hits, int(search_cfg.token_budget or 0))
            if not kept:
                return _unavailable_result(
                    "没有命中的设定条目。可换个说法（用 query 传对方原话），"
                    "或用 title 按条目标题直接取；管理员也可在配置「检索」节追加同义词。"
                )
            serialized = [
                {
                    "id": hit.entry.id,
                    "title": hit.entry.title,
                    "content": hit.entry.content,
                    "keys": list(hit.entry.keys),
                    "constant": hit.entry.constant,
                    "searchable": hit.entry.searchable,
                    "reason": hit.reason,
                }
                for hit in kept
            ]
            return {
                "success": True,
                "content": lorebook_si.render_hits(kept, dropped=dropped),
                "matches": serialized,
                "dropped_count": len(dropped),
                "total_count": len(entries),
                "mode": "tool_lookup",
            }
        except Exception as exc:  # noqa: BLE001 - 工具异常必须转可读错误
            self._log("error", "search_self_information 异常：%s: %s", type(exc).__name__, exc)
            return _unavailable_result(f"设定检索暂时不可用：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- Tool：浏览图库

    @Tool(
        "view_all_image",
        description=(
            "浏览 Bot 的人设图库（缩略图分页）。当你想回忆或展示自己的形象、"
            "或需要为后续选图（get_self_image）挑一张时调用。"
            "每页最多 10 张，可用 page 翻页；返回清单里的 index/name/id 以及装扮标签（tags）"
            "可用于 get_self_image 指定要取哪张原图。"
        ),
        parameters=[
            _tool_param("page", ToolParamType.INTEGER, "要浏览的页码，从 1 开始", False),
        ],
    )
    async def view_all_image(self, page: int = 1, **kwargs: Any) -> Dict[str, Any]:
        """分页返回人设图缩略图。"""
        del kwargs
        try:
            page_cfg = self.config.identity_image
            records = await self._scan_gallery_now()
            if not records:
                image_dir = self._resolve_configured_dir(page_cfg.image_dir, DEFAULT_IMAGE_DIR)
                return _unavailable_result(
                    "人设图库为空。请把人设图片放入插件目录的 self_image/ 文件夹后重试"
                    "（支持 jpg/png/webp/gif/bmp）。",
                    images=[],
                )

            page_records, total_pages, actual_page, clamped = gallery_si.page_slice(
                records, page, page_cfg.page_size
            )
            content_items: List[Dict[str, Any]] = []
            serialized: List[Dict[str, Any]] = []
            image_lines: List[str] = []
            for record in page_records:
                serialized.append(record.to_dict())
                tag_part = f"｜标签：{record.tag_text}" if record.tags else ""
                default_part = "｜基准参考图" if record.is_default else ""
                image_lines.append(f"{record.index}. {record.name}（id: {record.image_id}{tag_part}{default_part}）")
                if record.thumbnail_ok and record.thumbnail_path is not None:
                    thumb = await asyncio.to_thread(imageio_si.read_image_file, record.thumbnail_path)
                    if thumb is not None:
                        image_format, image_base64 = thumb
                        content_items.append(
                            {
                                "type": "image",
                                "data": image_base64,
                                "mime_type": imageio_si.mime_type(image_format),
                                "name": f"thumb_{record.index}_{record.name}.png",
                                "metadata": {
                                    "source": PLUGIN_ID,
                                    "usage": "self_identity_thumbnail",
                                    "image_index": record.index,
                                    "image_id": record.image_id,
                                    "image_name": record.name,
                                    "image_tags": list(record.tags),
                                },
                            }
                        )

            clamp_note = f"（请求的页码超出范围，已夹取到第 {actual_page} 页）" if clamped else ""
            tags_all = gallery_si.available_tags(records)
            tag_hint = (
                "可按标签取图（get_self_image 的 tag 参数，多个标签是 AND）："
                + "、".join(tags_all)
                if tags_all
                else "在文件名里加 # 标签即可按服饰/风格取图，例如「小镜#默认,制服.jpg」"
            )
            header = (
                f"人设图库第 {actual_page}/{total_pages} 页，共 {len(records)} 张{clamp_note}。"
                "可用 get_self_image 的 tag / image_index / image_name（或 id）获取原图，"
                "image_name 传 “random” 可随机抽一张。"
                f"{tag_hint}。"
            )
            content = header + "\n" + "\n".join(image_lines)
            return {
                "success": True,
                "content": content,
                "page": actual_page,
                "page_size": page_cfg.page_size,
                "total_pages": total_pages,
                "total_count": len(records),
                "images": serialized,
                "content_items": content_items,
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "view_all_image 异常：%s: %s", type(exc).__name__, exc)
            return _unavailable_result(f"浏览人设图库失败：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- Tool：取原图

    @Tool(
        "get_self_image",
        description=(
            "获取某张 Bot 人设图的原始大小版本。"
            "可按服饰/风格标签挑图（tag，如「制服」「夏日」「女仆」，多标签为 AND），"
            "也可用 image_index / image_name（可从 view_all_image 的结果里取，image_name 传 “random” 随机抽一张）。"
            "都不传时优先给「默认」标记的基准形象。拿到后请把这张图作为自己的形象参考。"
        ),
        parameters=[
            _tool_param("image_index", ToolParamType.INTEGER, "图片序号，从 1 开始", False),
            _tool_param("image_name", ToolParamType.STRING, "图片文件名或 id，或 “random”", False),
            _tool_param("tag", ToolParamType.STRING, "按服饰/风格标签挑图，如“制服”或“夏日,海边”，可为空", False),
        ],
    )
    async def get_self_image(
        self,
        image_index: int = 0,
        image_name: str = "",
        tag: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """返回指定人设图原图。"""
        del kwargs
        try:
            record, data, mime, error = await self._resolve_self_image_bytes(
                image_index=image_index, image_name=image_name, tag=tag
            )
            if data is None or record is None:
                return _unavailable_result(error)
            image_format = imageio_si.sniff_format(data, imageio_si.format_from_name(record.name))
            image_base64 = imageio_si.to_base64(data)
            tag_note = f"（装扮标签：{record.tag_text}）" if record.tags else ""
            return {
                "success": True,
                "content": (
                    f"已返回第 {record.index} 张 Bot 人设原图：{record.name}{tag_note}。"
                    "请把这张图作为自我形象参考：同一个角色可能有多套装扮，服装不同不代表不是同一个人，"
                    "判定以发色／发型／瞳色／五官／气质为准。"
                ),
                "image_index": record.index,
                "image_id": record.image_id,
                "image_name": record.name,
                "image_tags": list(record.tags),
                "is_default_reference": record.is_default,
                "image_format": image_format,
                "image_base64": image_base64,
                "mime_type": mime or imageio_si.mime_type(image_format),
                "content_items": [
                    {
                        "type": "image",
                        "data": image_base64,
                        "mime_type": mime or imageio_si.mime_type(image_format),
                        "name": record.name,
                        "metadata": {
                            "source": PLUGIN_ID,
                            "usage": "self_identity_reference",
                            "image_index": record.index,
                            "image_id": record.image_id,
                            "image_name": record.name,
                            "image_tags": list(record.tags),
                        },
                    }
                ],
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "get_self_image 异常：%s: %s", type(exc).__name__, exc)
            return _unavailable_result(f"人设图片工具暂时不可用：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- Tool：QQ 头像

    @Tool(
        "get_self_avatar",
        description=(
            "获取 Bot 自己的 QQ 头像（根据 bot.qq_account，24 小时缓存）。"
            "当需要查看、展示或引用自己的头像时调用。"
        ),
        parameters=[],
    )
    async def get_self_avatar(self, **kwargs: Any) -> Dict[str, Any]:
        """读取 bot.qq_account → qlogo.cn 高清头像（带磁盘缓存）。"""
        del kwargs
        try:
            try:
                config_value = await self.ctx.config.get("bot.qq_account", "")
            except Exception as exc:  # noqa: BLE001
                return _unavailable_result(f"读取 bot.qq_account 失败：{type(exc).__name__}: {exc}")

            qq_account = str(config_value or "").strip()
            if qq_account in {"", "0"}:
                return _unavailable_result("当前未配置 bot.qq_account，无法获取自己的 QQ 头像。")
            if not qq_account.isdigit():
                return _unavailable_result(f"bot.qq_account 不是有效 QQ 号：{qq_account}")

            avatar_url = fetch_si.build_qq_avatar_url(qq_account)
            cache = self._get_avatar_cache()
            # v1.3.2：缓存读写是磁盘 IO，移入线程池（审计第 13 项的口径统一）
            entry = await asyncio.to_thread(cache.load, qq_account) if cache is not None else None
            cache_state = "缓存命中"
            if entry is not None:
                image_format = entry.image_format
                image_bytes = entry.data
            else:
                image_bytes, content_type = await fetch_si.download_image_bytes(
                    avatar_url,
                    timeout_seconds=fetch_si.DEFAULT_TIMEOUT_SECONDS,
                    log=self._log,
                )
                image_format = imageio_si.sniff_format(
                    image_bytes, fetch_si.guess_format_from_content_type(content_type)
                )
                if cache is not None:
                    await asyncio.to_thread(cache.store, qq_account, image_bytes, image_format)
                cache_state = "已下载并缓存"

            image_base64 = await asyncio.to_thread(imageio_si.to_base64, image_bytes)
            mime = imageio_si.mime_type(image_format)
            suffix = imageio_si.suffix_for_format(image_format)
            self._log(
                "info",
                "get_self_avatar：qq=%s，%s，format=%s，%d 字节",
                qq_account,
                cache_state,
                image_format,
                len(image_bytes),
            )
            return {
                "success": True,
                "content": f"已获取 Bot 自己的 QQ 头像（QQ：{qq_account}，{cache_state}）。",
                "qq_account": qq_account,
                "avatar_url": avatar_url,
                "image_format": image_format,
                "image_base64": image_base64,
                "mime_type": mime,
                "content_items": [
                    {
                        "type": "image",
                        "data": image_base64,
                        "mime_type": mime,
                        "name": f"self_avatar_{qq_account}.{suffix}",
                        "metadata": {
                            "source": PLUGIN_ID,
                            "usage": "self_avatar",
                            "qq_account": qq_account,
                            "avatar_url": avatar_url,
                        },
                    }
                ],
            }
        except fetch_si.FetchUnavailableError as exc:
            return _unavailable_result(str(exc))
        except fetch_si.DownloadError as exc:
            self._log("warning", "get_self_avatar 下载失败：%s", exc)
            return _unavailable_result(f"QQ 头像下载失败：{exc}")
        except Exception as exc:  # noqa: BLE001
            self._log("error", "get_self_avatar 异常：%s: %s", type(exc).__name__, exc)
            return _unavailable_result(f"获取自己的头像失败：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- Tool：声明校验

    @Tool(
        "verify_self_claim",
        description=(
            "校验一句关于 Bot 自己的说法与档案是否一致，返回「符合 / 冲突 / 档案无记录」以及依据条目。"
            "当有人质疑你的设定（“你不是短发吗”）、或你不确定某个说法是否符合自己的人设时调用，"
            "用来防止人设漂移——先查档案再回答，不要凭印象。"
        ),
        parameters=[
            _tool_param(
                "claim",
                ToolParamType.STRING,
                "要校验的说法，例如「我是小镜，浅蓝长发」",
                True,
            ),
        ],
    )
    async def verify_self_claim(self, claim: str = "", **kwargs: Any) -> Dict[str, Any]:
        """把一句声明判成 符合 / 冲突 / 档案无记录，并附依据条目。

        v1.5.0：素材来源改为设定条目（投影成 IdentityInfo 复用同一套判定规则），
        判定逻辑本身零改动——忌讳词与名字冲突仍是确定性规则，不依赖模型。
        """
        del kwargs
        try:
            if self._book is None:
                await self._ensure_lorebook()
            infos = self._entries_as_infos()
            verdict = identity_si.verify_claim(
                infos,
                str(claim or ""),
                profile=self.config.profile,
                threshold=self.config.search.match_threshold,
            )
            evidence = [
                {"title": info.title, "full_information": info.full_information, "score": round(score, 1)}
                for score, info in verdict.evidence
            ]
            return {
                "success": True,
                "content": verdict.summary(),
                "state": verdict.state,
                "conflicts": list(verdict.conflicts),
                "evidence": evidence,
                "claims_checked": len(infos),
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "verify_self_claim 异常：%s: %s", type(exc).__name__, exc)
            return _unavailable_result(f"声明校验暂时不可用：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- Command：状态

    @Command(
        "persona_status",
        description="查看设定库与图库状态（仅管理员）",
        pattern=r"^\s*[/／]\s*(?:设定库状态|设定状态|人设状态|自我状态)\s*$",
    )
    async def cmd_persona_status(self, **kwargs: Any) -> Tuple[bool, str, int]:
        """汇报设定条目 / 常驻数 / 预算 / 图库 / 运行模式（仅管理员）。"""
        if not self._is_admin(kwargs):
            return await self._deny(kwargs)
        try:
            if self._book is None:
                await self._ensure_lorebook()
            if not self._gallery and not self._last_refresh_ts:
                await self._refresh_gallery()
            image_cfg = self.config.identity_image
            entries = self._entries()
            constants = [entry for entry in entries if entry.constant]
            lines = [
                "📖 自我设定库状态",
                f"配置版本：{self.config.plugin.config_version}",
                f"设定条目：{len(entries)} 条（常驻 {len(constants)}，备查 "
                f"{sum(1 for entry in entries if not entry.searchable)}，停用 "
                f"{sum(1 for entry in entries if not entry.enabled)}）",
                f"token 预算：{self.config.search.token_budget or '不限'}",
                identity_si.profile_summary(self.config.profile),
                f"人设图库：{len(self._gallery)} 张" + self._gallery_stats_note(),
                f"图库目录：{image_cfg.image_dir}（缩略图：{image_cfg.thumbnail_dir}）",
                f"上下文长边上限：{image_cfg.context_max_edge or '不压缩'} px",
                f"缩略图引擎：{'就绪' if gallery_si.PIL_AVAILABLE else 'Pillow 缺失，图库降级为纯文本'}",
                f"最近刷新：{self._format_ts(self._last_refresh_ts)}",
                "运行模式：工具检索（零 hook，不自动注入）——模型不调 "
                "search_self_information 时条目不会进上下文",
                f"条目文件：{self._lorebook_path()}",
            ]
            if self._book_error:
                lines.append(f"⚠ 设定库异常：{self._book_error}")
            lines.extend(self._gallery_status_lines())
            lines.extend(self._recognition_status_lines())
            return await self._reply(kwargs, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self._log("error", "cmd_persona_status 异常：%s: %s", type(exc).__name__, exc)
            return await self._reply(kwargs, f"查询状态失败：{type(exc).__name__}: {exc}")

    def _gallery_status_lines(self) -> List[str]:
        """图库标签与基准参考图状态行（多套装扮时的可发现性）。"""
        records = self._gallery
        if not records:
            return []
        default_tag = str(self.config.identity_image.default_reference_tag or gallery_si.DEFAULT_TAG)
        tags = gallery_si.available_tags(records)
        default = gallery_si.find_default(records, default_tag=default_tag)
        lines = [
            "装扮标签：" + ("、".join(tags) if tags else f"无（在文件名里加 # 标签即可，如「小镜#{default_tag},制服.jpg」）")
        ]
        lines.append(
            f"基准参考图：{default.name}"
            if default is not None
            else f"基准参考图：未标记（多张图时需显式给 tag/index/name，或给一张加「{default_tag}」标签）"
        )
        return lines

    def _recognition_status_lines(self) -> List[str]:
        """图像判定联动状态行（判定由 char-recog 承担，本插件只给指引文本）。"""
        character = self._self_character()
        if character:
            return [
                f"图像判定：联动角色识别插件（self_character={character}）",
                "识别指引：已启用（建议把下面这段粘进宿主 [personality] behavior_style）",
                identity_si.build_recognition_guide(character),
            ]
        return [
            "图像判定：未联动（在「身份档案」节填 self_character = 角色识别插件里代表自己的角色名）",
        ]

    def _gallery_stats_note(self) -> str:
        """图库统计附注。"""
        stats = self._gallery_stats or {}
        notes: List[str] = []
        if stats.get("generated"):
            notes.append(f"本次生成缩略图 {stats['generated']} 张")
        if stats.get("thumb_failed"):
            notes.append(f"缩略图失败 {stats['thumb_failed']} 张")
        if not stats.get("pil_available", True):
            notes.append("Pillow 缺失")
        return f"（{'；'.join(notes)}）" if notes else ""

    # ---------------------------------------------------------- Command：刷新

    @Command(
        "persona_refresh",
        description="重扫图库并重载设定库（热生效，仅管理员）",
        pattern=r"^\s*[/／]\s*(?:设定库刷新|设定刷新|人设刷新|刷新人设)\s*$",
    )
    async def cmd_persona_refresh(self, **kwargs: Any) -> Tuple[bool, str, int]:
        """重扫图库 + 重新读盘设定库 + 同步 profile 常驻条目（仅管理员）。"""
        if not self._is_admin(kwargs):
            return await self._deny(kwargs)
        try:
            async with self._book_lock:
                await asyncio.to_thread(self._reload_book_from_disk)
            await self._sync_profile_entry()
            count, stats = await self._refresh_gallery()
            entries = self._entries()
            lines = [
                "🔄 设定库与图库已刷新",
                f"设定条目：{len(entries)} 条（常驻 {sum(1 for e in entries if e.constant)}）",
                f"人设图库：{count} 张（生成缩略图 {stats.get('generated', 0)} 张"
                f"，失败 {stats.get('thumb_failed', 0)} 张）",
                f"刷新时间：{self._format_ts(self._last_refresh_ts)}",
            ]
            if self._book_error:
                lines.append(f"⚠ 设定库异常：{self._book_error}")
            return await self._reply(kwargs, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self._log("error", "cmd_persona_refresh 异常：%s: %s", type(exc).__name__, exc)
            return await self._reply(kwargs, f"刷新失败：{type(exc).__name__}: {exc}")

    def _reload_book_from_disk(self) -> None:
        """强制重新读盘（刷新命令用；文件被删则按建库规则重建）。"""
        path = self._lorebook_path()
        try:
            book = lorebook_si.load_lorebook(path, log=self._log)
        except ValueError as exc:
            self._book_error = str(exc)
            self._log("error", "设定库重新读盘失败（原文件已保留）：%s", exc)
            return
        if book is None:
            self._book = lorebook_si.migrate_from_config(
                infos=self._raw_infos(), profile=self.config.profile, log=self._log
            )
            try:
                lorebook_si.save_lorebook(path, self._book)
            except OSError as exc:
                self._book_error = f"设定库写盘失败：{exc}"
            return
        self._book = book
        self._book_error = ""

    # ---------------------------------------------------------- Command：图库清单

    @Command(
        "persona_gallery",
        description="以文本形式列出人设图库（仅管理员）",
        pattern=r"^\s*[/／]\s*(?:人设图库|图库清单)\s*$",
    )
    async def cmd_persona_gallery(self, **kwargs: Any) -> Tuple[bool, str, int]:
        """文本图库清单（仅管理员）。"""
        if not self._is_admin(kwargs):
            return await self._deny(kwargs)
        try:
            records = await self._scan_gallery_now()
            return await self._reply(kwargs, gallery_si.render_gallery_text(records))
        except Exception as exc:  # noqa: BLE001
            self._log("error", "cmd_persona_gallery 异常：%s: %s", type(exc).__name__, exc)
            return await self._reply(kwargs, f"读取图库失败：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- Command：设定条目速览

    @Command(
        # ⚠ 组件名**不能**叫 lorebook_list：宿主 runner_main 把 Command / Tool / API
        # 的 handler 映射塞进**同一张** dict（``meta.component_handlers[component_name]``），
        # 且 invoke_command / invoke_api / invoke_tool 共用 _handle_invoke。
        # 同名会让后注册者覆盖前者 —— 实测 API lorebook_list 被路由到 cmd_lorebook_entries，
        # WebUI 设定库页拿到 Tuple 而不是 dict，直接崩。
        # 复现与回归见 tests/test_audit.py::test_component_names_are_globally_unique。
        "lorebook_entries",
        description="列出设定条目标题与关键词（仅管理员）",
        pattern=r"^\s*[/／]\s*(?:设定库|设定清单|条目清单)\s*$",
    )
    async def cmd_lorebook_entries(self, **kwargs: Any) -> Tuple[bool, str, int]:
        """文本条目清单（给人看；编辑请去 WebUI）。"""
        if not self._is_admin(kwargs):
            return await self._deny(kwargs)
        try:
            if self._book is None:
                await self._ensure_lorebook()
            entries = self._entries()
            if not entries:
                return await self._reply(
                    kwargs,
                    "设定库还没有条目。请在侧栏「设定库」页新建，或在「身份档案」节填 profile。",
                )
            lines = [f"📖 设定库共 {len(entries)} 条（编辑请在侧栏「设定库」页）："]
            for index, entry in enumerate(entries, start=1):
                marks: List[str] = []
                if entry.constant:
                    marks.append("常驻")
                if not entry.enabled:
                    marks.append("停用")
                if not entry.searchable:
                    marks.append("备查")
                suffix = f"｜{'/'.join(marks)}" if marks else ""
                keys = "、".join(entry.keys[:6]) or "无"
                lines.append(
                    f"{index}. {entry.title or '未命名'}（关键词：{keys}；"
                    f"约 {entry.token_estimate} token{suffix}）"
                )
            lines.append("模式：工具检索（零 hook，不自动注入）")
            return await self._reply(kwargs, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self._log("error", "cmd_lorebook_entries 异常：%s: %s", type(exc).__name__, exc)
            return await self._reply(kwargs, f"读取设定库失败：{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════════ 关键词增强 job（v1.11.0）
    #
    # ★ 这里是**全插件唯一**允许碰 ctx.llm 的区域（AST 守卫按文件+函数双限定）。
    #
    # 为什么必须是后台 job：宿主 WebUI action 路径硬编码 10s 超时
    # （``webui/routers/plugin/webui_extensions.py:230`` invoke_api(timeout_ms=10000)
    # ＋外层 wait_for(11)），且每插件 WebUI 并发上限 2。同步调模型必然超时。
    # 所以 start 只**登记并起任务**后立即返回（毫秒级），进度靠 status 轮询。
    #
    # 不做断点续跑（已评估否决）：已增强条目逐条原子落盘 ⇒ 重启不丢数据；
    # 「幂等跳过」按条目**当前 keys 数量**判定 ⇒ 重启后重点一次只跑剩下的，
    # 效果等同续跑，但不需要进度文件、不需要失效判定、与撤销天然兼容。

    def _enhance_config(self) -> Dict[str, int]:
        """读取并夹取增强配置（运行期夹取，不依赖配置默认值）。

        ⚠ 为什么在运行期夹取而不是只靠 Field(ge/le)：已部署实例的
        ``config.toml`` 首跑落盘后**不再跟随插件升级**，旧值可能越界。
        """
        cfg = self.config.enhance
        return {
            "timeout_seconds": max(5, min(int(cfg.timeout_seconds or DEFAULT_ENHANCE_TIMEOUT_SECONDS), 300)),
            "budget_seconds": max(0, min(int(cfg.budget_seconds or 0), 7200)),
            "max_entries": max(1, min(int(cfg.max_entries or enhance_si.MAX_ENHANCE_ENTRIES),
                                      enhance_si.MAX_ENHANCE_ENTRIES)),
            "skip_key_count": max(1, min(int(cfg.skip_key_count or enhance_si.DEFAULT_SKIP_KEY_COUNT),
                                         lorebook_si.MAX_KEYS)),
            "max_new_keys": max(1, min(int(cfg.max_new_keys or enhance_si.MAX_NEW_KEYS_PER_ENTRY),
                                       enhance_si.MAX_NEW_KEYS_PER_ENTRY)),
        }

    def _enhance_assist(self, entries: List[Any]) -> Dict[str, Any]:
        """增强面板参数 + 待增强规模（纯本地计算，零 token）。"""
        options = self._enhance_config()
        pending = sum(
            1 for entry in entries
            if not enhance_si.should_skip(entry, skip_key_count=int(options["skip_key_count"]))
        )
        undo = self._load_undo()
        return {
            "task_name": str(self.config.enhance.task_name or DEFAULT_ENHANCE_TASK),
            "max_entries": int(options["max_entries"]),
            "skip_key_count": int(options["skip_key_count"]),
            "timeout_seconds": int(options["timeout_seconds"]),
            "budget_seconds": int(options["budget_seconds"]),
            "max_new_keys": int(options["max_new_keys"]),
            "pending": pending,
            "running": self._enhance_job_alive(),
            "undo_available": bool(undo),
            "undo_count": int((undo or {}).get("count") or 0),
        }

    def _enhance_job_alive(self) -> bool:
        """当前是否有正在跑的增强 job（同一时刻只允许一个）。

        ⚠ 必须同时看任务对象：取消路径下 worker 的 finally 已跑完、但
        ``state`` 要等取消方写（避免覆盖取消原因），这中间只看 state
        会误判成「还在跑」。任务已结束就是结束了。
        """
        job = self._enhance_job
        if not job or job.get("state") != "running":
            return False
        task = self._enhance_task
        return bool(task is not None and not task.done())

    def _prune_enhance_job(self) -> None:
        """过期 job 结果清出内存（跑完的结果只留 TTL 时长供前端取件）。"""
        job = self._enhance_job
        if job is None or job.get("state") == "running":
            return
        finished = float(job.get("finished_at") or 0.0)
        if finished and time.time() - finished > ENHANCE_JOB_TTL_SECONDS:
            self._enhance_job = None

    async def _cancel_enhance_job(self, reason: str) -> bool:
        """取消正在跑的 job；已完成的条目保留（逐条已落盘）。

        返回是否真的取消了一个在跑的任务。``CancelledError`` 由 worker
        原样上抛，统计由**发起取消的一方**（本函数）记，避免双记。
        """
        task = self._enhance_task
        job = self._enhance_job
        if task is None or task.done() or not self._enhance_job_alive():
            return False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001 - 取消收尾异常不该拖垮调用方
            self._log("warning", "增强 job 取消收尾异常：%s: %s", type(exc).__name__, exc)
        if job is not None:
            job["state"] = "cancelled"
            job["finished_at"] = time.time()
            job["note"] = f"已取消（{reason}）；已完成的条目保留"
        self._enhance_task = None
        self._log("info", "关键词增强已取消（%s）：已完成 %s 条",
                  reason, (job or {}).get("done", 0))
        return True

    def _undo_path(self) -> Path:
        return self._data_dir() / ENHANCE_UNDO_FILENAME

    def _load_undo(self) -> Optional[Dict[str, Any]]:
        """读撤销快照；坏文件/不存在都返回 None（**不当成空快照静默覆盖**）。"""
        path = self._undo_path()
        try:
            if not path.is_file():
                return None
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self._log("warning", "撤销快照不可读（忽略）：%s: %s", type(exc).__name__, exc)
            return None
        if not isinstance(raw, Mapping) or not isinstance(raw.get("items"), list):
            return None
        return dict(raw)

    async def _save_undo(self, items: List[Dict[str, Any]], *, job_id: str) -> bool:
        """写撤销快照（原子写，只留最近 1 次；新增强覆盖旧快照）。"""
        if not items:
            return True  # 没有任何改动就不必留快照
        payload = {
            "job_id": job_id,
            "created_at": time.time(),
            "count": len(items),
            "items": items,
        }
        path = self._undo_path()
        try:
            await asyncio.to_thread(_write_json_atomic, path, payload)
        except OSError as exc:
            self._log("warning", "撤销快照写盘失败（增强结果仍已落盘）：%s", exc)
            return False
        return True

    async def _generate_enhance(self, prompt: str, *, timeout_seconds: int, task_name: str) -> Dict[str, Any]:
        """调模型产出增强建议（**唯一**的 ctx.llm 调用点）。

        超时口径（runtime-gotchas §69/§70）：
        - ``timeout_ms`` 交给 SDK 设置本次 RPC 传输超时（``call_capability``
          的具名参数，不会混进业务 args）；
        - 插件侧 ``wait_for`` 是内层闸，**必须比 RPC 层短**，否则外层先断、
          抛的是 RPC 异常而非 asyncio.TimeoutError，日志会把病因带偏。
          这里内层 = timeout_seconds，RPC = timeout_seconds + 5s 余量。
        """
        rpc_ms = int(timeout_seconds + 5) * 1000
        return await asyncio.wait_for(
            self.ctx.llm.generate(
                prompt,
                task_name=str(task_name or DEFAULT_ENHANCE_TASK),
                timeout_ms=rpc_ms,
            ),
            timeout=timeout_seconds,
        )

    async def _enhance_worker(self, job_id: str, entry_ids: List[str], options: Dict[str, Any]) -> None:
        """后台逐条增强：**按单元隔离** + 总预算 + 取消原样上抛。

        纪律（runtime-gotchas §69.3，better-diary 真机踩出来的）：
        - 循环体必须按单元 try/except，否则第一条抛异常后面全做不了；
        - ``CancelledError`` 必须原样上抛，否则卸载时取消不掉；
        - 只对**超时类**失败继续（网络抖动性质），格式类失败不重试；
        - **配置类错误立刻中止整个 job**：任务名写错时逐条试 60 次
          只会烧 60 次无效调用，还把真正病因埋在 60 条失败里。
          ⚠ 宿主把配置错误当**返回值**给出（core.py:759），不抛异常。
        """
        job = self._enhance_job
        if job is None:
            return
        started = time.time()
        snapshots: List[Dict[str, Any]] = []
        budget_seconds = int(options["budget_seconds"])
        # ★ 终态与统计必须**一次性原子发布**（本轮实测踩出来的竞态）：
        # 早先实现在 for...else 里先把 state 写成 finished，再到 finally 里
        # 写 changed/finished_at。前端轮询看到 state≠running 就停止轮询，
        # 于是可能读到「已完成但 changed=0」的半截状态（实测复现）。
        # 现在：过程只记局部变量，收尾算完所有统计后**最后**才写 state。
        final_state, final_note = "finished", "全部处理完成"
        cancelled = False
        try:
            for index, entry_id in enumerate(entry_ids):
                # 总预算：到点主动停手，剩余条目留给下次（幂等跳过会接上）
                if budget_seconds and time.time() - started > budget_seconds:
                    final_state = "budget_stopped"
                    final_note = f"已达总时长上限 {budget_seconds}s，剩余 {len(entry_ids) - index} 条未处理"
                    self._log("warning", "关键词增强达总预算 %ds，已处理 %d/%d 条",
                              budget_seconds, index, len(entry_ids))
                    break
                job["current"] = entry_id
                try:
                    await self._enhance_one(entry_id, options, snapshots)
                except asyncio.CancelledError:
                    raise  # ★ 原样上抛：统计由取消方记
                except Exception as exc:  # noqa: BLE001 - 单条失败不拖垮整批
                    reason = f"{type(exc).__name__}: {exc}"
                    job["failed"].append({"id": entry_id, "error": reason})
                    if enhance_si.is_config_error(str(exc)):
                        final_state = "config_error"
                        final_note = f"模型配置不可用，已中止：{exc}"
                        self._log("error", "关键词增强中止（模型配置问题）：%s", exc)
                        break
                    self._log("warning", "增强条目 %s 失败（跳过，继续后面）：%s", entry_id, reason)
                finally:
                    job["done"] = index + 1
        except asyncio.CancelledError:
            cancelled = True
            final_state, final_note = "cancelled", "已取消；已完成的条目保留"
            raise
        except Exception as exc:  # noqa: BLE001 - worker 顶层兜底，绝不静默
            final_state = "error"
            final_note = f"任务异常终止：{type(exc).__name__}: {exc}"
            self._log("error", "关键词增强任务异常：%s: %s", type(exc).__name__, exc)
        finally:
            # 快照先落盘（取消路径也要保住，否则撤销不了已改的条目）
            undo_ok = await self._save_undo(snapshots, job_id=job_id)
            job["changed"] = len(snapshots)
            job["undo_saved"] = undo_ok
            job["finished_at"] = time.time()
            job["current"] = ""
            job["note"] = final_note
            self._enhance_task = None
            # ★ state 最后写：写完这一刻前端才认为结束，此时统计已全部就绪。
            # 取消路径由 _cancel_enhance_job 负责写 state（它 await 本任务，
            # 那时本 finally 已跑完），这里不抢先写以免覆盖它的取消原因。
            if not cancelled:
                job["state"] = final_state
            self._log(
                "info",
                "关键词增强结束（%s）：改动 %d 条，跳过 %d 条，失败 %d 条，耗时 %.1fs",
                final_state, len(snapshots), job.get("skipped", 0),
                len(job.get("failed") or []), time.time() - started,
            )

    async def _enhance_one(
        self, entry_id: str, options: Dict[str, Any], snapshots: List[Dict[str, Any]]
    ) -> None:
        """增强单条：调模型 → 解析净化 → 改 keys → **立即原子落盘**。

        落盘失败时把内存改回快照（不留「内存改了盘上没改」的半截状态）。
        """
        job = self._enhance_job
        async with self._book_lock:
            book = self._book
            entry = book.find(entry_id) if book is not None else None
        if entry is None:
            raise ValueError(f"条目不存在（可能已被删除）：{entry_id}")
        prompt = enhance_si.build_prompt(entry, max_keys=int(options["max_new_keys"]))
        result = await self._generate_enhance(
            prompt, timeout_seconds=int(options["timeout_seconds"]), task_name=str(options["task_name"]),
        )
        # ★ 宿主把失败当返回值给出（core.py:759），必须判 success 而不是只 catch
        if not isinstance(result, Mapping) or not result.get("success"):
            error = str((result or {}).get("error") or "模型未返回成功结果")
            if enhance_si.is_config_error(error):
                raise ValueError(error)  # 交给 worker 中止整个 job
            raise ValueError(f"模型调用失败：{error}")
        suggestion = enhance_si.parse_suggestion(
            str(result.get("response") or ""), entry, max_keys=int(options["max_new_keys"]),
        )
        if job is not None and suggestion.rejected:
            job["rejected"].extend(suggestion.rejected[:3])
        if suggestion.is_empty:
            if job is not None:
                job["no_gain"] = int(job.get("no_gain", 0)) + 1
            # ★ 无增益也要打「已增强」指纹并落盘：模型已经为这条花过 token，
            #   不打标记的话下次点增强会**再问一遍同一条**（实测踩到的重复烧
            #   token 缺口）。关键词没变 ⇒ 指纹按现有 keys 计算，语义仍是
            #   「这套词已经问过模型了」。不进 snapshots：没有改动可撤销。
            async with self._book_lock:
                book = self._book
                target = book.find(entry_id) if book is not None else None
                if target is None:
                    raise ValueError(f"条目在增强期间被删除：{entry_id}")
                previous_sig = target.enhanced_sig
                target.enhanced_sig = enhance_si.keys_signature(target.keys)
                ok, error = await self._save_book()
                if not ok:
                    target.enhanced_sig = previous_sig
                    raise ValueError(error or "设定库写盘失败")
            return
        async with self._book_lock:
            book = self._book
            target = book.find(entry_id) if book is not None else None
            if target is None:
                raise ValueError(f"条目在增强期间被删除：{entry_id}")
            snapshot = enhance_si.apply_suggestion(target, suggestion)
            ok, error = await self._save_book()
            if not ok:
                # 写盘失败：内存回滚，绝不留下与磁盘不一致的状态
                # ⚠ 指纹也要回滚，否则内存里「已增强」而盘上没有 ⇒ 重启后判定漂移
                target.keys = tuple(snapshot["keys"])
                target.title = snapshot["title"]
                target.enhanced_sig = snapshot["enhanced_sig"]
                raise ValueError(error or "设定库写盘失败")
        snapshots.append(snapshot)

    # ══════════════════════════════════════════════════════════ WebUI API（v1.5.0）
    #
    # 边界说明（宿主 1.4.5 源码核实）：
    # - 这些 API 只经 ``webui.json`` 声明的 binding 暴露。**宿主已强制登录**：
    #   ``host/proxy.py:114`` BotProxy.http 先 _require_session()，未登录 401；
    #   另有 IP 白名单（默认 127.0.0.1）与 AntiCrawlerMiddleware。
    #   但宿主**不传调用者身份**（webui_extensions.py:230 只传 args/confirmed）
    #   ⇒ 插件拿不到 QQ 号，无法复用命令侧的 admin_ids 鉴权。
    #   烧 token 的增强入口因此改用宿主原生 ``confirmation`` 二次确认
    #   ＋「同一时刻只允许一个 job」双闸（Q10 决策）。
    # - 返回体经宿主 ``validate_json(max_bytes=512*1024)``：单页最多 12 张缩略图，
    #   每张 data URL ≤ 24000 字符，条目列表分页，避免 502。
    # - 结构化参数（array/object）必须在 webui.json 声明 structured_arguments。

    async def _api_guard(self) -> Optional[Dict[str, Any]]:
        """API 统一前置：确保设定库已加载；返回 None 表示可继续。"""
        if self._book is None:
            await self._ensure_lorebook()
        if self._book is None:
            return {"ok": False, "error": self._book_error or "设定库不可用"}
        return None

    @API("lorebook_list", description="分页列出设定条目", version="1")
    async def api_lorebook_list(
        self, page: int = 1, search: str = "", **kwargs: Any
    ) -> Dict[str, Any]:
        """条目列表（常驻在前、其余按优先级；支持文本搜索）。

        v1.9.0：分组字段已删，``group`` 参数不再接受（旧前端多传会被
        kwargs 吞掉，不报错）；随列表下发**批量导入**配置（纯规则、零 LLM），
        前端据此渲染导入区——不另开 query，宿主 WebUI 每插件并发上限只有 2。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        try:
            entries = self._entries()
            needle = str(search or "").strip().lower()
            filtered = [
                entry
                for entry in entries
                if (
                    not needle
                    or needle in entry.title.lower()
                    or needle in entry.content.lower()
                    or any(needle in key for key in entry.keys)
                )
            ]
            filtered.sort(key=lambda entry: (0 if entry.constant else 1, -entry.priority, entry.id))
            page_size = 20
            total = len(filtered)
            total_pages = max(1, (total + page_size - 1) // page_size)
            try:
                actual = min(max(1, int(page or 1)), total_pages)
            except (TypeError, ValueError):
                actual = 1
            start = (actual - 1) * page_size
            items = [entry.to_dict() for entry in filtered[start : start + page_size]]
            import_cfg = self.config.import_
            return {
                "ok": True,
                "entries": items,
                "page": actual,
                "total_pages": total_pages,
                "total": total,
                "all_total": len(entries),
                "token_budget": int(self.config.search.token_budget or 0),
                "path": str(self._lorebook_path()),
                "error": self._book_error,
                # v1.9.0：批量导入是纯规则切分（毫秒级、零 token），
                # 没有开关——粘贴文档选切法即可，草稿过目后一键入库或逐条保存。
                "import_assist": {
                    "max_input_chars": int(import_cfg.max_input_chars or MAX_IMPORT_CHARS),
                    "max_entries": int(import_cfg.max_entries or MAX_IMPORT_ENTRIES),
                    "reference_chars": int(import_cfg.reference_chars or import_si.REFERENCE_MIN_CHARS),
                    "modes": list(import_si.IMPORT_MODES),
                },
                # v1.11.0：增强面板参数随列表下发（不另开 query，
                # 宿主 WebUI 每插件并发上限只有 2）。
                # pending = 按当前幂等阈值还有多少条值得增强，让用户点前就知道规模。
                "enhance_assist": self._enhance_assist(entries),
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_lorebook_list 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @API("lorebook_import", description="规则切分批量导入（纯本地、零 LLM，返回草稿不落盘）", version="1")
    async def api_lorebook_import(
        self, document: str = "", mode: str = "field", title: str = "", **kwargs: Any
    ) -> Dict[str, Any]:
        """把整篇设定文档按规则切成草稿（v1.9.0，替代 LLM 拆解/摘要）。

        三种切法由用户在导入界面选（Q6 决策）：
        - ``field`` 字段模式：「字段：值」→ 一条目（推荐，命中率最高）；
        - ``paragraph`` 段落模式：按非空行聚合，适合叙事/对话体；
        - ``whole`` 整篇模式：整篇 1 条备查（``title`` 参数给它命名）。

        确定性切分：不扩写、不编造，因此没有防扩写校验/重试/后台任务——
        毫秒级返回，天然在宿主 WebUI 10s 硬墙内。草稿只存前端内存，
        **本 API 不写盘**；入库走 ``lorebook_save``（单条）或
        ``lorebook_batch_save``（一键，v1.10.0）。
        超过 reference_chars 的条目自动 ``searchable=False``（备查层）。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        text = str(document or "").strip()
        if not text:
            return {"ok": False, "error": "请粘贴设定文档"}
        import_cfg = self.config.import_
        limit_chars = max(200, min(int(import_cfg.max_input_chars or MAX_IMPORT_CHARS), MAX_IMPORT_CHARS))
        if len(text) > limit_chars:
            return {
                "ok": False,
                "error": f"文档 {len(text)} 字，超过上限 {limit_chars} 字，请分段导入",
                "limit": limit_chars,
            }
        max_entries = max(1, min(int(import_cfg.max_entries or MAX_IMPORT_ENTRIES), MAX_IMPORT_ENTRIES))
        reference_chars = max(40, min(int(import_cfg.reference_chars or import_si.REFERENCE_MIN_CHARS), 2000))
        result = import_si.import_document(
            text,
            mode=str(mode or import_si.MODE_FIELD),
            max_entries=max_entries,
            reference_chars=reference_chars,
            title=str(title or ""),
        )
        payload = result.to_payload()
        payload["ok"] = True
        if not result.drafts:
            payload["error"] = "没有切出任何条目：文档为空或全是无效行"
        return payload

    @API("lorebook_save", description="新建或更新设定条目", version="1")
    async def api_lorebook_save(self, entry: Optional[Dict[str, Any]] = None, **kwargs: Any) -> Dict[str, Any]:
        """保存条目：``entry.id`` 为空 = 新建；否则按 id 覆盖。"""
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        if not isinstance(entry, Mapping):
            return {"ok": False, "error": "缺少 entry 对象"}
        try:
            raw = dict(entry)
            entry_id = str(raw.get("id") or "").strip()
            async with self._book_lock:
                book = self._book
                if book is None:
                    return {"ok": False, "error": "设定库不可用"}
                existing = book.find(entry_id) if entry_id else None
                if entry_id and existing is None:
                    return {"ok": False, "error": f"条目不存在：{entry_id}"}
                if existing is None and len(book.entries) >= lorebook_si.MAX_ENTRIES:
                    return {"ok": False, "error": f"条目数已达上限 {lorebook_si.MAX_ENTRIES}"}
                # source 一律记 webui：表示「这条已被人在 WebUI 动过」。
                # 身份条目也是如此——否则 _sync_profile_entry 会在下次配置热重载时
                # 把用户的手改内容冲掉（source 仍是 profile 就会被覆盖）。
                parsed = lorebook_si.make_entry(raw, entry_id=entry_id, source="webui")
                # ★ v1.11.0：编辑已有条目时保留「已增强」指纹，但**仅当关键词没变**。
                #   make_entry 刻意不认这个内部字段（防前端伪造），所以在这里显式搬。
                #   用户改了关键词 ⇒ 指纹留空 ⇒ 该条目重新变成待增强（符合直觉：
                #   我自己重写了关键词，下次增强应该按新词再补一遍）。
                if existing is not None and existing.enhanced_sig:
                    if enhance_si.keys_signature(parsed.keys) == enhance_si.keys_signature(existing.keys):
                        parsed.enhanced_sig = existing.enhanced_sig
                if existing is None:
                    book.entries.append(parsed)
                else:
                    book.entries = [parsed if item.id == entry_id else item for item in book.entries]
                ok, error = await self._save_book()
                if not ok:
                    return {"ok": False, "error": error}
                return {"ok": True, "entry": parsed.to_dict()}
        except lorebook_si.EntryValidationError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_lorebook_save 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @API("lorebook_batch_save", description="批量新建设定条目（草稿一键入库，原子写盘）", version="1")
    async def api_lorebook_batch_save(
        self, entries: Optional[List[Dict[str, Any]]] = None, **kwargs: Any
    ) -> Dict[str, Any]:
        """批量新建条目（v1.10.0）：草稿一键入库，免逐条点开编辑器再保存。

        与单条 ``lorebook_save`` 同口径走 ``make_entry`` 严格校验（source 一律
        webui）；区别只在**一把锁内改完、一次原子写盘**，不会留下半截状态。

        - 只接受新建（带 id 的条目会被拒绝进 ``failed``，防误覆盖已有条目）；
        - 坏条目不拖垮整批：逐条校验，失败的带序号进 ``failed`` 返回，
          合法条目照常入库（全失败才 ok=False）；
        - 单次上限 ``MAX_IMPORT_ENTRIES``（60）条——与单次切分上限同值，
          且保证正文全顶格时参数体积仍在宿主 64KiB 参数上限内；
          更多条目由前端分片多次调用；
        - 容量按 MAX_ENTRIES 预检，装不下的进 ``failed``，绝不静默截断。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        if not isinstance(entries, (list, tuple)) or not entries:
            return {"ok": False, "error": "缺少 entries 数组"}
        if len(entries) > MAX_IMPORT_ENTRIES:
            return {"ok": False, "error": f"单次最多保存 {MAX_IMPORT_ENTRIES} 条，请分批"}
        parsed: List[lorebook_si.LoreEntry] = []
        valid_indexes: List[int] = []
        failed: List[Dict[str, Any]] = []
        for index, raw in enumerate(entries):
            if not isinstance(raw, Mapping):
                failed.append({"index": index, "title": "", "error": "条目必须是对象"})
                continue
            title = str(raw.get("title") or "").strip()[:120]
            if str(raw.get("id") or "").strip():
                failed.append({"index": index, "title": title, "error": "批量保存只接受新建，不接受已有条目 id"})
                continue
            try:
                parsed.append(lorebook_si.make_entry(dict(raw), source="webui"))
                valid_indexes.append(index)
            except lorebook_si.EntryValidationError as exc:
                failed.append({"index": index, "title": title, "error": str(exc)})
        if not parsed:
            return {"ok": False, "error": "没有可保存的条目", "saved": [], "failed": failed}
        async with self._book_lock:
            book = self._book
            if book is None:
                return {"ok": False, "error": "设定库不可用"}
            room = lorebook_si.MAX_ENTRIES - len(book.entries)
            if len(parsed) > room:
                # 装不下的按原始序号进 failed（不静默截断），能装多少装多少
                for position in range(max(0, room), len(parsed)):
                    index = valid_indexes[position]
                    title = str(entries[index].get("title") or "").strip()[:120]
                    failed.append({"index": index, "title": title,
                                   "error": f"条目数已达上限 {lorebook_si.MAX_ENTRIES}"})
                parsed = parsed[: max(0, room)]
                if not parsed:
                    return {"ok": False, "error": f"条目数已达上限 {lorebook_si.MAX_ENTRIES}",
                            "saved": [], "failed": failed}
            book.entries.extend(parsed)
            ok, error = await self._save_book()
            if not ok:
                # 写盘失败：回滚内存追加，避免内存与磁盘漂移
                ids = {entry.id for entry in parsed}
                book.entries = [entry for entry in book.entries if entry.id not in ids]
                return {"ok": False, "error": error}
            return {"ok": True, "saved": [entry.to_dict() for entry in parsed], "failed": failed}

    @API("lorebook_delete", description="删除设定条目", version="1")
    async def api_lorebook_delete(self, entry_id: str = "", **kwargs: Any) -> Dict[str, Any]:
        """按 id 删除条目（id 经正则校验，绝不参与路径拼接）。"""
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        target = str(entry_id or "").strip()
        if not target:
            return {"ok": False, "error": "缺少 entry_id"}
        async with self._book_lock:
            book = self._book
            if book is None or book.find(target) is None:
                return {"ok": False, "error": f"条目不存在：{target}"}
            book.entries = [entry for entry in book.entries if entry.id != target]
            ok, error = await self._save_book()
        return {"ok": True} if ok else {"ok": False, "error": error}

    @API("lorebook_toggle", description="启用/停用设定条目", version="1")
    async def api_lorebook_toggle(self, entry_id: str = "", enabled: bool = True, **kwargs: Any) -> Dict[str, Any]:
        """切换条目启用状态（停用条目不参与检索与声明校验）。"""
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        target = str(entry_id or "").strip()
        async with self._book_lock:
            book = self._book
            entry = book.find(target) if book is not None else None
            if entry is None:
                return {"ok": False, "error": f"条目不存在：{target}"}
            entry.enabled = bool(enabled)
            ok, error = await self._save_book()
            if not ok:
                return {"ok": False, "error": error}
            return {"ok": True, "entry": entry.to_dict()}

    @API("lorebook_batch_toggle", description="批量启用/停用设定条目（原子写盘）", version="1")
    async def api_lorebook_batch_toggle(
        self, entry_ids: Optional[List[str]] = None, enabled: bool = True, **kwargs: Any
    ) -> Dict[str, Any]:
        """批量切换启用状态（v1.8.0）：一次锁内改完、一次原子写盘。

        与单条 toggle 同口径：停用条目不参与检索与声明校验。
        不存在的 id 会被收集进 ``missing`` 返回（不静默吞掉），
        但只要有一个合法 id 就执行；全部非法才报错。
        上限 100 条/次（宿主 webui_schema max_items 同值），防一次性全表翻转。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        if not isinstance(entry_ids, (list, tuple)) or not entry_ids:
            return {"ok": False, "error": "缺少 entry_ids 数组"}
        if len(entry_ids) > 100:
            return {"ok": False, "error": "单次最多批量操作 100 条"}
        wanted: List[str] = []
        for raw in entry_ids:
            target = str(raw or "").strip()
            if target and target not in wanted:
                wanted.append(target)
        if not wanted:
            return {"ok": False, "error": "entry_ids 里没有有效 id"}
        async with self._book_lock:
            book = self._book
            if book is None:
                return {"ok": False, "error": "设定库不可用"}
            changed: List[str] = []
            missing: List[str] = []
            for target in wanted:
                entry = book.find(target)
                if entry is None:
                    missing.append(target)
                    continue
                entry.enabled = bool(enabled)
                changed.append(target)
            if not changed:
                return {"ok": False, "error": "条目都不存在：" + "、".join(missing[:5])}
            ok, error = await self._save_book()
            if not ok:
                return {"ok": False, "error": error}
            return {"ok": True, "changed": changed, "missing": missing, "enabled": bool(enabled)}

    @API("enhance_start", description="启动关键词增强后台任务（消耗模型 token）", version="1")
    async def api_enhance_start(self, force: bool = False, **kwargs: Any) -> Dict[str, Any]:
        """登记增强 job 并立即返回（毫秒级，绝不在此同步调模型）。

        - **同一时刻只允许一个 job**：已有在跑的直接拒绝（防并发烧 token）；
        - 二次确认由宿主 ``binding.confirmation`` 弹窗（前端不许自己传 confirmed）；
        - 候选 = 全库条目按「幂等跳过」过滤后的前 N 条（N ≤ 60）；
        - ``force=True`` 忽略跳过阈值强制重跑（用户手写过关键词的条目也重补）。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        self._prune_enhance_job()
        if self._enhance_job_alive():
            job = self._enhance_job or {}
            return {
                "ok": False,
                "error": "已有增强任务在跑，请等它结束或先取消",
                "job_id": job.get("job_id", ""),
                "running": True,
            }
        try:
            options = self._enhance_config()
            options["task_name"] = str(self.config.enhance.task_name or DEFAULT_ENHANCE_TASK).strip()
            forced = bool(force)
            candidates = [
                entry for entry in self._entries()
                if not enhance_si.should_skip(
                    entry, skip_key_count=int(options["skip_key_count"]), force=forced,
                )
            ]
            skipped = len(self._entries()) - len(candidates)
            selected = candidates[: int(options["max_entries"])]
            if not selected:
                return {
                    "ok": False,
                    "error": (
                        f"没有需要增强的条目（{skipped} 条已跳过：已增强过、关键词已够多、"
                        "正文为空或已停用）。想重补请勾「强制重跑」"
                    ),
                    "skipped": skipped,
                }
            job_id = f"enh-{int(time.time() * 1000)}"
            self._enhance_job = {
                "job_id": job_id,
                "state": "running",
                "total": len(selected),
                "done": 0,
                "changed": 0,
                "skipped": skipped,
                "no_gain": 0,
                "remaining_candidates": max(0, len(candidates) - len(selected)),
                "failed": [],
                "rejected": [],
                "current": "",
                "note": "",
                "forced": forced,
                "started_at": time.time(),
                "finished_at": 0.0,
            }
            self._enhance_task = asyncio.create_task(
                self._enhance_worker(job_id, [entry.id for entry in selected], options)
            )
            self._log(
                "info", "关键词增强已启动：%d 条待处理（跳过 %d 条），任务名=%s，单条超时=%ds",
                len(selected), skipped, options["task_name"], options["timeout_seconds"],
            )
            return {
                "ok": True, "job_id": job_id, "total": len(selected),
                "skipped": skipped, "running": True,
                "remaining_candidates": max(0, len(candidates) - len(selected)),
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_enhance_start 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @API("enhance_status", description="查询关键词增强进度", version="1")
    async def api_enhance_status(self, **kwargs: Any) -> Dict[str, Any]:
        """轮询进度（纯内存读，毫秒级）。

        随进度下发 ``undo_available``：前端据此决定是否显示撤销按钮，
        不另开 query（宿主 WebUI 每插件并发上限只有 2）。
        """
        del kwargs
        self._prune_enhance_job()
        undo = self._load_undo()
        job = self._enhance_job
        if job is None:
            return {
                "ok": True, "running": False, "state": "idle",
                "total": 0, "done": 0, "changed": 0, "skipped": 0,
                "failed": [], "rejected": [], "note": "",
                "undo_available": bool(undo), "undo_count": int((undo or {}).get("count") or 0),
            }
        return {
            "ok": True,
            "running": job.get("state") == "running",
            "job_id": job.get("job_id", ""),
            "state": job.get("state", ""),
            "total": int(job.get("total") or 0),
            "done": int(job.get("done") or 0),
            "changed": int(job.get("changed") or 0),
            "skipped": int(job.get("skipped") or 0),
            "no_gain": int(job.get("no_gain") or 0),
            "remaining_candidates": int(job.get("remaining_candidates") or 0),
            # 失败/丢弃明细只回前若干条：返回体上限 512KiB，且用户只需看到代表性原因
            "failed": list(job.get("failed") or [])[:5],
            "failed_total": len(job.get("failed") or []),
            "rejected": list(job.get("rejected") or [])[:5],
            "note": str(job.get("note") or ""),
            "undo_available": bool(undo),
            "undo_count": int((undo or {}).get("count") or 0),
        }

    @API("enhance_cancel", description="取消关键词增强任务（已完成的保留）", version="1")
    async def api_enhance_cancel(self, **kwargs: Any) -> Dict[str, Any]:
        """取消在跑的 job；已增强的条目保留（逐条已落盘），快照仍可撤销。"""
        del kwargs
        try:
            cancelled = await self._cancel_enhance_job("用户取消")
            job = self._enhance_job or {}
            return {
                "ok": True, "cancelled": cancelled,
                "changed": int(job.get("changed") or 0),
                "done": int(job.get("done") or 0),
                "error": "" if cancelled else "当前没有正在运行的增强任务",
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_enhance_cancel 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @API("enhance_undo", description="撤销最近一次关键词增强（恢复旧关键词与标题）", version="1")
    async def api_enhance_undo(self, **kwargs: Any) -> Dict[str, Any]:
        """按快照回填 ``keys`` / ``title``（只留最近 1 次，撤销后即删快照）。

        - 在跑的 job 先取消（否则边撤边改会互相打架）；
        - 快照里已被删除的条目进 ``missing``，不静默；
        - **只回填 keys/title**：用户在增强后手改的正文/启用状态不受影响；
        - 一次原子写盘；写盘失败则内存整体回滚。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        try:
            if self._enhance_job_alive():
                await self._cancel_enhance_job("撤销前自动取消")
            undo = self._load_undo()
            if undo is None:
                return {"ok": False, "error": "没有可撤销的增强记录（只保留最近一次）"}
            items = [item for item in (undo.get("items") or []) if isinstance(item, Mapping)]
            async with self._book_lock:
                book = self._book
                if book is None:
                    return {"ok": False, "error": "设定库不可用"}
                rollback: List[Tuple[Any, Tuple[str, ...], str]] = []
                restored, missing = 0, []
                for item in items:
                    entry_id = str(item.get("id") or "")
                    entry = book.find(entry_id)
                    if entry is None:
                        missing.append(entry_id)
                        continue
                    rollback.append((entry, tuple(entry.keys), entry.title, entry.enhanced_sig))
                    entry.keys = lorebook_si.normalize_keys(item.get("keys") or ())
                    entry.title = str(item.get("title") or "")[: lorebook_si.MAX_TITLE_CHARS]
                    # ★ 指纹一起回填（通常是空串）：撤销后条目重新变成待增强，
                    #   于是「撤销 → 再点一次」能重新补，不需要任何进度名单。
                    entry.enhanced_sig = str(item.get("enhanced_sig") or "")[:64]
                    restored += 1
                if restored:
                    ok, error = await self._save_book()
                    if not ok:
                        for entry, keys, title, sig in rollback:
                            entry.keys, entry.title, entry.enhanced_sig = keys, title, sig
                        return {"ok": False, "error": error}
            # 撤销成功即删快照：只留最近 1 次，且防重复撤销把更早的状态盖回来
            try:
                await asyncio.to_thread(self._undo_path().unlink)
            except OSError as exc:
                self._log("warning", "撤销快照删除失败（不影响撤销结果）：%s", exc)
            self._log("info", "关键词增强已撤销：恢复 %d 条，%d 条已不存在", restored, len(missing))
            return {"ok": True, "restored": restored, "missing": missing}
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_enhance_undo 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @API("lorebook_preview", description="试跑设定检索（不写盘）", version="1")
    async def api_lorebook_preview(self, query: str = "", limit: int = 5, **kwargs: Any) -> Dict[str, Any]:
        """给管理员看「这句话会命中哪些条目、为什么命中、被预算挤掉哪些」。

        v1.9.0：与工具完全同口径（同义词表 + 阈值 + 单字兜底开关），
        并额外返回 ``expanded``（同义词扩展后的检索文本）与每条的
        ``score``/``reason``——「为什么这条被命中」可解释。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        try:
            normalized = min(max(1, int(limit or 5)), MAX_SEARCH_LIMIT)
        except (TypeError, ValueError):
            normalized = 5
        search_cfg = self.config.search
        table = search_si.build_synonym_table(getattr(search_cfg, "synonyms", ()) or ())
        expanded, notes = search_si.expand_query(str(query or ""), table)
        hits = lorebook_si.match_entries(
            self._entries(),
            str(query or ""),
            window=normalized,
            threshold=float(search_cfg.match_threshold or 0.0),
            table=table,
            fuzzy_fallback=bool(getattr(search_cfg, "fuzzy_fallback", True)),
        )
        kept, dropped = lorebook_si.apply_budget(hits, int(search_cfg.token_budget or 0))
        return {
            "ok": True,
            "text": lorebook_si.render_hits(kept, dropped=dropped),
            "expanded": expanded,
            "synonym_notes": notes,
            "hits": [
                {"id": hit.entry.id, "title": hit.entry.title, "reason": hit.reason,
                 "score": round(hit.score, 1), "tokens": hit.entry.token_estimate}
                for hit in kept
            ],
            "dropped": [
                {"id": hit.entry.id, "title": hit.entry.title, "tokens": hit.entry.token_estimate}
                for hit in dropped
            ],
            "used_tokens": sum(hit.entry.token_estimate for hit in kept),
            "token_budget": int(search_cfg.token_budget or 0),
        }

    @staticmethod
    def _sanitize_tags(tags: Any) -> Tuple[Tuple[str, ...], str]:
        """把用户输入的标签串净化成文件名安全的标签元组。

        必须在**拆分之前**校验原始串：``parse_tags`` 会按 ``/`` 和空白拆分，
        ``../escape`` 拆完变成 ``("..", "escape")``，逐标签查非法字符就漏了 ``/``，
        最终拼进文件名。这里先整串拒绝路径/控制字符，再拆分。

        Returns:
            (标签元组, 错误原因)；错误原因非空时调用方必须拒绝。
        """
        raw = str(tags or "").strip()
        if not raw:
            return (), ""
        if any(ch in raw for ch in '\\/:*?"<>|#') or ".." in raw:
            return (), "标签含非法字符（不能包含路径分隔符、通配符或 ..）"
        if any(ord(ch) < 32 for ch in raw):
            return (), "标签含控制字符"
        wanted = gallery_si.parse_tags(f"x#{raw}")[0]
        if len(wanted) > 12:
            return (), "标签最多 12 个"
        for tag in wanted:
            if len(tag) > 30:
                return (), f"标签过长（≤30 字符）：{tag[:20]}…"
        return wanted, ""

    async def _webui_thumb(self, record: Any, char_budget: int) -> Tuple[str, str]:
        """给一条图库记录做 WebUI 缩略图 data URL，返回 ``(url, note)``。

        v1.7.0：**读原图**而不是磁盘缩略图。磁盘缩略图是 512px PNG（给
        ``view_all_image`` 用的），拿它当 WebUI 图源等于先放大再压缩、白丢画质；
        直接从原图按目标尺寸编码，既清晰又小。

        缓存键含 mtime 与配额：换图或改配置后自动失效，不会拿到旧图。
        编码是 CPU + IO 重活 ⇒ ``to_thread``，不阻塞事件循环。
        """
        key = (str(record.image_id), float(record.mtime), int(char_budget))
        cached = self._thumb_cache.get(key)
        if cached is not None:
            self._thumb_cache.move_to_end(key)
            return cached, ""
        if not gallery_si.PIL_AVAILABLE:
            return "", "Pillow 未安装，无法生成缩略图"

        def _encode() -> Tuple[str, str]:
            try:
                data = record.path.read_bytes()
            except OSError as exc:
                return "", f"原图读取失败（{type(exc).__name__}）"
            return imageio_si.webui_thumbnail_data_url(data, char_budget)

        url, note = await asyncio.to_thread(_encode)
        if url:
            self._thumb_cache[key] = url
            self._thumb_cache.move_to_end(key)
            while len(self._thumb_cache) > WEBUI_THUMB_CACHE_ENTRIES:
                self._thumb_cache.popitem(last=False)
        return url, note

    @API("gallery_list", description="分页列出人设图库（含缩略图）", version="1")
    async def api_gallery_list(self, page: int = 1, **kwargs: Any) -> Dict[str, Any]:
        """图库分页：缩略图按**返回体预算**编码成 data URL（单页 ≤12 张）。

        v1.7.0 修复：不再用固定 24000 字符上限（那是宿主**声明式**渲染器的限制，
        custom 页不适用），改为按 512 KiB 返回体预算均分给单页每张图，
        并逐档降级保证「宁可糊一点也要有图」。失败原因随 ``thumb_note`` 下发，
        **不再静默丢弃**。
        """
        del kwargs
        try:
            records = await self._scan_gallery_now()
            page_records, total_pages, actual, _clamped = gallery_si.page_slice(
                records, page, WEBUI_GALLERY_PAGE_SIZE
            )
            char_budget = webui_thumb_char_budget(WEBUI_GALLERY_PAGE_SIZE)
            items: List[Dict[str, Any]] = []
            notes: List[str] = []
            for record in page_records:
                item = record.to_dict()
                item["size_text"] = gallery_si.format_size(record.size_bytes)
                url, note = await self._webui_thumb(record, char_budget)
                item["thumb"] = url
                item["thumb_note"] = note
                if note and note not in notes:
                    notes.append(note)
                items.append(item)
            return {
                "ok": True,
                "images": items,
                "page": actual,
                "total_pages": total_pages,
                "total": len(records),
                "tags": gallery_si.available_tags(records),
                "image_dir": str(self._resolve_configured_dir(
                    self.config.identity_image.image_dir, DEFAULT_IMAGE_DIR
                )),
                "pil_available": gallery_si.PIL_AVAILABLE,
                "default_tag": str(self.config.identity_image.default_reference_tag or gallery_si.DEFAULT_TAG),
                "thumb_char_budget": char_budget,
                "thumb_notes": notes,
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_gallery_list 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @API("gallery_delete", description="删除人设图（含缩略图）", version="1")
    async def api_gallery_delete(self, image_id: str = "", **kwargs: Any) -> Dict[str, Any]:
        """按内容 id 删图：只删扫描结果里的那条记录对应的路径（不接受任意路径）。"""
        del kwargs
        target = str(image_id or "").strip().lower()
        if not target:
            return {"ok": False, "error": "缺少 image_id"}
        records = await self._scan_gallery_now()
        record = next((item for item in records if item.image_id == target), None)
        if record is None:
            return {"ok": False, "error": f"图片不存在：{target}"}
        image_dir = self._resolve_configured_dir(self.config.identity_image.image_dir, DEFAULT_IMAGE_DIR)
        try:
            resolved = record.path.resolve()
            if not resolved.is_relative_to(image_dir.resolve()):
                return {"ok": False, "error": "图片路径超出图库目录，已拒绝"}
            await asyncio.to_thread(resolved.unlink)
            if record.thumbnail_path is not None and record.thumbnail_path.exists():
                await asyncio.to_thread(record.thumbnail_path.unlink)
        except OSError as exc:
            return {"ok": False, "error": f"删除失败：{exc}"}
        await self._refresh_gallery()
        return {"ok": True, "deleted": record.name}

    @API("gallery_retag", description="修改人设图的装扮标签（重命名文件）", version="1")
    async def api_gallery_retag(self, image_id: str = "", tags: str = "", **kwargs: Any) -> Dict[str, Any]:
        """改标签 = 按 ``基名#标签1,标签2.ext`` 重命名（图库的唯一标签来源是文件名）。"""
        del kwargs
        target = str(image_id or "").strip().lower()
        if not target:
            return {"ok": False, "error": "缺少 image_id"}
        records = await self._scan_gallery_now()
        record = next((item for item in records if item.image_id == target), None)
        if record is None:
            return {"ok": False, "error": f"图片不存在：{target}"}
        wanted, tag_error = self._sanitize_tags(tags)
        if tag_error:
            return {"ok": False, "error": tag_error}
        base = record.base_name or record.path.stem
        suffix = record.path.suffix
        new_name = f"{base}#{','.join(wanted)}{suffix}" if wanted else f"{base}{suffix}"
        image_dir = self._resolve_configured_dir(self.config.identity_image.image_dir, DEFAULT_IMAGE_DIR)
        destination = image_dir / new_name
        try:
            if not destination.resolve().is_relative_to(image_dir.resolve()):
                return {"ok": False, "error": "目标路径超出图库目录，已拒绝"}
            if destination.exists() and destination.resolve() != record.path.resolve():
                return {"ok": False, "error": f"同名文件已存在：{new_name}"}
            if destination.resolve() != record.path.resolve():
                await asyncio.to_thread(record.path.rename, destination)
        except OSError as exc:
            return {"ok": False, "error": f"重命名失败：{exc}"}
        await self._refresh_gallery()
        return {"ok": True, "name": new_name, "tags": list(wanted)}

    @API("gallery_upload", description="领取 WebUI 上传的人设图并放入图库", version="1")
    async def api_gallery_upload(
        self, upload_id: str = "", tags: str = "", file_name: str = "", **kwargs: Any
    ) -> Dict[str, Any]:
        """领取上传票据 → 落图库。

        安全要点（宿主 upload_store 已保证 owner 隔离 + 单次领取 + 1h 过期）：
        - ``upload_id`` 必须是 64 位十六进制（宿主签发格式），杜绝路径拼接；
        - 领取返回的 path 必须落在 ``data_dir/uploads`` 内，否则拒绝；
        - 目标文件名只取 ``Path(...).name`` 并过滤非法字符，绝不接受相对路径。
        """
        del kwargs
        token = str(upload_id or "").strip().lower()
        if len(token) != 64 or any(ch not in "0123456789abcdef" for ch in token):
            return {"ok": False, "error": "上传凭证格式不合法"}
        try:
            upload = await self.ctx.webui.claim_upload(token)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"领取上传失败：{type(exc).__name__}: {exc}"}
        source_text = str((upload or {}).get("path") or "")
        if not source_text:
            return {"ok": False, "error": "上传凭证未返回文件路径"}
        source = Path(source_text)
        try:
            uploads_root = (self._data_dir() / "uploads").resolve()
            if not source.resolve().is_relative_to(uploads_root):
                return {"ok": False, "error": "上传文件不在允许的目录内，已拒绝"}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"上传路径校验失败：{exc}"}

        safe_stem = "".join(
            ch for ch in Path(str(file_name or "")).name if ch not in '\\/:*?"<>|#'
        ).strip(" .")
        safe_stem = Path(safe_stem).stem[:60] or "self_image"
        wanted, tag_error = self._sanitize_tags(tags)
        if tag_error:
            return {"ok": False, "error": tag_error}
        suffix = source.suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
            suffix = ".png"
        image_dir = self._resolve_configured_dir(self.config.identity_image.image_dir, DEFAULT_IMAGE_DIR)
        base = f"{safe_stem}#{','.join(wanted)}" if wanted else safe_stem
        destination = image_dir / f"{base}{suffix}"
        try:
            image_dir.mkdir(parents=True, exist_ok=True)
            counter = 1
            while destination.exists():
                destination = image_dir / f"{base}_{counter}{suffix}"
                counter += 1
                if counter > 999:
                    return {"ok": False, "error": "同名文件过多，请换个文件名"}
            await asyncio.to_thread(_move_file, source, destination)
        except OSError as exc:
            return {"ok": False, "error": f"写入图库失败：{exc}"}
        count, _stats = await self._refresh_gallery()
        return {"ok": True, "name": destination.name, "total": count, "tags": list(wanted)}

    @API("diagnostics", description="设定库 / 图库 / 宿主人设漂移诊断", version="1")
    async def api_diagnostics(self, **kwargs: Any) -> Dict[str, Any]:
        """诊断面板数据：本地状态 + ``personality.get_current`` **只读**漂移检测。

        只读边界（Q2 决策）：只调 ``get_current``，**绝不调 switch**，零写盘。
        宿主没有该能力（旧版本 / 未授权）时降级为「不可用」，不影响其它诊断。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        entries = self._entries()
        drift: Dict[str, Any] = {"available": False, "reason": "", "name": "", "differences": []}
        try:
            current = await self.ctx.personality.get_current()
            drift["available"] = True
            drift["name"] = str((current or {}).get("name") or "")
            drift["differences"] = self._personality_differences(current or {})
        except Exception as exc:  # noqa: BLE001
            drift["reason"] = f"{type(exc).__name__}: {exc}"
        return {
            "ok": True,
            "config_version": self.config.plugin.config_version,
            "entry_total": len(entries),
            "constant_total": sum(1 for entry in entries if entry.constant),
            "disabled_total": sum(1 for entry in entries if not entry.enabled),
            "token_total": sum(entry.token_estimate for entry in entries if entry.enabled),
            "token_budget": int(self.config.search.token_budget or 0),
            "reference_total": sum(1 for entry in entries if not entry.searchable),
            "profile_summary": identity_si.profile_summary(self.config.profile),
            "lorebook_path": str(self._lorebook_path()),
            "lorebook_error": self._book_error,
            "migrated_from": self._book.migrated_from if self._book else "",
            "updated_at": self._format_ts(self._book.updated_at) if self._book else "尚未写入",
            "gallery_total": len(self._gallery),
            "gallery_refreshed": self._format_ts(self._last_refresh_ts),
            "pil_available": gallery_si.PIL_AVAILABLE,
            "context_max_edge": int(self.config.identity_image.context_max_edge or 0),
            "self_character": self._self_character(),
            "mode": "tool_lookup",
            "mode_note": "零 hook：条目不自动注入，靠 planner 调 search_self_information 进上下文",
            "llm_free": True,
            "llm_note": (
                "v1.9.0 起全链路零 LLM：检索是本地同义词 + 分层加权（search_si），"
                "批量导入是纯规则切分（import_si），不声明 llm.generate 能力"
            ),
            "search": {
                "match_threshold": float(self.config.search.match_threshold or 0.0),
                "fuzzy_fallback": bool(getattr(self.config.search, "fuzzy_fallback", True)),
                "builtin_synonyms": len(search_si.BUILTIN_SYNONYMS),
                "user_synonyms": len(search_si.parse_synonym_lines(
                    getattr(self.config.search, "synonyms", ()) or ()
                )),
            },
            "import_assist": {
                "max_input_chars": int(self.config.import_.max_input_chars or MAX_IMPORT_CHARS),
                "max_entries": int(self.config.import_.max_entries or MAX_IMPORT_ENTRIES),
                "reference_chars": int(self.config.import_.reference_chars or import_si.REFERENCE_MIN_CHARS),
                "modes": list(import_si.IMPORT_MODES),
            },
            "personality": drift,
        }

    def _personality_differences(self, current: Mapping[str, Any]) -> List[Dict[str, str]]:
        """比对 ``[profile]`` 与宿主当前人设，列出**提示性**差异（只读，不修改）。"""
        pairs = (
            ("name", "name", "名字"),
            ("personality", "personality", "性格"),
            ("speech_style", "reply_style", "说话风格"),
            ("role", "behavior_style", "身份定位 / 行为风格"),
        )
        differences: List[Dict[str, str]] = []
        for local_key, host_key, label in pairs:
            local_value = str(getattr(self.config.profile, local_key, "") or "").strip()
            host_value = str(current.get(host_key) or "").strip()
            if not local_value or not host_value:
                continue
            if local_value in host_value or host_value in local_value:
                continue
            differences.append(
                {
                    "field": label,
                    "plugin": local_value[:200],
                    "host": host_value[:200],
                }
            )
        return differences

    # ---------------------------------------------------------- 配置兜底工具

    @staticmethod
    def _merge_with_defaults(defaults: Dict[str, Any], user: Mapping[str, Any]) -> Dict[str, Any]:
        """浅层递归合并：默认值为骨架，用户已有值覆盖。"""
        merged = copy.deepcopy(defaults)
        for key, value in dict(user or {}).items():
            if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
                merged[key] = SelfIdentityPlugin._merge_with_defaults(merged[key], value)
            else:
                merged[key] = value
        return merged

    @staticmethod
    def _reset_path(candidate: Dict[str, Any], defaults: Dict[str, Any], loc: Tuple[Any, ...]) -> bool:
        """把校验错误 loc 指向的字段重置为默认值；返回是否成功。"""
        if not loc:
            return False
        node: Any = candidate
        source: Any = defaults
        for part in loc[:-1]:
            if isinstance(part, int) and isinstance(node, list):
                if isinstance(source, list) and 0 <= part < len(node) and part < len(source):
                    node = node[part]
                    source = source[part]
                    continue
                return False
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
            source = source.get(part) if isinstance(source, dict) else None
        last = loc[-1]
        if isinstance(last, int) and isinstance(node, list):
            if 0 <= last < len(node):
                fallback = source[last] if isinstance(source, list) and last < len(source) else None
                node[last] = copy.deepcopy(fallback)
                return True
            return False
        if isinstance(node, dict) and isinstance(last, str) and last in node:
            fallback = source.get(last) if isinstance(source, dict) else None
            node[last] = copy.deepcopy(fallback)
            return True
        return False

    @staticmethod
    def _repair_config(config_class: Any, merged: Dict[str, Any], defaults: Dict[str, Any]) -> Optional[Any]:
        """逐字段修复配置：定点还原非法字段后重试，直到通过或修不动。"""
        if config_class is None:
            return None
        candidate = copy.deepcopy(merged)
        for _round in range(24):  # 字段数量级上限，兼作死循环保险
            try:
                return config_class.model_validate(candidate)
            except Exception as exc:  # noqa: BLE001
                errors_fn = getattr(exc, "errors", None)
                if not callable(errors_fn):
                    return None
                try:
                    error_list = list(errors_fn())
                except Exception:  # noqa: BLE001
                    return None
                if not error_list:
                    return None
                repaired = False
                for err in error_list:
                    if SelfIdentityPlugin._reset_path(candidate, defaults, tuple(err.get("loc") or ())):
                        repaired = True
                if not repaired:
                    return None
        return None

    def _build_default_instance(self) -> Optional[SelfIdentityConfig]:
        """构造默认配置实例（兜底用）。"""
        try:
            config_class = type(self).get_config_model()
            if config_class is None:
                return None
            return config_class.model_validate(type(self).build_default_config())
        except Exception:  # noqa: BLE001
            return None


def create_plugin() -> SelfIdentityPlugin:
    """创建插件实例。"""
    return SelfIdentityPlugin()
