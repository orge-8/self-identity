/* 前端行为测试用的最小 DOM / maibot 桥 shim（Node 直接跑，无第三方依赖）。
 *
 * 为什么需要它：lorebook.html 里的增强面板是**有状态异步逻辑**（轮询、
 * 取消、撤销、并发上限、终态渲染）。`node --check` 只能验语法，验不出
 * 「轮询停不下来」「撤销提示被擦掉」「用户点取消被当错误弹红条」这类真 bug。
 * 这里只实现页面真正用到的那一小撮 DOM API，不追求完整浏览器语义。
 *
 * 用法：const { loadPage } = require('./webui_harness.js');
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function makeClassList(node) {
  return {
    add(name) {
      const set = new Set(node.className.split(/\s+/).filter(Boolean));
      set.add(name);
      node.className = Array.from(set).join(' ');
    },
    remove(name) {
      node.className = node.className.split(/\s+/).filter((c) => c && c !== name).join(' ');
    },
    contains(name) {
      return node.className.split(/\s+/).includes(name);
    },
  };
}

function makeNode(id, tagName) {
  const node = {
    id: id || '',
    tagName: (tagName || 'div').toUpperCase(),
    className: '',
    textContent: '',
    value: '',
    checked: false,
    disabled: false,
    indeterminate: false,
    style: {},
    children: [],
    attrs: {},
    listeners: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    appendChild(child) { this.children.push(child); return child; },
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
    },
    dispatch(type) {
      (this.listeners[type] || []).slice().forEach((fn) => fn({ target: node, type }));
    },
    scrollIntoView() {},
    focus() {},
    querySelectorAll() { return []; },
  };
  node.classList = makeClassList(node);
  return node;
}

/** 从 HTML 里抓出所有 id 与 <script>，构造一个可执行页面环境。 */
function loadPage(htmlPath, options) {
  const opts = options || {};
  const html = fs.readFileSync(htmlPath, 'utf8');
  const script = /<script>([\s\S]*?)<\/script>/.exec(html);
  if (!script) throw new Error('页面里没有 <script>');

  const nodes = new Map();
  // 抓 id 与标签名，便于按 id 取到带正确 tagName 的节点
  const idRe = /<([a-zA-Z0-9]+)([^>]*?)\sid="([a-zA-Z0-9_-]+)"/g;
  let m;
  while ((m = idRe.exec(html)) !== null) {
    const node = makeNode(m[3], m[1]);
    if (m[1].toLowerCase() === 'input' && /type="checkbox"/.test(m[2])) node.checked = /checked/.test(m[2]);
    nodes.set(m[3], node);
  }
  // 带 data-nav 的按钮（页面用 querySelectorAll('[data-nav]') 绑事件）
  const navButtons = [];
  const navRe = /<button[^>]*data-nav="([a-z_]+)"[^>]*>/g;
  while ((m = navRe.exec(html)) !== null) {
    const node = makeNode('', 'button');
    node.setAttribute('data-nav', m[1]);
    navButtons.push(node);
  }

  const document = {
    getElementById(id) {
      if (!nodes.has(id)) {
        // 刻意抛错而不是返回 null：页面引用了不存在的 id 必须立刻暴露
        throw new Error('DOM 里没有 id=' + id + '（前端引用了不存在的节点）');
      }
      return nodes.get(id);
    },
    createElement(tag) { return makeNode('', tag); },
    querySelectorAll(selector) {
      if (selector === '[data-nav]') return navButtons;
      return [];
    },
  };

  const calls = [];
  const timers = new Map();
  let timerSeq = 0;
  const windowListeners = {};

  const bridge = {
    ready: Promise.resolve(),
    page: { state: opts.pageState || {} },
    navigate(name) { calls.push({ kind: 'navigate', name }); return Promise.resolve({}); },
    query(name, args) {
      calls.push({ kind: 'query', name, args: args || {} });
      return Promise.resolve().then(() => opts.onQuery(name, args || {}, calls));
    },
    action(name, args) {
      calls.push({ kind: 'action', name, args: args || {} });
      return Promise.resolve().then(() => opts.onAction(name, args || {}, calls));
    },
  };

  const sandbox = {
    document,
    window: {
      maibot: bridge,
      addEventListener(type, fn) { (windowListeners[type] = windowListeners[type] || []).push(fn); },
      setTimeout(fn, ms) { const id = ++timerSeq; timers.set(id, { fn, ms }); return id; },
      clearTimeout(id) { timers.delete(id); },
    },
    setTimeout(fn, ms) { const id = ++timerSeq; timers.set(id, { fn, ms }); return id; },
    clearTimeout(id) { timers.delete(id); },
    Promise,
    Math,
    Number,
    String,
    Array,
    Object,
    JSON,
    RegExp,
    Date,
    Error,
    isNaN,
    parseInt,
    parseFloat,
    console,
  };
  sandbox.window.document = document;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(script[1], sandbox, { filename: path.basename(htmlPath) });

  return {
    $: (id) => document.getElementById(id),
    calls,
    bridge,
    /** 页面脚本所在沙箱（调试用：可注入探针读内部 state） */
    sandbox,
    evalIn(code) { return vm.runInContext(code, sandbox); },
    /** 当前挂着的定时器数量（验证轮询有没有停干净） */
    timerCount: () => timers.size,
    /** 手动推进一轮定时器：把当前所有到期回调执行掉（模拟时间流逝） */
    tick() {
      const due = Array.from(timers.entries());
      timers.clear();
      due.forEach(([, t]) => t.fn());
      return due.length;
    },
    fireWindow(type) {
      (windowListeners[type] || []).slice().forEach((fn) => fn({ type }));
    },
    /** 等微任务队列排空（页面里全是 Promise 链） */
    settle(times) {
      let chain = Promise.resolve();
      const rounds = times || 12;
      for (let i = 0; i < rounds; i += 1) chain = chain.then(() => {});
      return chain;
    },
  };
}

module.exports = { loadPage };
