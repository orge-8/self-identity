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

def _managed_node() -> pathlib.Path | None:
    """托管 Node 的路径（PATH 里没有 node 时的回退）。

    只查 PATH 会让「装了 Node 但不在 PATH」的机器静默 SKIP —— 与假绿同类问题。
    用用户主目录相对探测而不是写死绝对路径：仓库里不留本机用户名，
    多版本并存时取版本号最大的那个。
    """
    root = pathlib.Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
    if not root.is_dir():
        return None
    candidates = sorted(root.glob("*/node.exe"))
    return candidates[-1] if candidates else None


def _find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    managed = _managed_node()
    if managed is not None and managed.is_file():
        return str(managed)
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


# ---------------------------------------------------------------------------
# 1.12.0 方角主题跟随层：只在探测命中时生效，没装主题必须逐像素不变
# ---------------------------------------------------------------------------

_EF_PAGES = ("lorebook", "gallery", "diagnostics")
_EF_GATE = "html[data-ef-page='on']"


def _si_html(page: str) -> str:
    return (PLUGIN_DIR / "webui" / f"{page}.html").read_text(encoding="utf-8")


def _si_style(page: str) -> str:
    return _si_html(page).split("</style>")[0]


def test_radius_calc_never_goes_negative():
    """``calc(var(--si-radius) - Npx)`` 在方角主题下算出负值 = 非法值。

    非法值让整条声明被丢弃，``border-radius`` 不继承 ⇒ 取初始值 0，
    在主题下碰巧仍是方角（隐患非现症）；但令牌为小正值时会静默丢层级差。
    统一 ``max(0px, calc(...))``，两种模式下都是合法值。
    """
    import re

    total = 0
    for page in _EF_PAGES:
        html = _si_html(page)
        assert not re.search(r"border-radius:\s*calc\(var\(--si-radius\)\s*-", html), (
            f"{page}.html 仍有未钳住的负值 calc"
        )
        total += len(re.findall(r"max\(0px, calc\(var\(--si-radius\)", html))
    assert total == 10, f"10 处派生圆角都必须走 max(0px, ...)，实际 {total}"


def test_shape_layer_is_fully_gated():
    """形状跟随层每条规则都必须带门控，否则没装主题时外观会变。"""
    import re

    for page in _EF_PAGES:
        style = _si_style(page)
        assert _EF_GATE in style, f"{page}.html 缺少方角跟随层门控"
        for line in style.splitlines():
            if re.search(r"border-radius:\s*0\s*;", line):
                assert _EF_GATE in line, f"{page}.html 直角声明没门控: {line.strip()}"


def test_no_new_host_component_classes():
    """本轮不得**新增** maibot-* 组件类；既有的 ``maibot-page`` 必须保住。

    宿主组件类**无条件**注入（1.4.8 ``lib/plugin-page-theme.ts:120-130``，与风格、
    与是否装主题都无关），且 ``:133/:137`` 写死 ``.maibot-button{padding:8px 16px}``
    / ``.maibot-card{padding:20px}``。新增控件类会连没装主题时的内边距和字体
    一起改掉，违反「没装主题时保持现在的样子」。

    ⚠ 与 cv_lyric_context 的口径差别：本插件**本来就有** ``maibot-page``
    （``<div class="maibot-page si-root">``），那是既有状态、不是本轮引入，
    删掉它反而会改变现有外观。所以这里断言的是「控件类零新增 + page 类仍在」，
    不是「所有 maibot-* 一律为零」。
    """
    import re

    # 只认 class 属性里的类名，不能把令牌名 var(--maibot-muted) 误判成类
    # （--maibot-muted 是颜色令牌，.maibot-muted 才是类，两者同名不同物）。
    class_attr = re.compile(r"""class\s*=\s*["']([^"']*)["']""")
    control_cls = re.compile(
        r"\bmaibot-(?:button|card|input|select|badge|table|inset|number|muted)\b"
    )
    for page in _EF_PAGES:
        html = _si_html(page)
        classes = " ".join(class_attr.findall(html))
        offenders = control_cls.findall(classes)
        assert not offenders, f"{page}.html 新增了宿主控件类: {sorted(set(offenders))}"
        assert "maibot-page" in classes, (
            f"{page}.html 丢了既有的 maibot-page（底色/字体基线会翻车）"
        )


def test_probe_and_gate_identical_across_pages():
    """★ CSP 禁外链 ⇒ 探测代码只能每页内联一份，副本必须逐字节一致。

    三页各有一份副本。判据以后要调整时漏改一页，那页就静默不跟随主题
    （不报错、只是变回圆角），极难发现。这条断言把「副本同步」变成机器保证。
    同 char-recog 的 test_generated_pages_are_in_sync 思路。
    """
    def probe(page: str) -> str:
        text = _si_html(page)
        start = text.index("/* ---------- 方角主题能力探测")
        end = text.index("document.fonts.ready.then(efDetectSquareTheme)")
        return text[start:end]

    def gated(page: str) -> str:
        text = _si_html(page)
        start = text.index("/* ---- 方角主题跟随层")
        return text[start:text.index("</style>")]

    base_probe, base_gate = probe(_EF_PAGES[0]), gated(_EF_PAGES[0])
    for page in _EF_PAGES[1:]:
        assert probe(page) == base_probe, (
            f"{page}.html 的探测代码与 {_EF_PAGES[0]}.html 不一致，改判据要三页同步"
        )
        assert gated(page) == base_gate, (
            f"{page}.html 的门控 CSS 与 {_EF_PAGES[0]}.html 不一致"
        )


def test_probe_uses_capability_not_brand():
    """探测按能力（界面长什么样），不按品牌。

    宿主不传「装了哪个主题」——装主题时 dashboardStyle 仍是 modern。
    判据 = 圆角令牌归零 + 字体族含宽体拉丁。主题样式随 context 下发
    （初始 srcDoc 里没有），必须监听事件。
    """
    import re

    for page in _EF_PAGES:
        html = _si_html(page)
        for key in ("--maibot-radius", "--maibot-font-body", "maibot:context",
                    "data-ef-page", "removeAttribute", "document.fonts.ready"):
            assert key in html, f"{page}.html 探测缺少要素: {key}"
        assert not re.search(r"(?:dataset|context)\s*(?:\.|\[\s*['\"])dashboardStyle", html), (
            f"{page}.html 不得读 dashboardStyle 判主题品牌"
        )
