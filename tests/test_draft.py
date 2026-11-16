# -*- coding: utf-8 -*-
"""批量启停测试（v1.8.0 引入，v1.9.0 保留）。

★ 历史说明：本文件原名「LLM 辅助拆解测试」。v1.9.0 整体移除 LLM 辅助
（拆解/摘要/后台 job 全部删掉，改为规则切分导入 + 本地语义检索），
拆解/摘要相关用例随之删除；**批量启停与 LLM 无关**，原样保留。
检索与导入的新用例在 test_search.py / test_import.py。

加载方式与其它测试一致：包式加载，纯模块经包命名空间访问。
"""
# pylint: disable=missing-docstring

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG_NAME = "self_identity_batch_under_test"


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


def _plain_plugin(tmp_path: Path):
    """无 LLM 上下文的插件实例（v1.9.0 全链路零 LLM，ctx 里根本没有 llm）。"""
    plugin = MODULE.create_plugin()
    plugin._set_context(types.SimpleNamespace(
        logger=logging.getLogger("self-identity-batch-test"),
        paths=types.SimpleNamespace(runtime_dir=tmp_path / "runtime", data_dir=tmp_path / "data"),
    ))
    plugin.set_plugin_config({"plugin": {"config_version": MODULE.SUPPORTED_CONFIG_VERSION}})
    asyncio.run(plugin._ensure_lorebook())
    return plugin


# ══════════════════════════════════════════════════════════════ v1.8.0 批量启停


def _batch_plugin(tmp_path: Path):
    plugin = _plain_plugin(tmp_path)

    async def _seed():
        ids = []
        for index in range(3):
            saved = await plugin.api_lorebook_save(entry={
                "title": f"批量{index}", "content": f"鸣澜的设定{index}。", "keys": [f"批量{index}"],
            })
            assert saved["ok"] is True
            ids.append(saved["entry"]["id"])
        return ids

    ids = asyncio.run(_seed())
    return plugin, ids


def test_batch_toggle_changes_enabled_and_persists(tmp_path: Path):
    plugin, ids = _batch_plugin(tmp_path)

    async def _flow():
        result = await plugin.api_lorebook_batch_toggle(entry_ids=ids[:2], enabled=False)
        assert result["ok"] is True
        assert result["changed"] == ids[:2] and result["missing"] == []
        assert result["enabled"] is False
        book = plugin._book
        assert book.find(ids[0]).enabled is False
        assert book.find(ids[1]).enabled is False
        assert book.find(ids[2]).enabled is True  # 未选中的不受影响
        # 重新读盘验证原子写盘真的落盘了（_ensure_lorebook 总是从磁盘重读）
        await plugin._ensure_lorebook()
        assert plugin._book.find(ids[0]).enabled is False

    asyncio.run(_flow())


def test_batch_toggle_reports_missing_not_silent(tmp_path: Path):
    plugin, ids = _batch_plugin(tmp_path)

    async def _flow():
        result = await plugin.api_lorebook_batch_toggle(
            entry_ids=[ids[0], "ghost-id"], enabled=False
        )
        assert result["ok"] is True
        assert result["changed"] == [ids[0]] and result["missing"] == ["ghost-id"]

    asyncio.run(_flow())


def test_batch_toggle_rejects_bad_input(tmp_path: Path):
    plugin, ids = _batch_plugin(tmp_path)

    async def _flow():
        assert (await plugin.api_lorebook_batch_toggle(entry_ids=[], enabled=True))["ok"] is False
        assert (await plugin.api_lorebook_batch_toggle(entry_ids=None, enabled=True))["ok"] is False
        assert (await plugin.api_lorebook_batch_toggle(
            entry_ids=[f"x{i}" for i in range(101)], enabled=True))["ok"] is False
        assert (await plugin.api_lorebook_batch_toggle(
            entry_ids=["ghost-1", "ghost-2"], enabled=True))["ok"] is False
        # 去重：重复 id 只算一次
        dup = await plugin.api_lorebook_batch_toggle(entry_ids=[ids[0], ids[0]], enabled=False)
        assert dup["ok"] is True and dup["changed"] == [ids[0]]

    asyncio.run(_flow())


def test_batch_toggle_single_atomic_write(tmp_path: Path):
    """★ 批量必须一次写盘（不是 N 次单条 toggle）：防半截状态落盘。"""
    plugin, ids = _batch_plugin(tmp_path)
    writes: List[int] = []
    original = plugin._save_book

    async def _counting_save():
        writes.append(1)
        return await original()

    async def _flow():
        plugin._save_book = _counting_save
        result = await plugin.api_lorebook_batch_toggle(entry_ids=ids, enabled=False)
        assert result["ok"] is True and len(result["changed"]) == 3
        assert len(writes) == 1, f"批量 3 条写盘 {len(writes)} 次，应为 1 次"

    asyncio.run(_flow())


def test_batch_toggle_works_without_llm_capability(tmp_path: Path):
    """v1.9.0：ctx 里没有 llm 能力，批量启停照常工作（零 LLM 依赖）。"""
    plugin, ids = _batch_plugin(tmp_path)
    assert not hasattr(plugin._ctx, "llm")

    async def _flow():
        result = await plugin.api_lorebook_batch_toggle(entry_ids=ids, enabled=False)
        assert result["ok"] is True and len(result["changed"]) == 3

    asyncio.run(_flow())


# ══════════════════════════════════════════════════════════════ 声明一致性


def test_webui_json_declares_batch_binding():
    spec = json.loads((PLUGIN_DIR / "webui.json").read_text(encoding="utf-8"))
    page = next(p for p in spec["pages"] if p["id"] == "lorebook")
    batch = page["actions"]["batch_toggle"]
    assert batch["api"] == "lorebook_batch_toggle"
    ids_param = batch["parameters"]["entry_ids"]
    assert ids_param["type"] == "array" and ids_param["required"] is True
    assert ids_param["max_items"] == 100
    assert ids_param["items"] == {"type": "string", "max_length": 64}
    assert batch["parameters"]["enabled"] == {"type": "boolean", "required": True}
    # v1.9.0：LLM 拆解/摘要绑定必须已删除，导入绑定必须存在
    assert "draft" not in page["queries"] and "summarize" not in page["queries"]
    assert "draft_status" not in page["queries"]
    assert page["queries"]["import"]["api"] == "lorebook_import"


def test_lorebook_html_has_batch_ui():
    html = (PLUGIN_DIR / "webui" / "lorebook.html").read_text(encoding="utf-8")
    for element_id in ("si-batch-bar", "si-select-all",
                       "si-selected-count", "si-batch-enable", "si-batch-disable"):
        assert f'id="{element_id}"' in html, f"缺少元素 {element_id}"
    assert "action('batch_toggle'" in html or 'action("batch_toggle"' in html