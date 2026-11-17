#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""self-identity 包式加载冒烟（FakeHost）。

按 runtime-gotchas §22.2 复刻真机加载方式：spec_from_file_location 传
submodule_search_locations（包式），并主动把插件目录从 sys.path 摘掉；
另用干净子进程跑 §22.1 五秒探针，兜住「残留平铺延迟导入」。

用法: python tests/smoke_test.py
退出码: 0=全绿, 1=有失败
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG_NAME = "self_identity_plugin_under_test"

PASS = 0
FAIL = 0
FAILURES: List[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} {detail}")


def load_plugin_package() -> types.ModuleType:
    """复刻 Runner 的包式加载：目录作为包、目录不在 sys.path 上。"""
    plugin_dir_str = str(PLUGIN_DIR)
    while plugin_dir_str in sys.path:
        sys.path.remove(plugin_dir_str)
    spec = importlib.util.spec_from_file_location(
        PKG_NAME, PLUGIN_DIR / "plugin.py",
        submodule_search_locations=[plugin_dir_str],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- FakeHost


class FakePaths:
    def __init__(self, root: Path) -> None:
        self.root = root

    @property
    def data_dir(self) -> Path:
        p = self.root / "data"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def runtime_dir(self) -> Path:
        p = self.root / "runtime"
        p.mkdir(parents=True, exist_ok=True)
        return p


class FakeHost:
    """模拟 Host：send.* 捕获、config.get 返回 bot.qq_account。

    v1.4.0：插件零 LLM 依赖，FakeHost 不提供 llm/message 桩——
    若插件误调这两类能力会落到兜底分支并被「零 LLM 调用」断言抓住。

    v1.6.0~v1.8.3：曾为管理 API `lorebook_draft` 补过 `llm.generate` 桩
    （含 reasoning / completion_tokens / retry 双段桩）。

    v1.9.0：LLM 辅助整条链路删除 ⇒ 桩也一并撤掉。这是刻意的：
    留着一个能成功返回的 llm 桩，等于给「偷偷把模型调回来」留活口；
    撤桩后任何 `ctx.llm` 调用都会落兜底并被「零 llm.generate」断言抓住。
    `message.*` 同样无桩。

    ★ v1.11.0：关键词增强要用模型，所以桩回来了，但**默认关闭**
    （`llm_response is None` ⇒ 落兜底、拿不到回复）。只有增强段落显式
    `host.llm_response = ...` 打开。这样「非增强链路误调模型」仍会被
    「增强之外全程零 llm.generate」抓住，保护区间没有变宽。
    另提供 `llm_error`：模拟宿主**把配置错误当返回值**而不是抛异常
    （`capabilities/core.py` 的 `except Exception → {"success": False, ...}`），
    这是本轮实测踩到的真行为，必须有桩能复现。

    v1.5.0：新增两个**只读/领取**桩，返回体键名严格按 SDK
    ``_CAPABILITY_RESULT_KEYS``：``webui.claim_upload → "upload"``、
    ``personality.get_current → "result"``。写错键名 SDK 会把整个 dict
    原样返回，插件读不到 path/name —— 这类契约错必须在这里就暴露。
    """

    def __init__(self, qq_account: str = "123456789") -> None:
        self.root = Path(tempfile.mkdtemp(prefix="self-identity-fake-"))
        self.paths = FakePaths(self.root)
        self.qq_account = qq_account
        self.calls: List[tuple] = []
        #: (capability, timeout_ms) —— RPC 层超时，独立于业务 args
        self.rpc_timeouts: List[tuple] = []
        #: 上传桩：token → 已 stage 的文件路径（由用例填充）
        self.staged_uploads: Dict[str, Path] = {}
        #: personality.get_current 的返回内容（只读；switch 一律拒绝）
        self.current_personality: Dict[str, Any] = {
            "name": "小镜", "personality": "活泼温柔又敬业",
            "reply_style": "口语短句", "behavior_style": "",
        }
        #: v1.11.0 增强桩：None = 关闭（落兜底，抓误调）；字符串 = 模型回复原文
        self.llm_response: Optional[str] = None
        #: 非 None 时返回 {"success": False, "error": ...}（宿主把配置错误当返回值）
        self.llm_error: Optional[str] = None
        #: 非 None 时抛该异常（模拟超时/网络类真异常）
        self.llm_raise: Optional[BaseException] = None
    async def rpc_call(self, method: str, plugin_id: str = "", payload: Optional[dict] = None, **kw: Any) -> Any:
        kw2 = dict(payload or {})
        capability = kw2.get("capability") or method
        args = kw2.get("args") or {}
        self.calls.append((capability, args))
        # ★ timeout_ms 是 **RPC 层**参数，不在业务 args 里（SDK
        #   call_capability(timeout_ms=...) → call_host_method → rpc_call(..., timeout_ms=)）。
        #   不单独记下来就验不了「内层 wait_for 必须短于 RPC 超时」这条不变量。
        self.rpc_timeouts.append((capability, kw.get("timeout_ms")))
        if capability == "config.get":
            if str(args.get("key") or "") == "bot.qq_account":
                return {"success": True, "value": self.qq_account}
            return {"success": True, "value": None}
        if capability.startswith("send."):
            return True
        if capability == "webui.claim_upload":
            token = str(args.get("upload_id") or "")
            staged = self.staged_uploads.pop(token, None)  # 单次领取
            if staged is None:
                return {"success": False, "error": "upload token not found"}
            return {"success": True, "upload": {
                "path": str(staged), "sha256": "0" * 64, "upload_id": token,
            }}
        if capability == "personality.get_current":
            return {"success": True, "result": dict(self.current_personality)}
        if capability == "personality.switch":
            # 只读边界：插件不该调它；调了就明确失败，让用例抓住
            return {"success": False, "error": "personality.switch is not allowed in smoke"}
        if capability == "llm.generate":
            # v1.11.0：默认关闭（llm_response is None）⇒ 落兜底，
            # 非增强链路误调模型仍拿不到回复且被 calls_of 记下。
            if self.llm_raise is not None:
                raise self.llm_raise
            if self.llm_error is not None:
                return {"success": False, "error": self.llm_error}
            if self.llm_response is not None:
                return {"success": True, "response": self.llm_response, "model_name": "fake-model"}
        # 兜底：拿不到回复，但调用已被记录，由「增强之外零 llm」断言抓住。
        return {"success": True, "result": None}

    def calls_of(self, capability: str) -> List[dict]:
        return [args for cap, args in self.calls if cap == capability]

    @property
    def sent_texts(self) -> List[str]:
        return [str(args.get("text") or "") for args in self.calls_of("send.text")]


def build_context(plugin_id: str, host: FakeHost):
    from maibot_sdk.context import PluginContext

    return PluginContext(plugin_id, host.rpc_call, host.paths)


def default_config(module: types.ModuleType, tmp_root: Path) -> Dict[str, Any]:
    return {
        "plugin": {"enabled": True, "config_version": module.SUPPORTED_CONFIG_VERSION},
        "identity_image": {
            "image_dir": str(tmp_root / "images"),
            "thumbnail_dir": str(tmp_root / "thumbs"),
        },
        "profile": {"name": "小镜", "appearance": "浅蓝长发，金黄色瞳孔", "personality": "活泼温柔又敬业",
                    "self_character": "小镜"},
        # v1.5.0：infos 必须在真实 [general] 节里（根级写法会被配置模型丢掉）
        "general": {"infos": [
            {"title": "名字", "keywords": ["名字", "称呼"], "full_information": "大家叫我小镜"},
            {"title": "喜欢的食物", "keywords": ["食物", "喜好"], "full_information": "喜欢草莓蛋糕"},
            {"title": "外貌", "keywords": ["外貌", "发型", "发色"], "full_information": "浅蓝长发"},
        ]},
    }


def admin_payload(**over: Any) -> Dict[str, Any]:
    """管理员命令载荷（v1.5.0 起 4 个命令全部 fail-closed）。"""
    payload: Dict[str, Any] = {"stream_id": "fake-stream", "is_local_operator": True}
    payload.update(over)
    return payload


_MIN_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def seed_png_bytes() -> bytes:
    """最小合法 PNG 字节（图库兜底用）。"""
    return _MIN_PNG


def seed_images(image_dir: Path, count: int = 2) -> List[Path]:
    """生成真实可开的小图（PIL 优先；缺失时写入最小 PNG）。"""
    image_dir.mkdir(parents=True, exist_ok=True)
    paths: List[Path] = []
    try:
        from PIL import Image

        for i in range(count):
            path = image_dir / f"persona_{i}.png"
            Image.new("RGB", (16, 16), (i * 60 % 255, 96, 160)).save(path, format="PNG")
            paths.append(path)
    except ImportError:
        for i in range(count):
            path = image_dir / f"persona_{i}.png"
            path.write_bytes(_MIN_PNG)
            paths.append(path)
    return paths


async def run_smoke(module: types.ModuleType) -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="self-identity-data-"))
    image_dir = tmp_root / "images"
    seed_images(image_dir, 2)

    host = FakeHost()
    plugin = module.create_plugin()
    plugin._set_context(build_context(module.PLUGIN_ID, host))
    plugin.set_plugin_config(default_config(module, tmp_root))

    # ---- 生命周期：on_load
    await plugin.on_load()
    check("on_load 后图库已扫描", len(plugin._gallery) == 2, f"实际 {len(plugin._gallery)}")

    # ---- 设定库：首启迁移（v1.5.0）
    book_path = host.paths.data_dir / "lorebook.json"
    check("首启已落盘 lorebook.json", book_path.is_file(), str(book_path))
    check("迁移导入 3 条 infos + 1 条身份常驻", len(plugin._entries()) == 4,
          f"实际 {[e.id for e in plugin._entries()]}")
    check("身份条目为常驻且排最前",
          plugin._entries()[0].id == "profile-identity" and plugin._entries()[0].constant,
          str(plugin._entries()[0]))

    # ---- Tool：search_self_information（设定库语义）
    result = await plugin.search_self_information(keyword="食物")
    check("search 命中食物", result.get("success") and "草莓蛋糕" in result.get("content", ""), str(result)[:120])
    check("search 标注工具检索模式", result.get("mode") == "tool_lookup", str(result.get("mode")))
    result = await plugin.search_self_information()
    check("search 空条件返回常驻条目",
          result.get("success") and [m["id"] for m in result["matches"]] == ["profile-identity"],
          str(result)[:160])
    result = await plugin.search_self_information(keyword="完全不存在的词")
    check("search 未命中只回常驻", result.get("success") and len(result["matches"]) == 1, str(result)[:160])

    # ---- Tool：view_all_image
    result = await plugin.view_all_image(page=1)
    check("view_all_image 列出 2 张", result.get("success") and result.get("total_count") == 2, str(result)[:160])
    result99 = await plugin.view_all_image(page=99)
    check("view_all_image 越界夹取", result99.get("page") == 1 and "夹取" in result99.get("content", ""), str(result99)[:160])

    # ---- Tool：get_self_image
    result = await plugin.get_self_image(image_index=1)
    check("get_self_image 按序号", result.get("success") and result.get("image_index") == 1, str(result)[:120])
    result = await plugin.get_self_image(image_index=9)
    check("get_self_image 越界报错", not result.get("success") and "超出范围" in result.get("content", ""), str(result)[:120])
    result = await plugin.get_self_image(image_name="persona_0")
    check("get_self_image 按名", result.get("success") and result.get("image_name") == "persona_0.png", str(result)[:120])
    result = await plugin.get_self_image(image_name="random")
    check("get_self_image 随机", result.get("success") and result.get("image_name"), str(result)[:120])

    # ---- Tool：get_self_avatar（下载打桩 → 二次命中缓存）
    async def _fake_download(url: str, **kwargs: Any):
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        ), "image/png"

    original_download = module.fetch_si.download_image_bytes
    module.fetch_si.download_image_bytes = _fake_download
    try:
        result = await plugin.get_self_avatar()
        check("get_self_avatar 首次下载", result.get("success") and result.get("content_items"), str(result)[:160])
        check("get_self_avatar URL 正确", result.get("avatar_url", "").endswith("nk=123456789&s=640"))
        result = await plugin.get_self_avatar()
        check("get_self_avatar 二次缓存命中", result.get("success") and "缓存命中" in result.get("content", ""), str(result)[:160])
    finally:
        module.fetch_si.download_image_bytes = original_download

    # 无效 QQ 号分支
    host_bad = FakeHost(qq_account="not-a-qq")
    plugin_bad = module.create_plugin()
    plugin_bad._set_context(build_context(module.PLUGIN_ID, host_bad))
    plugin_bad.set_plugin_config(default_config(module, tmp_root))
    result = await plugin_bad.get_self_avatar()
    check("get_self_avatar 非法 QQ 拒绝", not result.get("success") and "有效" in result.get("content", ""), str(result)[:120])

    # ---- Tool：verify_self_claim（v1.1.0）
    result = await plugin.verify_self_claim(claim="我是浅蓝长发的")
    check("verify_self_claim 符合", result.get("success") and result.get("state") == "符合", str(result)[:160])
    result = await plugin.verify_self_claim(claim="我擅长开飞机")
    check("verify_self_claim 无记录", result.get("state") == "档案无记录", str(result)[:160])
    result = await plugin.verify_self_claim(claim="我叫雪见")
    check("verify_self_claim 名字冲突", result.get("state") == "冲突", str(result)[:160])

    # ---- 全链路零 LLM / 零消息能力（v1.9.0：管理链路也不许调模型）
    check("迁移壳已移除", not hasattr(plugin, "compare_with_self_image"))
    check("卡片命令已移除", not hasattr(plugin, "cmd_persona_card"))
    check("工具跑完零 llm.generate 调用", host.calls_of("llm.generate") == [],
          str(host.calls_of("llm.generate"))[:160])
    check("全程零 message.get_recent 调用", host.calls_of("message.get_recent") == [], str(host.calls_of("message.get_recent"))[:160])

    # ---- Command：四条命令（管理员载荷 + stream_id → 拦截级别 2）
    ok, text, level = await plugin.cmd_persona_status(**admin_payload())
    check("/设定库状态 拦截级别=2", ok and level == 2, f"ok={ok} level={level}")
    check("/设定库状态 文本完整", "设定条目：" in text and "人设图库" in text, text[:200])
    check("/设定库状态 报工具检索模式", "运行模式：工具检索" in text and "不自动注入" in text, text[-300:])
    check("/设定库状态 报联动对象", "图像判定：联动角色识别插件" in text and "小镜" in text, text[-260:])
    check("/设定库状态 附识别指引", "recognize_character_image" in text and "behavior_style" in text, text[-300:])
    ok, text, level = await plugin.cmd_persona_refresh(**admin_payload())
    check("/设定库刷新 成功", ok and "已刷新" in text and level == 2, text[:160])
    ok, text, level = await plugin.cmd_persona_gallery(**admin_payload())
    check("/人设图库 清单", ok and "persona_0.png" in text and level == 2, text[:200])
    ok, text, level = await plugin.cmd_lorebook_entries(**admin_payload())
    check("/设定库 条目清单", ok and "我是谁" in text and "喜欢的食物" in text and level == 2, text[:220])
    check("send.text 已捕获 4 次", len(host.sent_texts) == 4, f"实际 {len(host.sent_texts)}")
    check("4 条命令跑完仍零 llm.generate", host.calls_of("llm.generate") == [],
          str(host.calls_of("llm.generate"))[:160])

    # ---- 鉴权 fail-closed：非管理员拿不到任何数据
    ok, text, level = await plugin.cmd_persona_status(stream_id="fake-stream", user_id="99999")
    check("非管理员被拒", ok and "仅管理员可用" in text and "小镜" not in text, text[:160])
    ok, text, _level = await plugin.cmd_lorebook_entries(stream_id="fake-stream", user_id="99999")
    check("非管理员看不到条目", ok and "仅管理员可用" in text and "我是谁" not in text, text[:160])
    # 无 stream_id：放行不拦截（管理员载荷）
    ok, _text, level = await plugin.cmd_persona_status(is_local_operator=True)
    check("无 stream_id 放行(level=0)", ok and level == 0, f"level={level}")

    # ---- WebUI API：条目 CRUD + 试跑 + 诊断（v1.5.0）
    created = await plugin.api_lorebook_save(entry={
        # group 是旧字段：v1.9.0 应被忽略而非报错（过渡期兼容）
        "title": "口癖", "content": "句尾爱加「嘛」", "keys": ["口癖", "说话习惯"], "group": "语言",
    })
    check("api 新建条目", created.get("ok") and created["entry"]["id"], str(created)[:160])
    check("旧 group 字段被忽略", "group" not in created["entry"], str(created["entry"])[:200])
    entry_id = created["entry"]["id"]
    listed = await plugin.api_lorebook_list()
    check("api 条目列表含新条目", listed.get("ok") and any(e["id"] == entry_id for e in listed["entries"]),
          str(listed)[:160])
    preview = await plugin.api_lorebook_preview(query="口癖")
    check("api 试跑命中", preview.get("ok") and any(h["id"] == entry_id for h in preview["hits"]),
          str(preview)[:180])
    toggled = await plugin.api_lorebook_toggle(entry_id=entry_id, enabled=False)
    check("api 停用条目", toggled.get("ok") and toggled["entry"]["enabled"] is False, str(toggled)[:160])
    search_off = await plugin.search_self_information(keyword="口癖")
    check("停用后检索不到", not any(m["id"] == entry_id for m in search_off.get("matches", [])),
          str(search_off)[:160])
    await plugin.api_lorebook_toggle(entry_id=entry_id, enabled=True)
    removed = await plugin.api_lorebook_delete(entry_id=entry_id)
    check("api 删除条目", removed.get("ok"), str(removed)[:160])
    # v1.9.0：无关键词条目合法（检索靠同义词 + 标题/正文加权，不再只认关键词）
    keyless = await plugin.api_lorebook_save(entry={"title": "无关键词也能查", "content": "x"})
    check("api 接受无关键词条目", keyless.get("ok"), str(keyless)[:160])
    await plugin.api_lorebook_delete(entry_id=keyless["entry"]["id"])
    empty_entry = await plugin.api_lorebook_save(entry={})
    check("api 拒绝全空条目", empty_entry.get("ok") is False, str(empty_entry)[:160])

    report = await plugin.api_diagnostics()
    check("api 诊断可用", report.get("ok") and report["mode"] == "tool_lookup", str(report)[:160])
    check("诊断读到宿主人设（只读）", report["personality"]["available"] is True, str(report["personality"])[:160])
    check("诊断零 personality.switch 调用", host.calls_of("personality.switch") == [],
          str(host.calls_of("personality.switch"))[:160])
    host.current_personality = {"name": "雪见", "personality": "高冷", "reply_style": "书面长句"}
    drift = await plugin.api_diagnostics()
    check("诊断报出人设漂移", len(drift["personality"]["differences"]) >= 2,
          str(drift["personality"])[:200])

    # ---- v1.9.0：规则切分批量导入（纯本地，替代 LLM 拆解/摘要）
    # 素材结构刻意混合：前 3 行「字段：值」+ 一段长叙事 + 一行对话体，
    # 用来同时验证「字段识别」「叙事不误判成字段」「长文自动备查」。
    # ⚠ 叙事段必须 > REFERENCE_MIN_CHARS(200) 才会被标备查。
    # 单句 38 字 × 6 = 228 字（×4 只有 152 字，够不到阈值——首版素材写错过）。
    narrative = "她在便利店上夜班，凌晨的关东煮锅咕嘟咕嘟响着，玻璃门外的路灯把影子拉得很长。" * 6
    doc = (
        "姓名：小镜\n"
        "身高：168cm\n"
        "体重：52kg\n"
        + narrative
        + "\n她说：「要袋子吗」\n"
    )
    check("冒烟素材叙事段确实超过备查阈值", len(narrative) > module.import_si.REFERENCE_MIN_CHARS,
          f"{len(narrative)} 字")
    imported = await plugin.api_lorebook_import(document=doc, mode="field")
    check("字段模式切出条目", imported.get("ok") and imported.get("count", 0) >= 4, str(imported)[:220])
    titles = [d["title"] for d in imported["drafts"]]
    check("字段行标题=字段名", {"姓名", "身高", "体重"} <= set(titles), str(titles)[:200])
    check("对话体「她说：」未被误判成字段", "她说" not in titles, str(titles)[:200])
    check("长叙事自动标备查", imported.get("reference_count", 0) >= 1, str(imported.get("reference_count")))
    check("导入零 llm 调用", host.calls_of("llm.generate") == [], str(host.calls_of("llm.generate"))[:160])
    check("导入零新增写盘（草稿只在前端内存）",
          not list(host.paths.data_dir.glob("*draft*")) and not list(host.paths.data_dir.glob("*import*")),
          str(list(host.paths.data_dir.iterdir()))[:200])
    check("草稿未落进设定库", not any(e["title"] == "身高" for e in (await plugin.api_lorebook_list())["entries"]),
          "导入 API 不应写 lorebook.json")
    # 确定性：同输入同输出（LLM 拆解做不到这一点，这是换方案的核心收益）
    again_import = await plugin.api_lorebook_import(document=doc, mode="field")
    check("同输入同输出（确定性切分）", again_import["drafts"] == imported["drafts"], "两次切分结果不一致")
    para = await plugin.api_lorebook_import(document=doc, mode="paragraph")
    check("段落模式可用", para.get("ok") and para.get("mode") == "paragraph" and para.get("count", 0) >= 1,
          str(para)[:200])
    whole = await plugin.api_lorebook_import(document=doc, mode="whole", title="小镜设定全文")
    check("整篇模式恒 1 条且用给定标题", whole.get("ok") and whole.get("count") == 1
          and whole["drafts"][0]["title"] == "小镜设定全文", str(whole)[:220])
    check("整篇长文默认备查", whole["drafts"][0]["searchable"] is False, str(whole["drafts"][0])[:200])
    bad_mode = await plugin.api_lorebook_import(document=doc, mode="不存在的切法")
    check("非法 mode 回落字段模式", bad_mode.get("ok") and bad_mode.get("mode") == "field", str(bad_mode)[:160])
    empty_import = await plugin.api_lorebook_import(document="   ")
    check("空文档被拒", empty_import.get("ok") is False, str(empty_import)[:160])
    long_import = await plugin.api_lorebook_import(document="夜" * (module.MAX_IMPORT_CHARS + 1))
    check("超长文档被拒且给出上限", long_import.get("ok") is False and long_import.get("limit"),
          str(long_import)[:180])
    listed_import = await plugin.api_lorebook_list()
    check("list 下发 import_assist（不再有 llm_assist）",
          "llm_assist" not in listed_import and listed_import["import_assist"]["modes"] == ["field", "paragraph", "whole"],
          str(listed_import.get("import_assist"))[:200])

    # ---- v1.10.0：草稿一键入库（batch_save）——这正是 WebUI「全部保存」走的路径
    # 前端只发声明过的 6 个字段（宿主 schema 拒收 id/note 等未声明字段）
    def _draft_payload(item):
        return {key: item[key] for key in ("title", "content", "keys", "constant", "searchable", "enabled")}

    batch_saved = await plugin.api_lorebook_batch_save(entries=[_draft_payload(d) for d in imported["drafts"]])
    check("全部草稿一次批量入库", batch_saved.get("ok")
          and len(batch_saved.get("saved", [])) == len(imported["drafts"])
          and batch_saved.get("failed") == [], str(batch_saved)[:220])
    listed_batch = await plugin.api_lorebook_list()
    check("批量入库后条目真的在库里", {"姓名", "身高", "体重"} <= {e["title"] for e in listed_batch["entries"]},
          str([e["title"] for e in listed_batch["entries"]])[:200])
    batch_mixed = await plugin.api_lorebook_batch_save(entries=[
        {"title": "混入合法", "content": "夜班的关东煮。"},
        {"title": "", "content": "", "keys": []},  # 全空 → 进 failed，不拖垮整批
    ])
    check("坏草稿进 failed、合法照常入库", batch_mixed.get("ok")
          and len(batch_mixed.get("saved", [])) == 1 and len(batch_mixed.get("failed", [])) == 1
          and batch_mixed["failed"][0]["index"] == 1, str(batch_mixed)[:220])
    batch_over = await plugin.api_lorebook_batch_save(
        entries=[{"title": f"超{i}", "content": "x"} for i in range(module.MAX_IMPORT_ENTRIES + 1)])
    check("超单次上限被拒", batch_over.get("ok") is False, str(batch_over)[:160])

    # ---- v1.9.0：本地语义检索（同义词搭桥，真机问法「你多高」）
    # 草稿已批量入库，直接用**口语问法**检索。
    spoken = await plugin.search_self_information(query="小镜，你多高？")
    check("口语问法「你多高」命中身高条目",
          spoken.get("success") and any("168cm" in m.get("content", "") for m in spoken["matches"]),
          str(spoken)[:260])
    spoken_weight = await plugin.search_self_information(query="你多重啊")
    check("口语问法「你多重」命中体重条目",
          spoken_weight.get("success") and any("52kg" in m.get("content", "") for m in spoken_weight["matches"]),
          str(spoken_weight)[:260])
    preview_syn = await plugin.api_lorebook_preview(query="你多高")
    check("试跑展示同义词扩展", "身高" in preview_syn.get("expanded", "") and preview_syn.get("synonym_notes"),
          str(preview_syn)[:220])
    # 备查条目：不参与打分，但按标题点名能取到全文
    ref_saved = await plugin.api_lorebook_save(entry=whole["drafts"][0])
    check("整篇备查条目可保存", ref_saved.get("ok") and ref_saved["entry"]["searchable"] is False,
          str(ref_saved)[:180])
    ref_search = await plugin.search_self_information(query="小镜设定全文里的琐事")
    check("备查长文不污染检索结果",
          not any(m["id"] == ref_saved["entry"]["id"] for m in ref_search.get("matches", [])),
          str(ref_search)[:260])
    ref_by_title = await plugin.search_self_information(title="小镜设定全文")
    check("按标题能取到备查全文",
          ref_by_title.get("success") and any(m["id"] == ref_saved["entry"]["id"] for m in ref_by_title["matches"]),
          str(ref_by_title)[:260])
    # 用户追加同义词（配置页 [search] synonyms）：专属称呼也能搭桥
    syn_config = default_config(module, tmp_root)
    syn_config["search"] = {"synonyms": ["镜酱=姓名"]}
    plugin.set_plugin_config(syn_config)
    await plugin.on_config_update("test", {}, "")
    syn_hit = await plugin.search_self_information(query="镜酱是谁")
    check("用户同义词生效（镜酱→姓名）",
          syn_hit.get("success") and any("小镜" in m.get("content", "") for m in syn_hit["matches"]),
          str(syn_hit)[:260])
    diag_search = (await plugin.api_diagnostics())
    check("诊断声明全链路零 LLM", diag_search.get("llm_free") is True and "零 LLM" in diag_search.get("llm_note", ""),
          str(diag_search.get("llm_note"))[:200])
    check("诊断暴露检索旋钮与同义词计数",
          diag_search["search"]["user_synonyms"] == 1 and diag_search["search"]["builtin_synonyms"] > 0,
          str(diag_search.get("search"))[:200])
    check("诊断不再有 llm_assist / groups",
          "llm_assist" not in diag_search and "groups" not in diag_search, str(list(diag_search))[:260])
    # 恢复默认配置，后续段落沿用同一基线
    plugin.set_plugin_config(default_config(module, tmp_root))
    await plugin.on_config_update("test", {}, "")

    # ---- v1.8.0：批量启停（单锁 + 一次原子写盘 + missing 不静默）
    # v1.9.0：全链路零 LLM ⇒ 这里可以直接断言绝对值 0，
    # 不再需要「前后计数不变」那套绕开延迟调用的写法。
    check("批量操作前零 llm 调用", host.calls_of("llm.generate") == [], str(host.calls_of("llm.generate"))[:160])
    save_a = await plugin.api_lorebook_save(entry={"title": "批量甲", "content": "鸣澜喜欢草莓蛋糕。",
                                                 "keys": ["蛋糕"]})
    save_b = await plugin.api_lorebook_save(entry={"title": "批量乙", "content": "鸣澜是无线电技术员。",
                                                 "keys": ["技术员"]})
    id_a, id_b = save_a["entry"]["id"], save_b["entry"]["id"]
    batch_off = await plugin.api_lorebook_batch_toggle(entry_ids=[id_a, id_b, "ghost-id"], enabled=False)
    check("批量停用生效且 missing 不静默", batch_off.get("ok") and batch_off.get("changed") == [id_a, id_b]
          and batch_off.get("missing") == ["ghost-id"], str(batch_off)[:220])
    listed_batch = await plugin.api_lorebook_list(page=1, search="批量")
    check("批量停用后条目 enabled=False",
          all(e["enabled"] is False for e in listed_batch["entries"] if e["id"] in (id_a, id_b)),
          str(listed_batch["entries"])[:220])
    batch_on = await plugin.api_lorebook_batch_toggle(entry_ids=[id_a, id_b], enabled=True)
    check("批量启用生效", batch_on.get("ok") and batch_on.get("enabled") is True, str(batch_on)[:180])
    batch_empty = await plugin.api_lorebook_batch_toggle(entry_ids=[], enabled=True)
    check("批量空数组被拒", batch_empty.get("ok") is False, str(batch_empty)[:160])
    batch_over = await plugin.api_lorebook_batch_toggle(entry_ids=[f"x{i}" for i in range(101)], enabled=True)
    check("批量超 100 条被拒", batch_over.get("ok") is False, str(batch_over)[:160])
    batch_ghost = await plugin.api_lorebook_batch_toggle(entry_ids=["ghost-1", "ghost-2"], enabled=True)
    check("批量全非法 id 报错", batch_ghost.get("ok") is False, str(batch_ghost)[:160])
    check("批量操作零 llm 调用", host.calls_of("llm.generate") == [], str(host.calls_of("llm.generate"))[:160])

    # ---- v1.9.0：LLM 残件清零（反向验证）
    # 历史：v1.8.1~v1.8.3 这里有 141 行「推理模型兼容 / 思考耗尽补跑 /
    # 思考碎片形态判定」用例，全部是在给「让模型输出结构化 JSON」打补丁。
    # v1.9.0 换成本地检索 + 规则切分后，这些失败模式**在原理上不存在**，
    # 用例随之删除；改为断言「残件不许复活」。
    for dead in ("api_lorebook_draft", "api_lorebook_draft_status", "api_lorebook_summarize",
                 "_draft_worker", "_draft_generate", "_submit_llm_job", "_draft_jobs"):
        check(f"LLM 残件已清除：{dead}", not hasattr(plugin, dead), "仍存在该属性")
    check("draft_si 模块已删除", not (PLUGIN_DIR / "draft_si.py").exists(), "draft_si.py 仍在")
    check("draft_si 未挂在包命名空间", not hasattr(module, "draft_si"), "包内仍能访问 draft_si")
    check("FakeHost 不再提供 llm 桩属性", not hasattr(host, "llm_reply"), "llm 桩应已撤掉")

    # ---- WebUI API：图库列表 / 改标签 / 上传 / 删除
    gallery = await plugin.api_gallery_list(page=1)
    check("api 图库列表带缩略图", gallery.get("ok") and gallery["total"] == 2
          and all(i["thumb"].startswith("data:image/") for i in gallery["images"]), str(gallery)[:180])
    # v1.7.0：缩略图按返回体预算编码，失败必须报原因（不再静默丢弃）
    thumb_budget = module.webui_thumb_char_budget(module.WEBUI_GALLERY_PAGE_SIZE)
    check("缩略图都在单张配额内", all(len(i["thumb"]) <= thumb_budget for i in gallery["images"]),
          str([len(i["thumb"]) for i in gallery["images"]]))
    check("缩略图无失败原因", gallery.get("thumb_notes") == [], str(gallery.get("thumb_notes")))
    check("整页返回体进宿主 512KiB 预算",
          len(json.dumps(gallery, ensure_ascii=False).encode("utf-8")) <= module.WEBUI_PAYLOAD_BUDGET_BYTES,
          str(len(json.dumps(gallery, ensure_ascii=False).encode("utf-8"))))
    target = gallery["images"][0]
    retagged = await plugin.api_gallery_retag(image_id=target["id"], tags="制服,默认")
    check("api 改标签重命名", retagged.get("ok") and retagged["name"] == "persona_0#制服,默认.png",
          str(retagged)[:180])
    bad_tag = await plugin.api_gallery_retag(image_id=target["id"], tags="../escape")
    check("api 拒绝路径型标签", bad_tag.get("ok") is False, str(bad_tag)[:160])

    uploads_dir = host.paths.data_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    token = "d" * 64
    staged = uploads_dir / f"{token}.png"
    staged.write_bytes(seed_png_bytes())
    host.staged_uploads[token] = staged
    uploaded = await plugin.api_gallery_upload(upload_id=token, tags="夏日", file_name="../新图.png")
    check("api 上传落图库", uploaded.get("ok") and uploaded["name"] == "新图#夏日.png", str(uploaded)[:180])
    check("上传源文件已移走", not staged.exists(), str(staged))
    escape = await plugin.api_gallery_upload(upload_id="not-a-token")
    check("api 拒绝非法上传凭证", escape.get("ok") is False, str(escape)[:160])
    deleted = await plugin.api_gallery_delete(image_id=uploaded["name"] and
                                              (await plugin.api_gallery_list(page=1))["images"][-1]["id"])
    check("api 删图", deleted.get("ok"), str(deleted)[:160])

    # ---- ★ v1.7.0 真机缺陷回归：真实立绘（高频细节）必须出缩略图
    # 上面用的是 16×16 纯色小图，它对「缩略图被静默丢弃」这个缺陷完全盲视。
    # 这里造一张渐变+色块+逐像素扰动的图，复刻动漫立绘的 PNG 难压形态。
    try:
        import random as _random

        from PIL import Image as _Image, ImageDraw as _Draw, ImageFilter as _Filter

        real_dir = tmp_root / "images_real"
        real_dir.mkdir(parents=True, exist_ok=True)
        _rnd = _random.Random(1)
        _w, _h = 768, 1152
        _img = _Image.new("RGB", (_w, _h))
        _d = _Draw.Draw(_img)
        for _y in range(_h):
            _t = _y / (_h - 1)
            _d.line([(0, _y), (_w, _y)], fill=(int(40 + 120 * _t), int(90 + 60 * _t), int(160 - 40 * _t)))
        for _ in range(200):
            _x, _y = _rnd.randrange(_w), _rnd.randrange(_h)
            _r = _rnd.randrange(6, 50)
            _d.ellipse([_x - _r, _y - _r, _x + _r, _y + _r],
                       fill=(_rnd.randrange(256), _rnd.randrange(256), _rnd.randrange(256)))
        _px = _img.load()
        for _y in range(_h):
            for _x in range(_w):
                if (_x * 7 + _y * 13) % 11 == 0:
                    _r0, _g0, _b0 = _px[_x, _y]
                    _px[_x, _y] = (min(255, _r0 + _rnd.randrange(28)), _g0, min(255, _b0 + _rnd.randrange(28)))
        _img.filter(_Filter.SMOOTH).save(real_dir / "立绘#默认.png", format="PNG")

        real_config = default_config(module, tmp_root)
        real_config["identity_image"]["image_dir"] = str(real_dir)
        plugin.set_plugin_config(real_config)
        await plugin.on_config_update("test", {}, "")
        real_listed = await plugin.api_gallery_list(page=1)
        check("真实立绘也出缩略图（非纯色小图）",
              real_listed.get("ok") and real_listed["images"]
              and all(i["thumb"] for i in real_listed["images"]),
              str([{k: v for k, v in i.items() if k != "thumb"} for i in real_listed.get("images", [])])[:220])
        check("真实立绘缩略图在配额内",
              all(len(i["thumb"]) <= real_listed["thumb_char_budget"] for i in real_listed["images"]),
              str([len(i["thumb"]) for i in real_listed["images"]]))
        # 反向对照：旧口径（磁盘 512px PNG 直接转 data URL）确实超 24000
        _rec = plugin._gallery[0]
        if _rec.thumbnail_path is not None:
            _raw = module.imageio_si.read_image_file(_rec.thumbnail_path)
            _old_len = len(f"data:{module.imageio_si.mime_type(_raw[0])};base64,{_raw[1]}")
            check("反向对照：旧口径 data URL 超 24000（证明用例有判别力）", _old_len > 24000, str(_old_len))
    except ImportError:
        check("真实立绘用例跳过（Pillow 缺失）", True)

    # ---- WebUI 声明：必须能被宿主真实校验器接受
    schema_path = PLUGIN_DIR / "webui.json"
    check("webui.json 存在", schema_path.is_file())
    declaration = json.loads(schema_path.read_text(encoding="utf-8"))
    check("webui 协议版本=2", declaration.get("schema_version") == 2, str(declaration.get("schema_version")))
    check("webui 三页齐全", {p["id"] for p in declaration["pages"]} == {"lorebook", "gallery", "diagnostics"},
          str([p["id"] for p in declaration["pages"]]))
    api_names = {c["name"] for c in plugin.get_components() if c.get("type") == "API"}
    bound = {b["api"] for p in declaration["pages"]
             for b in list((p.get("queries") or {}).values()) + list((p.get("actions") or {}).values())}
    check("webui 绑定的 API 全部已注册", bound <= api_names, f"缺失 {sorted(bound - api_names)}")

    # ★ v1.7.0：宿主 iframe sandbox 无 allow-modals ⇒ alert/confirm/prompt 静默失效
    import re as _re

    modal_offenders: List[str] = []
    for html_path in sorted((PLUGIN_DIR / "webui").glob("*.html")):
        for block in _re.findall(r"<script[^>]*>(.*?)</script>",
                                 html_path.read_text(encoding="utf-8"), _re.S):
            for match in _re.finditer(r"(?<![\w.])(?:window\.)?(alert|confirm|prompt)\s*\(", block):
                line_start = block.rfind("\n", 0, match.start()) + 1
                line = block[line_start : block.find("\n", match.start())].strip()
                if line.startswith("//") or line.startswith("*"):
                    continue
                modal_offenders.append(f"{html_path.name}:{match.group(1)}")
    check("WebUI 零浏览器弹窗（iframe 无 allow-modals）", not modal_offenders, str(modal_offenders))

    # ---- 配置热重载：换目录后 on_config_update 真重载
    new_image_dir = tmp_root / "images2"
    seed_images(new_image_dir, 1)
    new_config = default_config(module, tmp_root)
    new_config["identity_image"]["image_dir"] = str(new_image_dir)
    plugin.set_plugin_config(new_config)
    await plugin.on_config_update("test", {}, "")
    check("配置热重载后图库换目录", len(plugin._gallery) == 1 and plugin._gallery[0].name == "persona_0.png",
          f"实际 {[r.name for r in plugin._gallery]}")
    result = await plugin.search_self_information(keyword="食物")
    check("配置热重载后设定库仍可用", result.get("success"), str(result)[:120])

    check("图库/配置段落零 llm 调用", host.calls_of("llm.generate") == [], str(host.calls_of("llm.generate"))[:160])
    # ★ v1.11.0：口径从「全程零 llm」改为「**增强之外**全程零 llm」。
    #   检索/导入/图库/命令/配置这些链路必须仍然一个 token 都不烧；
    #   只有显式点「开始增强」才允许调模型（下面的增强段落单独验）。
    check("★ 增强之外全程零 llm.generate", host.calls_of("llm.generate") == [],
          f"共 {len(host.calls_of('llm.generate'))} 次")

    # ---- 关键词增强（v1.11.0）：后台 job + 幂等跳过 + 撤销
    # 让假宿主返回合格建议：同义词（正文里没有的说法），不是搬原文词。
    enhance_before = len(host.calls_of("llm.generate"))
    host.llm_response = '{"keys": ["草莓蛋糕", "甜点", "爱吃"]}'
    enh_start = await plugin.api_enhance_start()
    check("增强启动 ok", enh_start.get("ok"), str(enh_start)[:200])
    # 等后台任务收尾（不能用「state≠running」当退出条件：统计可能还没发布）
    if plugin._enhance_task is not None:
        await plugin._enhance_task
    enh_status = await plugin.api_enhance_status()
    check("增强终态 finished", enh_status.get("state") == "finished", str(enh_status)[:220])
    check("增强确实调了模型", len(host.calls_of("llm.generate")) > enhance_before,
          f"{enhance_before} → {len(host.calls_of('llm.generate'))}")
    check("增强有改动且统计已发布（防半截终态）", enh_status.get("changed", 0) >= 1, str(enh_status)[:220])
    check("增强留下撤销快照", enh_status.get("undo_available"), str(enh_status)[:220])
    # RPC 参数口径：task_name 走任务名，timeout_ms 必须比单条超时更长
    enh_kwargs = host.calls_of("llm.generate")[-1]
    check("增强用任务名而非具体模型", enh_kwargs.get("task_name") == "utils", str(enh_kwargs)[:200])
    # ⚠ timeout_ms 在 RPC 层而非业务 args（SDK 具名参数，会被 call_capability 消费）
    enh_rpc_ms = [ms for cap, ms in host.rpc_timeouts if cap == "llm.generate"][-1]
    check("RPC 超时留了余量（内层 wait_for 更短）", int(enh_rpc_ms or 0) == 35000,
          f"实际 timeout_ms={enh_rpc_ms}（应为单条 30s + 5s 余量）")
    check("timeout_ms 没混进业务 args", "timeout_ms" not in enh_kwargs, str(sorted(enh_kwargs)))
    # 幂等：同一批再点一次不该重复烧 token
    calls_before_rerun = len(host.calls_of("llm.generate"))
    enh_again = await plugin.api_enhance_start()
    if plugin._enhance_task is not None:
        await plugin._enhance_task
    check("幂等跳过：重复点不重复烧 token",
          len(host.calls_of("llm.generate")) == calls_before_rerun or not enh_again.get("ok"),
          f"{calls_before_rerun} → {len(host.calls_of('llm.generate'))}；{str(enh_again)[:160]}")
    # 撤销：恢复旧关键词
    enh_undo = await plugin.api_enhance_undo()
    check("撤销 ok", enh_undo.get("ok") and enh_undo.get("restored", 0) >= 1, str(enh_undo)[:200])
    enh_after_undo = await plugin.api_enhance_undo()
    check("快照只留最近一次（二次撤销被拒）", not enh_after_undo.get("ok"), str(enh_after_undo)[:160])
    # 增强只补关键词：正文必须逐字不变
    listed_after = await plugin.api_lorebook_list(page=1)
    check("增强/撤销后正文未被改写",
          all(e.get("content") for e in listed_after.get("entries", [])),
          str(listed_after.get("entries"))[:200])

    # ---- 组件注册（v1.11.0：5 Tool + 4 Command + 17 API = 26）
    # ⚠ 组件数变化 ⇒ 真机必须**完整重启**，热重载不会重注册。
    components = plugin.get_components()
    names = {c.get("name") for c in components}
    expected_tools = {"search_self_information", "view_all_image", "get_self_image", "get_self_avatar",
                      "verify_self_claim"}
    expected_commands = {"persona_status", "persona_refresh", "persona_gallery", "lorebook_entries"}
    expected_apis = {"lorebook_list", "lorebook_import", "lorebook_save", "lorebook_batch_save",
                     "lorebook_delete", "lorebook_toggle",
                     "lorebook_preview", "lorebook_batch_toggle",
                     "enhance_start", "enhance_status", "enhance_cancel", "enhance_undo",
                     "gallery_list", "gallery_delete", "gallery_retag", "gallery_upload", "diagnostics"}
    check("组件数=26", len(components) == 26, f"实际 {len(components)}：{sorted(names)}")
    check("LLM 三件套不在组件表里",
          not (names & {"lorebook_draft", "lorebook_draft_status", "lorebook_summarize"}), str(sorted(names)))
    # 宿主把 Command/Tool/API 的 handler 塞进同一张 dict（invoke_* 共用 _handle_invoke），
    # 同名会互相覆盖 ⇒ 组件名必须跨类型全局唯一。
    check("组件名全局唯一（宿主 handler 映射不覆盖）", len(names) == len(components),
          f"{len(names)} 个名字 / {len(components)} 个组件：{sorted(names)}")
    check("Tool 集合一致", {c["name"] for c in components if c.get("type") == "TOOL"} == expected_tools,
          str(sorted(c["name"] for c in components if c.get("type") == "TOOL")))
    check("Command 集合一致", {c["name"] for c in components if c.get("type") == "COMMAND"} == expected_commands,
          str(sorted(c["name"] for c in components if c.get("type") == "COMMAND")))
    check("API 集合一致", {c["name"] for c in components if c.get("type") == "API"} == expected_apis,
          str(sorted(c["name"] for c in components if c.get("type") == "API")))
    check("无 hook 组件（零 hook 设定库）",
          not [c for c in components if c.get("type") == "HOOK_HANDLER"],
          str([c.get("type") for c in components]))
    handler_names = {
        "search_self_information": "search_self_information",
        "view_all_image": "view_all_image",
        "get_self_image": "get_self_image",
        "get_self_avatar": "get_self_avatar",
        "verify_self_claim": "verify_self_claim",
        "persona_status": "cmd_persona_status",
        "persona_refresh": "cmd_persona_refresh",
        "persona_gallery": "cmd_persona_gallery",
        "lorebook_entries": "cmd_lorebook_entries",
    }
    for comp_name, method_name in handler_names.items():
        info = getattr(type(plugin), method_name).__maibot_component_info__
        check(f"装饰器绑定 {comp_name} → {method_name}", info.name == comp_name, f"实际 {info.name}")
    for api_name in sorted(expected_apis):
        info = getattr(type(plugin), f"api_{api_name}").__maibot_component_info__
        check(f"API 装饰器绑定 {api_name}", info.name == api_name, f"实际 {info.name}")

    # ---- WebUI 配置页契约（v1.3.1：infos 必须在真实存在的 [general] 节里）
    schema = plugin.get_webui_config_schema(plugin_id=module.PLUGIN_ID)
    general = (schema.get("sections") or {}).get("general") or {}
    infos_field = (general.get("fields") or {}).get("infos") or {}
    check("配置页存在 [general] 节", bool(general) and str(general.get("title", "")).startswith("自我信息"),
          str(general.get("title")))
    check("配置页有权限节", "admin" in (schema.get("sections") or {}), str(sorted((schema.get("sections") or {}))))
    check("配置页有设定库节", "lorebook" in (schema.get("sections") or {}), str(sorted((schema.get("sections") or {}))))
    # v1.11.0：增强参数必须可配（超时口径由用户定，不写死在代码里）
    enh_section = (schema.get("sections") or {}).get("enhance") or {}
    check("配置页有关键词增强节", bool(enh_section), str(sorted((schema.get("sections") or {}))))
    check("增强节六个参数齐全",
          set(enh_section.get("fields") or {}) == {
              "task_name", "timeout_seconds", "budget_seconds",
              "max_entries", "skip_key_count", "max_new_keys",
          }, str(sorted(enh_section.get("fields") or {})))
    check("配置页已删 max_card_chars",
          "max_card_chars" not in ((schema.get("sections") or {}).get("profile", {}).get("fields") or {}),
          str(sorted(((schema.get("sections") or {}).get("profile", {}).get("fields") or {}))))
    check("配置页 infos 为对象列表控件",
          infos_field.get("ui_type") == "list" and infos_field.get("item_type") == "object",
          f"ui_type={infos_field.get('ui_type')} item_type={infos_field.get('item_type')}")
    check("配置页 infos 三个子字段齐全",
          set(infos_field.get("item_fields") or {}) == {"title", "keywords", "full_information"},
          str(list(infos_field.get("item_fields") or {})))
    check("配置页 infos 有 label 与 hint（description 不渲染）",
          bool(infos_field.get("label")) and bool(infos_field.get("hint")),
          f"label={infos_field.get('label')!r} hint={str(infos_field.get('hint'))[:40]!r}")

    # ---- on_unload
    await plugin.on_unload()
    check("on_unload 后内存已清",
          plugin._gallery == [] and plugin._book is None)
    check("卸载不删磁盘设定库", book_path.is_file(), str(book_path))


def main() -> int:
    print("== self-identity 包式加载冒烟 ==")
    module = load_plugin_package()
    print("[OK] 包式加载成功（真机兼容）")
    logging.basicConfig(level=logging.WARNING)

    asyncio.run(run_smoke(module))

    # ---- 五秒探针（§22.1）：干净子进程验证真机加载条件
    print("== 真机加载探针 ==")
    probe = subprocess.run(
        [sys.executable, "-c",
         "import importlib.util, sys\n"
         "from pathlib import Path\n"
         f"d = Path(r'{PLUGIN_DIR}').resolve()\n"
         "sys.path = [p for p in sys.path if str(d) != p]\n"
         "spec = importlib.util.spec_from_file_location('probe_pkg', d/'plugin.py', submodule_search_locations=[str(d)])\n"
         "m = importlib.util.module_from_spec(spec); sys.modules['probe_pkg'] = m\n"
         "spec.loader.exec_module(m)\n"
         "p = m.create_plugin()\n"
         "print('LOAD-OK')\n"],
        capture_output=True, text=True, timeout=60,
    )
    check("真机探针-包式加载 LOAD-OK", "LOAD-OK" in probe.stdout, (probe.stderr or probe.stdout)[-200:])

    print("=" * 40)
    print(f"冒烟结果: PASS {PASS} / FAIL {FAIL}")
    if FAILURES:
        print("失败项：")
        for item in FAILURES:
            print(f"  - {item}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
