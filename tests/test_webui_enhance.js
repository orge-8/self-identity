/* lorebook.html 增强面板的行为测试（Node 直跑，零第三方依赖）。
 *
 * 运行：node tests/test_webui_enhance.js
 * 由 tests/test_webui_enhance.py 包一层进 pytest / 门禁。
 *
 * 覆盖的都是「语法检查查不出来」的真 bug 面：
 *   1. 轮询用递归 setTimeout，且结束后必须停干净（不能留定时器）
 *   2. 同一时刻绝不并发打两个请求（宿主每插件 WebUI 并发上限 2）
 *   3. 用户在宿主确认弹窗点「取消」不是错误，不能弹红条
 *   4. 前端绝不自己传 confirmed（宿主按未声明参数拒绝 422）
 *   5. 撤销提示不能被后续刷新擦掉
 *   6. 连续查询失败必须停手（不能无限静默轮询）
 *   7. 刷新页面时若有 job 在跑，必须自动接上进度
 */
'use strict';
const path = require('path');
const { loadPage } = require('./webui_harness.js');

const HTML = path.join(__dirname, '..', 'webui', 'lorebook.html');

let passed = 0;
const failures = [];

function check(name, condition, detail) {
  if (condition) { passed += 1; console.log('  ok   ' + name); }
  else { failures.push(name + (detail ? ' → ' + detail : '')); console.log('  FAIL ' + name + (detail ? ' → ' + detail : '')); }
}

function listPayload(assist) {
  return {
    ok: true, entries: [], total: 0, all_total: 0, page: 1, total_pages: 1,
    token_budget: 0, path: '/tmp/lorebook.json',
    import_assist: { max_input_chars: 20000, max_entries: 60, reference_chars: 200 },
    enhance_assist: Object.assign({
      task_name: 'utils', max_entries: 60, skip_key_count: 5, timeout_seconds: 30,
      budget_seconds: 0, max_new_keys: 8, pending: 3, running: false,
      undo_available: false, undo_count: 0,
    }, assist || {}),
  };
}

function statusPayload(over) {
  return Object.assign({
    ok: true, running: false, state: 'idle', total: 0, done: 0, changed: 0,
    skipped: 0, no_gain: 0, remaining_candidates: 0, failed: [], failed_total: 0,
    rejected: [], note: '', undo_available: false, undo_count: 0,
  }, over || {});
}

/** 统计某一时刻在途请求数最大值（并发闸门验证） */
function trackConcurrency(calls) {
  let inflight = 0;
  let peak = 0;
  calls.forEach(() => {});
  return {
    enter() { inflight += 1; peak = Math.max(peak, inflight); },
    leave() { inflight -= 1; },
    peak: () => peak,
  };
}

async function testPollStopsWhenFinished() {
  console.log('\n[1] 跑完后轮询必须停干净，且末轮刷新列表');
  const seq = [
    statusPayload({ running: true, state: 'running', total: 3, done: 1 }),
    statusPayload({ running: true, state: 'running', total: 3, done: 2 }),
    statusPayload({ running: false, state: 'finished', total: 3, done: 3, changed: 2, undo_available: true, undo_count: 2 }),
  ];
  let index = 0;
  let started = false;
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload({ undo_available: started, undo_count: started ? 2 : 0 });
      if (name === 'enhance_status') {
        // ⚠ 初始必须 idle：否则页面按「有 job 在跑」正确禁用开始按钮，
        //   点击就成了空操作（这是产品正确行为，不是 bug）。
        if (!started) return statusPayload();
        return seq[Math.min(index++, seq.length - 1)];
      }
      throw new Error('意外 query ' + name);
    },
    onAction(name) {
      if (name === 'enhance_start') { started = true; return { ok: true, job_id: 'j1', total: 3, running: true }; }
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  check('初始 idle 时开始按钮可用', page.$('si-enh-start').disabled === false);
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  check('启动后进入 running', page.$('si-enh-state').textContent === '进行中', page.$('si-enh-state').textContent);
  check('启动后挂了一个轮询定时器', page.timerCount() === 1, 'timers=' + page.timerCount());
  check('start 只传 force，绝不传 confirmed',
    !Object.prototype.hasOwnProperty.call(page.calls.find((c) => c.kind === 'action' && c.name === 'enhance_start').args, 'confirmed'));

  // 第 1 次轮询 → done=1
  page.tick(); await page.settle();
  check('第 1 轮进度 1/3', /1 \/ 3/.test(page.$('si-enh-progress').textContent), page.$('si-enh-progress').textContent);
  check('第 1 轮仍在跑并继续挂定时器', page.timerCount() === 1);

  // 第 2 次轮询 → done=2
  page.tick(); await page.settle();
  check('第 2 轮进度推进到 2/3', /2 \/ 3/.test(page.$('si-enh-progress').textContent), page.$('si-enh-progress').textContent);
  check('第 2 轮仍在跑并继续挂定时器', page.timerCount() === 1);

  // 第 3 次轮询 → finished
  page.tick(); await page.settle();
  check('终态后不再挂定时器', page.timerCount() === 0, 'timers=' + page.timerCount());
  check('终态显示已完成', page.$('si-enh-state').textContent === '已完成');
  check('终态 changed 正确显示（防半截状态）', /改动 2/.test(page.$('si-enh-progress').textContent), page.$('si-enh-progress').textContent);
  check('终态刷新了列表', page.calls.filter((c) => c.name === 'list').length >= 2);
  check('有快照时撤销按钮可用', page.$('si-enh-undo').disabled === false);
  check('结束后开始按钮恢复可用', page.$('si-enh-start').disabled === false);
  page.fireWindow('pagehide');
  check('pagehide 后无残留定时器', page.timerCount() === 0);
}

async function testNoConcurrentRequests() {
  console.log('\n[2] 同一时刻绝不并发两个请求（宿主上限 2，含确认弹窗占用）');
  const gate = { inflight: 0, peak: 0 };
  const wrap = (fn) => (...args) => {
    gate.inflight += 1;
    gate.peak = Math.max(gate.peak, gate.inflight);
    return Promise.resolve().then(() => fn(...args)).then((v) => { gate.inflight -= 1; return v; },
      (e) => { gate.inflight -= 1; throw e; });
  };
  let running = true;
  const page = loadPage(HTML, {
    onQuery: wrap((name) => {
      if (name === 'list') return listPayload({ running });
      return statusPayload({ running, state: running ? 'running' : 'finished', total: 2, done: running ? 1 : 2, changed: 2 });
    }),
    onAction: wrap((name) => {
      if (name === 'enhance_start') return { ok: true, total: 2, running: true };
      if (name === 'enhance_cancel') { running = false; return { ok: true, cancelled: true, changed: 2, done: 2 }; }
      throw new Error('意外 action ' + name);
    }),
  });
  await page.settle();
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  page.tick(); await page.settle();
  page.tick(); await page.settle();
  check('初始化 + 轮询期间峰值并发 ≤ 1', gate.peak <= 1, 'peak=' + gate.peak);
  page.$('si-enh-cancel').dispatch('click');
  await page.settle();
  check('取消后峰值并发仍 ≤ 1', gate.peak <= 1, 'peak=' + gate.peak);
  check('取消后轮询停止', page.timerCount() === 0, 'timers=' + page.timerCount());
}

async function testUserCancelIsNotError() {
  console.log('\n[3] 用户在确认弹窗点取消：不弹红条、不进 running');
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload();
      return statusPayload();
    },
    onAction(name) {
      if (name === 'enhance_start') throw new Error('Action cancelled');
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  check('未弹错误红条', page.$('si-banner').classList.contains('active') === false,
    page.$('si-banner-text').textContent);
  check('状态仍是未运行', page.$('si-enh-state').textContent === '未运行');
  check('没有启动轮询', page.timerCount() === 0);
  check('开始按钮已恢复可用', page.$('si-enh-start').disabled === false);
}

async function testRealErrorShowsBanner() {
  console.log('\n[4] 真失败（模型配置错）必须弹红条，不能被取消判定吞掉');
  const page = loadPage(HTML, {
    onQuery(name) { return name === 'list' ? listPayload() : statusPayload(); },
    onAction(name) {
      if (name === 'enhance_start') return { ok: false, error: '未找到名为 `nope` 的模型配置' };
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  check('弹出红条', page.$('si-banner').classList.contains('active') === true);
  check('红条含真实原因', /模型配置/.test(page.$('si-banner-text').textContent), page.$('si-banner-text').textContent);
}

async function testAlreadyRunningTurnsIntoPoll() {
  console.log('\n[5] 「已有任务在跑」是状态不是错误：转入轮询而非报错');
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload();
      return statusPayload({ running: true, state: 'running', total: 4, done: 2 });
    },
    onAction(name) {
      if (name === 'enhance_start') return { ok: false, error: '已有增强任务在跑，请等它结束或先取消', running: true, job_id: 'j9' };
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  check('不弹红条', page.$('si-banner').classList.contains('active') === false, page.$('si-banner-text').textContent);
  check('转入 running 并挂轮询', page.timerCount() === 1 && page.$('si-enh-state').textContent === '进行中');
  check('running 时开始按钮禁用', page.$('si-enh-start').disabled === true);
  check('running 时撤销按钮禁用', page.$('si-enh-undo').disabled === true);
  page.fireWindow('pagehide');
}

async function testUndoNoteSurvivesRefresh() {
  console.log('\n[6] 撤销提示不能被后续刷新擦掉（曾踩过的真 bug）');
  let undone = false;
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload({ undo_available: !undone, undo_count: undone ? 0 : 2 });
      // ★ 撤销前必须是「已完成且有明细」的真实场景：明细非空才能验出
      //   「提示被后续渲染擦掉」。若初始就 idle（明细为空），提前写也能存活，
      //   测试就失去判别力（反向验证 M1 曾漏网，据此修正）。
      // ★ 撤销后回到 idle（真实场景：job 结果已过 10min TTL 或插件重载过）。
      //   此时 renderEnhanceStatus 会把明细整段清空 —— 只有「提示写在所有
      //   刷新之后」才能存活。若撤销后仍返回 finished 明细，追加逻辑会把
      //   提前写的提示救回来，用例就失去判别力（M1 两次漏网的原因）。
      return statusPayload(undone
        ? {}
        : {
          state: 'finished', total: 2, done: 2, changed: 2, no_gain: 1,
          note: '全部处理完成', undo_available: true, undo_count: 2,
        });
    },
    onAction(name) {
      if (name === 'enhance_undo') { undone = true; return { ok: true, restored: 2, missing: [] }; }
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  check('撤销前明细非空（前置条件，保证本用例有判别力）',
    page.$('si-enh-detail').textContent.length > 0, page.$('si-enh-detail').textContent);
  check('撤销前有快照可点', page.$('si-enh-undo').disabled === false);
  page.$('si-enh-undo').dispatch('click');
  await page.settle();
  const detail = page.$('si-enh-detail').textContent;
  check('撤销结果提示仍在', /已撤销：恢复 2 条/.test(detail), JSON.stringify(detail));
  check('撤销后按钮重新禁用（快照已删）', page.$('si-enh-undo').disabled === true);
  check('撤销后无残留定时器', page.timerCount() === 0);
  check('undo 不自己传 confirmed',
    !Object.prototype.hasOwnProperty.call(page.calls.find((c) => c.kind === 'action' && c.name === 'enhance_undo').args, 'confirmed'));
}

async function testUndoMissingNotSilent() {
  console.log('\n[7] 撤销时条目已被删：missing 不静默');
  const page = loadPage(HTML, {
    onQuery(name) { return name === 'list' ? listPayload() : statusPayload(); },
    onAction(name) {
      if (name === 'enhance_undo') return { ok: true, restored: 1, missing: ['e2', 'e3'] };
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  page.$('si-enh-undo').disabled = false;
  page.$('si-enh-undo').dispatch('click');
  await page.settle();
  check('弹出 missing 提示', page.$('si-banner').classList.contains('active') === true);
  check('提示含缺失 id', /e2/.test(page.$('si-banner-text').textContent), page.$('si-banner-text').textContent);
}

async function testPollFailureStops() {
  console.log('\n[8] 连续查询失败必须停手，且不把状态改成 idle 诱导重跑');
  let started = false;
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload();
      // 初始 idle（否则开始按钮被正确禁用，点击成空操作）；启动后一律失败
      if (!started) return statusPayload();
      throw new Error('channel closed');
    },
    onAction(name) {
      if (name === 'enhance_start') { started = true; return { ok: true, total: 5, running: true }; }
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  check('启动后确实进入 running（确认点击生效）', page.$('si-enh-state').textContent === '进行中');
  for (let i = 0; i < 8; i += 1) { page.tick(); await page.settle(); }
  check('失败到上限后停止轮询', page.timerCount() === 0, 'timers=' + page.timerCount());
  check('弹出停止刷新提示', /连续失败/.test(page.$('si-banner-text').textContent), page.$('si-banner-text').textContent);
  check('状态未被改成未运行（防诱导重复触发）', page.$('si-enh-state').textContent !== '未运行',
    page.$('si-enh-state').textContent);
  // ★ 关键断言：开始按钮必须**仍然禁用**。只断言徽标文字不够——
  //   把 state 改成 idle 后徽标虽变，真正会造成重复烧 token 的是按钮被点亮。
  check('开始按钮仍禁用（不诱导用户重复触发）', page.$('si-enh-start').disabled === true,
    'disabled=' + page.$('si-enh-start').disabled);
  check('强制重跑勾选仍禁用', page.$('si-enh-force').disabled === true);
}

async function testResumeOnReload() {
  console.log('\n[9] 刷新页面时 job 还在跑：自动接上进度');
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload({ running: true });
      return statusPayload({ running: true, state: 'running', total: 6, done: 4, changed: 3 });
    },
    onAction() { throw new Error('初始化不该触发任何 action'); },
  });
  await page.settle();
  check('自动进入进行中', page.$('si-enh-state').textContent === '进行中', page.$('si-enh-state').textContent);
  check('自动挂上轮询', page.timerCount() === 1, 'timers=' + page.timerCount());
  check('进度接上 4/6', /4 \/ 6/.test(page.$('si-enh-progress').textContent), page.$('si-enh-progress').textContent);
  check('初始化只打一次 list', page.calls.filter((c) => c.name === 'list').length === 1,
    'list=' + page.calls.filter((c) => c.name === 'list').length);
  page.fireWindow('pagehide');
}

async function testForceFlagPassed() {
  console.log('\n[10] 强制重跑勾选必须真的传到后端');
  let started = false;
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload();
      return started ? statusPayload({ running: true, state: 'running', total: 1, done: 0 }) : statusPayload();
    },
    onAction(name) {
      if (name === 'enhance_start') { started = true; return { ok: true, total: 1, running: true }; }
      throw new Error('意外 action ' + name);
    },
  });
  await page.settle();
  page.$('si-enh-force').checked = true;
  page.$('si-enh-start').dispatch('click');
  await page.settle();
  const call = page.calls.find((c) => c.name === 'enhance_start');
  check('force=true 已传', call.args.force === true, JSON.stringify(call.args));
  check('参数集合只有 force', Object.keys(call.args).join(',') === 'force', Object.keys(call.args).join(','));
  page.fireWindow('pagehide');
}

async function testFailureDetailsRendered() {
  console.log('\n[11] 失败/丢弃明细与剩余候选必须显示出来（不静默）');
  const page = loadPage(HTML, {
    onQuery(name) {
      if (name === 'list') return listPayload({ undo_available: true, undo_count: 1 });
      return statusPayload({
        state: 'finished', total: 3, done: 3, changed: 1, skipped: 2, no_gain: 1,
        remaining_candidates: 7, failed_total: 1,
        failed: [{ id: 'e2', title: '身高', error: '超时' }],
        rejected: [{ key: '我害怕打雷所以开灯', reason: '像句子' }],
        note: '全部处理完成', undo_available: true, undo_count: 1,
      });
    },
    onAction() { throw new Error('不该有 action'); },
  });
  await page.settle();
  const detail = page.$('si-enh-detail').textContent;
  check('显示失败明细', /身高/.test(detail) && /超时/.test(detail), detail);
  check('显示丢弃原因', /像句子/.test(detail), detail);
  check('显示剩余候选提示', /还有 7 条/.test(detail), detail);
  check('显示无增益条数', /没给出可用的新说法/.test(detail), detail);
  check('显示可撤销条数', /快照含 1 条/.test(detail), detail);
}

(async function main() {
  const tests = [
    testPollStopsWhenFinished, testNoConcurrentRequests, testUserCancelIsNotError,
    testRealErrorShowsBanner, testAlreadyRunningTurnsIntoPoll, testUndoNoteSurvivesRefresh,
    testUndoMissingNotSilent, testPollFailureStops, testResumeOnReload,
    testForceFlagPassed, testFailureDetailsRendered,
  ];
  for (const test of tests) {
    try { await test(); }
    catch (error) { failures.push(test.name + ' 抛异常：' + (error && error.stack || error)); console.log('  ERROR ' + test.name + ': ' + error); }
  }
  console.log('\n──────────────────────────────');
  console.log('通过 ' + passed + ' 项，失败 ' + failures.length + ' 项');
  if (failures.length) {
    failures.forEach((f) => console.log('  ✗ ' + f));
    process.exit(1);
  }
  console.log('前端增强面板行为测试全部通过');
})();
