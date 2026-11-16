# -*- coding: utf-8 -*-
"""批量启停测试（v1.8.0 引入）。

v1.9.3：文件从 test_draft.py 改名为 test_batch_toggle.py —— LLM 拆解用例
早在 v1.9.0 就删净了，留着 draft 这个名字会让人以为还有拆解功能。
检索与导入的用例在 test_search.py / test_import.py。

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


# ══════════════════════════════════════════════════════════════ v1.10.0 批量保存


def test_batch_save_creates_entries_and_persists(tmp_path: Path):
    """★ 一键入库端到端：批量新建 → 原子落盘 → 重读仍在。"""
    plugin = _plain_plugin(tmp_path)

    async def _flow():
        result = await plugin.api_lorebook_batch_save(entries=[
            {"title": "身高", "content": "168cm", "keys": ["身高"]},
            {"title": "体重", "content": "51kg", "keys": ["体重"], "searchable": True},
            {"title": "长文备查", "content": "夜班的关东煮。" * 40, "searchable": False},
        ])
        assert result["ok"] is True
        assert len(result["saved"]) == 3 and result["failed"] == []
        assert all(entry["source"] == "webui" for entry in result["saved"])
        assert result["saved"][2]["searchable"] is False
        # 重新读盘验证真的落盘了
        await plugin._ensure_lorebook()
        titles = {entry.title for entry in plugin._book.entries}
        assert {"身高", "体重", "长文备查"} <= titles

    asyncio.run(_flow())


def test_batch_save_single_atomic_write(tmp_path: Path):
    """★ 批量保存必须一次写盘（不是 N 次单条 save）：防半截状态落盘。"""
    plugin = _plain_plugin(tmp_path)
    writes: List[int] = []
    original = plugin._save_book

    async def _counting_save():
        writes.append(1)
        return await original()

    async def _flow():
        plugin._save_book = _counting_save
        result = await plugin.api_lorebook_batch_save(entries=[
            {"title": f"条目{i}", "content": f"内容{i}"} for i in range(5)
        ])
        assert result["ok"] is True and len(result["saved"]) == 5
        assert len(writes) == 1, f"批量 5 条写盘 {len(writes)} 次，应为 1 次"

    asyncio.run(_flow())


def test_batch_save_bad_entries_isolated_not_fatal(tmp_path: Path):
    """★ 坏条目进 failed（带原始序号），合法条目照常入库，不整批失败。"""
    plugin = _plain_plugin(tmp_path)

    async def _flow():
        result = await plugin.api_lorebook_batch_save(entries=[
            {"title": "合法甲", "content": "x"},
            {"title": "", "content": "", "keys": []},          # 全空
            "不是对象",                                          # 类型错
            {"title": "带id拒绝", "content": "x", "id": "e1"},  # 批量只收新建
            {"title": "合法乙", "content": "y"},
        ])
        assert result["ok"] is True
        assert [entry["title"] for entry in result["saved"]] == ["合法甲", "合法乙"]
        assert [item["index"] for item in result["failed"]] == [1, 2, 3]
        assert all(item["error"] for item in result["failed"])
        # 全失败才 ok=False
        all_bad = await plugin.api_lorebook_batch_save(entries=[{"title": "", "content": ""}])
        assert all_bad["ok"] is False and len(all_bad["failed"]) == 1

    asyncio.run(_flow())


def test_batch_save_rejects_bad_input_and_limit(tmp_path: Path):
    plugin = _plain_plugin(tmp_path)

    async def _flow():
        assert (await plugin.api_lorebook_batch_save(entries=[]))["ok"] is False
        assert (await plugin.api_lorebook_batch_save(entries=None))["ok"] is False
        over = await plugin.api_lorebook_batch_save(entries=[
            {"title": f"超{i}", "content": "x"} for i in range(MODULE.MAX_IMPORT_ENTRIES + 1)
        ])
        assert over["ok"] is False
        # 恰好上限可以过
        edge = await plugin.api_lorebook_batch_save(entries=[
            {"title": f"顶{i}", "content": "x"} for i in range(MODULE.MAX_IMPORT_ENTRIES)
        ])
        assert edge["ok"] is True and len(edge["saved"]) == MODULE.MAX_IMPORT_ENTRIES

    asyncio.run(_flow())


def test_batch_save_capacity_overflow_reported(tmp_path: Path):
    """★ 超过 MAX_ENTRIES 的部分进 failed（带序号），不静默截断。"""
    plugin = _plain_plugin(tmp_path)

    async def _flow():
        # 先塞到只剩 2 个空位
        fill = MODULE.lorebook_si.MAX_ENTRIES - 2
        for start in range(0, fill, MODULE.MAX_IMPORT_ENTRIES):
            count = min(MODULE.MAX_IMPORT_ENTRIES, fill - start)
            seeded = await plugin.api_lorebook_batch_save(entries=[
                {"title": f"底{i}", "content": "x"} for i in range(start, start + count)
            ])
            assert seeded["ok"] is True
        result = await plugin.api_lorebook_batch_save(entries=[
            {"title": "还能装甲", "content": "x"},
            {"title": "还能装乙", "content": "x"},
            {"title": "装不下丙", "content": "x"},
        ])
        assert result["ok"] is True and len(result["saved"]) == 2
        assert len(result["failed"]) == 1 and result["failed"][0]["index"] == 2
        assert str(MODULE.lorebook_si.MAX_ENTRIES) in result["failed"][0]["error"]
        assert len(plugin._book.entries) == MODULE.lorebook_si.MAX_ENTRIES

    asyncio.run(_flow())


def test_batch_save_write_failure_rolls_back_memory(tmp_path: Path):
    """★ 写盘失败必须回滚内存追加：内存与磁盘不能漂移。"""
    plugin = _plain_plugin(tmp_path)

    async def _flow():
        before = len(plugin._book.entries)

        async def _broken_save():
            return False, "模拟写盘失败"

        plugin._save_book = _broken_save
        result = await plugin.api_lorebook_batch_save(entries=[{"title": "会回滚", "content": "x"}])
        assert result["ok"] is False
        assert len(plugin._book.entries) == before, "写盘失败后内存里多了幽灵条目"

    asyncio.run(_flow())


def test_batch_save_matches_single_save_semantics(tmp_path: Path):
    """★ 批量与单条同一校验口径：同样的脏数据两条路都拒。"""
    plugin = _plain_plugin(tmp_path)

    async def _flow():
        bad = {"title": "超长", "content": "夜" * (MODULE.lorebook_si.MAX_ENTRY_CONTENT_CHARS + 1)}
        single = await plugin.api_lorebook_save(entry=bad)
        assert single["ok"] is False
        batch = await plugin.api_lorebook_batch_save(entries=[bad])
        assert batch["ok"] is False and batch["failed"][0]["error"] == single["error"]
        # 无关键词条目两条路都收（v1.9.0 起标题/正文也参与检索）
        keyless = {"title": "无关键词也能查", "content": "x"}
        assert (await plugin.api_lorebook_save(entry=keyless))["ok"] is True
        assert (await plugin.api_lorebook_batch_save(entries=[keyless]))["ok"] is True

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


def test_webui_json_declares_batch_save_binding():
    """v1.10.0：一键入库绑定必须存在，且 schema 与后端校验口径一致。"""
    spec = json.loads((PLUGIN_DIR / "webui.json").read_text(encoding="utf-8"))
    page = next(p for p in spec["pages"] if p["id"] == "lorebook")
    batch = page["actions"]["batch_save"]
    assert batch["api"] == "lorebook_batch_save"
    entries_param = batch["parameters"]["entries"]
    assert entries_param["type"] == "array" and entries_param["required"] is True
    # 单次上限与后端 MAX_IMPORT_ENTRIES 同值（改一处必须改两处）
    assert entries_param["max_items"] == MODULE.MAX_IMPORT_ENTRIES
    props = entries_param["items"]["properties"]
    single_props = page["actions"]["save"]["parameters"]["entry"]["properties"]
    # 批量条目字段 = 单条字段去掉 id（批量只收新建）
    assert set(props) == set(single_props) - {"id"}
    for name in props:
        assert props[name] == single_props[name], f"字段 {name} 与单条 save 口径漂移"
    # 结构化参数需要声明能力（宿主 WebUIExtension 校验会拒）
    assert "structured_arguments" in spec["required_capabilities"]


def test_lorebook_html_has_draft_batch_save_ui():
    """v1.10.0：草稿区一键入库 UI 必须齐全，且真的调 batch_save。"""
    html = (PLUGIN_DIR / "webui" / "lorebook.html").read_text(encoding="utf-8")
    for element_id in ("si-draft-bar", "si-draft-select-all", "si-draft-selected",
                       "si-draft-save-all", "si-draft-progress"):
        assert f'id="{element_id}"' in html, f"缺少元素 {element_id}"
    assert "action('batch_save'" in html or 'action("batch_save"' in html
    # 分片双约束必须都在（只按条数分片会在长文场景撞宿主 64KiB 参数墙）
    assert "BATCH_MAX_ENTRIES" in html and "BATCH_SAFE_BYTES" in html
    # 编辑器打开必须滚入视野（用户痛点：点编辑后还要手动滚下去找保存）
    assert "scrollIntoView" in html