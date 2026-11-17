"""把「前端行为回归」与「反向验证」接进门禁入口（gate.sh → pytest）。

背景：devkit 的 `run_gates.py` 只认四步（check_plugin / contracts / smoke_test / pytest），
不认识 Node 测试与变异脚本。devkit 是**跨插件共享工具**，为一个插件改它不合适；
所以这里用 pytest 用例做桥接 —— 门禁跑 pytest 时自然覆盖到，不需要动 devkit。

两档设计（刻意的）：

- **前端行为回归**：默认跑。Node 直跑、零依赖、秒级；缺 Node 记 SKIP（不算缺陷）。
- **反向验证（变异测试）**：默认 SKIP，需显式 `SI_RUN_MUTATION=1` 才跑。
  为什么默认不跑：变异脚本会**临时改写源码**再还原，耗时分把钟；
  若在全量 pytest 里被 `-x` 提前中断或被 Ctrl+C 打断，可能留下变异体污染源码
  （本轮真踩过一次「上一次调试的 MUTANT 字符串残留在 lorebook.html」）。
  把它做成 opt-in，交付前显式跑一次，既不拖慢日常门禁也不冒污染风险。

交付口径：`SI_RUN_MUTATION=1 python -m pytest tests/test_frontend_gate.py -q`
必须全绿（后端 14 项 + 前端 8 项变异全部 CAUGHT）才算判据立住。
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

import pytest

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]
TESTS_DIR = PLUGIN_DIR / "tests"

#: 托管 Node 的绝对路径（PATH 里没有 node 时的回退）。
#: 只查 PATH 会让「装了 Node 但不在 PATH」的机器静默 SKIP —— 与假绿同类问题。
_MANAGED_NODE = pathlib.Path(
    r"C:/Users/38160/.workbuddy/binaries/node/versions/22.22.2-6/node.exe"
)


def _find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    if _MANAGED_NODE.is_file():
        return str(_MANAGED_NODE)
    return None


def test_webui_enhance_frontend_behaviour():
    """前端 53 项行为断言（并发上限 / 终态停轮询 / 取消不弹红条 / 撤销提示不被擦掉…）。

    用最小 DOM/maibot 桥 shim 在 Node 里直跑页面**同一份代码**，
    不是把逻辑抄一遍到测试里（抄一遍就测不到真实页面了）。
    """
    node = _find_node()
    if node is None:
        pytest.skip("找不到 Node（PATH 与托管路径都没有），前端行为回归未跑")
    script = TESTS_DIR / "test_webui_enhance.js"
    assert script.is_file(), f"前端行为用例不见了：{script}"
    result = subprocess.run(
        [node, str(script)],
        cwd=str(PLUGIN_DIR), capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, (
        "前端行为回归失败：\n" + (result.stdout or "")[-3000:] + (result.stderr or "")[-1500:]
    )


@pytest.mark.skipif(
    os.environ.get("SI_RUN_MUTATION") != "1",
    reason="反向验证默认不跑（会临时改写源码、耗时分把钟）；交付前用 SI_RUN_MUTATION=1 显式跑",
)
@pytest.mark.parametrize(
    "script_name, expected",
    [("mutation_check_enhance.py", 16), ("mutation_check_webui.py", 8)],
)
def test_mutation_checks_all_caught(script_name: str, expected: int):
    """★ 判据的判别力：把缺陷按真实形态注入回去，用例必须真的会红。

    「用例全绿」不等于有判别力 —— 空变异、只多加一句而保留正确写入的变异，
    都会 MISSED。退出码非 0 即表示有判据立不住，必须修用例而不是放行。
    """
    script = TESTS_DIR / script_name
    assert script.is_file(), f"反向验证脚本不见了：{script}"
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(PLUGIN_DIR), capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    out = (result.stdout or "") + (result.stderr or "")
    assert result.returncode == 0, f"{script_name} 有判据没有判别力：\n{out[-3500:]}"
    assert "MISSED" not in out, f"{script_name} 存在未被捕获的变异：\n{out[-3500:]}"
    assert "锚点未命中" not in out, f"{script_name} 有变异锚点失效（源码已变，锚点要跟着更新）：\n{out[-3500:]}"
    assert f"{expected} 项变异全部被捕获" in out, (
        f"{script_name} 的变异条数与预期 {expected} 不符（新增判据要同步这里的数字）：\n{out[-2000:]}"
    )
