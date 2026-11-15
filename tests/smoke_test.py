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

    v1.4.0：插件零 LLM 依赖，FakeHost 不再提供 llm/message 桩——
    若插件误调这两类能力会落到兜底分支并被「零 LLM 调用」断言抓住。

    v1.6.0：**回复链路仍然零 LLM**，但管理 API `lorebook_draft` 允许调一次。
    因此这里补 `llm.generate` 桩（默认返回一段合法 JSON），并把断言拆成两段：
    工具/命令跑完时 `llm.generate` 必须为 0；只有显式调拆解 API 后才允许非 0。
    `message.*` 依旧无桩 —— 误调会落兜底并被断言抓住。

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
        #: 上传桩：token → 已 stage 的文件路径（由用例填充）
        self.staged_uploads: Dict[str, Path] = {}
        #: personality.get_current 的返回内容（只读；switch 一律拒绝）
        self.current_personality: Dict[str, Any] = {
            "name": "小镜", "personality": "活泼温柔又敬业",
            "reply_style": "口语短句", "behavior_style": "",
        }
        #: llm.generate 桩的回复文本（用例可改写成坏 JSON 试补跑）
        self.llm_reply: str = "[]"
        #: v1.8.1：推理模型的思考内容（宿主 payload 的 reasoning 字段）。
        #: 默认空；用例置非空 + llm_reply="" 复现「response 空、reasoning 非空」。
        self.llm_reasoning: str = ""
        #: v1.8.2：llm.generate 桩的 completion_tokens（默认 80；
        #: 置成首跑预算值可复现「思考烧满预算」的耗尽型场景）。
        self.llm_completion_tokens: int = 80
        #: v1.8.2：第 2 次及以后调用的回复覆盖（None=沿用 llm_reply）。
        #: 耗尽型场景：首跑烧满预算、补跑拿到正文——单回复桩做不到。
        #: ⚠ 序号用独立计数器 llm_call_seq（场景开始前归零），不能用
        #: 全会话累计 calls_of 计数——前面场景已调过多次，首跑会被误判成补跑。
        self.llm_reply_retry: Optional[str] = None
        #: 第 2 次及以后调用的 reasoning / completion_tokens 覆盖
        self.llm_reasoning_retry: Optional[str] = None
        self.llm_completion_tokens_retry: Optional[int] = None
        #: llm.generate 场景内调用序号（用例在场景开始前归零）
        self.llm_call_seq: int = 0
        #: 每次 llm.generate 的延迟秒数（试超时分支）
        self.llm_delay: float = 0.0

    async def rpc_call(self, method: str, plugin_id: str = "", payload: Optional[dict] = None, **kw: Any) -> Any:
        kw2 = dict(payload or {})
        capability = kw2.get("capability") or method
        args = kw2.get("args") or {}
        self.calls.append((capability, args))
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
            # 键名按宿主 LLMCompletionResult.to_capability_payload()：
            # response + 三个 token 字段。llm.generate 不在 _CAPABILITY_RESULT_KEYS 里，
            # SDK 会把整个 dict 原样交给插件 —— 所以这里不能包一层 "result"。
            if self.llm_delay:
                await asyncio.sleep(self.llm_delay)
            # v1.8.2：第 2 次及以后调用可用 *_retry 覆盖（耗尽→补跑场景）
            self.llm_call_seq += 1
            nth = self.llm_call_seq
            reply = self.llm_reply_retry if (nth >= 2 and self.llm_reply_retry is not None) else self.llm_reply
            reasoning = (self.llm_reasoning_retry
                         if (nth >= 2 and self.llm_reasoning_retry is not None) else self.llm_reasoning)
            completion = (self.llm_completion_tokens_retry
                          if (nth >= 2 and self.llm_completion_tokens_retry is not None)
                          else self.llm_completion_tokens)
            return {
                "success": True, "response": reply, "reasoning": reasoning,
                "model": "fake-model",
                "prompt_tokens": 120, "completion_tokens": completion,
                "total_tokens": 120 + completion,
            }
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


async def poll_draft(plugin: Any, job_id: str, *, poll_limit: int = 600) -> Dict[str, Any]:
    """轮询取件直到 job 结束（v1.7.0 异步语义）。

    ⚠ 必须在**调用方所在的同一个事件循环**里跑完（本函数是 async，
    由 run_smoke 直接 await）。后台任务由 asyncio.create_task 创建，
    分多次 asyncio.run 会让它挂在已关闭的循环上。
    """
    for _ in range(poll_limit):
        status = await plugin.api_lorebook_draft_status(job_id=job_id)
        if status.get("state") != "running":
            return status
        await asyncio.sleep(0.01)
    raise AssertionError("后台拆解任务在轮询上限内没结束")


async def run_draft(plugin: Any, document: str, *, poll_limit: int = 600) -> Dict[str, Any]:
    """提交 job + 轮询取件（一步到位；需要在中间插断言时改用 poll_draft）。"""
    submitted = await plugin.api_lorebook_draft(document=document)
    if not submitted.get("ok"):
        return submitted
    return await poll_draft(plugin, submitted["job_id"], poll_limit=poll_limit)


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
    check("on_load 后档案已加载", len(plugin._infos) == 3, f"实际 {len(plugin._infos)}")

    # ---- 世界书：首启迁移（v1.5.0）
    book_path = host.paths.data_dir / "lorebook.json"
    check("首启已落盘 lorebook.json", book_path.is_file(), str(book_path))
    check("迁移导入 3 条 infos + 1 条身份常驻", len(plugin._entries()) == 4,
          f"实际 {[e.id for e in plugin._entries()]}")
    check("身份条目为常驻且排最前",
          plugin._entries()[0].id == "profile-identity" and plugin._entries()[0].constant,
          str(plugin._entries()[0]))

    # ---- Tool：search_self_information（世界书语义）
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

    # ---- 回复链路零 LLM / 全程零消息能力（v1.6.0：管理链路才允许调模型）
    check("迁移壳已移除", not hasattr(plugin, "compare_with_self_image"))
    check("卡片命令已移除", not hasattr(plugin, "cmd_persona_card"))
    check("回复链路零 llm.generate 调用（工具跑完）", host.calls_of("llm.generate") == [],
          str(host.calls_of("llm.generate"))[:160])
    check("全程零 message.get_recent 调用", host.calls_of("message.get_recent") == [], str(host.calls_of("message.get_recent"))[:160])

    # ---- Command：四条命令（管理员载荷 + stream_id → 拦截级别 2）
    ok, text, level = await plugin.cmd_persona_status(**admin_payload())
    check("/世界书状态 拦截级别=2", ok and level == 2, f"ok={ok} level={level}")
    check("/世界书状态 文本完整", "世界书条目：" in text and "人设图库" in text, text[:200])
    check("/世界书状态 报工具检索模式", "运行模式：工具检索" in text and "不自动注入" in text, text[-300:])
    check("/世界书状态 报联动对象", "图像判定：联动角色识别插件" in text and "小镜" in text, text[-260:])
    check("/世界书状态 附识别指引", "recognize_character_image" in text and "behavior_style" in text, text[-300:])
    ok, text, level = await plugin.cmd_persona_refresh(**admin_payload())
    check("/世界书刷新 成功", ok and "已刷新" in text and level == 2, text[:160])
    ok, text, level = await plugin.cmd_persona_gallery(**admin_payload())
    check("/人设图库 清单", ok and "persona_0.png" in text and level == 2, text[:200])
    ok, text, level = await plugin.cmd_lorebook_entries(**admin_payload())
    check("/世界书 条目清单", ok and "我是谁" in text and "喜欢的食物" in text and level == 2, text[:220])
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
        "title": "口癖", "content": "句尾爱加「嘛」", "keys": ["口癖", "说话习惯"], "group": "语言",
    })
    check("api 新建条目", created.get("ok") and created["entry"]["id"], str(created)[:160])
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
    bad = await plugin.api_lorebook_save(entry={"title": "无关键词", "content": "x"})
    check("api 拒绝无关键词条目", bad.get("ok") is False and "主关键词" in bad.get("error", ""), str(bad)[:160])

    report = await plugin.api_diagnostics()
    check("api 诊断可用", report.get("ok") and report["mode"] == "tool_lookup", str(report)[:160])
    check("诊断读到宿主人设（只读）", report["personality"]["available"] is True, str(report["personality"])[:160])
    check("诊断零 personality.switch 调用", host.calls_of("personality.switch") == [],
          str(host.calls_of("personality.switch"))[:160])
    host.current_personality = {"name": "雪见", "personality": "高冷", "reply_style": "书面长句"}
    drift = await plugin.api_diagnostics()
    check("诊断报出人设漂移", len(drift["personality"]["differences"]) >= 2,
          str(drift["personality"])[:200])

    # ---- LLM 辅助拆解（v1.7.0：后台 job + 轮询取件，仅管理链路，默认关）
    doc = "小镜在便利店上夜班。她喜欢草莓蛋糕。她的口头禅是「要袋子吗」。"
    off = await plugin.api_lorebook_draft(document=doc)
    check("拆解默认关闭时拒绝", off.get("ok") is False and "未开启" in off.get("error", ""), str(off)[:160])
    check("默认关闭时不烧 token", host.calls_of("llm.generate") == [], str(host.calls_of("llm.generate"))[:160])
    listed_off = await plugin.api_lorebook_list()
    check("list 下发 llm_assist 开关（关）", listed_off["llm_assist"]["enabled"] is False,
          str(listed_off.get("llm_assist"))[:160])

    llm_config = default_config(module, tmp_root)
    llm_config["llm"] = {"enabled": True}
    plugin.set_plugin_config(llm_config)
    await plugin.on_config_update("test", {}, "")
    listed_on = await plugin.api_lorebook_list()
    check("list 下发 llm_assist 开关（开）", listed_on["llm_assist"]["enabled"] is True,
          str(listed_on.get("llm_assist"))[:160])
    check("开关上限=4000/12", listed_on["llm_assist"]["max_input_chars"] == 4000
          and listed_on["llm_assist"]["max_entries"] == 12, str(listed_on["llm_assist"])[:160])
    check("list 下发后台模式与超时预算",
          listed_on["llm_assist"]["async_mode"] is True
          and listed_on["llm_assist"]["timeout_seconds"] == module.LLM_DRAFT_TIMEOUT_SECONDS
          and listed_on["llm_assist"]["poll_interval_ms"] == 2000,
          str(listed_on["llm_assist"])[:200])

    too_long = await plugin.api_lorebook_draft(document="夜" * 4001)
    check("超长文档在调模型前被拒", too_long.get("ok") is False and host.calls_of("llm.generate") == [],
          str(too_long)[:160])
    empty_doc = await plugin.api_lorebook_draft(document="   ")
    check("空文档被拒", empty_doc.get("ok") is False, str(empty_doc)[:160])

    host.llm_reply = json.dumps([
        {"title": "夜班", "content": "小镜在便利店上夜班。", "keys": ["夜班", "工作"],
         "source_excerpt": "小镜在便利店上夜班。"},
        {"title": "编造的爱好", "content": "小镜会开飞机。", "keys": ["飞机"],
         "source_excerpt": "小镜持有商用飞行执照。"},
    ], ensure_ascii=False)
    # v1.7.0：提交必须**立即**返回 job_id，此时还没调模型
    submitted = await plugin.api_lorebook_draft(document=doc)
    check("提交立即返回 job_id", submitted.get("ok") and submitted.get("job_id")
          and submitted.get("state") == "running", str(submitted)[:200])
    check("提交时还没烧 token（后台才调模型）", host.calls_of("llm.generate") == [],
          str(host.calls_of("llm.generate"))[:160])
    check("短文档条数自适应（31 字 → 1 条）", submitted.get("max_entries") == 1,
          str(submitted.get("max_entries")))
    # 并发护栏：在**确实 running 时**再提交必须被拒（job 已结束后再提交是合法的，
    # 所以这条断言必须夹在轮询之前，不能事后补测）
    concurrent = await plugin.api_lorebook_draft(document=doc)
    check("同时只允许 1 个 job", concurrent.get("ok") is False and concurrent.get("reason") == "busy",
          str(concurrent)[:180])
    # 接着轮询**同一个** job
    drafted = await poll_draft(plugin, submitted["job_id"])
    check("取件拿到草稿", drafted.get("ok") and drafted.get("state") == "done"
          and len(drafted["drafts"]) == 1, str(drafted)[:220])
    check("编造摘录被丢弃", drafted.get("rejected") == 1, str(drafted.get("rejected")))
    check("草稿带原文摘录", drafted["drafts"][0]["source_excerpt"] == "小镜在便利店上夜班。",
          str(drafted["drafts"][0])[:200])
    check("用量取宿主实测 token", drafted["usage"]["total_tokens"] == 200, str(drafted.get("usage")))
    check("管理链路才调 llm.generate（1 次）", len(host.calls_of("llm.generate")) == 1,
          f"实际 {len(host.calls_of('llm.generate'))}")
    call_args = host.calls_of("llm.generate")[0]
    # v1.7.0：max_tokens 按条数自适应（1 条 → 120 + 110 = 230），不再是固定 2000
    expected_tokens = module.draft_si.suggest_max_tokens(submitted["max_entries"])
    check("拆解传 temperature + 自适应 max_tokens",
          call_args.get("temperature") == 0.2 and call_args.get("max_tokens") == expected_tokens,
          f"{call_args.get('max_tokens')} 期望 {expected_tokens}")
    check("自适应预算远小于旧固定 2000", expected_tokens < 2000, str(expected_tokens))
    check("prompt 用 document 围栏", "<document>" in str(call_args.get("prompt", "")), str(call_args)[:160])
    # 取件 API 必须零 LLM（否则会重新撞上宿主 10s 硬墙）
    calls_before_status = len(host.calls_of("llm.generate"))
    again = await plugin.api_lorebook_draft_status(job_id=submitted["job_id"])
    check("结果可重复取件", again.get("ok") and again.get("state") == "done", str(again)[:160])
    check("取件 API 零 llm 调用", len(host.calls_of("llm.generate")) == calls_before_status,
          f"{calls_before_status} → {len(host.calls_of('llm.generate'))}")
    unknown = await plugin.api_lorebook_draft_status(job_id="draft-99999")
    check("未知 job_id 可读报错", unknown.get("ok") is False, str(unknown)[:160])
    check("拆解零新增写盘", not (host.paths.data_dir / "drafts.json").exists()
          and not list(host.paths.data_dir.glob("*draft*")), str(list(host.paths.data_dir.iterdir()))[:200])
    check("草稿未落进世界书", not any(e["title"] == "夜班" for e in (await plugin.api_lorebook_list())["entries"]),
          "拆解 API 不应写 lorebook.json")

    host.llm_reply = "这不是 JSON"
    twice_bad = await run_draft(plugin, doc)
    check("坏 JSON 报错带 reason", twice_bad.get("ok") is False and twice_bad.get("reason") == "parse_failed",
          str(twice_bad)[:200])
    check("坏 JSON 只补跑 1 次（共 2 次）", len(host.calls_of("llm.generate")) == 3,
          f"实际 {len(host.calls_of('llm.generate'))}")

    # v1.7.0：超时预算由 worker 参数决定（配置层收敛 10~300）。
    # 这里直接驱动 worker 传 1 秒预算，避开配置层把短预算抬回 10 秒。
    host.llm_reply = "[]"
    host.llm_delay = 3.0
    job_id = "draft-smoke-timeout"
    plugin._draft_jobs[job_id] = {
        "state": "running", "created": module.time.monotonic(), "finished": None,
        "payload": {}, "task": None, "chars": len(doc),
    }
    await plugin._draft_worker(job_id, doc, 1, 1)
    slow = await plugin.api_lorebook_draft_status(job_id=job_id)
    check("超时返回结构化失败", slow.get("ok") is False and slow.get("reason") == "timeout", str(slow)[:200])
    check("超时文案可操作", "timeout_seconds" in slow.get("error", "") or "删减" in slow.get("error", "")
          or "时限" in slow.get("error", ""), str(slow)[:220])
    host.llm_delay = 0.0

    diag_llm = (await plugin.api_diagnostics())["llm_assist"]
    check("诊断暴露 llm 作用域", diag_llm["scope"] == "management_only", str(diag_llm)[:200])
    # calls 只统计**成功拿到回复**的调用：超时与解析失败分别记 timeouts / parse_failures，
    # 不重复计入 calls（否则成本统计会把失败调用也算成有效用量）。
    check("诊断累计 calls/失败分项", diag_llm["stats"]["calls"] == 1
          and diag_llm["stats"]["timeouts"] >= 1 and diag_llm["stats"]["parse_failures"] == 1,
          str(diag_llm["stats"])[:200])
    check("诊断累计 token 取实测值", diag_llm["stats"]["total_tokens"] == 200, str(diag_llm["stats"])[:200])

    # ---- v1.8.0：摘要独立链路（允许改写 + 段号溯源 + 2-gram 事实锚点）
    summary_doc = "鸣澜是共鸣电台的无线电技术员。\n她身高一米六八，喜欢草莓蛋糕。\n她的口头禅是「频率对上了吗」。"
    host.llm_reply = json.dumps([
        {"title": "身高", "content": "鸣澜身高一米六八。", "keys": ["身高", "多高"], "source_paragraphs": [2]},
        {"title": "编造", "content": "鸣澜会驾驶商用飞机。", "keys": ["飞机"], "source_paragraphs": [1]},
        {"title": "缺段号", "content": "鸣澜喜欢草莓蛋糕。", "keys": ["蛋糕"]},
    ], ensure_ascii=False)
    sum_submitted = await plugin.api_lorebook_summarize(document=summary_doc)
    check("摘要提交立即返回 job_id", sum_submitted.get("ok") and sum_submitted.get("job_id")
          and sum_submitted.get("mode") == "summary", str(sum_submitted)[:200])
    check("摘要 job_id 带 mode 前缀", str(sum_submitted.get("job_id", "")).startswith("summary-"),
          str(sum_submitted.get("job_id")))
    # 拆解/摘要共享槽位：摘要在跑时提交拆解必须 busy
    busy_cross = await plugin.api_lorebook_draft(document=doc)
    check("摘要在跑时拆解被拒（共享槽位）", busy_cross.get("ok") is False
          and busy_cross.get("reason") == "busy", str(busy_cross)[:180])
    summarized = await poll_draft(plugin, sum_submitted["job_id"])
    check("摘要取件 mode=summary", summarized.get("mode") == "summary", str(summarized)[:200])
    check("摘要合法条目通过、编造与缺段号被丢", summarized.get("ok")
          and len(summarized.get("drafts", [])) == 1 and summarized.get("rejected") == 2,
          str(summarized)[:260])
    check("摘要条目带段号溯源标记", "依据段" in summarized["drafts"][0].get("source_excerpt", ""),
          str(summarized["drafts"][0])[:200])
    sum_call = host.calls_of("llm.generate")[-1]
    check("摘要 prompt 带段号围栏", "[段1]" in str(sum_call.get("prompt", ""))
          and "<document>" in str(sum_call.get("prompt", "")), str(sum_call)[:160])
    check("摘要 max_tokens 走独立预算",
          sum_call.get("max_tokens") == module.draft_si.suggest_summary_max_tokens(sum_submitted["max_entries"]),
          f"{sum_call.get('max_tokens')}")
    check("摘要零新增写盘", not list(host.paths.data_dir.glob("*summar*")),
          str(list(host.paths.data_dir.iterdir()))[:200])

    # ---- v1.8.0：批量启停（单锁 + 一次原子写盘 + missing 不静默）
    # 基线计数：前面超时用例的延迟调用可能在 worker 超时后才完成并记录，
    # 绝对值不稳定 ⇒ 用「批量前后计数不变」断言零 LLM，不依赖绝对值。
    llm_calls_before_batch = len(host.calls_of("llm.generate"))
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
    check("批量操作零 llm 调用", len(host.calls_of("llm.generate")) == llm_calls_before_batch,
          f"{llm_calls_before_batch} → {len(host.calls_of('llm.generate'))}")

    # ---- v1.8.1：推理模型兼容（真机报错「模型返回空内容」复现）
    # 宿主对「content 空 + reasoning 非空」返回 success=True（openai_client
    # 只在三者全空时才抛异常）。旧版只读 response ⇒ 误判空内容并白烧补跑。
    reasoning_final = json.dumps([
        {"title": "夜班", "content": "小镜在便利店上夜班。", "keys": ["夜班", "工作"],
         "source_excerpt": "小镜在便利店上夜班。"},
    ], ensure_ascii=False)
    host.llm_reply = ""
    host.llm_reasoning = "让我想想怎么拆……最终答案：\n" + reasoning_final
    calls_before_reasoning = len(host.calls_of("llm.generate"))
    reasoning_sub = await plugin.api_lorebook_draft(document=doc)
    reasoning_done = await poll_draft(plugin, reasoning_sub["job_id"])
    check("推理模型 response 空时从 reasoning 兜底成功",
          reasoning_done.get("ok") and len(reasoning_done.get("drafts", [])) == 1,
          str(reasoning_done)[:220])
    check("reasoning 兜底只调 1 次（不白烧补跑）",
          len(host.calls_of("llm.generate")) == calls_before_reasoning + 1,
          f"{calls_before_reasoning} → {len(host.calls_of('llm.generate'))}")
    # 真双空（v1.8.2 语义）：没烧满预算也没正文 → 快速失败 + 可操作文案。
    # completion=80 < 首跑预算 230 ⇒ 真双空（烧满型见下方耗尽用例）。
    host.llm_reasoning = "我需要分析文档……（没写正文）"
    calls_before_empty = len(host.calls_of("llm.generate"))
    empty_sub = await plugin.api_lorebook_draft(document=doc)
    empty_done = await poll_draft(plugin, empty_sub["job_id"])
    check("真双空快速失败（只调 1 次）",
          empty_done.get("ok") is False and empty_done.get("reason") == "parse_failed"
          and len(host.calls_of("llm.generate")) == calls_before_empty + 1,
          str(empty_done)[:220])
    check("空回复文案可操作（换非推理模型 + token 诊断）",
          "非推理模型" in empty_done.get("error", "") and "80" in empty_done.get("error", ""),
          str(empty_done.get("error"))[:220])
    # ---- v1.8.2：思考耗尽预算（真机 680=680）→ 加思考预算补跑，不再误杀
    # 摘要 3 段 → 首跑预算 120+3*70=330；completion 置 330 构造烧满。
    # ⚠ 双段桩必须在**提交前**配好：worker 提交后立即发首跑，事后改桩会竞态。
    host.llm_reply = ""
    host.llm_reasoning = "（长思考，烧满预算没写正文）"
    host.llm_completion_tokens = 330
    host.llm_reply_retry = json.dumps([
        {"title": "身高", "content": "鸣澜身高一米六八。", "keys": ["身高", "多高"], "source_paragraphs": [2]},
    ], ensure_ascii=False)
    host.llm_reasoning_retry = ""
    host.llm_completion_tokens_retry = 80
    host.llm_call_seq = 0  # 场景内序号归零：首跑=1 用基础桩，补跑=2 用 retry 桩
    calls_before_exhausted = len(host.calls_of("llm.generate"))
    exh_sub = await plugin.api_lorebook_summarize(document=summary_doc)
    exh_done = await poll_draft(plugin, exh_sub["job_id"])
    exh_calls = host.calls_of("llm.generate")[calls_before_exhausted:]
    check("思考耗尽预算时加量补跑成功（不再误杀）",
          exh_done.get("ok") and len(exh_done.get("drafts", [])) == 1
          and exh_done.get("attempts") == 2, str(exh_done)[:220])
    check("耗尽型补跑预算 = 首跑 + max(4096, 首跑)",
          len(exh_calls) == 2 and exh_calls[0].get("max_tokens") == 330
          and exh_calls[1].get("max_tokens") == 330 + 4096,
          str([c.get("max_tokens") for c in exh_calls])[:160])
    host.llm_reply = "[]"
    host.llm_reasoning = ""
    host.llm_completion_tokens = 80
    host.llm_reply_retry = None
    host.llm_reasoning_retry = None
    host.llm_completion_tokens_retry = None
    # 反向：response 有正文时绝不用 reasoning（哪怕思考里也有数组）
    host.llm_reply = reasoning_final
    host.llm_reasoning = '[{"title": "思考里的假条目", "content": "x", "keys": ["x"], "source_excerpt": "小镜在便利店上夜班。"}]'
    priority_sub = await plugin.api_lorebook_draft(document=doc)
    priority_done = await poll_draft(plugin, priority_sub["job_id"])
    check("response 优先于 reasoning",
          priority_done.get("ok") and priority_done["drafts"][0]["title"] == "夜班",
          str(priority_done)[:220])
    host.llm_reply = "[]"
    host.llm_reasoning = ""

    # ---- v1.8.3：形态判定（真机报错「已丢弃部分产出：不是对象 4 条」复现）
    # ① reasoning 外层数组截断 → 不得退取内层 keys 4 词当答案。
    #    修复前：兜底交出关键词列表 ⇒ 0 草稿 + 「不是对象 4 条」。
    host.llm_reply = ""
    host.llm_reasoning = (
        "第一条应该是身高，关键词我选这几个。\n"
        '[{"title":"夜班","content":"小镜在便利店上夜班。","keys":["夜班","工作","便利店","小镜"],'
        '"source_excerpt":"小镜在便利店上夜班。"},{"title":"身份","content":"她是店员'
    )
    host.llm_completion_tokens = 80  # 未烧满 ⇒ 真双空快速失败（不白烧补跑）
    host.llm_call_seq = 0
    calls_before_trunc = len(host.calls_of("llm.generate"))
    trunc_sub = await plugin.api_lorebook_draft(document=doc)
    trunc_done = await poll_draft(plugin, trunc_sub["job_id"])
    check("思考碎片（截断外层的内层 keys）不被当成答案",
          trunc_done.get("ok") is False and trunc_done.get("reason") == "parse_failed"
          and not trunc_done.get("drafts"),
          str(trunc_done)[:220])
    check("碎片场景不再产出「不是对象」notice",
          "不是对象" not in str(trunc_done.get("notice", ""))
          and "不是条目对象" not in str(trunc_done.get("notice", "")),
          str(trunc_done.get("notice"))[:160])
    check("碎片场景走双空快速失败（只调 1 次）",
          len(host.calls_of("llm.generate")) == calls_before_trunc + 1,
          f"{calls_before_trunc} → {len(host.calls_of('llm.generate'))}")

    # ② response 直接给字符串数组（模型把 keys 当答案）→ 补跑一次拿到对象
    host.llm_reply = '["夜班","工作","便利店","小镜"]'
    host.llm_reasoning = ""
    host.llm_reply_retry = reasoning_final
    host.llm_call_seq = 0
    calls_before_shape = len(host.calls_of("llm.generate"))
    shape_sub = await plugin.api_lorebook_draft(document=doc)
    shape_done = await poll_draft(plugin, shape_sub["job_id"])
    shape_calls = host.calls_of("llm.generate")[calls_before_shape:]
    check("字符串数组不再静默零产出：补跑后拿到条目",
          shape_done.get("ok") and len(shape_done.get("drafts", [])) == 1
          and shape_done.get("attempts") == 2, str(shape_done)[:220])
    check("形态错补跑带对象约束 + 叠加思考预算",
          len(shape_calls) == 2
          and "每个元素必须是一个对象" in str(shape_calls[1].get("prompt", ""))
          and shape_calls[1].get("max_tokens", 0) > shape_calls[0].get("max_tokens", 0),
          str([c.get("max_tokens") for c in shape_calls])[:160])
    # ③ 反向：两次都是字符串数组 → 明确失败，不是 0 草稿 + 术语 notice
    host.llm_reply_retry = '["夜班","工作","便利店","小镜"]'
    host.llm_call_seq = 0
    twice_sub = await plugin.api_lorebook_draft(document=doc)
    twice_done = await poll_draft(plugin, twice_sub["job_id"])
    check("两次形态错报可操作错误（含非对象元素个数）",
          twice_done.get("ok") is False and twice_done.get("reason") == "parse_failed"
          and "没有条目对象" in twice_done.get("error", "")
          and "4 个非对象元素" in twice_done.get("error", ""),
          str(twice_done)[:240])
    host.llm_reply_retry = None
    # ④ 反向：空数组仍是合法的「没什么可拆」，不补跑（语义不得改）
    host.llm_reply = "[]"
    host.llm_call_seq = 0
    calls_before_empty_arr = len(host.calls_of("llm.generate"))
    empty_arr_sub = await plugin.api_lorebook_draft(document=doc)
    empty_arr_done = await poll_draft(plugin, empty_arr_sub["job_id"])
    check("空数组不判形态错（只调 1 次，沿用零草稿提示）",
          empty_arr_done.get("ok") and empty_arr_done.get("drafts") == []
          and len(host.calls_of("llm.generate")) == calls_before_empty_arr + 1,
          str(empty_arr_done)[:220])
    host.llm_reasoning = ""

    # 拆完关掉开关，后续段落回到「零 LLM」基线
    back_off = default_config(module, tmp_root)
    plugin.set_plugin_config(back_off)
    await plugin.on_config_update("test", {}, "")
    llm_calls_before_rest = len(host.calls_of("llm.generate"))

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
    check("配置热重载后世界书仍可用", result.get("success"), str(result)[:120])

    check("图库/配置段落零新增 llm 调用", len(host.calls_of("llm.generate")) == llm_calls_before_rest,
          f"{llm_calls_before_rest} → {len(host.calls_of('llm.generate'))}")

    # ---- 组件注册（v1.8.0：5 Tool + 4 Command + 14 API = 23）
    components = plugin.get_components()
    names = {c.get("name") for c in components}
    expected_tools = {"search_self_information", "view_all_image", "get_self_image", "get_self_avatar",
                      "verify_self_claim"}
    expected_commands = {"persona_status", "persona_refresh", "persona_gallery", "lorebook_entries"}
    expected_apis = {"lorebook_list", "lorebook_save", "lorebook_delete", "lorebook_toggle", "lorebook_preview",
                     "lorebook_draft", "lorebook_draft_status", "lorebook_summarize", "lorebook_batch_toggle",
                     "gallery_list", "gallery_delete", "gallery_retag", "gallery_upload", "diagnostics"}
    check("组件数=23", len(components) == 23, f"实际 {len(components)}：{sorted(names)}")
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
    check("无 hook 组件（零 hook 世界书）",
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
    check("配置页有世界书节", "lorebook" in (schema.get("sections") or {}), str(sorted((schema.get("sections") or {}))))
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
          plugin._gallery == [] and plugin._infos == [] and plugin._book is None)
    check("卸载不删磁盘世界书", book_path.is_file(), str(book_path))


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
