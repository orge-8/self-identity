"""增强链路后端判据的**反向验证**（变异测试）。

「用例全绿」不等于有判别力。把对应缺陷注入回去、确认用例真的会红，
这条判据才算立住。本轮多处判据正是这样被证明有效的。

运行：python tests/mutation_check_enhance.py
退出码 0 = 全部变异被捕获；非 0 = 有判据没有判别力，必须修用例。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _resolve_python() -> pathlib.Path:
    """变异测试用的解释器：优先托管 env（依赖齐全），否则回退当前解释器。

    用主目录相对探测，仓库里不留本机用户名与绝对路径。
    """
    envs = pathlib.Path.home() / ".workbuddy" / "binaries" / "python" / "envs"
    if envs.is_dir():
        hits = sorted(envs.glob("self-identity*/Scripts/python.exe"))
        if hits:
            return hits[-1]
    return pathlib.Path(sys.executable)


PYTHON = _resolve_python()
#: 两套用例都要跑：纯逻辑/编排在 test_enhance，AST 守卫在 test_audit。
#: （只跑 test_enhance 的话，守卫类判据的变异会全部 MISSED。）
SUITES = ("tests/test_enhance.py", "tests/test_audit.py")

ENHANCE = ROOT / "enhance_si.py"
PLUGIN = ROOT / "plugin.py"
LOREBOOK = ROOT / "lorebook_si.py"

MUTATIONS = [
    (
        "N1 幂等只看词数（补过的条目会被重复烧 token）",
        ENHANCE,
        "    if signature and signature == keys_signature(keys):\n        return True\n",
        "",
    ),
    (
        "N2 无增益不打指纹（下次会再问同一条）",
        PLUGIN,
        "                previous_sig = target.enhanced_sig\n"
        "                target.enhanced_sig = enhance_si.keys_signature(target.keys)\n",
        "                previous_sig = target.enhanced_sig\n",
    ),
    (
        "N3 读盘不保留指纹（重启后幂等失效）",
        LOREBOOK,
        "        entry.enhanced_sig = str(raw.get(\"enhanced_sig\") or \"\")[:64]\n",
        "",
    ),
    (
        "N4 撤销不回填指纹（撤销后无法重补）",
        PLUGIN,
        "                    entry.enhanced_sig = str(item.get(\"enhanced_sig\") or \"\")[:64]\n",
        "",
    ),
    (
        "N5 make_entry 接受用户传的指纹（可伪造已增强）",
        LOREBOOK,
        "        enhanced_sig=\"\",\n    )",
        "        enhanced_sig=str(raw.get(\"enhanced_sig\") or \"\")[:64],\n    )",
    ),
    (
        "N6 不判 success 只 catch 异常（配置错误被当空结果静默跑完）",
        PLUGIN,
        "        if not isinstance(result, Mapping) or not result.get(\"success\"):",
        "        if not isinstance(result, Mapping):",
    ),
    (
        "N7 配置错误不中止整批（逐条烧无效调用）",
        ENHANCE,
        "    text = str(message or \"\")\n    return any(\n"
        "        hint in text\n"
        "        for hint in (\"未找到名为\", \"没有可用的模型\", \"模型配置\", \"不能指定不同的模型\")\n    )",
        "    return False",
    ),
    (
        "N8 超时判定漏 timed out（真机文本判不出来）",
        ENHANCE,
        "for hint in (\"timeout\", \"timed out\", \"e_timeout\", \"超时\")",
        "for hint in (\"timeout\", \"e_timeout\", \"超时\")",
    ),
    (
        # 只摘掉「词首代词」这一支，连词支保留 ⇒ 「他的爱好」会被放行，
        # 而「我害怕打雷所以开灯」仍被连词支拒。定向验证词首代词判据本身。
        "N9 句子闸门放行词首代词（句子被当关键词）",
        ENHANCE,
        "    r\"^[我你他她它]|所以|因为|但是|而且|于是|就会|都会|总是|的时候|之后|之前\"",
        "    r\"所以|因为|但是|而且|于是|就会|都会|总是|的时候|之后|之前\"",
    ),
    (
        "N10 净化接受原文已有词（做零增益的无用功）",
        ENHANCE,
        "    if content and normalized in str(content).lower():\n"
        "        return \"\", \"原文已出现（正文层已能匹配，补了无增益）\"\n",
        "",
    ),
    (
        "N11 RPC 超时不留余量（外层先炸，内层 wait_for 失效）",
        PLUGIN,
        "        rpc_ms = int(timeout_seconds + 5) * 1000",
        "        rpc_ms = int(timeout_seconds) * 1000",
    ),
    (
        # ★ 真实缺陷形态：state 抢在统计之前发布，且**把末尾的正确写入挪走**
        #   （只多加一句、末尾仍正确写入 = 缺陷不可观测，上一版就栽在这里）。
        #   _save_undo 内部 await asyncio.to_thread 会让出事件循环，
        #   轮询方正好在这个窗口读到 state=finished / changed=0。
        "N12 终态先发布 state 再算统计（前端读到半截状态）",
        PLUGIN,
        "            undo_ok = await self._save_undo(snapshots, job_id=job_id)\n"
        "            job[\"changed\"] = len(snapshots)\n"
        "            job[\"undo_saved\"] = undo_ok\n"
        "            job[\"finished_at\"] = time.time()\n"
        "            job[\"current\"] = \"\"\n"
        "            job[\"note\"] = final_note\n"
        "            self._enhance_task = None\n"
        "            # ★ state 最后写：写完这一刻前端才认为结束，此时统计已全部就绪。\n"
        "            # 取消路径由 _cancel_enhance_job 负责写 state（它 await 本任务，\n"
        "            # 那时本 finally 已跑完），这里不抢先写以免覆盖它的取消原因。\n"
        "            if not cancelled:\n"
        "                job[\"state\"] = final_state",
        "            if not cancelled:\n"
        "                job[\"state\"] = final_state\n"
        "            undo_ok = await self._save_undo(snapshots, job_id=job_id)\n"
        "            job[\"changed\"] = len(snapshots)\n"
        "            job[\"undo_saved\"] = undo_ok\n"
        "            job[\"finished_at\"] = time.time()\n"
        "            job[\"current\"] = \"\"\n"
        "            job[\"note\"] = final_note\n"
        "            self._enhance_task = None",
    ),
    (
        "N13 增强改写正文（越过「只补关键词」边界）",
        ENHANCE,
        "    entry.enhanced_sig = keys_signature(entry.keys)\n    return snapshot",
        "    entry.content = \"被模型改写的正文\"\n"
        "    entry.enhanced_sig = keys_signature(entry.keys)\n    return snapshot",
    ),
    (
        "N14 用户手改关键词后仍跳过（指纹不随内容失效）",
        ENHANCE,
        "    if signature and signature == keys_signature(keys):",
        "    if signature:",
    ),
    (
        # ★ 专打「子集判定」这个旧口径：快照多带一个字段，子集断言发现不了，
        #   精确相等断言必须红。多带 content 还会让撤销快照无谓地存整篇正文。
        "N15 撤销快照多带字段（子集判定漏掉的越界）",
        ENHANCE,
        "        \"enhanced_sig\": str(getattr(entry, \"enhanced_sig\", \"\") or \"\"),\n    }",
        "        \"enhanced_sig\": str(getattr(entry, \"enhanced_sig\", \"\") or \"\"),\n"
        "        \"content\": str(getattr(entry, \"content\", \"\") or \"\"),\n    }",
    ),
    (
        # 写入字段白名单：多写一个 priority 就会打乱预算保留顺序，
        # 而它既不在 forbidden 集合里、也不在快照里 ⇒ 只有 assigned 白名单能抓。
        "N16 增强顺手改 priority（超出 keys/title/指纹的写入）",
        ENHANCE,
        "    entry.enhanced_sig = keys_signature(entry.keys)\n    return snapshot",
        "    entry.priority = 999\n"
        "    entry.enhanced_sig = keys_signature(entry.keys)\n    return snapshot",
    ),
]


#: 每轮用独立 basetemp，避免 pytest 的 tmp_path 垃圾累积。
#:
#: ★ 实测踩到的真坑（不是代码缺陷，是环境拦截）：跑十几轮变异后，
#:   pytest 收尾要清理累积的 `pytest-of-<user>/garbage-*` 目录，数量攒到 51 个
#:   超过沙箱 safe-delete 的批量阈值 50 ⇒ 被拦下，进程非 0 退出。
#:   表现为「56 个点全过、[100%] 也打了，却没有汇总行」+
#:   stderr 里的 `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]`，
#:   极易被误判成「还原有误」。给每轮独立 basetemp 就不会触发批量清理。
_BASETEMP_ROOT = pathlib.Path(tempfile.gettempdir()) / "si-mutation-basetemp"


def run_suite() -> subprocess.CompletedProcess:
    _BASETEMP_ROOT.mkdir(parents=True, exist_ok=True)
    basetemp = pathlib.Path(
        tempfile.mkdtemp(prefix="run-", dir=str(_BASETEMP_ROOT))
    )
    return subprocess.run(
        # -p no:cacheprovider：本脚本可能被 test_frontend_gate.py 当子进程跑，
        # 不让父子两层 pytest 争抢同一份 .pytest_cache。
        [str(PYTHON), "-m", "pytest", *SUITES, "-q", "--no-header", "-x",
         "-p", "no:cacheprovider", f"--basetemp={basetemp}"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
    )


def main() -> int:
    if not PYTHON.is_file():
        print(f"找不到解释器：{PYTHON}")
        return 2
    originals = {path: path.read_text(encoding="utf-8") for path in (ENHANCE, PLUGIN, LOREBOOK)}

    baseline = run_suite()
    if baseline.returncode != 0:
        print("基线未通过，先修实现/用例：")
        print(baseline.stdout[-2500:])
        return 2
    print("基线：全部通过\n")

    missed: list[str] = []
    try:
        for name, path, good, bad in MUTATIONS:
            source = originals[path]
            if good not in source:
                missed.append(f"{name}（锚点未命中）")
                print(f"SKIP    {name} —— 锚点未命中")
                continue
            path.write_text(source.replace(good, bad, 1), encoding="utf-8")
            result = run_suite()
            caught = result.returncode != 0
            print(f"{'CAUGHT' if caught else 'MISSED'}  {name}")
            if caught:
                for line in (result.stdout or "").splitlines():
                    if line.startswith("FAILED") or line.startswith("tests/") and "FAILED" in line:
                        print(f"        {line.strip()[:150]}")
                        break
            else:
                missed.append(name)
            path.write_text(source, encoding="utf-8")
    finally:
        for path, source in originals.items():
            path.write_text(source, encoding="utf-8")
        print("\n已还原全部源文件")

    restored = run_suite()
    if restored.returncode != 0:
        print(f"还原后基线不通过（退出码 {restored.returncode}）")
        print("--- stdout ---")
        print(restored.stdout[-3000:])
        print("--- stderr ---")
        print((restored.stderr or "(空)")[-3000:])
        return 2

    if missed:
        print(f"\n有 {len(missed)} 条判据没有判别力：")
        for item in missed:
            print(f"  ✗ {item}")
        return 1
    print(f"\n{len(MUTATIONS)} 项变异全部被捕获，后端判据有判别力")
    return 0


if __name__ == "__main__":
    sys.exit(main())
