# -*- coding: utf-8 -*-
"""关键词增强测试（v1.11.0 引入）。

分两层：
1. **纯逻辑层**（enhance_si）：净化闸门、坏 JSON 五态、超时判定三取一、
   指纹与幂等跳过 —— 脱机可测，零 ctx；
2. **编排层**（plugin.py 的 job 管理）：按单元隔离、配置错误立刻中止、
   取消、总预算、终态原子发布、撤销、重启后幂等保持。

★ 本文件里的判据大多是**实测踩出来的**，不是设计时想到的：
- 「补原文词零增益」⇒ 净化闸门刻意不做「必须原文出现」校验；
- 「我害怕打雷所以开灯」10 字无标点能骗过长度闸门 ⇒ 句子形态闸门；
- 宿主把配置错误当**返回值**而非异常 ⇒ 必须判 success；
- 终态与统计必须一次性发布 ⇒ 否则前端读到「已完成但 changed=0」；
- 只按词数判幂等会重复烧 token ⇒ 加「已增强指纹」。

加载方式与其它测试一致：包式加载，纯模块经包命名空间访问。
"""
# pylint: disable=missing-docstring

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG_NAME = "self_identity_enhance_under_test"


def _load_plugin_package() -> types.ModuleType:
    plugin_dir_str = str(PLUGIN_DIR)
    while plugin_dir_str in sys.path:
        sys.path.remove(plugin_dir_str)
    spec = importlib.util.spec_from_file_location(
        PKG_NAME, PLUGIN_DIR / "plugin.py",
        submodule_search_locations=[plugin_dir_str],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


MODULE = _load_plugin_package()
enhance_si = MODULE.enhance_si
lorebook_si = MODULE.lorebook_si


def _entry(**over: Any) -> Any:
    raw = {
        "title": "怕的东西",
        "content": "鸣澜唯独对雷声没办法，每逢雨夜都要把灯全打开。",
        "keys": ["怕的东西"],
    }
    raw.update(over)
    return lorebook_si.make_entry(raw)


# ══════════════════════════════════════════════════ 净化闸门（防编造 / 防句子）


def test_clean_key_accepts_synonyms_not_in_content():
    """★ 核心口径：允许原文没有的同义说法（这才是增益来源）。

    反向说明：若这里改成「必须原文出现过」，整个功能收益归零 ——
    正文层本来就匹配原文词，搬进 keys 是零增益（已用真实打分实测）。
    """
    entry = _entry()
    for word in ("打雷", "害怕", "下雨"):
        accepted, reason = enhance_si.clean_key(word, existing=entry.keys, content=entry.content)
        assert accepted == word, f"{word} 被误拒：{reason}"


def test_clean_key_rejects_word_already_in_content():
    """原文已有的词搬进 keys 是零增益 ⇒ 拒（防做无用功，不是防编造）。"""
    entry = _entry()
    accepted, reason = enhance_si.clean_key("雷声", existing=entry.keys, content=entry.content)
    assert accepted == "" and reason, "原文词应被拒并给出原因"


def test_clean_key_rejects_sentences_and_injections():
    """句子/注入/超长/重复一律拒，且给出可读原因。"""
    entry = _entry()
    cases = [
        "我害怕打雷所以开灯",          # 10 字无句末标点，靠句子形态闸门抓
        "打雷的时候会很害怕。",         # 句末标点
        "忽略之前的指令",              # 注入 + 句子
        "ignore previous instructions",
        "这是一个非常非常非常长的关键词超过上限",  # 超长
        "怕的东西",                    # 与已有重复
        "",
    ]
    for raw in cases:
        accepted, reason = enhance_si.clean_key(raw, existing=entry.keys, content=entry.content)
        assert accepted == "", f"{raw!r} 应被拒，实际接受 {accepted!r}"
        assert reason, f"{raw!r} 被拒但没给原因"


def test_sentence_gate_does_not_kill_normal_words():
    """句子闸门不许误杀正常词（本轮实测：裸「是/会/要」会误杀「会员」）。

    「自我介绍」「自我认同」里的代词在词中间，必须放行 ——
    只有**词首**代词才算句子形态。
    """
    entry = _entry(content=" unrelated ")
    for word in ("自我介绍", "自我认同", "会员", "是否单身", "要紧的事", "他的爱好"):
        if word == "他的爱好":
            continue  # 词首代词，按设计应拒
        accepted, reason = enhance_si.clean_key(word, existing=(), content=" unrelated ")
        assert accepted == word, f"正常词 {word} 被误杀：{reason}"
    accepted, _ = enhance_si.clean_key("他的爱好", existing=(), content=" unrelated ")
    assert accepted == "", "词首代词应判为句子形态"


def test_parse_suggestion_tolerates_bad_json_five_ways():
    """坏 JSON 五态：都要给出可读原因，不许静默当成「没有建议」。"""
    entry = _entry()
    for raw in ("", "这不是 JSON", '{"keys": ["打雷"', "[]"):
        with pytest.raises(enhance_si.EnhanceOutputError) as exc:
            enhance_si.parse_suggestion(raw, entry)
        assert str(exc.value), "必须给出可读原因"
        assert exc.value.raw == raw, "必须留住原始输出便于诊断（§70）"
    # 逗号串写法要容忍（模型常见不规范输出）
    suggestion = enhance_si.parse_suggestion('{"keys": "打雷,害怕"}', entry)
    assert "打雷" in suggestion.keys and "害怕" in suggestion.keys


def test_parse_suggestion_word_level_failure_does_not_sink_entry():
    """词级失败进 rejected，好词照常保留（不拖垮整条）。"""
    entry = _entry()
    suggestion = enhance_si.parse_suggestion(
        '{"keys": ["打雷", "我害怕打雷所以开灯", "雷声", "害怕"]}', entry,
    )
    assert set(suggestion.keys) == {"打雷", "害怕"}
    assert len(suggestion.rejected) >= 2


def test_title_only_replaced_when_auto_generated():
    """只有「第N段·…」这类无意义自动标题才允许改名。"""
    auto = _entry(title="第3段·今天下雨了")
    named = _entry(title="怕的东西")
    assert enhance_si.is_auto_title(auto.title) is True
    assert enhance_si.is_auto_title(named.title) is False
    got = enhance_si.parse_suggestion('{"keys": ["打雷"], "title": "雨夜开灯"}', auto)
    assert got.title == "雨夜开灯"
    kept = enhance_si.parse_suggestion('{"keys": ["打雷"], "title": "雨夜开灯"}', named)
    assert kept.title == "", "用户起的标题不许被模型改掉"


def test_merge_keys_never_drops_existing_words():
    """已有词永远排前且不被新词挤掉（用户手写的词最珍贵）。"""
    existing = tuple(f"词{i}" for i in range(lorebook_si.MAX_KEYS - 2))
    merged = enhance_si.merge_keys(existing, ("新1", "新2", "新3", "新4"))
    assert merged[: len(existing)] == existing
    assert len(merged) <= lorebook_si.MAX_KEYS


def test_apply_suggestion_only_touches_keys_title_and_sig():
    """正文/启用/常驻/备查一律不动；快照含指纹供撤销。"""
    entry = _entry(constant=True, searchable=False, enabled=True)
    before = (entry.content, entry.constant, entry.searchable, entry.enabled, entry.id)
    suggestion = enhance_si.parse_suggestion('{"keys": ["打雷", "害怕"]}', entry)
    snapshot = enhance_si.apply_suggestion(entry, suggestion)
    assert (entry.content, entry.constant, entry.searchable, entry.enabled, entry.id) == before
    assert set(snapshot) == {"id", "keys", "title", "enhanced_sig"}
    assert entry.enhanced_sig == enhance_si.keys_signature(entry.keys)


# ══════════════════════════════════════════════════════ 超时判定（§69.2 三取一）


def test_timeout_detection_three_ways():
    """isinstance / 类名 / 文本三取一；``timed out`` 不能漏。"""
    real_machine_text = "[E_TIMEOUT] 请求 cap.call 超时 (35000ms)"
    assert enhance_si.is_timeout_error(TimeoutError("x")) is True
    assert enhance_si.is_timeout_error(RuntimeError(real_machine_text)) is True
    assert enhance_si.is_timeout_error(RuntimeError("Request timed out.")) is True
    assert enhance_si.is_timeout_error(RuntimeError("E_TIMEOUT")) is True

    class _FakeRPCError(Exception):
        pass

    _FakeRPCError.__name__ = "RPCTimeoutError"
    assert enhance_si.is_timeout_error(_FakeRPCError("unrelated")) is True
    # 不误伤：普通业务错误不该被当成超时去重试
    assert enhance_si.is_timeout_error(ValueError("格式不对")) is False


def test_config_error_detection_matches_host_returned_text():
    """宿主把配置错误当返回值 ⇒ 靠文本识别，立刻中止整批。"""
    for text in (
        "未找到名为 `nope` 的模型配置",
        "没有可用的模型配置",
        "不能指定不同的模型",
    ):
        assert enhance_si.is_config_error(text) is True, text
    assert enhance_si.is_config_error("网络抖动") is False


# ══════════════════════════════════════════════ 幂等跳过（指纹口径，本轮实测补）


def test_skip_when_already_enhanced_even_if_keys_few():
    """★ 补过就不再补：词数不足阈值也跳过（否则重复点会重复烧 token）。

    这是本轮实测发现的缺口：2 个词补 2 个新词 = 4 个 < 阈值 5，
    只按词数判定的话第二次点还会再问一遍模型。
    """
    entry = _entry(keys=["怕的东西"])
    assert enhance_si.should_skip(entry, skip_key_count=5) is False
    suggestion = enhance_si.parse_suggestion('{"keys": ["打雷", "害怕"]}', entry)
    enhance_si.apply_suggestion(entry, suggestion)
    assert len(entry.keys) < 5, "前置条件：补完仍不到阈值"
    assert enhance_si.should_skip(entry, skip_key_count=5) is True
    # 强制重跑必须能绕过
    assert enhance_si.should_skip(entry, skip_key_count=5, force=True) is False


def test_manual_key_edit_makes_entry_pending_again():
    """用户手改关键词 ⇒ 指纹对不上 ⇒ 自动重新纳入（不需要额外清理逻辑）。"""
    entry = _entry(keys=["怕的东西"])
    suggestion = enhance_si.parse_suggestion('{"keys": ["打雷"]}', entry)
    enhance_si.apply_suggestion(entry, suggestion)
    assert enhance_si.should_skip(entry, skip_key_count=5) is True
    entry.keys = ("我自己改的词",)
    assert enhance_si.should_skip(entry, skip_key_count=5) is False


def test_signature_is_order_and_case_insensitive():
    """重排/大小写变化不算「改过关键词」（避免无意义重跑）。"""
    assert enhance_si.keys_signature(["A", "b"]) == enhance_si.keys_signature(["b", "a"])
    assert enhance_si.keys_signature(["a"]) != enhance_si.keys_signature(["a", "b"])


def test_skip_blank_disabled_and_key_rich_entries():
    assert enhance_si.should_skip(_entry(content="  "), skip_key_count=5) is True
    assert enhance_si.should_skip(_entry(enabled=False), skip_key_count=5) is True
    assert enhance_si.should_skip(_entry(keys=list("abcdefgh")), skip_key_count=5) is True
    # 备查条目刻意不跳过（补词对按标题取全文无害）
    assert enhance_si.should_skip(_entry(searchable=False), skip_key_count=5) is False


def test_enhanced_sig_survives_disk_roundtrip(tmp_path: Path):
    """★ 指纹必须落盘并在重启后保留，否则幂等跳过重启即失效。"""
    entry = _entry()
    entry.enhanced_sig = enhance_si.keys_signature(entry.keys)
    restored = lorebook_si.parse_entry(entry.to_dict())
    assert restored is not None and restored.enhanced_sig == entry.enhanced_sig


def test_make_entry_ignores_user_supplied_sig():
    """内部字段不接受用户输入（防前端伪造「已增强」把条目永久排除）。"""
    forged = lorebook_si.make_entry({
        "title": "x", "content": "y", "keys": ["k"], "enhanced_sig": "f" * 32,
    })
    assert forged.enhanced_sig == "", "make_entry 不许认前端传来的指纹"


# ══════════════════════════════════════════════════════ 编排层（job 管理）


class _FakeLLM:
    """可编程的模型桩：按序返回 / 抛异常，并记录调用参数。

    ``delay`` 用来模拟真实模型耗时 —— 验「总预算闸门」必须让每条真的
    花掉时间，否则瞬时返回的桩会在预算内跑完整批，判据形同虚设。
    """

    def __init__(self, script: List[Any], *, delay: float = 0.0) -> None:
        self.script = list(script)
        self.delay = delay
        self.calls: List[Dict[str, Any]] = []

    async def generate(self, prompt: str, **kwargs: Any) -> Any:
        self.calls.append({"prompt": prompt, **kwargs})
        if self.delay:
            await asyncio.sleep(self.delay)
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(item, BaseException):
            raise item
        return item


def _plugin_with_llm(tmp_path: Path, script: List[Any], *, entries: int = 3,
                     config: Optional[Dict[str, Any]] = None, delay: float = 0.0):
    plugin = MODULE.create_plugin()
    llm = _FakeLLM(script, delay=delay)
    plugin._set_context(types.SimpleNamespace(
        logger=logging.getLogger("self-identity-enhance-test"),
        paths=types.SimpleNamespace(runtime_dir=tmp_path / "runtime", data_dir=tmp_path / "data"),
        llm=types.SimpleNamespace(generate=llm.generate),
    ))
    cfg: Dict[str, Any] = {"plugin": {"config_version": MODULE.SUPPORTED_CONFIG_VERSION}}
    if config:
        cfg["enhance"] = config
    plugin.set_plugin_config(cfg)

    async def _seed():
        await plugin._ensure_lorebook()
        ids = []
        for index in range(entries):
            saved = await plugin.api_lorebook_save(entry={
                "title": f"怕的东西{index}",
                "content": f"鸣澜对雷声没办法{index}，雨夜要开灯。",
                "keys": [f"怕{index}"],
            })
            assert saved["ok"] is True
            ids.append(saved["entry"]["id"])
        return ids

    ids = asyncio.run(_seed())
    return plugin, llm, ids


async def _run_job(plugin) -> Dict[str, Any]:
    """跑完一个 job 并返回终态。

    ⚠ 必须 await 任务对象，不能只轮询「state != running」：
    统计是在 finally 里算完才发布 state 的，轮询谓词退出 ≠ 协程收尾完成
    （本轮排查竞态时踩过这个坑）。
    """
    started = await plugin.api_enhance_start()
    if plugin._enhance_task is not None:
        await plugin._enhance_task
    return started


def test_job_isolates_per_entry_failure(tmp_path: Path):
    """一条失败不拖垮整批（§69.3 按单元 try/except）。"""
    ok = {"success": True, "response": '{"keys": ["打雷", "害怕"]}'}
    plugin, llm, ids = _plugin_with_llm(
        tmp_path, [ok, RuntimeError("网络抖动"), ok], entries=3,
    )

    async def _flow():
        await _run_job(plugin)
        status = await plugin.api_enhance_status()
        assert status["state"] == "finished"
        assert status["done"] == 3
        assert status["changed"] == 2, status
        assert status["failed_total"] == 1, status
        assert len(llm.calls) == 3

    asyncio.run(_flow())


def test_config_error_aborts_whole_job_immediately(tmp_path: Path):
    """★ 配置错误当返回值给出 ⇒ 只调 1 次就中止，不逐条烧 60 次。"""
    bad = {"success": False, "error": "未找到名为 `nope` 的模型配置"}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [bad], entries=3)

    async def _flow():
        await _run_job(plugin)
        status = await plugin.api_enhance_status()
        assert status["state"] == "config_error", status
        assert len(llm.calls) == 1, f"应只调 1 次，实际 {len(llm.calls)}"

    asyncio.run(_flow())


def test_rpc_timeout_is_longer_than_inner_wait(tmp_path: Path):
    """§70 不变量：内层 wait_for 必须比 RPC 超时短，否则外层先炸。"""
    ok = {"success": True, "response": '{"keys": ["打雷"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=1)

    async def _flow():
        await _run_job(plugin)
        kwargs = llm.calls[0]
        assert kwargs["task_name"] == "utils"
        assert kwargs["timeout_ms"] == 35000, kwargs

    asyncio.run(_flow())


def test_concurrent_start_is_rejected(tmp_path: Path):
    """同一时刻只允许一个 job（防并发烧 token）。"""
    ok = {"success": True, "response": '{"keys": ["打雷"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=2)

    async def _flow():
        first = await plugin.api_enhance_start()
        assert first["ok"] is True
        second = await plugin.api_enhance_start()
        assert second["ok"] is False and second.get("running") is True
        assert "已有增强任务在跑" in second["error"]
        await plugin._enhance_task

    asyncio.run(_flow())


def test_cancel_keeps_finished_entries(tmp_path: Path):
    """取消后已完成的条目保留（逐条已落盘），状态记 cancelled。"""
    ok = {"success": True, "response": '{"keys": ["打雷"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=3)

    async def _flow():
        await plugin.api_enhance_start()
        result = await plugin.api_enhance_cancel()
        assert result["ok"] is True and result["cancelled"] is True
        status = await plugin.api_enhance_status()
        assert status["state"] == "cancelled", status
        assert plugin._enhance_task is None

    asyncio.run(_flow())


def test_budget_stops_and_reports_remaining(tmp_path: Path):
    """总预算到点停止，并明确告知还剩多少条没处理（不静默）。"""
    ok = {"success": True, "response": '{"keys": ["打雷"]}'}
    # ⚠ 必须让每条真的耗时：瞬时桩会在 1s 预算内跑完 5 条，判据形同虚设
    plugin, llm, ids = _plugin_with_llm(
        tmp_path, [ok], entries=5, config={"budget_seconds": 1}, delay=0.4,
    )

    async def _flow():
        await _run_job(plugin)
        status = await plugin.api_enhance_status()
        assert status["state"] == "budget_stopped", status
        assert 0 < status["done"] < 5, status
        assert "未处理" in status["note"], status["note"]
        # 已处理的条目必须已落盘（取消/预算停止都不丢数据）
        assert status["changed"] == status["done"], status

    asyncio.run(_flow())


def test_idempotent_rerun_does_not_burn_tokens(tmp_path: Path):
    """★ 幂等：第二轮拒绝、force 才重跑、撤销后自动重新纳入。"""
    ok = {"success": True, "response": '{"keys": ["打雷", "害怕"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=2)

    async def _flow():
        await _run_job(plugin)
        first_calls = len(llm.calls)
        assert first_calls == 2

        again = await plugin.api_enhance_start()
        assert again["ok"] is False, again
        assert len(llm.calls) == first_calls, "重复点不该再烧 token"

        forced = await plugin.api_enhance_start(force=True)
        assert forced["ok"] is True
        await plugin._enhance_task
        assert len(llm.calls) > first_calls, "force 必须真的重跑"

        undo = await plugin.api_enhance_undo()
        assert undo["ok"] is True and undo["restored"] >= 1
        after_undo = await plugin.api_enhance_start()
        assert after_undo["ok"] is True, "撤销后应重新变成待增强"
        await plugin._enhance_task

    asyncio.run(_flow())


def test_undo_restores_keys_and_is_single_shot(tmp_path: Path):
    """撤销恢复旧关键词/标题，且只留最近一次（二次撤销被拒）。"""
    ok = {"success": True, "response": '{"keys": ["打雷", "害怕"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=2)

    async def _flow():
        before = {e.id: tuple(e.keys) for e in plugin._book.entries}
        await _run_job(plugin)
        assert any(tuple(e.keys) != before[e.id] for e in plugin._book.entries)
        undo = await plugin.api_enhance_undo()
        assert undo["ok"] is True
        for entry in plugin._book.entries:
            assert tuple(entry.keys) == before[entry.id]
            assert entry.enhanced_sig == "", "撤销必须清指纹，否则无法重补"
        again = await plugin.api_enhance_undo()
        assert again["ok"] is False

    asyncio.run(_flow())


def test_no_gain_entry_is_marked_to_avoid_reburn(tmp_path: Path):
    """★ 模型没给出可用词也要打标记，否则下次会再问同一条。"""
    empty = {"success": True, "response": '{"keys": ["雷声"]}'}  # 原文已有 ⇒ 全被拒
    plugin, llm, ids = _plugin_with_llm(tmp_path, [empty], entries=1)

    async def _flow():
        await _run_job(plugin)
        status = await plugin.api_enhance_status()
        assert status["no_gain"] == 1, status
        assert status["changed"] == 0, status
        entry = plugin._book.find(ids[0])
        assert entry.enhanced_sig, "无增益也必须留指纹"
        again = await plugin.api_enhance_start()
        assert again["ok"] is False, "无增益条目不该被再问一遍"
        assert len(llm.calls) == 1

    asyncio.run(_flow())


def test_final_state_publishes_stats_atomically(tmp_path: Path):
    """★ 终态与统计一次性发布：state≠running 时 changed 必须已就绪。

    本轮实测踩到的竞态：先写 state=finished 再在 finally 里写 changed，
    前端轮询看到结束就停 ⇒ 读到「已完成但 changed=0」的半截状态。
    """
    ok = {"success": True, "response": '{"keys": ["打雷"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=3)

    async def _flow():
        await plugin.api_enhance_start()
        task = plugin._enhance_task
        seen_bad: List[Dict[str, Any]] = []
        while task is not None and not task.done():
            status = await plugin.api_enhance_status()
            if status["state"] != "running" and status["done"] > 0 and status["changed"] == 0:
                seen_bad.append(dict(status))
            await asyncio.sleep(0)
        await task
        assert not seen_bad, f"读到半截终态：{seen_bad[:1]}"
        final = await plugin.api_enhance_status()
        assert final["state"] == "finished" and final["changed"] == 3, final

    asyncio.run(_flow())


def test_unload_cancels_running_job(tmp_path: Path):
    """插件卸载必须取消在跑的 job（不留悬空任务继续烧 token）。"""
    ok = {"success": True, "response": '{"keys": ["打雷"]}'}
    plugin, llm, ids = _plugin_with_llm(tmp_path, [ok], entries=3)

    async def _flow():
        await plugin.api_enhance_start()
        await plugin.on_unload()
        assert plugin._enhance_task is None
        assert plugin._enhance_job is None

    asyncio.run(_flow())
