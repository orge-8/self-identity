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
            return {
                "success": True, "response": self.llm_reply, "reasoning": "", "model": "fake-model",
                "prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200,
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

    # ---- LLM 辅助拆解（v1.6.0：仅管理链路，默认关）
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
    check("开关上限=1500/12", listed_on["llm_assist"]["max_input_chars"] == 1500
          and listed_on["llm_assist"]["max_entries"] == 12, str(listed_on["llm_assist"])[:160])

    too_long = await plugin.api_lorebook_draft(document="夜" * 1501)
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
    drafted = await plugin.api_lorebook_draft(document=doc)
    check("拆解成功返回草稿", drafted.get("ok") and len(drafted["drafts"]) == 1, str(drafted)[:220])
    check("编造摘录被丢弃", drafted.get("rejected") == 1, str(drafted.get("rejected")))
    check("草稿带原文摘录", drafted["drafts"][0]["source_excerpt"] == "小镜在便利店上夜班。",
          str(drafted["drafts"][0])[:200])
    check("用量取宿主实测 token", drafted["usage"]["total_tokens"] == 200, str(drafted.get("usage")))
    check("管理链路才调 llm.generate（1 次）", len(host.calls_of("llm.generate")) == 1,
          f"实际 {len(host.calls_of('llm.generate'))}")
    call_args = host.calls_of("llm.generate")[0]
    check("拆解传 temperature/max_tokens", call_args.get("temperature") == 0.2
          and call_args.get("max_tokens") == 2000, str(call_args)[:200])
    check("prompt 用 document 围栏", "<document>" in str(call_args.get("prompt", "")), str(call_args)[:160])
    check("拆解零新增写盘", not (host.paths.data_dir / "drafts.json").exists()
          and not list(host.paths.data_dir.glob("*draft*")), str(list(host.paths.data_dir.iterdir()))[:200])
    check("草稿未落进世界书", not any(e["title"] == "夜班" for e in (await plugin.api_lorebook_list())["entries"]),
          "拆解 API 不应写 lorebook.json")

    host.llm_reply = "这不是 JSON"
    twice_bad = await plugin.api_lorebook_draft(document=doc)
    check("坏 JSON 报错带 reason", twice_bad.get("ok") is False and twice_bad.get("reason") == "parse_failed",
          str(twice_bad)[:200])
    check("坏 JSON 只补跑 1 次（共 2 次）", len(host.calls_of("llm.generate")) == 3,
          f"实际 {len(host.calls_of('llm.generate'))}")

    host.llm_reply = "[]"
    host.llm_delay = 9.0
    slow = await plugin.api_lorebook_draft(document=doc)
    check("超时返回结构化失败", slow.get("ok") is False and slow.get("reason") == "timeout", str(slow)[:200])
    check("超时文案可操作", "删减" in slow.get("error", "") or "1500" in slow.get("error", ""), str(slow)[:200])
    host.llm_delay = 0.0

    diag_llm = (await plugin.api_diagnostics())["llm_assist"]
    check("诊断暴露 llm 作用域", diag_llm["scope"] == "management_only", str(diag_llm)[:200])
    # calls 只统计**成功拿到回复**的调用：超时与解析失败分别记 timeouts / parse_failures，
    # 不重复计入 calls（否则成本统计会把失败调用也算成有效用量）。
    check("诊断累计 calls/失败分项", diag_llm["stats"]["calls"] == 1
          and diag_llm["stats"]["timeouts"] >= 1 and diag_llm["stats"]["parse_failures"] == 1,
          str(diag_llm["stats"])[:200])
    check("诊断累计 token 取实测值", diag_llm["stats"]["total_tokens"] == 200, str(diag_llm["stats"])[:200])

    # 拆完关掉开关，后续段落回到「零 LLM」基线
    back_off = default_config(module, tmp_root)
    plugin.set_plugin_config(back_off)
    await plugin.on_config_update("test", {}, "")
    llm_calls_before_rest = len(host.calls_of("llm.generate"))

    # ---- WebUI API：图库列表 / 改标签 / 上传 / 删除
    gallery = await plugin.api_gallery_list(page=1)
    check("api 图库列表带缩略图", gallery.get("ok") and gallery["total"] == 2
          and all(i["thumb"].startswith("data:image/") for i in gallery["images"]), str(gallery)[:180])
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

    # ---- 组件注册（v1.6.0：5 Tool + 4 Command + 11 API = 20）
    components = plugin.get_components()
    names = {c.get("name") for c in components}
    expected_tools = {"search_self_information", "view_all_image", "get_self_image", "get_self_avatar",
                      "verify_self_claim"}
    expected_commands = {"persona_status", "persona_refresh", "persona_gallery", "lorebook_entries"}
    expected_apis = {"lorebook_list", "lorebook_save", "lorebook_delete", "lorebook_toggle", "lorebook_preview",
                     "lorebook_draft", "gallery_list", "gallery_delete", "gallery_retag", "gallery_upload",
                     "diagnostics"}
    check("组件数=20", len(components) == 20, f"实际 {len(components)}：{sorted(names)}")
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
