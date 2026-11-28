"""前端增强面板判据的**反向验证**（变异测试）。

为什么必须有这一步：新写的用例「全部通过」不等于它有判别力。
只有把对应缺陷注入回去、确认用例真的会红，才算这条判据立住了。
本轮实测教训：M1（撤销提示被刷新擦掉）连续三次「MISSED」，
根因不是产品有问题，而是①用例初始态明细为空 ②变异体只在前面
多加一句、末尾正确写入仍在 —— 变异必须还原**缺陷的真实形态**。

运行：python tests/mutation_check_webui.py
退出码 0 = 全部变异都被捕获；非 0 = 有判据没有判别力，必须修用例。
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
PAGE = ROOT / "webui" / "lorebook.html"
SUITE = ROOT / "tests" / "test_webui_enhance.js"


def _resolve_node() -> pathlib.Path:
    """变异测试用的 Node：托管目录优先，其次 PATH，最后留一个必定失败的占位。

    用主目录相对探测，仓库里不留本机用户名与绝对路径。
    """
    root = pathlib.Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
    if root.is_dir():
        hits = sorted(root.glob("*/node.exe"))
        if hits:
            return hits[-1]
    found = shutil.which("node")
    if found:
        return pathlib.Path(found)
    return pathlib.Path("node-not-found")


NODE = _resolve_node()

# 撤销提示：正确形态是「所有刷新之后再写」
UNDO_GOOD = """      return pollEnhance(false).then(load).then(function () {
        var note = '已撤销：恢复 ' + (Number(data.restored) || 0) + ' 条的关键词与标题';
        var detail = $('si-enh-detail');
        text(detail, detail.textContent ? detail.textContent + '\\n· ' + note : note);
        if ((data.missing || []).length) {"""
UNDO_BAD = """      text($('si-enh-detail'), '已撤销：恢复 ' + (Number(data.restored) || 0) + ' 条的关键词与标题');
      return pollEnhance(false).then(load).then(function () {
        if ((data.missing || []).length) {"""

MUTATIONS = [
    (
        "M1 撤销提示写在刷新之前（会被 renderEnhanceStatus/clearFail 擦掉）",
        UNDO_GOOD,
        UNDO_BAD,
    ),
    (
        "M2 启动后不立即渲染 running（徽标停在「未运行」与按钮自相矛盾）",
        "        renderEnhanceStatus({\n          ok: true, running: true, state: 'running',",
        "        if (false) renderEnhanceStatus({\n          ok: true, running: true, state: 'running',",
    ),
    (
        "M3 轮询失败无限重试（通道已死仍一直打空请求）",
        "if (state.enhanceFails >= ENHANCE_MAX_FAILS) {",
        "if (false) {",
    ),
    (
        "M4 终态后仍继续轮询（停不下来）",
        "if (running) { scheduleEnhancePoll(); return true; }",
        "scheduleEnhancePoll(); if (running) { return true; }",
    ),
    (
        "M5 用户在确认弹窗点取消也弹红条",
        "if (!isUserCancelled(error)) fail(error.message || error);\n"
        "      }).then(function () {\n"
        "        state.enhanceBusy = false;\n"
        "        updateEnhanceButtons();\n"
        "      });\n  }\n\n  function cancelEnhance",
        "fail(error.message || error);\n"
        "      }).then(function () {\n"
        "        state.enhanceBusy = false;\n"
        "        updateEnhanceButtons();\n"
        "      });\n  }\n\n  function cancelEnhance",
    ),
    (
        "M6 前端自己传 confirmed（宿主按未声明参数拒绝 422）",
        "window.maibot.action('enhance_start', { force: $('si-enh-force').checked })",
        "window.maibot.action('enhance_start', { force: $('si-enh-force').checked, confirmed: true })",
    ),
    (
        "M7 查询失败后把状态改成 idle（诱导用户重复触发烧 token）",
        "        updateEnhanceButtons();\n"
        "        fail('增强进度查询连续失败，已停止刷新。请点「刷新」重试；若插件已重载，任务可能已终止。');",
        "        state.enhanceState = 'idle';\n"
        "        updateEnhanceButtons();\n"
        "        fail('增强进度查询连续失败，已停止刷新。请点「刷新」重试；若插件已重载，任务可能已终止。');",
    ),
    (
        "M8 初始化不接管在跑的 job（刷新页面后进度丢失）",
        "    return pollEnhance(false).then(function () { return load(); });",
        "    return load();",
    ),
]


def run_suite() -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(NODE), str(SUITE)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
    )


def main() -> int:
    original = PAGE.read_text(encoding="utf-8")
    if not NODE.is_file():
        print(f"找不到 Node：{NODE}")
        return 2

    baseline = run_suite()
    if baseline.returncode != 0:
        print("基线未通过，先修用例/实现再做反向验证：")
        print(baseline.stdout[-2000:])
        return 2
    print("基线：全部通过\n")

    missed: list[str] = []
    try:
        for name, good, bad in MUTATIONS:
            if good not in original:
                missed.append(f"{name}（锚点未命中，无法注入）")
                print(f"SKIP  {name} —— 锚点未命中")
                continue
            PAGE.write_text(original.replace(good, bad, 1), encoding="utf-8")
            result = run_suite()
            caught = result.returncode != 0
            print(f"{'CAUGHT' if caught else 'MISSED'}  {name}")
            for line in (result.stdout or "").splitlines():
                if line.strip().startswith("✗"):
                    print(f"        {line.strip()}")
                    break
            if not caught:
                missed.append(name)
    finally:
        PAGE.write_text(original, encoding="utf-8")
        print("\n已还原 webui/lorebook.html")

    restored = run_suite()
    if restored.returncode != 0:
        print("还原后基线不通过（还原有误！）")
        return 2

    if missed:
        print(f"\n有 {len(missed)} 条判据没有判别力，必须修用例：")
        for item in missed:
            print(f"  ✗ {item}")
        return 1
    print(f"\n{len(MUTATIONS)} 项变异全部被捕获，前端判据有判别力")
    return 0


if __name__ == "__main__":
    sys.exit(main())
