# -*- coding: utf-8 -*-
"""self-identity：自我身份档案插件入口。

本文件是唯一允许出现 ``self.ctx`` 的地方（check_plugin.py 只扫本文件推导
能力声明）。plugin.py 只做装配：生命周期、Tool/Command 注册、依赖注入；
纯逻辑全在 ``*_si`` 模块里，经回调注入、可脱机单测。

⚠ 入口文件禁止 ``from __future__ import annotations``（pydantic 配置模型
解析需要运行时可解析的注解）。
"""

import asyncio
import copy
import logging
import time
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from maibot_sdk import API, Command, Field, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType
from pydantic import field_validator

if __package__:  # 包式加载（Runner 真机）
    from . import draft_si, fetch_si, gallery_si, identity_si, imageio_si, lorebook_si
else:  # 平铺兜底（脚本直跑/本地测试）
    import draft_si
    import fetch_si
    import gallery_si
    import identity_si
    import imageio_si
    import lorebook_si

#: 插件 ID（与 _manifest.json 一致）
PLUGIN_ID = "org.mai-mai.self-identity"

#: 配置版本（1.2.3+ 硬性要求；与 PluginSectionConfig.config_version 同步）
SUPPORTED_CONFIG_VERSION = "1.8.3"

#: 人设图目录默认值（插件目录相对路径）
DEFAULT_IMAGE_DIR = "self_image"
DEFAULT_THUMB_DIR = "image_thumbup"

#: 头像缓存：24 小时磁盘缓存（runtime 目录，可重建）
AVATAR_CACHE_TTL_SECONDS = 24 * 3600.0
AVATAR_CACHE_DIR_NAME = "avatar_cache"

#: 工具返回条数上限（防 LLM 传超大 limit）
MAX_SEARCH_LIMIT = 20

#: 世界书默认 token 预算（一次检索最多带回多少 token 的条目）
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

#: ★ v1.7.0：拆解改为「后台跑 + 轮询取件」，彻底摆脱宿主 10s 硬墙。
#:
#: 宿主事实（1.4.5 源码核实）：
#: - ``webui_extensions.py::_invoke`` 把单次请求超时**写死** 10s，
#:   插件在 @API 声明 timeout_ms 无效，uploads 通道同样 10s；
#: - 但 ``runner_main._handle_invoke`` **没有取消机制**——超时后 handler
#:   仍在后台跑完，只记一条 ``rpc_completed_after_timeout`` 诊断。
#: ⇒ 慢模型的结果其实算得出来，只是那次 HTTP 响应收不到。
#:   于是：提交 API 立刻返回 job_id（毫秒级），模型在后台任务里慢慢跑，
#:   前端每 2s 调状态 API 取件（同样毫秒级）。**10s 只约束单次请求，
#:   不约束后台任务总时长。**
#:
#: 这是后台任务的**总预算**（首跑 + 补跑），默认 90s，可由
#: ``[llm] timeout_seconds`` 调整。超了才真正取消（我们自己 create_task，
#: 有 cancel 的能力，与宿主那层不同）。
LLM_DRAFT_TIMEOUT_SECONDS = 90

#: 后台 job 表容量：只保留最近几个，防止内存无界增长
LLM_DRAFT_JOB_SLOTS = 3

#: job 结果在内存里的存活秒数（取件后仍保留一会儿，供前端重试取件）
LLM_DRAFT_JOB_TTL_SECONDS = 300

#: 拆解失败最多补跑几次（Q7：宽松抽取 + 最多补跑 1 次）
LLM_DRAFT_MAX_RETRY = 1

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
    """检索配置（v1.5.0 起作用于世界书条目）。"""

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
            "一次世界书检索的 token 预算（0 = 不限）。常驻条目先占位，"
            "其余按 priority 大的先保留；装不下的整条省略，不截断正文"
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
            "hint": "留空 = 只有本机操作者能用这些命令（fail-closed）。世界书 WebUI 走宿主登录态，不受此名单影响。",
        },
    )


class LorebookSectionConfig(PluginConfigBase):
    """世界书运行参数（条目本体在 data_dir/lorebook.json，由 WebUI 编辑）。

    ⚠ 条目为什么不放 config.toml（宿主 1.4.5 源码核实的能力边界）：
    SDK 的 ConfigCapability 只有 get/get_plugin/get_all，宿主没有 config.set；
    database.save 只认宿主自有模型，插件不能建表。⇒ 插件唯一的可写落点是自有文件。
    """

    __ui_label__ = "世界书"
    __ui_icon__ = "book-open"
    __ui_order__ = 6

    auto_migrate: bool = Field(
        default=True,
        description=(
            "首次启动时把旧版 [general] infos 与 [profile] 一次性导入世界书"
            "（幂等：lorebook.json 已存在就不再导入；旧配置不删除，可回滚）"
        ),
    )
    warn_legacy_edits: bool = Field(
        default=True,
        description="迁移后仍检测到 config 里的 infos 被改动时打 WARNING，提示改到 WebUI 编辑",
    )


class LLMSectionConfig(PluginConfigBase):
    """LLM 辅助拆解（v1.6.0，**默认关闭**，只作用于管理 WebUI）。

    ⚠ 能力面边界（Q9/Q11 决策，宿主 1.4.5 源码核实）：
    - **回复链路零 LLM**：5 个 Tool 与 4 个 Command 的代码路径里不得出现
      ``ctx.llm``，由 ``test_llm_capability_is_management_only`` 做 AST 断言；
    - ``llm.generate`` 能力**无条件声明**在 manifest 里——因为
      ``test_manifest_capabilities_match_literal_ctx_calls`` 要求
      「声明 == 用到」，而 manifest 是静态 JSON，无法按配置动态增减。
      所以 enabled=False 时**能力仍声明、但代码不调用**，UI 也不渲染入口。

    ⚠ 为什么默认关：v1.4.0 砍掉 VLM、v1.5.0 的卖点之一是「零 LLM 依赖」。
    新增一条会烧 token 的路径不该默认打开，老用户升级后行为完全不变。
    """

    __ui_label__ = "LLM 辅助"
    __ui_icon__ = "sparkles"
    __ui_order__ = 7

    enabled: bool = Field(
        default=False,
        description=(
            "在世界书页开启「LLM 辅助拆解」：粘贴设定文档 → 拆成多条草稿 → 逐条过审后保存。"
            "默认关闭；关闭时回复行为与 v1.5.0 完全一致，且 WebUI 不显示该入口"
        ),
    )
    model_name: str = Field(
        default="",
        description="指定模型名（留空 = 跟随宿主 task_name 对应的模型）。慢模型可用：拆解在后台跑，不受 10 秒限制",
    )
    task_name: str = Field(
        default="utils",
        description="宿主任务名（model_name 留空时按此路由；宿主默认任务为 utils）",
    )
    max_input_chars: int = Field(
        default=draft_si.MAX_DOCUMENT_CHARS,
        ge=200,
        le=draft_si.MAX_DOCUMENT_CHARS,
        description=(
            "单次拆解/摘要的文档字数上限（4000 字，v1.8.0 从 1500 抬高）。"
            "拆解在后台跑，不再受宿主 10 秒限制；保留该上限是为了控制 token 成本与草稿质量"
        ),
    )
    max_entries: int = Field(
        default=draft_si.MAX_DRAFT_ENTRIES,
        ge=1,
        le=draft_si.MAX_DRAFT_ENTRIES,
        description=(
            "单次最多产出几条草稿（上限）。实际条数按文档长度自适应：短文档只出 1~3 条，"
            "避免模型凑数扩写、也省输出 token"
        ),
    )
    timeout_seconds: int = Field(
        default=LLM_DRAFT_TIMEOUT_SECONDS,
        ge=10,
        le=300,
        description=(
            "后台拆解的总时限（秒，含最多 1 次补跑）。慢模型可调大到 180~300。"
            "超时才真正取消任务；前端每 2 秒查一次进度，页面可关但 job 只在内存里存 5 分钟"
        ),
    )


class ProfileSectionConfig(PluginConfigBase):
    """身份档案（v1.5.0：作为世界书的**常驻条目**来源，不再渲染人设卡片）。

    填写后由 ``lorebook_si.build_profile_entry`` 生成固定 id ``profile-identity``
    的常驻条目（order=0，priority=1000），每次检索都参与。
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
            "填写后 /世界书状态 会给出识别指引文本（图片标注为该角色即是你，"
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

    __ui_label__ = "自我信息（旧版·只读）"
    __ui_icon__ = "list"
    __ui_order__ = 4

    infos: List[IdentityInfoItem] = Field(
        default_factory=list,
        description="【v1.5.0 起只读兼容】旧版自我信息列表；首次启动会一次性导入世界书，之后请在世界书 WebUI 编辑",
        json_schema_extra={
            "label": "自我信息条目（旧版）",
            # webui 的可视化模式只渲染 label/hint/placeholder，不渲染 description（webui 契约）
            "hint": (
                "⚠ v1.5.0 起条目已迁到世界书（侧栏「世界书」页编辑）。"
                "本节仅作旧配置兼容与回滚保留：lorebook.json 存在时这里改了也不生效。"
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
    llm: LLMSectionConfig = Field(default_factory=LLMSectionConfig)



# ══════════════════════════════════════════════════════════════ 插件主体


class SelfIdentityPlugin(MaiBotPlugin):
    """自我身份世界书插件：条目检索 + 人设图库 + 头像获取 + 声明自检 + 管理 WebUI。

    v1.5.0 定位变更：从「人设卡片」转向**工具式世界书**——
    条目落 ``data_dir/lorebook.json``，由 custom WebUI 全功能管理；
    **保持零 hook**：不改写任何模型请求，条目只在 planner 调工具时进上下文。
    图像身份判定仍由角色识别插件（char-recog）承担，本插件零 LLM 依赖。
    """

    config_model = SelfIdentityConfig

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # 基类 __init__ 不接受参数：收下但不转发（runtime-gotchas §61.4）
        super().__init__()
        del args, kwargs
        self._infos: List[identity_si.IdentityInfo] = []
        self._gallery: List[gallery_si.SelfImageRecord] = []
        self._gallery_stats: Dict[str, Any] = {}
        self._last_refresh_ts: float = 0.0
        self._avatar_cache: Optional[fetch_si.DiskCache] = None
        self._fallback_config_instance: Optional[SelfIdentityConfig] = None
        # ── 世界书状态（v1.5.0）
        self._book: Optional[lorebook_si.LoreBook] = None
        self._book_error: str = ""
        self._legacy_fingerprint: str = ""
        self._legacy_warned: bool = False
        self._book_lock = asyncio.Lock()
        # ── LLM 辅助拆解统计（v1.6.0，仅内存，不落盘）
        self._llm_draft_stats: Dict[str, int] = {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "timeouts": 0,
            "parse_failures": 0,
            "errors": 0,
            "cancelled": 0,
        }
        # ── 后台拆解 job 表（v1.7.0，**仅内存**，重启即丢，零新增写盘路径）
        #: job_id → {"state", "created", "finished", "payload", "task", "chars"}
        self._draft_jobs: Dict[str, Dict[str, Any]] = {}
        self._draft_seq: int = 0
        # ── WebUI 缩略图缓存（v1.7.0，**仅内存**，重启即丢）
        #: (image_id, mtime, 字符配额) → data URL；OrderedDict 做 LRU 淘汰
        self._thumb_cache: "OrderedDict[Tuple[str, float, int], str]" = OrderedDict()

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
        """归一化配置：把**旧版根级** ``infos`` 迁进 ``[general]`` 节，再交给 SDK。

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
                    "检测到旧版根级 infos（%d 条），已迁入 [general] 节（下次保存后落盘为该节）",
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
        """插件加载：世界书（含首启迁移）→ 档案兼容层 → 图库。单点失败不阻断启动。"""
        try:
            await self._ensure_lorebook()
            self._reload_infos()
            count, _stats = await self._refresh_gallery()
            book = self._book
            self._log(
                "info",
                "自我身份世界书已加载：条目 %d（常驻 %d），人设图 %d 张，缩略图引擎=%s"
                "（零 hook：不改写模型请求，条目靠工具检索进上下文）",
                len(book.entries) if book else 0,
                sum(1 for entry in book.entries if entry.constant) if book else 0,
                count,
                "Pillow" if gallery_si.PIL_AVAILABLE else "缺失（图库降级为纯文本）",
            )
        except Exception as exc:  # noqa: BLE001 - on_load 抛异常即插件加载失败
            self._log("error", "on_load 执行异常（插件继续运行）：%s: %s", type(exc).__name__, exc)

    async def on_unload(self) -> None:
        """插件卸载：清空内存状态（磁盘缓存按 TTL 自然过期，不清理）。

        v1.7.0：必须先取消在跑的后台拆解任务——否则卸载后任务仍持有
        ``self.ctx`` 继续调模型，既烧 token 又可能对着已失效的上下文写状态。
        """
        await self._cancel_draft_jobs("插件卸载")
        self._infos = []
        self._gallery = []
        self._avatar_cache = None
        self._book = None
        self._thumb_cache.clear()
        self._log("info", "自我身份世界书已卸载")

    async def _cancel_draft_jobs(self, reason: str) -> None:
        """取消所有在跑的拆解任务并清空 job 表（卸载 / 关掉开关时调用）。

        ⚠ 顺序很重要：**先等取消落地，再清表**。
        反过来先 clear() 会让 worker 的 CancelledError 分支写进一个已被丢弃的
        dict —— 统计与状态看着"生效了"其实写在空处，是典型的可疑竞态。
        """
        tasks = []
        for job in self._draft_jobs.values():
            task = job.get("task")
            if job.get("state") == "running" and task is not None and not task.done():
                task.cancel()
                self._mark_draft_cancelled(job)
                tasks.append(task)
        if tasks:
            # 等取消真正落地，避免「卸载完成但任务还在跑」
            await asyncio.gather(*tasks, return_exceptions=True)
            self._log("info", "已取消 %d 个后台拆解任务（%s）", len(tasks), reason)
        self._draft_jobs.clear()

    async def on_config_update(self, scope: str, config_data: Dict[str, Any], version: str) -> None:
        """配置热重载：真重载 infos 与图库目录（参考插件的空函数已修正）。

        WebUI 保存配置后 Runner 会先注入新配置再回调本方法，
        此时 ``self.config`` 已是最新值，直接重建派生状态即可。
        """
        del config_data, version
        try:
            # v1.7.0：关掉 LLM 开关时立刻掐掉在跑的后台任务，
            # 否则「已关闭」还在偷偷烧 token（用户会认为开关没用）
            if not bool(getattr(self.config.llm, "enabled", False)):
                await self._cancel_draft_jobs("LLM 辅助已关闭")
            infos = self._reload_infos()
            await self._sync_profile_entry()
            self._check_legacy_edits()
            count, stats = await self._refresh_gallery()
            self._avatar_cache = None  # 运行时目录可能变化，下次用时惰性重建
            # 图库目录可能换了：旧目录的 image_id 不该继续占着缓存
            self._thumb_cache.clear()
            book = self._book
            self._log(
                "info",
                "配置已更新（scope=%s）：世界书条目 %d，人设图 %d 张（缩略图生成 %d 张）",
                scope,
                len(book.entries) if book else len(infos),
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
        所以「整目录替换 + 完整重启」的真机部署流程不会丢世界书。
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

    # ---------------------------------------------------------- 世界书：加载 / 迁移 / 保存

    async def _ensure_lorebook(self) -> Optional[lorebook_si.LoreBook]:
        """确保世界书已加载；文件不存在时执行一次性迁移（幂等）。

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
            self._log("error", "世界书加载失败（原文件已保留，未覆盖）：%s", exc)
            return self._book
        if book is None:
            if not bool(getattr(self.config.lorebook, "auto_migrate", True)):
                self._book = lorebook_si.LoreBook()
                self._log("info", "世界书为空且已关闭自动迁移；请在 WebUI 新建条目")
            else:
                self._book = lorebook_si.migrate_from_config(
                    infos=self._raw_infos(), profile=self.config.profile, log=self._log
                )
            try:
                lorebook_si.save_lorebook(path, self._book)
                self._book_error = ""
            except OSError as exc:
                self._book_error = f"世界书写盘失败：{exc}"
                self._log("error", "%s（条目仅在内存中生效，重启会丢失）", self._book_error)
        else:
            self._book = book
            self._book_error = ""
        self._legacy_fingerprint = lorebook_si.config_infos_fingerprint(self._raw_infos())
        self._legacy_warned = False
        return self._book

    def _raw_infos(self) -> List[Any]:
        section = getattr(self.config, "general", None)
        return list(getattr(section, "infos", None) or ()) if section is not None else []

    async def _save_book(self) -> Tuple[bool, str]:
        """把内存世界书原子落盘（调用方须持锁）。"""
        if self._book is None:
            return False, "世界书尚未初始化"
        try:
            await asyncio.to_thread(lorebook_si.save_lorebook, self._lorebook_path(), self._book)
        except OSError as exc:
            self._book_error = f"世界书写盘失败：{exc}"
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

    def _check_legacy_edits(self) -> None:
        """迁移后仍改 config.infos → 打一次 WARNING（不静默吞掉用户的编辑）。"""
        if not bool(getattr(self.config.lorebook, "warn_legacy_edits", True)):
            return
        if self._legacy_warned or not self._legacy_fingerprint:
            return
        current = lorebook_si.config_infos_fingerprint(self._raw_infos())
        if current != self._legacy_fingerprint:
            self._legacy_warned = True
            self._log(
                "warning",
                "检测到 config 里的 [general] infos 被改动，但条目已迁到世界书（%s）——"
                "这里的修改不会生效，请在侧栏「世界书」页编辑",
                self._lorebook_path(),
            )

    def _entries(self) -> List[lorebook_si.LoreEntry]:
        """当前世界书条目（未初始化时给空列表，绝不抛异常）。"""
        return list(self._book.entries) if self._book is not None else []

    def _entries_as_infos(self) -> List[identity_si.IdentityInfo]:
        """把世界书条目投影成 IdentityInfo，供 verify_claim 复用（零重复实现）。"""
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

    def _reload_infos(self) -> List[identity_si.IdentityInfo]:
        """从当前配置重建档案条目（``[general] infos``；空条目已过滤）。"""
        section = getattr(self.config, "general", None)
        raw_infos = getattr(section, "infos", None) if section is not None else None
        self._infos = identity_si.collect_infos(raw_infos or (), log=self._log)
        return self._infos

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
            "查询 Bot 自己的世界书设定（名字、外貌、性格、喜好、背景、人际关系、口癖等）。"
            "世界书条目不会自动出现在上下文里——不调用本工具，你就等于不知道这些设定，"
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
        """世界书检索：主关键词 OR → 次要逻辑 → 常驻并入 → token 预算裁剪。

        v1.5.0 语义变更（相对 v1.4.0 的 infos 打分检索）：
        - 条目来源改为 ``lorebook.json``（含 profile 常驻条目）；
        - **空条件不再报错**：返回常驻条目（「我是谁」底座），这正是世界书的用法；
        - 命中受 ``scan_depth`` 与 ``token_budget`` 约束，装不下的整条省略。
        """
        del kwargs
        try:
            if self._book is None:
                await self._ensure_lorebook()
            entries = self._entries()
            if not entries:
                return _unavailable_result(
                    "世界书还没有任何条目。请管理员在侧栏「世界书」页新建条目，"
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
            hits = lorebook_si.match_entries(entries, text, window=normalized_limit)
            # 标题精确匹配补充：title 参数是「按标题找」，关键词没覆盖时也要能找到
            title_query = str(title or "").strip().lower()
            if title_query:
                known = {hit.entry.id for hit in hits}
                for entry in entries:
                    if entry.id in known or not entry.enabled or entry.is_blank:
                        continue
                    if title_query in entry.title.lower():
                        hits.append(lorebook_si.MatchHit(entry=entry, score=90.0, reason="标题匹配"))
            hits = hits[: max(normalized_limit, sum(1 for hit in hits if hit.entry.constant))]
            kept, dropped = lorebook_si.apply_budget(hits, int(search_cfg.token_budget or 0))
            if not kept:
                return _unavailable_result(
                    "没有命中的世界书条目。可换个说法（用 query 传对方原话），"
                    "或让管理员在 WebUI 给条目补上更贴近口语的主关键词。"
                )
            serialized = [
                {
                    "id": hit.entry.id,
                    "title": hit.entry.title,
                    "content": hit.entry.content,
                    "keys": list(hit.entry.keys),
                    "group": hit.entry.group,
                    "constant": hit.entry.constant,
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
            return _unavailable_result(f"世界书检索暂时不可用：{type(exc).__name__}: {exc}")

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

        v1.5.0：素材来源改为世界书条目（投影成 IdentityInfo 复用同一套判定规则），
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
        description="查看世界书与图库状态（仅管理员）",
        pattern=r"^\s*[/／]\s*(?:世界书状态|人设状态|自我状态)\s*$",
    )
    async def cmd_persona_status(self, **kwargs: Any) -> Tuple[bool, str, int]:
        """汇报世界书条目 / 常驻数 / 预算 / 图库 / 运行模式（仅管理员）。"""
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
                "📖 自我身份世界书状态",
                f"配置版本：{self.config.plugin.config_version}",
                f"世界书条目：{len(entries)} 条（常驻 {len(constants)}，停用 "
                f"{sum(1 for entry in entries if not entry.enabled)}）",
                f"分组：{'、'.join(self._book.groups()) if self._book and self._book.groups() else '无'}",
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
                lines.append(f"⚠ 世界书异常：{self._book_error}")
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
        description="重扫图库并重载世界书（热生效，仅管理员）",
        pattern=r"^\s*[/／]\s*(?:世界书刷新|人设刷新|刷新人设)\s*$",
    )
    async def cmd_persona_refresh(self, **kwargs: Any) -> Tuple[bool, str, int]:
        """重扫图库 + 重新读盘世界书 + 同步 profile 常驻条目（仅管理员）。"""
        if not self._is_admin(kwargs):
            return await self._deny(kwargs)
        try:
            async with self._book_lock:
                await asyncio.to_thread(self._reload_book_from_disk)
            await self._sync_profile_entry()
            self._check_legacy_edits()
            count, stats = await self._refresh_gallery()
            entries = self._entries()
            lines = [
                "🔄 世界书与图库已刷新",
                f"世界书条目：{len(entries)} 条（常驻 {sum(1 for e in entries if e.constant)}）",
                f"人设图库：{count} 张（生成缩略图 {stats.get('generated', 0)} 张"
                f"，失败 {stats.get('thumb_failed', 0)} 张）",
                f"刷新时间：{self._format_ts(self._last_refresh_ts)}",
            ]
            if self._book_error:
                lines.append(f"⚠ 世界书异常：{self._book_error}")
            return await self._reply(kwargs, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self._log("error", "cmd_persona_refresh 异常：%s: %s", type(exc).__name__, exc)
            return await self._reply(kwargs, f"刷新失败：{type(exc).__name__}: {exc}")

    def _reload_book_from_disk(self) -> None:
        """强制重新读盘（刷新命令用；文件被删则按迁移规则重建）。"""
        path = self._lorebook_path()
        try:
            book = lorebook_si.load_lorebook(path, log=self._log)
        except ValueError as exc:
            self._book_error = str(exc)
            self._log("error", "世界书重新读盘失败（原文件已保留）：%s", exc)
            return
        if book is None:
            self._book = lorebook_si.migrate_from_config(
                infos=self._raw_infos(), profile=self.config.profile, log=self._log
            )
            try:
                lorebook_si.save_lorebook(path, self._book)
            except OSError as exc:
                self._book_error = f"世界书写盘失败：{exc}"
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

    # ---------------------------------------------------------- Command：世界书条目速览

    @Command(
        # ⚠ 组件名**不能**叫 lorebook_list：宿主 runner_main 把 Command / Tool / API
        # 的 handler 映射塞进**同一张** dict（``meta.component_handlers[component_name]``），
        # 且 invoke_command / invoke_api / invoke_tool 共用 _handle_invoke。
        # 同名会让后注册者覆盖前者 —— 实测 API lorebook_list 被路由到 cmd_lorebook_entries，
        # WebUI 世界书页拿到 Tuple 而不是 dict，直接崩。
        # 复现与回归见 tests/test_audit.py::test_component_names_are_globally_unique。
        "lorebook_entries",
        description="列出世界书条目标题与关键词（仅管理员）",
        pattern=r"^\s*[/／]\s*(?:世界书|世界书清单|条目清单)\s*$",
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
                    "世界书还没有条目。请在侧栏「世界书」页新建，或在「身份档案」节填 profile。",
                )
            lines = [f"📖 世界书共 {len(entries)} 条（编辑请在侧栏「世界书」页）："]
            for index, entry in enumerate(entries, start=1):
                marks: List[str] = []
                if entry.constant:
                    marks.append("常驻")
                if not entry.enabled:
                    marks.append("停用")
                if entry.group:
                    marks.append(entry.group)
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
            return await self._reply(kwargs, f"读取世界书失败：{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════════ WebUI API（v1.5.0）
    #
    # 边界说明（宿主 1.4.5 源码核实）：
    # - 这些 API 只经 ``webui.json`` 声明的 binding 暴露，宿主 dashboard 已带登录态；
    #   插件侧不再重复鉴权（也拿不到 QQ 身份）。命令侧的 admin_ids 与此无关。
    # - 返回体经宿主 ``validate_json(max_bytes=512*1024)``：单页最多 12 张缩略图，
    #   每张 data URL ≤ 24000 字符，条目列表分页，避免 502。
    # - 结构化参数（array/object）必须在 webui.json 声明 structured_arguments。

    async def _api_guard(self) -> Optional[Dict[str, Any]]:
        """API 统一前置：确保世界书已加载；返回 None 表示可继续。"""
        if self._book is None:
            await self._ensure_lorebook()
        if self._book is None:
            return {"ok": False, "error": self._book_error or "世界书不可用"}
        return None

    @API("lorebook_list", description="分页列出世界书条目", version="1")
    async def api_lorebook_list(
        self, page: int = 1, group: str = "", search: str = "", **kwargs: Any
    ) -> Dict[str, Any]:
        """条目列表（按 order 升序；支持分组过滤与文本搜索）。"""
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        try:
            entries = self._entries()
            needle = str(search or "").strip().lower()
            wanted_group = str(group or "").strip()
            filtered = [
                entry
                for entry in entries
                if (not wanted_group or (entry.group or "未分组") == wanted_group)
                and (
                    not needle
                    or needle in entry.title.lower()
                    or needle in entry.content.lower()
                    or any(needle in key for key in entry.keys)
                )
            ]
            filtered.sort(key=lambda entry: (entry.order, -entry.priority, entry.id))
            page_size = 20
            total = len(filtered)
            total_pages = max(1, (total + page_size - 1) // page_size)
            try:
                actual = min(max(1, int(page or 1)), total_pages)
            except (TypeError, ValueError):
                actual = 1
            start = (actual - 1) * page_size
            items = [entry.to_dict() for entry in filtered[start : start + page_size]]
            return {
                "ok": True,
                "entries": items,
                "page": actual,
                "total_pages": total_pages,
                "total": total,
                "all_total": len(entries),
                "groups": self._book.groups() if self._book else [],
                "token_budget": int(self.config.search.token_budget or 0),
                "path": str(self._lorebook_path()),
                "error": self._book_error,
                # v1.6.0：随列表一并下发 LLM 辅助开关，前端据此决定是否渲染拆解区。
                # 不另开一个 query —— 宿主 WebUI 每插件并发上限只有 2。
                "llm_assist": {
                    "enabled": bool(getattr(self.config.llm, "enabled", False)),
                    "model_name": str(getattr(self.config.llm, "model_name", "") or ""),
                    "task_name": str(getattr(self.config.llm, "task_name", "") or "utils"),
                    "max_input_chars": int(
                        getattr(self.config.llm, "max_input_chars", draft_si.MAX_DOCUMENT_CHARS) or 0
                    ),
                    "max_entries": int(getattr(self.config.llm, "max_entries", draft_si.MAX_DRAFT_ENTRIES) or 0),
                    # v1.7.0：后台跑 + 轮询取件，前端据此显示预计等待与轮询间隔
                    "async_mode": True,
                    "timeout_seconds": self._draft_timeout_seconds(),
                    "poll_interval_ms": 2000,
                },
            }
        except Exception as exc:  # noqa: BLE001
            self._log("error", "api_lorebook_list 异常：%s: %s", type(exc).__name__, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _draft_timeout_seconds(self) -> int:
        """后台拆解总时限（秒），按配置收敛到 10~300。"""
        raw = int(getattr(self.config.llm, "timeout_seconds", LLM_DRAFT_TIMEOUT_SECONDS) or 0)
        return max(10, min(raw or LLM_DRAFT_TIMEOUT_SECONDS, 300))

    def _prune_draft_jobs(self) -> None:
        """清理过期 job，并把表容量压到 ``LLM_DRAFT_JOB_SLOTS``。

        只动**已结束**的 job：正在跑的绝不淘汰，否则前端取件会拿到「不存在」。
        """
        now = time.monotonic()
        for job_id, job in list(self._draft_jobs.items()):
            if job.get("state") == "running":
                continue
            finished = float(job.get("finished") or job.get("created") or now)
            if now - finished > LLM_DRAFT_JOB_TTL_SECONDS:
                self._draft_jobs.pop(job_id, None)
        finished_ids = [
            jid for jid, job in self._draft_jobs.items() if job.get("state") != "running"
        ]
        # 超容量时淘汰最早结束的
        overflow = len(self._draft_jobs) - LLM_DRAFT_JOB_SLOTS
        if overflow > 0:
            finished_ids.sort(key=lambda jid: float(self._draft_jobs[jid].get("finished") or 0))
            for jid in finished_ids[:overflow]:
                self._draft_jobs.pop(jid, None)

    def _running_draft_job(self) -> Optional[str]:
        """当前是否有正在跑的拆解 job（同时只允许一个，防并发烧 token）。"""
        for job_id, job in self._draft_jobs.items():
            if job.get("state") == "running":
                return job_id
        return None

    def _mark_draft_cancelled(self, job: Dict[str, Any]) -> None:
        """由**发起取消的一方**落状态与计数。

        ⚠ 不能只靠 worker 的 ``except CancelledError``：任务若在协程体
        开始执行前就被 cancel，那个分支永远不会运行 ⇒ 状态卡在 running、
        计数漏计，前端会一直显示「拆解中」。
        """
        if job.get("state") == "running":
            self._llm_draft_stats["cancelled"] += 1
        job["state"] = "cancelled"
        job["payload"] = {"ok": False, "error": "拆解已取消", "reason": "cancelled"}
        job["finished"] = time.monotonic()

    @API("lorebook_draft", description="提交 LLM 拆解任务（后台跑，立即返回 job_id）", version="1")
    async def api_lorebook_draft(self, document: str = "", **kwargs: Any) -> Dict[str, Any]:
        """提交拆解任务：**立刻返回 job_id**，模型在后台跑，不写任何文件。

        ★ v1.7.0 为什么改成异步提交（用户报「161 字都超时」）：
        宿主 WebUI 路由把单次请求超时写死 10s，插件无法调大；但宿主
        **不取消** runner 里的 handler，说明慢模型的结果其实算得出来，
        只是那次 HTTP 响应收不到。于是把调模型搬进后台任务：
        本 API 只做校验 + 建 job（毫秒级），前端用 ``lorebook_draft_status``
        每 2 秒取件。**10s 只约束单次请求，不约束后台任务总时长。**

        这是全插件**唯一**允许调用 ``ctx.llm`` 的链路（Q9 链路切分）：
        5 个 Tool 与 4 个 Command 的代码路径零 LLM，回复行为不变。

        草稿只存前端内存，job 表只存插件内存（重启即丢）；
        保存仍走 ``lorebook_save``，**零新增写盘路径**。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        return await self._submit_llm_job(document, mode="draft")

    @API("lorebook_summarize", description="提交 LLM 摘要任务（允许概括改写，后台跑，立即返回 job_id）", version="1")
    async def api_lorebook_summarize(self, document: str = "", **kwargs: Any) -> Dict[str, Any]:
        """提交摘要任务（v1.8.0）：与拆解**独立**的链路，允许概括改写。

        校验改为「来源段号可溯源 + 2-gram 事实锚点」（draft_si.validate_summaries），
        不做逐字摘录子串校验——摘要天然对不上逐字原文。
        复用同一套后台 job 机制（提交→轮询→取消），同时只允许一个 job
        （拆解与摘要共享槽位，防并发烧 token）。草稿不落盘，保存走 lorebook_save。
        """
        del kwargs
        return await self._submit_llm_job(document, mode="summary")

    async def _submit_llm_job(self, document: str, *, mode: str) -> Dict[str, Any]:
        """拆解/摘要共用的提交逻辑：校验 + 建 job（毫秒级），模型在后台跑。

        ``mode`` ∈ {"draft", "summary"}，决定提示词、校验器与条数自适应策略。
        这是全插件**唯一**允许调用 ``ctx.llm`` 的链路入口（Q9 链路切分）：
        5 个 Tool 与 4 个 Command 的代码路径零 LLM，回复行为不变。
        """
        guard = await self._api_guard()
        if guard is not None:
            return guard
        if not bool(getattr(self.config.llm, "enabled", False)):
            return {"ok": False, "error": "LLM 辅助未开启：请在配置页「LLM 辅助」里打开 enabled"}
        text = str(document or "").strip()
        if not text:
            return {"ok": False, "error": "请粘贴设定文档"}
        limit_chars = int(getattr(self.config.llm, "max_input_chars", draft_si.MAX_DOCUMENT_CHARS) or 0)
        limit_chars = max(200, min(limit_chars, draft_si.MAX_DOCUMENT_CHARS))
        if len(text) > limit_chars:
            return {
                "ok": False,
                "error": f"文档 {len(text)} 字，超过上限 {limit_chars} 字，请分段处理",
                "limit": limit_chars,
            }

        self._prune_draft_jobs()
        running = self._running_draft_job()
        if running is not None:
            return {
                "ok": False,
                "error": "已有一个拆解/摘要任务在跑，请等它完成或先取消",
                "reason": "busy",
                "job_id": running,
            }

        if mode == "summary":
            max_entries = draft_si.suggest_summary_limit(text)
        else:
            configured = int(getattr(self.config.llm, "max_entries", draft_si.MAX_DRAFT_ENTRIES) or 0)
            configured = max(1, min(configured, draft_si.MAX_DRAFT_ENTRIES))
            # ★ 慢模型根因修复：条数按文档长度自适应，短文档不让模型凑数铺满输出
            max_entries = draft_si.suggest_entry_limit(text, configured)
        timeout_seconds = self._draft_timeout_seconds()

        self._draft_seq += 1
        job_id = f"{mode}-{self._draft_seq}"
        job: Dict[str, Any] = {
            "state": "running",
            "created": time.monotonic(),
            "finished": 0.0,
            "payload": None,
            "chars": len(text),
            "max_entries": max_entries,
            "timeout_seconds": timeout_seconds,
            "mode": mode,
            "task": None,
        }
        self._draft_jobs[job_id] = job
        try:
            job["task"] = asyncio.create_task(
                self._draft_worker(job_id, text, max_entries, timeout_seconds)
            )
        except RuntimeError as exc:  # 没有运行中的事件循环（不该发生，防御）
            self._draft_jobs.pop(job_id, None)
            return {"ok": False, "error": f"无法启动后台任务：{exc}"}
        return {
            "ok": True,
            "job_id": job_id,
            "state": "running",
            "mode": mode,
            "chars": len(text),
            "max_entries": max_entries,
            "timeout_seconds": timeout_seconds,
            "poll_interval_ms": 2000,
        }

    async def _draft_worker(
        self, job_id: str, document: str, max_entries: int, timeout_seconds: int
    ) -> None:
        """后台拆解任务：调模型 → 校验 → 把结果写进内存 job 表。

        ⚠ 与 ``api_lorebook_draft`` 同属**唯一** LLM 链路，AST 白名单里两者都在。
        本方法**不返回给宿主**，结果只经 ``lorebook_draft_status`` 取件。
        """
        job = self._draft_jobs.get(job_id)
        if job is None:  # 已被取消/淘汰
            return
        mode = str(job.get("mode") or "draft")
        try:
            payload, usage, attempts = await self._draft_generate(
                document, max_entries, timeout_seconds, mode=mode
            )
            items = draft_si.extract_json_array(payload)
            if mode == "summary":
                result = draft_si.validate_summaries(items, document, max_entries)
                notice = draft_si.describe_summary_rejection(result)
            else:
                result = draft_si.validate_drafts(items, document, max_entries)
                notice = draft_si.describe_rejection(result)
            self._llm_draft_stats["calls"] += attempts
            self._llm_draft_stats["prompt_tokens"] += usage.get("prompt_tokens", 0)
            self._llm_draft_stats["completion_tokens"] += usage.get("completion_tokens", 0)
            self._llm_draft_stats["total_tokens"] += usage.get("total_tokens", 0)
            out = result.to_payload()
            out.update(
                {
                    "ok": True,
                    "mode": mode,
                    "usage": usage,
                    "attempts": attempts,
                    "notice": notice,
                    "max_entries": max_entries,
                }
            )
            if not result.drafts:
                out["error"] = (
                    "没有可用摘要：模型产出的内容都对不上所标段落，请检查文档或换模型"
                    if mode == "summary"
                    else "没有可用草稿：模型产出的内容都对不上原文，请检查文档或换模型"
                )
            job["payload"] = out
            job["state"] = "done"
        except asyncio.CancelledError:
            # ⚠ 这里**不记** cancelled 统计：任务可能在协程体还没开始执行时
            # 就被 cancel（提交后立刻取消），那时本分支根本不会运行。
            # 统计由发起取消的一方记（见 _mark_draft_cancelled），否则会漏计。
            job["payload"] = {"ok": False, "error": "拆解已取消", "reason": "cancelled"}
            job["state"] = "cancelled"
            raise
        except asyncio.TimeoutError:
            self._llm_draft_stats["timeouts"] += 1
            job["payload"] = {
                "ok": False,
                "error": (
                    f"模型 {timeout_seconds} 秒内没返回。"
                    "可在配置页调大「后台拆解时限」，或删减文档、换更快的模型"
                ),
                "reason": "timeout",
            }
            job["state"] = "failed"
        except draft_si.DraftParseError as exc:
            # ⚠ 必须排在通用 except 之前：它是 ValueError 子类，
            # 被通用分支吞掉就丢了 reason，前端无法区分「格式坏」与「模型挂」。
            self._llm_draft_stats["parse_failures"] += 1
            job["payload"] = {
                "ok": False,
                "error": f"模型输出无法解析（已尝试 {LLM_DRAFT_MAX_RETRY + 1} 次）：{exc}",
                "reason": "parse_failed",
            }
            job["state"] = "failed"
        except Exception as exc:  # noqa: BLE001 - 后台任务必须兜住一切，否则静默失败
            self._log("error", "拆解后台任务异常：%s: %s", type(exc).__name__, exc)
            self._llm_draft_stats["errors"] += 1
            job["payload"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            job["state"] = "failed"
        finally:
            job["finished"] = time.monotonic()
            job["task"] = None

    @API("lorebook_draft_status", description="查询/取消后台拆解任务（轮询取件）", version="1")
    async def api_lorebook_draft_status(
        self, job_id: str = "", cancel: bool = False, **kwargs: Any
    ) -> Dict[str, Any]:
        """取件：``running`` 时返回进度，``done`` 时返回草稿，``failed`` 返回可读错误。

        本 API **不调模型**，只做内存查表，因此永远在宿主 10s 硬墙内。
        ``cancel=True`` 真正取消后台任务（我们自己 create_task，有 cancel 能力）。
        """
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        self._prune_draft_jobs()
        wanted = str(job_id or "").strip()
        if not wanted:
            return {"ok": False, "error": "缺少 job_id"}
        job = self._draft_jobs.get(wanted)
        if job is None:
            return {
                "ok": False,
                "error": "任务不存在或已过期（内存任务只保留 5 分钟，插件重启也会丢），请重新拆解",
                "reason": "not_found",
            }
        if cancel:
            task = job.get("task")
            if job.get("state") == "running" and task is not None and not task.done():
                task.cancel()
                self._mark_draft_cancelled(job)
                return {"ok": True, "job_id": wanted, "state": "cancelling"}
            return {"ok": True, "job_id": wanted, "state": str(job.get("state") or "unknown")}

        state = str(job.get("state") or "unknown")
        elapsed = max(0.0, time.monotonic() - float(job.get("created") or 0.0))
        base = {
            "ok": True,
            "job_id": wanted,
            "state": state,
            "mode": str(job.get("mode") or "draft"),
            "elapsed_seconds": round(elapsed, 1),
            "timeout_seconds": int(job.get("timeout_seconds") or 0),
            "chars": int(job.get("chars") or 0),
            "max_entries": int(job.get("max_entries") or 0),
        }
        if state == "running":
            base["poll_interval_ms"] = 2000
            return base
        payload = job.get("payload")
        if isinstance(payload, Mapping):
            base.update(payload)
        # ⚠ 刻意**不**在取件后立刻删除：那一次 HTTP 响应万一丢了，
        # 用户就得重烧一次 token。结果保留到 TTL（5 分钟）自然过期，
        # 允许重复取件；草稿是否落盘完全由用户点保存决定，重复取件无副作用。
        return base

    async def _draft_generate(
        self, document: str, max_entries: int, timeout_seconds: int = LLM_DRAFT_TIMEOUT_SECONDS,
        *, mode: str = "draft",
    ) -> Tuple[str, Dict[str, int], int]:
        """调 LLM 并做宽松抽取；解析失败最多补跑 1 次。返回 (文本, token 用量, 尝试次数)。

        ⚠ 本方法是后台拆解/摘要链路的私有辅助，**不注册为组件**——
        全插件的 ``ctx.llm`` 调用点只有这一处，便于 AST 审计。

        v1.7.0：``timeout_seconds`` 是**后台任务**总预算（默认 90s，可配 10~300），
        不再是宿主 10s 硬墙下的 8.5s 自我了断。max_tokens 按条数自适应。
        v1.8.0：``mode="summary"`` 走摘要提示词与摘要 token 预算（独立链路）。
        v1.8.1：推理模型兼容——response 空但 reasoning 含完整 JSON 数组时兜底
        抽取；补跑叠加思考预算；两者皆空**不重试**直接报可操作错误
        （重试只会重复烧思考 token，见 draft_si 模块头部注释）。
        """
        if mode == "summary":
            prompts = [
                draft_si.build_summary_prompt(document, max_entries),
                draft_si.build_summary_retry_prompt(document, max_entries),
            ]
            max_tokens = draft_si.suggest_summary_max_tokens(max_entries)
        else:
            prompts = [
                draft_si.build_prompt(document, max_entries),
                draft_si.build_retry_prompt(document, max_entries),
            ]
            max_tokens = draft_si.suggest_max_tokens(max_entries)
        model_name = str(getattr(self.config.llm, "model_name", "") or "").strip()
        task_name = str(getattr(self.config.llm, "task_name", "") or "utils").strip() or "utils"
        last_error: Optional[Exception] = None
        usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        # 总时限覆盖「首跑 + 补跑」：补跑不能把预算翻倍。
        # ⚠ 这里只做「正数」兜底，**不**重复抬到 10 秒：10~300 的收敛由
        # 配置层 ``_draft_timeout_seconds`` 与 Field(ge=10, le=300) 负责，
        # 两处都抬会让「配置说 10 秒、实际更久」这种不一致难以排查。
        deadline = time.monotonic() + max(1, int(timeout_seconds or LLM_DRAFT_TIMEOUT_SECONDS))
        for attempt, prompt in enumerate(prompts[: LLM_DRAFT_MAX_RETRY + 1], start=1):
            remaining = deadline - time.monotonic()
            if remaining <= 0.2:
                # 预算耗尽（首跑吃掉了几乎全部时间）：这是超时，不是「模型没返回」。
                # 早先版本在这里 break 后落到通用 RuntimeError，用户看到的文案
                # 会误导他去查模型配置，而真正该做的是删减文档。
                raise asyncio.TimeoutError()
            try:
                raw = await asyncio.wait_for(
                    self.ctx.llm.generate(
                        prompt,
                        model_name=model_name,
                        task_name=task_name,
                        temperature=draft_si.DEFAULT_TEMPERATURE,
                        max_tokens=max_tokens,
                    ),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                raise
            except Exception as exc:  # noqa: BLE001 - 交给上层转可读错误
                raise exc
            usage = draft_si.usage_from_payload(raw)
            for key in usage_total:
                usage_total[key] += usage.get(key, 0)
            if isinstance(raw, Mapping) and raw.get("success") is False:
                last_error = RuntimeError(str(raw.get("error") or "模型调用失败"))
                continue
            text = draft_si.response_text_from_payload(raw)
            if not text.strip():
                # v1.8.1 推理模型场景：宿主对「content 空 + reasoning 非空」
                # 返回 success=True（openai_client 只在三者全空时才抛异常）。
                # 先试 reasoning 兜底（只认完整 JSON 数组，思考举例不会误取）。
                fallback = draft_si.reasoning_fallback_text(raw)
                if fallback:
                    text = fallback
                else:
                    # v1.8.2：区分两种性质，不再一律判死——
                    # ① 思考耗尽预算（completion_tokens >= max_tokens，真机
                    #    实证 680=680）：加预算补跑能救，叠加思考预算再试；
                    # ② 真双空（没烧满也没正文）：加预算无意义，快速失败。
                    # v1.8.1 把①也判死是设计缺口：思考预算永远没机会用上。
                    used = usage.get("completion_tokens", 0)
                    exhausted = used > 0 and used >= max_tokens
                    if exhausted and attempt <= LLM_DRAFT_MAX_RETRY:
                        last_error = draft_si.DraftParseError(
                            draft_si.EMPTY_RESPONSE_HINT
                            + f"（本次输出 {used} token 已烧满预算 {max_tokens}，追加思考预算重试）"
                        )
                        max_tokens += draft_si.thinking_token_budget(max_tokens)
                        continue
                    detail = (
                        f"（已追加预算重试仍耗尽：本次输出 {used} token，预算 {max_tokens}）"
                        if exhausted
                        else (f"（本次输出 {used} token，预算 {max_tokens}）" if used else "")
                    )
                    raise draft_si.DraftParseError(draft_si.EMPTY_RESPONSE_HINT + detail)
            try:
                items = draft_si.extract_json_array(text)
            except draft_si.DraftParseError as exc:
                last_error = exc
                # v1.8.1：补跑叠加思考预算——首跑已证明模型在思考上烧掉了
                # 正文额度，补跑不加量只会重蹈覆辙。首跑预算保持自适应不变。
                max_tokens += draft_si.thinking_token_budget(max_tokens)
                continue
            # v1.8.3：数组拿到了，但一条对象都没有 ⇒ 形态错，不是成功。
            # 真机「已丢弃部分产出：不是对象 4 条」就是这里放过去的：
            # 模型交出 keys 关键词列表（4 个词）当成答案，旧实现判成功，
            # 校验层逐条 not_object，最终 0 草稿 + 一句无从下手的 notice。
            # 现在按解析失败同等对待：补跑一次（提示词已强化形态要求），
            # 补跑仍旧如此则报可操作错误，而不是静默返回空列表。
            # ⚠ 空数组不在此列：提示词明写「宁少勿滥，短文档只出 1~2 条」，
            # 模型返回 [] 是合法的「没什么可拆」，仍走既有的零草稿提示，
            # 不能当形态错去补跑（那会白烧一次 token 并改变既有语义）。
            if items and not draft_si.has_entry_object(items):
                last_error = draft_si.DraftParseError(
                    draft_si.NOT_OBJECT_ARRAY_HINT + f"（本次拿到 {len(items)} 个非对象元素）"
                )
                max_tokens += draft_si.thinking_token_budget(max_tokens)
                continue
            return text, usage_total, attempt
        if isinstance(last_error, draft_si.DraftParseError):
            raise last_error
        raise last_error or RuntimeError("模型没有返回可用内容")

    @API("lorebook_save", description="新建或更新世界书条目", version="1")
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
                    return {"ok": False, "error": "世界书不可用"}
                existing = book.find(entry_id) if entry_id else None
                if entry_id and existing is None:
                    return {"ok": False, "error": f"条目不存在：{entry_id}"}
                if existing is None and len(book.entries) >= lorebook_si.MAX_ENTRIES:
                    return {"ok": False, "error": f"条目数已达上限 {lorebook_si.MAX_ENTRIES}"}
                # source 一律记 webui：表示「这条已被人在 WebUI 动过」。
                # 身份条目也是如此——否则 _sync_profile_entry 会在下次配置热重载时
                # 把用户的手改内容冲掉（source 仍是 profile 就会被覆盖）。
                parsed = lorebook_si.make_entry(raw, entry_id=entry_id, source="webui")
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

    @API("lorebook_delete", description="删除世界书条目", version="1")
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

    @API("lorebook_toggle", description="启用/停用世界书条目", version="1")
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

    @API("lorebook_batch_toggle", description="批量启用/停用世界书条目（原子写盘）", version="1")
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
                return {"ok": False, "error": "世界书不可用"}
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

    @API("lorebook_preview", description="试跑世界书检索（不写盘）", version="1")
    async def api_lorebook_preview(self, query: str = "", limit: int = 5, **kwargs: Any) -> Dict[str, Any]:
        """给管理员看「这句话会命中哪些条目、被预算挤掉哪些」。"""
        del kwargs
        guard = await self._api_guard()
        if guard is not None:
            return guard
        try:
            normalized = min(max(1, int(limit or 5)), MAX_SEARCH_LIMIT)
        except (TypeError, ValueError):
            normalized = 5
        hits = lorebook_si.match_entries(self._entries(), str(query or ""), window=normalized)
        hits = hits[: max(normalized, sum(1 for hit in hits if hit.entry.constant))]
        kept, dropped = lorebook_si.apply_budget(hits, int(self.config.search.token_budget or 0))
        return {
            "ok": True,
            "text": lorebook_si.render_hits(kept, dropped=dropped),
            "hits": [
                {"id": hit.entry.id, "title": hit.entry.title, "reason": hit.reason,
                 "tokens": hit.entry.token_estimate}
                for hit in kept
            ],
            "dropped": [
                {"id": hit.entry.id, "title": hit.entry.title, "tokens": hit.entry.token_estimate}
                for hit in dropped
            ],
            "used_tokens": sum(hit.entry.token_estimate for hit in kept),
            "token_budget": int(self.config.search.token_budget or 0),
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

    @API("diagnostics", description="世界书 / 图库 / 宿主人设漂移诊断", version="1")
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
            "groups": self._book.groups() if self._book else [],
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
            "llm_assist": {
                "enabled": bool(getattr(self.config.llm, "enabled", False)),
                "model_name": str(getattr(self.config.llm, "model_name", "") or ""),
                "task_name": str(getattr(self.config.llm, "task_name", "") or "utils"),
                "max_input_chars": int(getattr(self.config.llm, "max_input_chars", 0) or 0),
                "max_entries": int(getattr(self.config.llm, "max_entries", 0) or 0),
                "timeout_seconds": self._draft_timeout_seconds(),
                "async_mode": True,
                "jobs_in_memory": len(self._draft_jobs),
                "job_running": self._running_draft_job() or "",
                "scope": "management_only",
                "scope_note": (
                    "只有管理 WebUI 的拆解链路会调模型（后台任务 + 轮询取件）；"
                    "Tool/Command 回复链路零 LLM"
                ),
                "stats": dict(self._llm_draft_stats),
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
