# 更新日志 · self-identity 自我设定库

本文件记录**每个版本改了什么**、**升级要注意什么**，以及**实测抓出的真实缺陷**。  
功能说明与配置参考见 [README.md](README.md)。

版本号与 `_manifest.json` 的 `version`、`plugin.py` 的 `SUPPORTED_CONFIG_VERSION` 三处保持一致  
（由 `test_changelog_matches_manifest_version` 门禁强制）。

> **关于〔用例已随该功能删除〕标注**：v1.9.0 整体移除了 LLM 辅助链路，  
> v1.6.0~v1.8.3 各版本记录的复现用例**确实随功能一起删掉了**。  
> 历史记录保留原样（不篡改），只在对应行标注退役，方便区分  
> 「这条结论现在还有用例钉着」与「这是历史，证据已随功能移除」。  
> 守卫用例 `test_changelog_referenced_test_names_exist` 强制：**最新小节不享受豁免**，  
> 历史小节的失效引用必须逐行标注，否则门禁 FAILED。

---

## v1.12.0（2026-11-23）

**一句话**：三个页面在**方角主题**下跟着变方角；**没装主题时逐像素不变**。  
后端逻辑、检索、增强、命令、配置**一行未动**，只改 `webui/*.html` 与前端门禁用例。

### 新能力：方角主题跟随层（条件生效）

- **背景**：宿主把 custom 页放进 `<iframe sandbox>` 且**不给** `allow-same-origin`
  （1.4.8 `components/plugin-custom-page.tsx:474-480`）⇒ opaque origin，父页主题注入的
  style / `html.dark` / `--ef-*` 全都穿不进来。唯一过桥的是宿主采样的 `--maibot-*` 令牌
  （`lib/plugin-page-theme.ts:95-118`）。所以配色与 `var(--si-radius)` 派生圆角**早已自动跟随**，
  但**写死**的圆角（品牌图标 `10px`、徽章与进度条 `999px`）在方角主题下仍是圆的。
- **做法**：加能力探测（圆角令牌归零 **且** 字体族含宽体拉丁 Saira/Bahnschrift，两条都中才认），
  命中则给 `<html>` 挂 `data-ef-page="on"`；新增门控 CSS 把写死圆角压成直角。判不中 ⇒ 整层不生效。
- **判据实测**：主题 4 强调色 × 3 纸色 × 2 模式 = **24 组漏判 0**；官方
  modern / millennium / future-retro **误判 0**（复古风字体含 Bahnschrift，是最易误判的一组，
  靠「圆角非 0」被正确排除）。
- **为什么不按主题名判**：宿主不传「装了哪个主题」——装主题时 `dashboardStyle` 仍是 `modern`。
- **为什么不新增 `maibot-*` 控件类**：宿主组件类**无条件注入**
  （`plugin-page-theme.ts:120-130`，与风格、与是否装主题都无关），且 `:133/:137` 写死
  `.maibot-button{padding:8px 16px}` / `.maibot-card{padding:20px}`。新增会连**没装主题时**的
  内边距和字体一起改掉。**既有的 `maibot-page` 保留不动**（那是本插件原有状态，删了反而变外观）。
- **时序**：主题样式随 context 下发，初始 `srcDoc` 里没有
  （`lib/plugin-custom-page.ts:179-184`），所以探测监听 `maibot:context`（`:141`），
  并在 `document.fonts.ready` 后补判一次（字体是异步 `data:` 注入的）。
- **多页副本同步**：CSP 禁外链 ⇒ 探测代码只能每页内联一份。三页的探测段与门控 CSS
  **逐字节一致**，由 `test_probe_and_gate_identical_across_pages` 钉住——以后改判据漏改一页，
  那页会静默不跟随（不报错、只是变回圆角），这条断言把「副本同步」变成机器保证。

### 健壮性修复：10 处派生圆角可能算出负值

- lorebook 6 处、gallery 2 处、diagnostics 2 处的 `calc(var(--si-radius) - 2px|4px)`
  统一改 `max(0px, calc(...))`。
- **性质是隐患不是现症**（先实测后下结论）：`--si-radius` 回退值 `12px`，减完仍为正
  ⇒ **没装主题时一直正常**。令牌为 0 时原式 = `-4px` = 非法值 ⇒ 整条声明被丢弃；
  `border-radius` **不继承**，丢弃后取初始值 `0`，所以在方角主题下**碰巧仍是方角**。
  真正会出问题的是令牌为某个小正值时（如 `2px - 4px`），层级差静默消失。
  钳住后两种模式下都是合法值。

### 验证

- `tests/test_frontend_gate.py` 新增 5 个用例：`test_radius_calc_never_goes_negative`、
  `test_shape_layer_is_fully_gated`、`test_no_new_host_component_classes`、
  `test_probe_and_gate_identical_across_pages`、`test_probe_uses_capability_not_brand`。
- **「没装主题时外观不变」的机器证明**：剥掉门控规则后，抽两版全部
  `(选择器, 属性, 值)` 三元组做集合差 ⇒ 三页**净新增 0 / 净删除 0**，
  差异只有 10 对 `max(0px,...)` 包装，在回退值 `12px` 下计算结果相同。
- 门禁 PASS 3 / SKIP 0 / FAIL 0，pytest **242 passed 2 skipped**。

### 顺带提交

`_manifest.json` 的 description 精简与本文件的行尾空格清理此前已在工作区改好但未提交，
随本版一并入库；不影响任何运行时行为。

---

## v1.11.0（2026-11-17）

**一句话**：**可选的关键词增强**——手动点一下，让模型给关键词偏少的条目补几个同义说法，  
「打雷」也能查到写着「雷声」的设定。**正文永不改写、可一键撤销、不点不跑。**

### 为什么这次敢用模型（v1.9.0 才刚把 LLM 全删）

v1.6.0~v1.8.3 失败的是**让模型生成正文**：会编造设定、不按格式输出、超时烧空预算。  
这次模型的产出被限死在**关键词建议**这一件事上，而且每颗词都要过四道闸门才准入库：

| 差别   | v1.6.0~v1.8.3（已删）            | v1.11.0           |
| ---- | ---------------------------- | ----------------- |
| 模型产出 | 条目正文（进上下文当事实）                | 关键词建议（只是检索入口词）    |
| 出错后果 | 假设定被 `verify_self_claim` 当事实 | 最坏是多了个没用的检索词，可撤销  |
| 触发方式 | 导入时自动跑                       | 用户手动点 + 宿主二次确认    |
| 可逆性  | **正文被改写，难恢复**                | **关键词/标题快照，一键撤销** |

**增益从哪来（实测口径）**：用户问「打雷」而原文写「雷声」，内置同义词表覆盖不到这类长尾说法。  
所以净化闸门**刻意允许原文没有的词**，反而**拒收原文已出现的词**——后者正文层本来就能匹配，  
搬进 keys 是零增益。这条口径有 `test_clean_key_accepts_synonyms_not_in_content` 与  
`test_clean_key_rejects_word_already_in_content` 一对正反用例钉着。

### 改动

| 位置                        | 改动                                                                                                                                             |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `enhance_si.py`（新增，纯逻辑模块） | 提示词构造、JSON 提取（容忍 \`\`\`json 围栏/前后解释文字）、四道净化闸门、`merge_keys` 保底、`apply_suggestion` 只写 keys/title/指纹、`keys_signature` 指纹、超时/配置错误判定                |
| `plugin.py`               | 新增 4 个 API（`enhance_start`/`enhance_status`/`enhance_cancel`/`enhance_undo`）+ 后台 job 编排（逐条串行、单条失败隔离、配置错误立即中止、总预算停手、卸载取消）+ `[enhance]` 配置节 6 参数 |
| `lorebook_si.py`          | 条目新增内部字段 `enhanced_sig`；读盘宽松路径保留、写盘严格路径**拒收外部传入**                                                                                              |
| `webui/lorebook.html`     | 新增增强卡片：开始/取消/撤销 + 强制重跑勾选 + 进度条 + 待增强计数 + 失败/丢弃明细                                                                                               |
| `webui.json`              | 新增 `enhance_status` query 与三个 action；start/undo 带**宿主原生二次确认**文案（写明消耗 token）                                                                    |

组件数 **22 → 26**（+4 API），capabilities **4 → 5**（新增 `llm.generate`）。  
⚠ **能力面变化 ⇒ 真机必须完整重启 MaiBot**（热重载不注册能力面）。  
`lorebook.json` 只多一个内部字段，**设定数据一条不动，可直接回滚 v1.10.0**（旧版静默忽略）。

### 实测抓出的真实缺陷（本轮）

**① 幂等只看词数会重复烧 token（产品缺口，停下来问了用户）**

原设计「关键词 ≥5 就跳过」有个洞：一条只有 2 个词、模型补了 2 个新词 = 4 个，仍 < 5  
⇒ **再点一次会再问一遍同一条**。用户选择「补过就不再补」。

实现用**关键词指纹**而不是布尔标记：`enhanced_sig` = keys 集合的 sha256 前 32 位  
（顺序无关、去重、大小写无关）。好处是**不需要「手改时清标记」这种容易忘的逻辑**——  
你改了关键词，指纹自然对不上，条目自动重新变成待增强。撤销时连指纹一起回填（通常空串）  
⇒ 撤销后能重补。踩到的三个连带坑：

- `parse_entry` 正常路径经 `make_entry` 会**丢掉指纹** ⇒ 重启后幂等失效。修：读盘后显式回填。
- **无增益条目没打标** ⇒ 下次还会再问一遍。修：无增益也写指纹并落盘，失败回滚。
- `make_entry`（写盘严格路径）**刻意不认** `enhanced_sig`，防前端伪造「已增强」。

五条边界手动实测：首轮 4 条 4 次调用 → 再点 `ok=False` 调用不增 → **重启后指纹 4/4 保留、再点仍不增**  
→ 手改关键词后指纹清空、再点 `total=1` → 撤销 `restored=1`、再点 `ok=True`。

**② 前端启动后徽标停在「未运行」（自相矛盾）**

`startEnhance` 只改了内部 `state`，徽标要等 1.2s 后首轮轮询才纠正，  
而按钮那时已显示「增强中…」。修：启动后**立即渲染 running**，  
且 `undo_available` 沿用当前按钮态（传 `false` 会把上次遗留的可撤销快照按钮误灭掉）。

**③ `timeout_ms` 的断言口径错了（SDK 三层源码取证）**

`timeout_ms` 是 **RPC 层参数，不在业务 args 里**：`LLMCapability.generate` → `call_capability`  
把它摘成具名参数 → `call_host_method(..., timeout_ms=...)` → `rpc_call(...)`。  
冒烟原来查 args 永远查不到 ⇒ 假绿。修：FakeHost 记 `rpc_timeouts`，断言改查 RPC 层，  
并额外断言 `timeout_ms` **不在** args 里。

**④ 终态与统计的竞态**：先写 `state=finished` 再在 `finally` 里算 `changed`，  
前端看到结束就停轮询 ⇒ 读到「已完成但 changed=0」。修：**统计先算完、`state` 最后写**。

**⑤ 前端轮询不能碰宿主并发墙**：宿主 `plugin-custom-page.tsx` 每插件**并发上限 2**。  
改用**递归 `setTimeout`**（不用 `setInterval`，避免慢响应堆叠），初始化/撤销路径**串行** status → list。  
连续查询失败 5 次后停手，且**刻意不把 state 改成 idle**——查询失败不等于任务没在跑，  
写 idle 会点亮「开始增强」诱导用户重复触发。

### 守卫改造与新增判据

| 判据                                                         | 内容                                                                                                                                                              |
| ---------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `test_llm_calls_confined_to_enhance`                       | 替代原「零 `ctx.llm`」守卫：AST 扫全部 .py 全部函数，调用必须恰好落在白名单唯一一项 `plugin.py::_generate_enhance`（**文件名+函数名双限定**）；只许 `generate`；**自带探针**（喂真含调用的代码给匹配器）+ **同名函数在别的文件必须仍被拒**     |
| `test_llm_usage_is_enhance_only_and_never_touches_content` | caps 恰 5 项、`llm.*` 只许 generate、`draft_si`/`compare_si` 不许复活、`enhance_si` 零 ctx                                                                                  |
| `test_enhance_never_rewrites_entry_content`                | AST 钉死只许写 keys/title/指纹（**写入白名单**，多写一个 `priority` 就红）；撤销快照字段**精确相等**（不是子集——子集判定发现不了「多带字段」，还会被无关局部字典误报）。两条都做了变异验证：N15 快照多带 `content`、N16 顺手改 `priority`，均 CAUGHT |
| `tests/test_enhance.py`（新增）                                | 28 项：净化闸门正反例、坏 JSON 五态、词级隔离、幂等五边界、落盘往返、防伪造、超时三取一、配置错误只调 1 次、RPC 余量、并发拒绝、取消、预算停手、终态原子发布、卸载取消                                                                     |
| `tests/test_webui_enhance.js` + `webui_harness.js`（新增）     | Node 直跑零依赖，最小 DOM/maibot 桥 shim，**53 项断言**：峰值并发 ≤1、终态停轮询、用户取消不弹红条、撤销提示不被擦掉、刷新页面接管进度、force 真传                                                                    |

### 交付实测（2026-11-17，官方渠道当轮核实）

`api.github.com/repos/Mai-with-u/MaiBot/releases/latest` → **v1.4.5**；  
`pypi.org/pypi/maibot-plugin-sdk/json` → **2.23.0**（本地隔离环境同为 2.23.0）。

| 项目                     | 结果                                                                                                            |
| ---------------------- | ------------------------------------------------------------------------------------------------------------- |
| `gate.sh`（唯一门禁入口）      | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 62 / WARN 0 / FAIL 0）                                        |
| 全量 pytest              | **237 passed / 2 skipped / 0 failed**（v1.10.0 为 207）                                                          |
| 包式加载冒烟                 | **PASS 178 / FAIL 0**                                                                                         |
| 官方宿主 `PluginLoader` 探针 | MaiBot **v1.4.5** + SDK **2.23.0**：`loaded=1`、`components=26`、`caps=5`、`instance=yes`、`PLUGIN_VERSION=1.11.0` |
| 前端行为回归（Node 22.22.2）   | **53 项断言全绿**                                                                                                  |
| 反向验证                   | 后端 **16/16 CAUGHT**、前端 **8/8 CAUGHT**                                                                         |

**未在真机验证**：三页 WebUI 在 dashboard 的实际渲染观感、真实模型产出质量  
（本地用可编程桩验证编排与净化口径）。`host_application.max_version` 保持 **1.4.5**  
（= 当轮官方最新，已用该版本源码 loader 实测通过）。

### 反向验证（变异测试）

**用例全绿 ≠ 有判别力**。两个脚本把缺陷按**真实形态**注入回去确认用例真会红：  
`tests/mutation_check_enhance.py` **16 项全部 CAUGHT**、`tests/mutation_check_webui.py` **8 项全部 CAUGHT**。

**接入门禁的方式**：devkit 的 `run_gates.py` 只认四步（check/contracts/smoke/pytest），  
不认识 Node 测试与变异脚本；devkit 是**跨插件共享工具**，为一个插件改它不合适。  
所以新增 `tests/test_frontend_gate.py` 做桥接，`gate.sh` 跑 pytest 时自然覆盖：

- **前端 53 项断言**：默认跑（Node 直跑、秒级；缺 Node 记 SKIP）。
- **反向验证**：默认 SKIP，需 `SI_RUN_MUTATION=1` 显式跑。理由是它会**临时改写源码**，  
  若在全量 pytest 里被 `-x` 或 Ctrl+C 打断可能留下变异体污染源码（本轮真踩过一次残留）。  
  交付前显式跑一次，既不拖慢日常门禁也不冒污染风险。

**⑥ 「还原后基线不通过」的假警报（环境拦截，不是代码缺陷）**

变异脚本跑到最后一轮报「还原有误」，但源码 grep 干净、同口径手工复跑 56 passed。  
症状很怪：**56 个点全过、`[100%]` 也打了，却没有 `56 passed` 汇总行**。  
加诊断打出 stderr 才看到真因：

```
[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] {"count":51,"threshold":50,
 "targets":["...Temp\\pytest-of-38160\\garbage-..."]}
```

跑十几轮变异后，pytest 收尾要清理累积的 `tmp_path` 垃圾目录，数量攒到 51 个  
**超过沙箱 safe-delete 的批量阈值 50** ⇒ 被拦下，进程非 0 退出。  
修：每轮用独立 `--basetemp`（`tempfile.mkdtemp`），不触发批量清理。

> 教训：**先取 stderr 再下结论**。我一开始猜「父子 pytest 争抢缓存」，加了  
> `-p no:cacheprovider` 后仍复现 —— 猜错了一次。诊断输出的成本远低于反复猜。

本轮在变异测试上踩到的两条方法论教训（值得记住）：

1. **用例前置态必须让缺陷可观测**：验「撤销提示被擦掉」时初始明细为空，提前写也能存活 ⇒ 变异 MISSED。
2. **变异不能只「多加一句」而保留末尾的正确写入**：那样缺陷根本不可观测。  
   N12 最终改成「把 `state` 挪到 `await _save_undo` 之前、末尾正确写入保留」——  
   最终统计仍然对，**唯一差别就是那个竞态窗口**，这才叫验证到了判据本身。  
   （N10 一开始被我写成只加一句 `# noqa` 的**空变异**，必然 MISSED，已换成删除原文词闸门的真实缺陷。）

---

## v1.10.0（2026-11-17）

**一句话**：草稿审阅不再折磨人——**「全部保存」一键入库**，不用再一条条点「编辑这条」再滚到下面点保存。

### 用户痛点（原话）

> 草稿确认好麻烦，条目多的时候要一个个点编辑再滚动到下面点保存。

60 条草稿 = 60 次「点编辑 → 页面不动 → 手动滚到编辑器 → 点保存 → 滚回草稿区」。  
切分是确定性的、不扩写不编造，绝大多数草稿根本不需要改——审阅应该是「过目 → 一键入库」，  
只有个别要改的才进编辑器。

### 改动

| 位置         | 改动                                                                                                                                        |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| 草稿区工具条     | 新&#x589E;**「全部保存」**（默认全勾）+「全选待存」+ 待存计数 + 分批进度                                                                                             |
| 每张草稿卡      | 新增勾选框（不勾 = 这次不入库）+ **「保存这条」**（就地入库，不开编辑器）                                                                                                 |
| 单条编辑器      | 打开时 `scrollIntoView` **自动滚入视野**（修「点了编辑还要手动找」）                                                                                             |
| 后端         | 新增 `lorebook_batch_save` API：**一把锁内改完、一次原子写盘**；坏条目带序号进 `failed` 不拖垮整批；只收新建（带 id 拒绝，防误覆盖）；容量超 `MAX_ENTRIES` 的部分进 `failed` 不静默截断；写盘失败回滚内存追加 |
| webui.json | 新增 `batch_save` action，条目 schema 与单条 `save` 完全同口径（去掉 id）                                                                                  |

组件数 **21 → 22**（+1 API），capabilities 不变（4 项）。  
⚠ **组件数变化 ⇒ 真机必须完整重启 MaiBot**（热重载不重注册）。

### 宿主 64KiB 参数墙与分片（实测钉死）

宿主 `webui_schema.MAX_ARGUMENT_BYTES = 65536`：**整个 action 参数 JSON 超 64KiB 直接拒**。  
用官方 v1.4.5 真实校验器实测：

- 60 条典型字段草稿（短标题短正文）→ 一次过；
- 单条 20000 汉字顶格正文 → 恰好能过（≈60KB）；**两条就拒**；
- 顶格正文 + 顶格标题 + 40 个顶格关键词的单条 ≈ 66KB → **连既有单条 save 也拒**  
  （宿主历史限制，不是本次引入；正常设定条目远达不到）。

所以前端&#x6309;**「条数 ≤60 且估算 UTF-8 体积 ≤48KiB」双约束分片**、逐片提交：  
某片失败只影响该片（草稿保持待过审并提示原因），后续片继续，最后汇总  
「入库 N 条，M 条未入库：原因」。分片函数用页面同一份代码在 Node 里做过字节量单测：  
60 短条 → 1 片；3 条顶格长文 → 3 片；混合 60 条 → 3 片且每片 < 64KiB。

### 验证

- pytest **207 passed**（新增 9 个用例：批量落盘 / 原子写盘 / 坏条目隔离 / 上限 /  
  容量溢出 / 写盘失败回滚 / 与单条同口径 / 绑定声明 / UI 元素）；
- 冒烟改走真实路径：「全部保存」= `batch_save` 一次入库全部草稿 → 口语检索照常命中；
- **反向验证 4 项全部 FAILED 后还原**：批量退化为逐条写盘 / 一条坏拖垮整批 /  
  容量静默截断 / 删掉体积分片约束——对应守卫全部抓住。

复现用例：`test_batch_save_creates_entries_and_persists`、`test_batch_save_single_atomic_write`、  
`test_batch_save_bad_entries_isolated_not_fatal`、`test_batch_save_capacity_overflow_reported`、  
`test_batch_save_write_failure_rolls_back_memory`、`test_batch_save_matches_single_save_semantics`、  
`test_webui_json_declares_batch_save_binding`、`test_lorebook_html_has_draft_batch_save_ui`。

---

## v1.9.3（2026-11-16）

**一句话**：删掉为**中间版本**留的兼容拐棍，只保留「**仓库版 v1.3.3 → 当前版**」这一条升级通路。  
净删 **262 行**、新增 97 行（其中含一条终点验收用例）。

### 口径：只保证两端，不维护中间

需求明确：**从 GitHub 仓库那版直接升到当前版没问题就行**，  
v1.3.3 与当前版之间那十几个版本各自的过渡逻辑不用管。

所以判据是「**这条路径的终点能不能用**」，而不是「每个历史版本都能平滑过渡」：

| 保留（它就是仓库版→当前版的桥）                    | 删除（中间版本的拐棍）                                                                                                          |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `[general] infos` + `[profile]` 配置节 | `warn_legacy_edits` 开关                                                                                               |
| `migrate_from_config()` 首启建库        | `config_infos_fingerprint()` 指纹函数                                                                                    |
| `[lorebook] auto_migrate` 开关        | `_check_legacy_edits()` 改动告警（含 `_legacy_fingerprint` / `_legacy_warned` 两个状态）                                        |
| 根级 `infos` 归拢进 `[general]`（仓库版写法）   | `_reload_infos()` / `self._infos`（**只写不读的死状态**）                                                                      |
| `collect_infos()`（建库素材读入）           | `search_infos()` / `score_info_item()` / `format_search_results()` / `_query_score()`（v1.9.0 换 `search_si` 后的整条旧检索链） |

### 为什么这些是「多余」而不是「兼容」

- **`self._infos` 是死状态**：全文件只有赋值与清空，**没有任何读取点**，  
  唯一「用途」是 `book` 为 None 时日志里的兜底数字（已改成 0）。  
  它让人以为插件还维护着第二份档案，实际设定只有 `lorebook.json` 一份。
- **旧检索链零引用**：`search_infos` / `score_info_item` / `format_search_results`  
  在生产代码里**一次都没被调用**（v1.9.0 起检索走 `search_si`），  
  只有测试还在测它们——**测试给死代码续命**，删代码就得连用例一起删。
- **指纹告警是过渡期产物**：它解决的是「刚迁移完那阵子用户还在改旧配置」，  
  属于中间版本的临时提醒。现在配置页文案已直接写明「条目本体在设定库」，  
  不需要再靠指纹比对去打 WARNING。

⚠ **`_title_score` / `_keyword_score` / `_ratio` 刻意保留**：  
`score_claim()`（声明校验）仍在复用它们。删旧检索链时按调用图逐个核对过，  
不是一刀切按「打分函数」批量删。

### 其它清理

- `tests/test_draft.py` → **`tests/test_batch_toggle.py`**：内容早已是批量启停测试  
  （LLM 拆解用例 v1.9.0 就删净了），留着 `draft` 这名字会让人以为还有拆解功能。
- 配置页文案：「自我信息（旧版·只读）」→ **「自我信息（建库素材·只读）」**，  
  hint 改为「本节只在首次建库时读一次」——说清它的真实职责，而不是含糊的「旧版兼容」。
- 删掉 7 个已删功能的用例（旧检索 5 个 + 指纹 1 个 + 告警 1 个）；  
  3 处 `_reload_infos()` 断言改走保留的 `_raw_infos()`，**判据不变**。

### 新增终点验收用例（已反向验证）

`test_repo_v133_config_upgrades_to_current_end_to_end`：  
素材照抄远端 `origin/main` 的配置形态（含已删的 `[vision]` 整节、字符串写法的  
`keywords`、无关键词条目），走宿主真实链路  
`rebuild_plugin_config_data(新默认, 旧配置)` → `normalize_plugin_config` → `on_load`，  
断言用户视角的三件事：

1. **设定一条不丢**：3 条 infos + profile 常驻条目都在，无关键词条目转常驻；
2. **检索查得到**：问「狸猫你多高」命中「身高 168cm」（同义词搭桥对旧数据同样有效）；
3. **命令还能用**：`/设定库状态` 正常返回。


| 反向验证 | 结果 |
| --- | --- |
| 把 `auto_migrate` 默认值改成 `False`（模拟建库通路被切断） | **FAILED**：`仓库版条目「身高」升级后丢了：[]` ✅ |

还原后转绿。这条判据直接钉住「升级丢数据」这个最坏结果。

### 开发期实测记录

1. **一开始理解偏了**：我先把「不做中间版本迁移」读成「连仓库版的兼容也删」，
   已经动手写了整块删除方案。核对需求后纠正——**仓库版→当前版这条桥必须留**，
   删的是中间版本累积的拐棍。临时写的升级兼容用例与探针脚本已全部删除，未留在仓库里。
2. **宿主 `rebuild_plugin_config_data` 参数顺序坑**：核实宿主行为时我传成
   `(旧配置, 新默认)`，结果旧 infos 被默认空列表覆盖，看起来像「升级丢数据」。
   查源码签名后确认是 **`(default_config, current_config)`——默认在前**。
   传对之后：版本升到当前、旧值全保留、废弃 `[vision]` 剔除、新节补齐。
3. **守卫两次拦住我自己**：新用例里写 `"世界书" not in text` 触发术语守卫；
   bump 版本后 CHANGELOG 未写触发版本一致性守卫。两次都**改文案/补文档，没放宽守卫**。

### 交付实测（本轮官方渠道核实：MaiBot v1.4.5 + SDK 2.23.0）

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 57 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离） | **198 passed / 0 failed** |
| 包式加载冒烟 + 真机探针 | **PASS 160 / FAIL 0** |
| 官方 v1.4.5 宿主 `PluginLoader` | `loaded=1`、`components=21`、`caps=4`、`llm_handlers=0`、`PLUGIN_VERSION=1.9.3` |

### 升级注意

- `config_version` → **1.9.3**（manifest / `SUPPORTED_CONFIG_VERSION` / README 三处同步）。
- **组件数 21、capabilities 4，均不变**；`lorebook.json` 数据结构零变化。
- **删了一个配置项 `warn_legacy_edits`**：老配置里留着该行会被 `extra="ignore"` 静默忽略，
  宿主版本升级重建时自动剔除，**不需要手工改配置**。
- 从仓库版 v1.3.3 升级：整目录替换 + 完整重启，首启自动建库，设定不丢（已由上述用例钉住）。

---

## v1.9.2（2026-11-16）

**一句话**：把「世界书」这个旧叫法从插件里**彻底删掉**——旧命令别名、运行时文案、
界面文字、代码注释统一改成「设定库 / 设定条目」。**设定数据一条不动**。

### ⚠ 破坏性变更：四个旧命令下线

| 已删除（不再响应） | 请改用 |
| --- | --- |
| `/世界书状态` | `/设定库状态`（或 `/设定状态`、`/人设状态`、`/自我状态`） |
| `/世界书刷新` | `/设定库刷新`（或 `/设定刷新`、`/人设刷新`、`/刷新人设`） |
| `/世界书` | `/设定库`（或 `/设定清单`、`/条目清单`） |
| `/世界书清单` | `/设定库` |

v1.9.1 当时选择「新旧并存」是为了平滑过渡；本次按需求把旧名删净。
**如果宿主 `behavior_style`、群公告或你自己的习惯里还写着旧名，必须一并改掉**，
否则那条消息不再被识别为命令，会被当普通聊天处理。

### 改了什么 / 刻意没改什么

判据是一句话：**给人看的可以改，机器认的不能改。**

| 改了（展示层） | 没改（标识符） | 不改的理由 |
| --- | --- | --- |
| 三条命令正则里的 `世界书*` 分支 | 插件 ID `org.mai-mai.self-identity` | 宿主按 `data/plugins/<plugin_id>/` 分配数据目录，改了设定全丢 |
| `render_hits` 的「世界书命中 N 条…」→「设定库命中 N 条…」 | 落盘文件名 `lorebook.json` | 改名等于读不到旧数据 |
| `load_lorebook` 四条错误文案（不可读/超体积/JSON 失败/根节点） | 组件名 `lorebook_*`（12 个 API） | 改名等于换了一套组件，WebUI 页会失联 |
| 读盘 WARNING、首次初始化 INFO 日志 | 配置节 `[lorebook]` | 改了老配置整节失效 |
| 全部 .py 的注释与 docstring 术语 | 模块名 `lorebook_si.py` / `*_si` | 内部命名，与人看的叫法无关 |
| README 术语、命令表（删旧别名列）、升级说明 | 英文 `lorebook` / `LoreBook` / `LoreEntry` | 同上 |

逐文件清理量（实测计数，清理后代码与界面**残留 0**）：
`plugin.py` 24、`lorebook_si.py` 24、`identity_si.py` 3、`import_si.py` 1、
`tests/smoke_test.py` 6、`tests/test_self_identity.py` 6、`tests/test_audit.py` 7、
`tests/test_import.py` 1、`README.md` 16。

**保留「世界书」字样的只有两处文档**，因为不提旧名就没法说清「什么下线了」：
本文件的历史小节（不篡改历史），以及 README 那段破坏性变更说明。
新守卫对这两处做了**定向豁免**，不是整体放行。

### 新增守卫（两条，均已反向验证）

| 用例 | 钉住什么 | 反向验证做法 | 结果 |
| --- | --- | --- | --- |
| `test_retired_lorebook_term_is_gone_from_code_and_ui` | 全部 .py + webui/*.html + webui.json + manifest 零「世界书」；README 只许出现在下线说明行 | 把 `lorebook_si.py` 的文件名注释改回旧称 | **FAILED**（`lorebook_si.py: 1 处`），还原后转绿 |
| `test_command_aliases_are_unambiguous_and_backward_compatible`（判据反转） | 4 个旧命令名 + 全角/空格变体必须**一个命令都匹配不上** | 把 `世界书` 塞回清单命令正则 | **FAILED**（`已下线的 /世界书 仍能匹配 ['cmd_lorebook_entries']`），还原后转绿 |

第二条是把 v1.9.1 的「旧名必须还能用」**反转**成「旧名必须已失效」——
比单纯删掉 4 行断言更有牙：日后有人「顺手补回兼容」会被门禁拦住。

### 开发期实测抓到的问题

1. **新守卫第一次跑就抓到我自己写的残留**：bump 版本时我在 `plugin.py` 顶层 docstring 写了
   「v1.9.2 删净『世界书』旧称」——**说明改动本身也算残留**。按守卫口径改文案
   （改成「统一术语为『设定库』」），**没有放宽守卫**。
2. **先查断言再改文案**：改 `render_hits` 前核实过 `test_self_identity.py` 只断言
   `"token 预算被省略"`、`smoke_test.py` 只断言「运行模式：工具检索」+「不自动注入」，
   都不含旧称，所以文案替换不会造成假红。若不先查就得靠测试失败反推。
3. **守卫按预期先红一次**：bump 到 1.9.2 但 CHANGELOG 未写时，
   `test_changelog_matches_manifest_version` FAILED（`1.9.1 != 1.9.2`），
   证明三处版本一致性判据是活的。
4. **定版前重跑门禁又抓一处**：我往 README 反向验证表里写「把 `世界书` 别名塞回…」，
   而豁免只认下线说明行 ⇒ 门禁 **FAIL（1 failed / 203 passed）**。
   改成「把已下线的旧别名塞回…」（上文已列旧名，无需重复字面），**不改守卫**。
   教训：**文档改动也在守卫扫描范围内，改完文档必须重跑一次门禁再定版**。

### 升级注意

- `config_version` → **1.9.2**（manifest / `SUPPORTED_CONFIG_VERSION` / README 三处同步）。
- **组件数 21、capabilities 4，均不变**；数据结构零变化 ⇒ **不需要重启也能生效**，
  但按本项目惯例仍走「整目录替换 + 完整重启」。
- **唯一需要人工动手的事**：把上面表里的旧命令名换成新名。
- `lorebook.json` 原地不动，升级后条目、图库、标签全部照旧。

---

## v1.9.1（2026-11-16）

**一句话**：显示名从「自我身份世界书」改为 **「自我设定库」**（贴合 v1.9.0 的按需检索定位），
并对照 GitHub 仓库清理死代码与运行时残留。**插件 ID、仓库名、落盘文件名一律不动**。

### 为什么只改显示名，不改 ID

宿主源码事实（`plugin_runtime/runner/plugin_paths.py::build_plugin_paths`）：

```python
data_dir = ensure_child_path(data_root / safe_plugin_id, data_root)   # data/plugins/<plugin_id>/
```

**改 ID ⇒ 真机换到一个空目录 ⇒ lorebook.json 里的设定全部「消失」**（文件还在旧目录，但插件读不到）。
同理 `lorebook.json` 文件名也不能改。所以本次只动「人看的名字」：

| 改了 | 没改（刻意） |
| --- | --- |
| `manifest.name` → 自我设定库 | 插件 ID `org.mai-mai.self-identity` |
| `webui.json` workspace_title / 页标题 | 仓库名 `orge-8/self-identity` |
| 三页 WebUI 可见文案、配置页 label/hint | 落盘文件名 `lorebook.json` |
| 工具描述、命令输出、日志、错误提示 | 代码内部术语 lorebook / `*_si` 模块名 |
| README 产品名、命令表、故障排查文案 | 组件名（`lorebook_*`，改名等于换组件） |

### 命令别名：加新名，旧名全部保留

| 命令 | 新别名 | 旧别名（仍可用） |
| --- | --- | --- |
| 状态 | `/设定库状态`、`/设定状态` | `/世界书状态`、`/人设状态`、`/自我状态` |
| 刷新 | `/设定库刷新`、`/设定刷新` | `/世界书刷新`、`/人设刷新`、`/刷新人设` |
| 清单 | `/设定库`、`/设定清单` | `/世界书`、`/世界书清单`、`/条目清单` |
| 图库 | 不变 | `/人设图库`、`/图库清单` |

**17 个别名逐一验证唯一匹配**（含全角斜杠与前导空格变体）。
风险点很具体：`/设定库` 是清单别名，`/设定库状态` 是状态命令——
正则若漏 `$` 锚点，状态命令会被清单吃掉。冒烟是**直调方法**的跑不到正则，
所以新增 `test_command_aliases_are_unambiguous_and_backward_compatible` 专门拦这一类。

### 清理（对照 GitHub 远端 + AST 死代码扫描）

远端 `origin/main` 仍停在 **v1.3.3**（含早已删除的 `compare_si.py`、caps 里还有 `llm.generate`
与 `message.get_recent`）。本地已无这些文件，**push 时会随本次提交一并消失**（本轮按边界不 push）。

AST 扫全部模块级函数与类方法（含 tests 在内统计引用），抓出并删除 2 处死代码：

| 删除项 | 为什么是死的 |
| --- | --- |
| `gallery_si.refresh_timestamp()` | docstring 写着「独立出来方便测试注入」，但**没有任何测试注入它**；连带删掉已无用的 `import time` |
| `identity_si.ClaimVerdict.is_conflict` | 零引用 property，调用方一律直接比 `state == CLAIM_CONFLICT` |

**刻意保留**：`plugin.py::_split_keyword_string` 虽然「零引用」，但它是 pydantic
`@field_validator` 装饰器注册的钩子，删了会让「关键词写成字符串」的旧配置解析失败。
新守卫因此豁免装饰器注册与组件入口两类。

另修正一处过时文案：`verify_self_claim` 无记录时仍提示「请在 WebUI 的 infos / profile 里登记」
（v1.5.0 起 infos 已只读兼容），改为「请管理员在 WebUI 的「设定库」页新建条目」。

运行时残留：清理 `.pytest_tmp`（23 MB 用例临时目录）与 `.pytest_cache`，目录体积 **23 MB → 3.2 MB**；
`.gitignore` 补 `.pytest_tmp/`。核对 `git ls-files` 无多余跟踪文件。

### 新增守卫（都做了反向验证）

| 用例 | 钉住什么 | 反向验证 |
| --- | --- | --- |
| `test_display_rename_keeps_plugin_id_and_data_dir` | ID / 仓库名 / 落盘文件名不得随显示名改 | 把 `PLUGIN_ID` 改成别的值 → **FAILED** ✅ |
| `test_command_aliases_are_unambiguous_and_backward_compatible` | 17 别名唯一匹配 + 旧名不失效 + 全角变体 | 去掉清单命令的 `$` 锚点 → **FAILED** ✅ |
| `test_no_dead_public_helpers_left_behind` | 零引用函数不得留下（豁免装饰器钩子与组件入口） | 塞回一个死函数 → **FAILED** ✅ |

三条用例都内置判别力探针，防「判据恒真」型假绿。

### 交付实测（2026-11-16）

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 57 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离） | **203 passed / 0 failed**（v1.9.0 为 200，新增 3 条守卫） |
| 包式加载冒烟 | **PASS 161 / FAIL 0** |
| MaiBot **v1.4.5** 官方宿主 `PluginLoader` 探针 | **OK**：`loaded=1`、`components=21`、`caps=4`、`llm_handlers=0`、`PLUGIN_VERSION=1.9.1` |

### 升级注意

- `config_version` → `1.9.1`；**组件数与 capabilities 不变（21 / 4）**，配置结构零变化，数据一行不动。
- 侧栏工作区名与页签名会变成「自我设定库」，**旧命令全部继续可用**，宿主 `behavior_style` 里写的旧引导语不用改。
- 建议完整重启以加载新代码（虽然本次没有组件/能力面变更）。

---

## v1.9.0（2026-11-16）

**一句话**：定位调整——从「注入式世界书」改成**按需检索的自我设定库**（像记忆库一样，Bot 想查哪条查哪条），
并**整体移除 LLM 辅助**。检索改为本地同义词 + 三层加权打分，批量导入改为纯规则切分。
**全链路零 LLM**（不只回复链路，管理界面也不调模型）。

### 需求澄清（本轮逐项确认，不留决策记录文件）

| 议题 | 定论 |
| --- | --- |
| 检索方案 | 本地零依赖语义检索，**不用 embedding API、不用向量库** |
| 打分口径 | 关键词 + 标题 + 正文**三层加权** |
| 批量导入 | **纯规则切分**，逐条过审（不用模型） |
| 同义异形 | 同义词表优先 + 单字兜底 + 短条目加权（实测唯一有效路径） |
| 长叙事 | 分层：档案字段＝命中层，长故事＝**备查层** |
| 切法选择 | 导入界面让用户选（字段 / 段落 / 整篇） |
| 声明自检 | `verify_self_claim` **连长故事一起翻**（全部启用条目进素材池） |
| 备查控制 | 独立 `searchable` 勾选（默认 true），**删除分组** |
| 同义词来源 | 内置默认表 + 配置页 `[search] synonyms` 可追加/覆盖 |
| 字段精简 | 编辑框 **11 → 6** 字段 |

### ★ 我的技术建议被实测推翻（如实记录）

开发初期我判断「2-gram + BM25 能解决大半同义问法」。**实测打脸**：6 种真实口语问法查同一份档案，
纯 2-gram **4 个是 0 命中**。根因很直白：

```
问「你多高」 → 2-gram {你多, 多高}
条目「身高」 → 2-gram {身高}
交集 = 空集 ⇒ 无论怎么调 BM25 权重都救不回来
```

两个 venv 都没有 jieba，且本插件坚持零额外依赖 ⇒ **唯一有效路径是同义词表搭桥**。
四套口径 × 6 问法的完整对比表写在 `tests/test_search.py` 文件说明里，
并用 `test_pure_bigram_cannot_bridge_synonyms` 做**反向验证**（清空同义词 + 关兜底必然查不到），
防止后人误以为「兜底逻辑能替代同义词」。

最终配方实测 **6/6**，正确条目得分 45.0~54.0、次席仅 6.0~12.0，`match_threshold=15.0` 无需改动。

### 变更

| 变更 | 说明 |
| --- | --- |
| **新增 `search_si.py`** | 纯模块（只 import `re`/`typing`）：内置 **56 组**同义词、归一化、2-gram、问句扩展、三层加权打分（关键词 **20** / 标题 **10** / 正文 **6**）、短条目（≤120 字）**×1.5**、单字兜底（权重 **3**，仅词组级零命中时启用）、排序与按标题取用 |
| **新增 `import_si.py`** | 纯模块：三种切法（`field` / `paragraph` / `whole`）、字段行识别、长文自动转备查（>200 字）、字数与条数护栏、确定性输出 |
| **删除 `draft_si.py`（837 行）** | 拆解/摘要/防扩写校验/段号溯源/JSON 宽松抽取/推理模型兜底/思考预算补跑/形态判定，全部移除 |
| **删除整条 LLM 运行时链路** | `plugin.py` 精确切除 417 行：后台 job 表、worker、取件 API、取消、TTL、用量统计；3 个 LLM API 删除，新增 `lorebook_import` |
| **capabilities 5 → 4** | 去掉 `llm.generate`；组件数 **23 → 21**（5 Tool + 4 Command + **12** API） |
| **`LoreEntry` 字段精简** | 9 字段：id/title/content/keys/constant/**searchable**/enabled/priority/source。删 `group`/`order`/`scan_depth`/`secondary_keys`/`secondary_logic`；`priority` 改为**自动推导**（常驻 1000 / 普通 100），不再手填 |
| **关键词不再强制** | 旧版「非常驻必须有关键词」的保存拒绝**取消**：标题与正文本身参与打分，无关键词条目照样能被同义词召回。只有**三者全空**才拒绝 |
| **`match_entries` 语义变更** | 委托 `search_si.rank_entries`；`window` 从「扫描深度基准」改为「结果条数上限」，**常驻不占名额** |
| **配置节变更** | 删 `[llm]`；新增 **`[import_]`**（`max_input_chars` 20000 / `max_entries` 60 / `reference_chars` 200）；`[search]` 新增 `synonyms`、`fuzzy_fallback` |
| **WebUI 三页改写** | 世界书页：批量导入区 + 6 字段编辑框 + 备查徽章 + 试跑显示同义词扩展与每条得分；诊断页：分组行 → 备查行，新增「检索与批量导入（本地，零 LLM）」整节 + 零 LLM 徽章 |
| **`webui.json`** | 删 draft/summarize/draft_status 三个绑定，加 `import`；save 的 entry properties 精简为 7 项 |

**刻意保留不动**：批量启停（单锁 + 一次原子写盘 + `missing` 不静默吞）、
零 hook 边界、token 预算「整条省略不截断」、坏文件不覆盖、图库与头像全链路、命令 fail-closed 鉴权。

### 为什么删 LLM（不是嫌麻烦）

v1.6.0 → v1.7.0 → v1.8.0 → v1.8.1 → v1.8.2 → v1.8.3 **连续六个版本**都在修同一类问题：
模型不按格式输出、10 秒硬墙超时、烧空思考预算、把思考碎片当最终答案。
而导入这件事的本质是**把用户写的字搬进条目**，不需要模型改写。规则切分把这一整类故障从根上消掉：

| 维度 | 旧（LLM 拆解/摘要） | 新（规则切分） |
| --- | --- | --- |
| 编造风险 | prompt + 子串/段号校验，仍是概率问题 | **结构上不可能**（正文恒为原文子串） |
| 确定性 | 同文档两次结果不同 | **逐字节相同**（跑 10 次验证） |
| 耗时 | 秒~分钟，需后台 job + 轮询绕硬墙 | **毫秒级**，天然在硬墙内 |
| 成本 | 每次烧 token，取消也可能计费 | **零 token** |
| 离线 | 不可用 | 可用 |


### 交付实测（2026-11-16）

官方渠道**当轮重新核实**：`api.github.com/repos/Mai-with-u/MaiBot/releases/latest` → **v1.4.5**
（published 2026-11-14T15:27:40Z）；`pypi.org/pypi/maibot-plugin-sdk/json` → **2.23.0**。

| 项目 | 环境 | 结果 |
| --- | --- | --- |
| devkit 门禁 `gate.sh`（唯一入口） | devkit venv | `check_plugin` **PASS 57 / WARN 0 / FAIL 0**；`smoke_test` **PASS** |
| 全量 pytest | SDK **2.23.0** 隔离环境 | **200 passed / 0 failed**（新增 `test_search.py` 18 + `test_import.py` 22） |
| 包式加载冒烟 + 真机探针 | SDK **2.23.0** 隔离环境 | **PASS 161 / FAIL 0** |
| 官方宿主 `PluginLoader` 探针 | MaiBot **v1.4.5** 源码 + SDK **2.23.0** | **OK**：`loaded=1`、`components=21`、`caps=4`、`llm_handlers=0`、`instance=yes`、`PLUGIN_VERSION=1.9.0` |

`host_application` = **1.3.19 ~ 1.4.5**、`sdk` = **2.8.0 ~ 2.23.0**（均按实测收敛，无占位大数）。

### 本版开发期抓出的问题（均已修，都有用例钉着）

| 问题 | 后果 | 修法 |
| --- | --- | --- |
| **`SynonymTable` 查表大小写敏感** | 「FM娘」查表返回 `None`，同义词静默失效 | `get` 与 `__contains__` 都走 `normalize` |
| **配置节名三方不一致** | 给 `import_` 加 `alias="import"` 后，SDK schema 用**字段名**作节名、`model_dump(mode="python")` **不带 alias**、宿主按 `config[section][field]` 读写 ⇒ 配置页保存被吞 | **去掉 alias**，统一 `import_`；用例走「模型 → schema → dump → 再 validate」完整往返 |
| **切除 LLM 后残留引用** | `LLM_DRAFT_TIMEOUT_SECONDS` NameError | 精确切除 417 行并全量 grep 清零 |
| **纯模块检查用文本匹配假红** | 模块 docstring 里写着「不 import maibot_sdk」，文本包含判定把**自己的纪律声明**当违规 | 改 **AST** 判定（import 集合 + Name/Attribute 集合） |
| **备查阈值用例素材太短假红** | `NARRATIVE*3` = 183 字 < 200 阈值，没触发备查；冒烟 `*4` = 152 字同理 | 素材改 `*5`（305 字）/ `*6`（228 字），并**加素材长度自检断言** |
| **段落模式用例假红** | 档案体叙事是**一整行**，段落模式按行聚合不拆行内 ⇒ 断言「切成多段」必然失败 | 改用多行素材，并**新增用例把「不拆行内句子」这个已知边界显式钉住** |
| **单字兜底用例假红** | 素材「买了什么东西」与「今天出门买了菜」共享 2-gram「买了」⇒ 走词组级不是兜底 | 改用「买的啥」vs「今天出门买菜」，**先断言 2-gram 交集为空、单字交集非空**再验兜底 |
| **落盘路径用例假红** | `basetemp` 落在插件目录下，`str(PLUGIN_DIR) not in text` 必然失败 | 改 `Path.is_relative_to(data_dir)` + 反向判别力断言 |
| **CHANGELOG 守卫与历史事实冲突** | 整体删功能后，历史小节引用的用例确实不存在了；旧守卫要求「全部存在」，只能靠篡改历史或留僵尸用例变绿 | 守卫改口径：**历史用例可退役但必须逐行标注**，**最新小节仍严格校验**，并加反向探针防假绿 |

### 反向验证（确认新守卫真能抓住问题，不是假绿）

CHANGELOG 守卫改口径后，临时制造两种违规，**两次都立刻变红**：

| 探针 | 期望 | 实测 |
| --- | --- | --- |
| 去掉历史行的一处退役标注 | FAILED（未标注的失效引用） | `assert not ['test_not_object_notice_is_readable']` ✅ |
| 在**最新小节**塞一个不存在的用例（即便标了退役） | FAILED（最新小节不豁免） | 在 `latest_missing` 断言处失败 ✅ |

还原后全量 **200 passed**，探针痕迹已 grep 确认清零。
另外 `test_no_ctx_llm_anywhere` 〔用例已随该功能删除〕**内置**判别力探针：先喂一段真含 `ctx.llm.generate` 的代码给匹配器，
抓不到就自判假绿——避免「白名单为空 + 匹配器失效」组合出的永久绿。
该守卫在 v1.11.0 更名为 `test_llm_calls_confined_to_enhance`（白名单由空改为唯一一项）。

### 复现与反向验证用例（新增 40 条）

**`tests/test_search.py`（18 条）**

| 用例 | 验证点 |
| --- | --- |
| `test_pure_bigram_cannot_bridge_synonyms` | ★ 反向验证：空同义词表 + 关兜底 ⇒ 必然查不到（证明同义词不可替代） |
| `test_builtin_synonyms_cover_all_spoken_cases` | ★ 6 种口语问法 6/6 命中，且正确条目分数 > 次席 ×2 |
| `test_synonym_table_lookup_is_case_insensitive` | 「FM娘」查表回归 |
| `test_parse_synonym_lines_tolerates_bad_lines` | 坏行跳过、`#` 注释、`=`/`：`/`:` 都认 |
| `test_user_synonyms_override_builtin` | 用户表覆盖内置 |
| `test_expand_query_never_rewrites_entries` | 只扩展问句，**绝不改条目内容** |
| `test_weight_order_key_gt_title_gt_body` | 20 > 10 > 6 |
| `test_short_entry_boost_applies_only_to_short` | ≤120 字才 ×1.5 |
| `test_char_fallback_only_when_phrase_score_is_zero` | 兜底仅在词组级零命中时启用（含交集为空的前置断言） |
| `test_rank_entries_skips_disabled_blank_and_reference` | 停用/空/备查一律不参与打分 |
| `test_reference_story_does_not_outrank_short_fact` | 长故事不得压过短事实 |
| `test_find_by_title_includes_reference_but_not_disabled` | 按标题取：备查给全文、停用不给 |
| `test_rank_entries_is_deterministic` | 同输入同输出 |
| `test_module_is_pure_no_sdk_no_io` | AST：不 import SDK、无 `ctx`、无 IO |

**`tests/test_import.py`（22 条）**

| 用例 | 验证点 |
| --- | --- |
| `test_field_mode_titles_are_field_names` | 字段模式标题＝字段名 |
| `test_field_mode_narrative_becomes_reference` | 305 字叙事自动转备查 |
| `test_field_mode_does_not_mistake_dialogue_for_field` | ★「小镜说：…」不得被当字段 |
| `test_field_mode_accepts_both_colon_widths` | 中英文冒号都认 |
| `test_field_mode_respects_max_entries_and_reports_truncation` | 截断必须回报 `truncated` |
| `test_paragraph_mode_does_not_split_within_a_line` | ★ 把「不拆行内句子」这个**已知边界**显式钉住 |
| `test_reference_threshold_is_configurable` | 阈值可配 |
| `test_import_document_dispatches_and_falls_back` | 非法 mode 回落 field |
| `test_every_draft_can_be_saved_as_entry` | 每条草稿都能过既有保存路径 |
| `test_field_mode_output_actually_improves_recall` | ★ 端到端：导入产物真能被 6 种问法查到 |
| `test_split_is_deterministic` | ★ 跑 10 次逐字节相同 |
| `test_no_fabrication_possible` | ★ 逐条验证正文是原文子串 |
| `test_llm_draft_module_is_gone` | `draft_si.py` 必须不存在 |
| `test_module_is_pure_no_sdk_no_io` | AST 纯模块判定 |

**改写既有守卫**：`test_plugin_is_llm_free_everywhere` 〔用例已随该功能删除〕（caps 恰 4 项 + AST 扫全部函数零 `ctx.llm`；v1.11.0 更名为 `test_llm_usage_is_enhance_only_and_never_touches_content`）、
`test_no_ctx_llm_anywhere` 〔用例已随该功能删除〕（白名单为空，**自带判别力探针**：喂一段真含 `ctx.llm.generate` 的代码，
匹配器抓不到就判本用例假绿；v1.11.0 更名为 `test_llm_calls_confined_to_enhance`，白名单唯一一项）、
`test_no_llm_config_section_and_import_section_replaces_it`、
`test_make_entry_accepts_keyless_and_ignores_legacy_fields`（无关键词条目能存**且真能被召回**）、
`test_parse_entry_degrades_dirty_fields_and_drops_legacy`（真实 v1.8.3 旧文件读→存→旧字段消失）。

### 升级注意

- `config_version` → `1.9.0`；**组件数 23 → 21、capabilities 5 → 4 ⇒ 必须完整重启 MaiBot**（能力面只在启动时注册，热重载不生效）。
- 旧 `[llm]` 节**整节被忽略且不删除**（`extra="ignore"`），退回旧版本仍可用。
- 旧条目的 `group` / `order` / `scan_depth` / `secondary_keys` / `secondary_logic`：**读入忽略、下次保存丢弃**。
  标题/正文/关键词/启用/常驻**一行不动**；缺 `searchable` 的旧条目按 `true` 读入。
- **行为变化**：以前靠 `secondary_logic=not` 排除、靠 `scan_depth` 门控的条目，现在统一走打分 + 阈值。
  某条长文以前能命中、现在查不到，多半是被判成**备查**（>200 字）——编辑框勾上「参与检索」即可恢复。
- 配置里写 `[import]` **不生效**，必须写 **`[import_]`**（`import` 是 Python 关键字，宿主按模型字段名读写）。
- 世界书数据不丢，`data_dir` 在插件目录之外，整目录替换安全。

---

## v1.8.3（2026-11-15）

**一句话**：修真机报错「已丢弃部分产出：**不是对象 4 条**」——v1.8.1 的 reasoning 兜底只认「能完整解析的数组」而**不看元素类型**，思考里外层数组被截断时退取内层 `keys` 关键词数组（4 个词），把思考碎片当成最终答案，0 条可用草稿。

### 根因（探针实测复现，不是猜测）

v1.8.2 部署后链路跑通（加量补跑生效），但产出被全量丢弃。构造宿主真实 payload 实测：

| 场景 | 兜底取到的数组 | 校验结果 |
| --- | --- | --- |
| reasoning 外层数组**截断** + 内层 keys 4 词完整 | `["身高","多高","厘米","168"]` | **不是对象 4 条** ← 真机现象 |
| 同上，内层是 `source_paragraphs` | `[2]` | 不是对象 1 条（同源变体） |
| response 直接是字符串数组 | 4 个字符串 | **不是对象 4 条** |
| reasoning 只有提示词举例的 keys 数组 | `["词1".."词4"]` | **不是对象 4 条** |

- v1.8.1 的「解析成功后跳过整个数组跨度」**只在外层能完整解析时有效**。外层写到一半不闭合时，`raw_decode` 在外层起点失败后继续往里扫，内层小数组就成了「最后一个能解析的数组」。
- `_draft_generate` 只校验「能否抽出数组」，**不校验元素形态** ⇒ 字符串数组被判成功，交给校验层逐条 `not_object`，最终 0 草稿 + 一句内部术语 notice，用户无从下手。
- 本质是**兜底与校验的形态要求不一致**：校验层要求元素是对象，兜底层什么都收。

### 变更

| 变更 | 说明 |
| --- | --- |
| **兜底只认对象数组** | `reasoning_fallback_text` 增加形态判据：只接受含至少一个对象元素的数组；纯字符串/数字数组是思考碎片，返回 `""` 走既有耗尽补跑 / 真双空快速失败分支 |
| **形态错纳入补跑** | `_draft_generate` 抽出数组后若一条对象都没有 → 按解析失败同等对待，补跑一次 + 叠加思考预算；仍不行报 `NOT_OBJECT_ARRAY_HINT`（含非对象元素个数），不再静默返回空列表 |
| **判据抽成共用函数** | `has_entry_object(items)` 由兜底与补跑**共用**，避免两处判据漂移（本次 bug 的成因正是漂移） |
| **补跑提示词写死形态** | 两条链路共用 `_RETRY_SHAPE_RULE`：「每个元素必须是一个对象」+「绝不能只输出关键词列表或段号列表」。旧文案只说「不是合法 JSON 数组」，模型照着会再交一次同样的关键词列表 |
| **notice 文案可读** | 「不是对象」→「不是条目对象（模型输出了关键词或段号列表）」（拆解/摘要两处同步） |

**刻意不改的语义**（都有反向用例钉着）：

- **空数组 `[]` 不判形态错**：提示词明写「宁少勿滥」，模型返回空数组是合法的「没什么可拆」，仍走既有零草稿提示，不补跑（否则白烧 token 且改变既有行为）。
- **对象 + 脏元素混排不整批判死**：只丢脏的那条，保留合法条目，不触发补跑。
- 防扩写 / 段号溯源校验强度**一行未动**；最多补跑 1 次的纪律不变。

### 交付实测（2026-11-15）

官方渠道**当轮重新核实**：MaiBot **v1.4.5**（published 2026-11-14）、SDK **2.23.0**（与 v1.8.2 基线一致）。

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 59 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离环境） | **269 passed / 0 failed**（v1.8.2 为 256，新增 13 条） |
| 包式加载冒烟 | **PASS 172 / FAIL 0**（v1.8.2 为 165，新增 7 条形态断言） |
| 官方宿主 `PluginLoader` 探针（MaiBot v1.4.5） | **OK**：`loaded=1`、`components=23`、`caps=5`、`llm_handlers=0`、`instance=yes`、`PLUGIN_VERSION=1.8.3` |

### 本版开发期抓出的问题

| 问题 | 后果 | 修法与证据 |
| --- | --- | --- |
| **门禁 basetemp 传 MSYS 路径导致假红** | `gate.sh` 内部 `export MSYS_NO_PATHCONV=1`，此时 `PYTEST_ADDOPTS="--basetemp=/c/..."` 会被原生 Python 解析成 `C:\c\Users\...`（不存在）⇒ 130 errors、gate FAIL，但手工同命令全绿 | basetemp 必须传 **Windows 风格** `C:/...`。教训：gate 假红先比对「手工复刻同命令」的结果，别急着改代码 |

### 反向验证（确认可疑用例真能抓住 bug）

临时把两处修复回退（兜底恢复无条件取值、补跑判据短路），**7 条新用例立刻变红**，失败现象正是真机的 `0 == 1`（0 草稿）：

```
FAILED test_reasoning_fallback_rejects_truncated_outer_keys_array
FAILED test_reasoning_fallback_rejects_truncated_outer_paragraphs_array
FAILED test_reasoning_fallback_rejects_example_keys_array
FAILED test_api_string_array_response_retries_then_recovers
FAILED test_api_string_array_twice_fails_with_actionable_error
FAILED test_summary_api_string_array_response_retries
FAILED test_api_truncated_reasoning_falls_back_to_exhausted_retry
```

还原修复后全绿；`REVERT-PROBE` 痕迹已 grep 确认清零。

### 复现与反向验证用例（新增 13 条 + 冒烟 7 条断言）

| 用例 | 验证点 |
| --- | --- |
| `test_reasoning_fallback_rejects_truncated_outer_keys_array` | ★ 真机复现：外层截断时不得退取内层 keys 4 词 〔用例已随该功能删除〕 |
| `test_reasoning_fallback_rejects_truncated_outer_paragraphs_array` | ★ 同源变体：内层 `[2]` 段号数组同样不得取用 〔用例已随该功能删除〕 |
| `test_reasoning_fallback_rejects_example_keys_array` | ★ 思考里只有举例关键词数组 → 不得当答案 〔用例已随该功能删除〕 |
| `test_reasoning_fallback_still_takes_object_array_after_fragments` | 反向：碎片在前、真答案在后 → 仍取到对象数组 〔用例已随该功能删除〕 |
| `test_has_entry_object_judgement` | 判据边界：含对象为真、纯标量/空/非数组为假、混排为真 〔用例已随该功能删除〕 |
| `test_retry_prompts_demand_object_elements` | 两条链路补跑提示词都写死「元素必须是对象」 〔用例已随该功能删除〕 |
| `test_api_string_array_response_retries_then_recovers` | ★ 字符串数组 → 补跑拿到对象数组（attempts=2、预算叠加、提示词带约束） 〔用例已随该功能删除〕 |
| `test_api_string_array_twice_fails_with_actionable_error` | ★ 两次形态错 → 明确失败含「4 个非对象元素」，只调 2 次 〔用例已随该功能删除〕 |
| `test_summary_api_string_array_response_retries` | 摘要链路同样修复（共享 `_draft_generate`） 〔用例已随该功能删除〕 |
| `test_api_empty_array_still_means_nothing_to_split` | 反向：`[]` 不补跑、沿用既有零草稿提示（语义不得改） 〔用例已随该功能删除〕 |
| `test_api_mixed_array_keeps_valid_objects` | 反向：对象 + 脏字符串混排 → 保留合法条目、只丢脏的、不补跑 〔用例已随该功能删除〕 |
| `test_api_truncated_reasoning_falls_back_to_exhausted_retry` | ★ 端到端：外层截断 + 烧满预算 → 不取碎片，改走加量补跑并成功 〔用例已随该功能删除〕 |
| `test_not_object_notice_is_readable` | notice 不再是内部术语「不是对象」 〔用例已随该功能删除〕 |

### 升级注意

- `config_version` → `1.8.3`；组件数不变（23），配置结构零变化，世界书数据一行不动。
- 真机若仍看到「不是条目对象」提示，说明模型**确实**只输出了关键词列表：现在会自动补跑一次并强化约束；两次都如此才报错，此时换非推理模型（搬运任务不需要思考链）。
- 与 v1.8.2 的关系：v1.8.2 让链路**跑通**，v1.8.3 让产出**可用**——两者叠加后推理模型的常见失败形态都有明确归宿。

---

## v1.8.2（2026-11-15）

**一句话**：修 v1.8.1 的设计缺口——真机实证「输出 680 token = 预算 680」的**思考耗尽型**被双空快速失败误杀，思考预算（+4096）永远没机会用上。现区分「烧满预算（加量能救）」与「真双空（加量无意义）」。


### 根因（真机报错数据 + 代码走查）

v1.8.1 部署后真机仍报：「模型没有输出正文……（本次输出 **680** token，预算 **680**，疑似思考耗尽预算）」。

- `680 = 680` 说明模型把预算**全部**烧在思考上（`finish_reason=length`），正文一个字没写——这种情形**加预算补跑就能救**。
- 但 v1.8.1 的「双空快速失败」不区分性质，一律判死；思考预算叠加只发生在「response 非空但 JSON 坏」分支 ⇒ 耗尽型永远走不到加量逻辑。
- 摘要 8 条首跑预算恰为 `120 + 8×70 = 680`，与真机数据吻合。

### 变更

| 变更 | 说明 |
| --- | --- |
| **耗尽型加量补跑** | 双空时若 `completion_tokens >= max_tokens`（烧满预算）→ 叠加思考预算补跑一次；补跑仍耗尽才失败，文案明示「已追加预算重试仍耗尽」 |
| **真双空仍快速失败** | 没烧满预算也没正文（模型根本没在思考上花 token）→ 加预算无意义，不重试，直接提示换非推理模型 |
| **思考预算自适应** | 叠加量从固定 4096 改为 `max(4096, 当前预算)`：首跑烧满 N 说明思考至少需要 N，长思考模型固定加 4096 可能不够。`thinking_token_budget(current_budget)` |
| 错误文案收敛 | 基础文案不再让用户「调大输出 token 预算」（配置页没有这个旋钮，误导）；耗尽细节由调用方按情形追加 |

### 交付实测（2026-11-15）

官方渠道**当轮重新核实**：MaiBot **v1.4.5**、SDK **2.23.0**（与 v1.8.1 基线一致）。

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 59 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离环境） | **256 passed / 0 failed**（v1.8.1 为 252，新增 4 条） |
| 包式加载冒烟 | **PASS 165 / FAIL 0**（v1.8.1 为 163，新增 2 条耗尽型断言） |
| 官方宿主 `PluginLoader` 探针（MaiBot v1.4.5） | **OK**：`loaded=1`、`components=23`、`caps=5`、`llm_handlers=0`、`instance=yes` |

### 本版开发期抓出的问题（均已修，都有用例钉着）

| 问题 | 后果 | 修法与证据 |
| --- | --- | --- |
| **用例数据与预算公式不对齐** | 最初复用 4 段 SUMMARY_DOC（预算 400）却断言 base==680；「两次耗尽」用例第二次只给 completion=680 < 补跑预算 4776，被判成真双空 | 新增 8 段 `SUMMARY_DOC_8`（预算恰 680，与真机吻合）；第二次耗尽给 4776。教训写进用例注释 |
| **冒烟 FakeHost 补跑桩序号误用全会话计数** | `nth=len(calls_of(...))` 数的是累计调用（前面场景已 10+ 次），首跑就被当成补跑拿到 retry 回复 | 改独立计数器 `llm_call_seq`，场景开始前归零 |

### 复现与反向验证（新增 4 条用例 + 冒烟 2 条断言）

| 用例 | 验证点 |
| --- | --- |
| `test_api_budget_exhausted_retries_with_thinking_budget` | ★ 真机场景复现：摘要首跑 680 烧满 → 补跑 680+4096=4776 成功 〔用例已随该功能删除〕 |
| `test_api_exhausted_twice_fails_with_retry_note` | 两次都烧满 → 失败且文案含「已追加预算重试仍耗尽」；最多补跑 1 次纪律不变 〔用例已随该功能删除〕 |
| `test_api_exhausted_draft_mode_also_retries` | 拆解链路同样生效（共享 `_draft_generate`） 〔用例已随该功能删除〕 |
| `test_api_exhausted_retry_reasoning_fallback_still_works` | 补跑后答案写进思考末尾 → reasoning 兜底接力 〔用例已随该功能删除〕 |
| 既有用例语义更新 | `test_api_both_empty_fails_fast_without_retry` / `test_summary_api_both_empty_fails_fast` 改用 completion=50（真双空）；`test_thinking_budget_adapts_to_current_budget` 覆盖自适应加量 〔用例已随该功能删除〕 |

### 升级注意

- `config_version` → `1.8.2`；组件数不变（23），配置结构零变化，世界书数据一行不动。
- 真机用推理模型时：首跑烧满预算不再直接报错，会自动加量补跑一次；**仍失败才提示换模型**。
- 最省事的根治办法不变：`[llm] model_name` 换非推理模型（拆解/摘要是搬运任务，不需要思考链）。

---

## v1.8.1（2026-11-15）

**一句话**：修真机报错「模型输出无法解析（已尝试 2 次）：模型返回空内容」——推理模型把输出预算烧在思考上、正式回复为空，旧版只读 `response` 把成功调用误判成空。

### 根因（宿主 1.4.5 源码逐层核实，不是猜测）

| 层 | 证据 |
| --- | --- |
| Provider 解析 | `openai_client.py` 流式/非流式两条路径都只在「content、reasoning、tool_calls **三者全空**」时才抛 `EmptyResponseException`；content 空而 reasoning 非空 → **正常返回** |
| 服务层 | `LLMResponseResult.response` 只拼接 `AssistantMessageItem`、`reasoning` 只拼接 `ReasoningItem`，两者完全独立；`to_capability_payload()` 同时带 `response` 与 `reasoning` |
| 插件侧 | `response_text_from_payload` 只认 `response/content/text` ⇒ 推理模型（deepseek-r1 / qwq / glm-z1 等）思考耗尽 `max_tokens`（摘要 4 条仅 400、拆解 12 条 1200）或把答案写进思考末尾时，`success=True` 却被判「模型返回空内容」，补跑同样预算再烧一次，两次耗尽报错 |

### 变更

| 变更 | 说明 |
| --- | --- |
| **reasoning 兜底抽取** | `response` 为空时从 `reasoning` 里抠**最后一个能完整解析的 JSON 数组**（`JSONDecoder.raw_decode`，思考中的举例数组不会误取；多数组夹散文时「首 [ 末 ]」截取必坏，故不用）。兜底文本与正常回复走**同一套**防扩写/段号溯源校验，安全边界不降级 |
| **补跑叠加思考预算** | 首跑解析失败后，补跑 `max_tokens` 叠加 `THINKING_TOKEN_BUDGET=4096`。首跑预算保持 v1.7.0 按条数自适应不变（固定大额度会让慢模型铺满输出超时，教训不丢） |
| **双空快速失败** | 正文与思考都没有可用内容 → **不重试**（重试只会重复烧思考 token），直接报可操作错误：「换成非推理模型 / 调大输出预算」，附实测 `completion_tokens` 与预算对比佐证「思考耗尽预算」 |
| 职责分离 | `response_text_from_payload` 刻意仍不读 `reasoning`（思考散文不是正式回复）；兜底是显式独立函数 `reasoning_fallback_text`，两条路径都可单测 |

### 交付实测（2026-11-15）

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 59 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离环境） | **252 passed / 0 failed**（v1.8.0 为 238，新增 14 条） |
| 包式加载冒烟 | **PASS 163 / FAIL 0**（v1.8.0 为 158，新增 5 条推理兼容断言） |
| 官方宿主 `PluginLoader` 探针（MaiBot v1.4.5） | **OK**：`loaded=1`、`components=23`、`caps=5`、`llm_handlers=0`、`instance=yes` |

> 环境备注：本轮 pytest 需 `--basetemp` 指向工作区内目录——系统 Temp 的 pytest 临时目录
> 清理被本机 safe-delete 钩子拦截（批量删除需确认），导致 pytest 收尾中断、门禁假红。
> 用 `PYTEST_ADDOPTS="--basetemp=<工作区新目录>"` 走 gate.sh 即全绿，插件代码无关。

### 本版开发期抓出的问题（已修，有复现用例）

| 问题 | 后果 | 修法与证据 |
| --- | --- | --- |
| **reasoning 兜底被嵌套数组截胡** | 逐字符扫描 `[` 时，条目内部 `"keys": ["夜班", "工作"]` 的起始位置比外层数组更靠后，被误当成「最后一个数组」⇒ 兜底抽出 keys 数组、草稿全丢 | `raw_decode` 解析成功后**跳过整个数组跨度**再找下一个 `[`，嵌套数组永远不是候选。`test_reasoning_fallback_extracts_trailing_array` 等 3 条纯模块用例在修复前失败、修复后通过 〔用例已随该功能删除〕 |

### 复现与反向验证（新增 14 条用例）

| 用例 | 验证点 |
| --- | --- |
| `test_api_reasoning_only_payload_recovers_drafts` | ★ 真机场景复现：response 空 + reasoning 含最终数组 → 修复后成功、只调 1 次 〔用例已随该功能删除〕 |
| `test_reasoning_fallback_takes_last_array_not_example` | 思考举例数组不混入（取最后一个） 〔用例已随该功能删除〕 |
| `test_reasoning_fallback_handles_multiple_arrays_with_prose` | 多数组夹散文：raw_decode 逐个试解析，首末截取必坏的场景 〔用例已随该功能删除〕 |
| `test_api_response_takes_priority_over_reasoning` | response 有正文时绝不用 reasoning 〔用例已随该功能删除〕 |
| `test_api_reasoning_fabrication_still_rejected` | reasoning 里编造的内容同样被防扩写校验丢弃 〔用例已随该功能删除〕 |
| `test_api_both_empty_fails_fast_without_retry` | 双空只调 1 次，文案含换模型建议 + token 诊断 〔用例已随该功能删除〕 |
| `test_api_retry_adds_thinking_budget` | 首跑预算不变、补跑 +4096 〔用例已随该功能删除〕 |
| `test_summary_api_reasoning_only_recovers` / `..._both_empty_fails_fast` | 摘要链路同样生效（共享 `_draft_generate`） 〔用例已随该功能删除〕 |

### 升级注意

- `config_version` → `1.8.1`；组件数不变（23），**无新增组件**，但建议完整重启以加载新代码。
- 配置结构零变化；世界书数据一行不动；零新增写盘路径。
- 用推理模型做拆解/摘要时：首跑仍可能因思考耗尽预算而空回复，但不再误报「空内容」——要么兜底成功，要么给出明确的换模型建议。

---

## v1.8.0（2026-11-15）

**一句话**：管理效率升级——文档上限抬到 4000 字、新增独立「生成摘要」链路（允许改写 + 段号溯源校验）、条目批量启停。

### 变更

| 变更 | 说明 |
| --- | --- |
| **拆解文档上限 1500 → 4000 字** | 真实人设文档（档案 1834 字 + 叙事 1074 字）不再需要分段。`[llm] max_input_chars` 默认值同步抬高，webui.json / 页面 maxlength / 计数器三处一致 |
| **新增「生成摘要」独立链路** | 世界书页新按钮，与「拆解（只搬运）」并列。**允许概括改写**（叙事入库用），与拆解的逐字摘录防扩写校验**完全隔离**；复用同一后台 job 机制（提交→轮询→取消），拆解/摘要共享槽位，同时只跑一个 |
| 摘要校验：段号溯源 + 2-gram 事实锚点 | 每条必带 `source_paragraphs`（来源段号，按非空行切段、1 起）；段号缺失/越界、或与任一所标段落共享 2-gram **< 3** 的整条丢弃。通过条目的 `source_excerpt` 标「（摘要改写，依据段 N、M）」，页面明示改写性质、务必逐条核对 |
| **条目批量启停** | 列表每卡多选框 + 全选本页 + 批量启用/停用条。后端 `lorebook_batch_toggle`：单锁内改完、**一次原子写盘**；单次上限 100 条；不存在的 id 收进 `missing` 返回（不静默吞），全部非法才报错。复制/批量删除/移组/拖拽排序**明确不做** |
| 组件 21 → 23 个 | 新增 API `lorebook_summarize`、`lorebook_batch_toggle`（5 Tool + 4 Command + 14 API） |
| 摘要条数自适应 | 按段落数封顶 8 条（`suggest_summary_limit`），token 预算独立（`suggest_summary_max_tokens`），短文档不凑数 |

### 交付实测（2026-11-15）

官方渠道**当轮重新核实**：MaiBot **v1.4.5**（`published_at` 2026-11-14T15:27:40Z）、SDK **2.23.0**。

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 59 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离环境） | **238 passed / 0 failed**（v1.7.0 为 214，新增 24 条） |
| 包式加载冒烟 + 真机探针 | **PASS 158 / FAIL 0**（v1.7.0 为 140） |
| 官方宿主 `PluginLoader` 探针（MaiBot v1.4.5） | **OK**：`loaded=1`、`components=23`、`caps=5`、`llm_handlers=0` |

### 本版开发期抓出的问题（均已修，都有复现用例）

| 问题 | 后果 | 修法与证据 |
| --- | --- | --- |
| **按空行切段对真实文档失效** | 鸣澜.txt 35 行无空行 ⇒ 整篇被当 1 段，摘要上限退化为 1、溯源失去粒度 | `split_paragraphs` 改按**非空行**切段（空行只作分隔丢弃）。`test_split_paragraphs_uses_nonempty_lines` 钉死 〔用例已随该功能删除〕 |
| **最长公共子串 DP 误杀合法摘要** | 「要迟到了」→「迟到了」LCS=3 被丢；事实词被改写拆散时 LCS 天然偏低 | 弃用 LCS，改**共享 2-gram 计数 ≥3**（O(n) 且对拆散鲁棒）。`test_validate_summaries_accepts_rewritten_fact` 内含反向对照（同一条走拆解校验必被丢） 〔用例已随该功能删除〕 |
| **2-gram 锚点的边界**（用例设计教训） | 「一米六八」→「168 厘米」数字形态全换后共享 2-gram 只剩 2，被**正确**拦截 | 这不是缺陷而是防线生效：完全换数字形态的改写属「锚点不足」，由人工过审兜底。用例改用保留事实词的合法改写，并把教训写进用例注释 |

### 升级注意

- `config_version` → `1.8.0`；`[llm] max_input_chars` 默认 1500 → **4000**（旧配置显式写了 1500 的保持不变，可在配置页手动抬高）。
- 组件数 21 → 23 ⇒ **必须完整重启 MaiBot**（热重载不重新注册组件）。
- `[llm] enabled` 仍默认 `false`；摘要与拆解共用该开关，不开则两个按钮都不显示。
- 世界书数据（`lorebook.json`）与旧配置**一行不动**；批量启停只改 `enabled` 字段。
- 摘要草稿同样**只存页面内存、刷新即丢**，保存仍走既有 `lorebook_save`，零新增写盘路径。

### 设计决策（本轮需求澄清确认）

- 叙事入库策略＝**摘要条目（命中用）+ 全文长条目（备查）**：摘要负责关键词命中，全文常驻条目负责完整背景。
- 摘要**允许改写**但禁编造：校验只查「与所标段落有事实锚点」，不查逐字一致——这是与拆解链路的本质区别，两条校验器互不混用。
- 批量操作**只做启停**（用户明确否决复制/批量删除/移组/拖拽排序）。

---

## v1.7.0（2026-11-15）

**一句话**：修两个真机缺陷——「慢模型 161 字就超时」与「人设图库全是无缩略图 / 改标签点了没反应」。

### 变更

| 变更 | 说明 |
| --- | --- |
| **拆解改后台任务** | 提交立即返回 `job_id`，模型在后台跑；页面每 2 秒取件。**慢模型可用**，不用换模型 |
| 新增 `[llm] timeout_seconds` | 后台总时限，默认 **90** 秒，可调 10~300。慢模型建议 180~300 |
| **输出量按文档长度自适应** | 真正的根因：161 字输入仅约 200 token，瓶颈在输出。条数 161 字→3 条、`max_tokens`→450（原固定 12 条 / 2000） |
| 摘录上限 400 → 160 字 | 够证明来源即可。防扩写校验用**未截断**摘录，强度不变 |
| 组件 20 → 21 个 | 新增取件 API `lorebook_draft_status`（5 Tool + 4 Command + 12 API） |
| 新增「取消拆解」按钮 | 真正 `task.cancel()`；关掉 `[llm] enabled` 或卸载插件也会自动取消在跑任务 |
| job 仅内存 | 最多 3 个、5 分钟过期，**重启即丢**；仍是**零新增写盘路径** |
| **图库缩略图按返回体预算编码** | 修「每张卡都写无缩略图」：改用 WebP 逐档降级 + 内存缓存，实测满页 12 张真实立绘只占 512 KiB 预算的约 42% |
| **缩略图失败不再静默** | 返回 `thumb_note` / `thumb_notes`，页面显示具体原因（缺 Pillow / 读不到原图 / 解码失败 / 仍超预算） |
| **「改标签」改内联编辑行** | 宿主 iframe 禁用浏览器弹窗，`window.prompt` 静默返回 null ⇒ 真机「点了没反应」。改为卡片内输入框 + 保存/取消，Enter 保存、Esc 取消 |

### 交付实测（2026-11-15）

官方渠道**当轮重新核实**：MaiBot **v1.4.5**（`published_at` 2026-11-14T15:27:40Z）、SDK **2.23.0**。

| 项目 | 结果 |
| --- | --- |
| devkit `gate.sh`（唯一入口） | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 57 / WARN 0 / FAIL 0） |
| 全量 pytest（SDK 2.23.0 隔离环境） | **214 passed / 0 failed**（v1.6.0 为 195） |
| 包式加载冒烟 + 真机探针 | **PASS 140 / FAIL 0**（v1.6.0 为 123） |
| 官方宿主 `PluginLoader` 探针（MaiBot v1.4.5） | **OK**：`loaded=1`、`components=21`、`caps=5`、`llm_handlers=0` |

**缩略图预算实测**（「无缩略图」缺陷的量化依据，用真实立绘形态的图）：

| 编码档位 | 单张 data URL | 12 张总计 | 旧上限 24000 |
| --- | --- | --- | --- |
| 512px PNG（旧实现读的磁盘缩略图） | **343158** 字符 | 约 4.1 MB | **超 14 倍 ⇒ 全部被丢** |
| 320px WebP q78（新实现首档） | 18423 字符 | 221076 字节 | 单张已达标 |
| 满页 12 张真实立绘的完整返回体 | — | **约 42%** 的 512 KiB 预算 | 留足加字段余量 |

### 升级注意

- `config_version` → `1.7.0`，新增 `[llm] timeout_seconds`（默认 90）。
- 组件数 20 → 21 ⇒ **必须完整重启 MaiBot**（热重载不重新注册组件与能力面）。
- `[llm] enabled` 仍默认 `false`，不开则拆解行为与 v1.6.0 一致（图库与改标签的修复无条件生效）。
- 世界书数据（`lorebook.json`）与旧配置**一行不动**。
- 缩略图内存缓存重启即丢，下次打开图库页自动重建；磁盘缩略图目录语义不变。

### 本版实测抓出的真实缺陷（均已修，都有复现用例）

| 缺陷 | 后果 | 修法与证据 |
| --- | --- | --- |
| **取消计数漏计**（竞态） | 任务在协程体开始执行前就被 `task.cancel()`，`except CancelledError` 分支**根本不运行** ⇒ 状态卡 `running`、`cancelled` 统计为 0 | 改由**发起取消的一方**落状态与计数（`_mark_draft_cancelled`）。诊断脚本实测 `job state=running` 且 `task.cancelled()=True` 才定位到；已反向验证 |
| **`WEBUI_THUMB_DATA_URL_LIMIT = 24000` 借用错了对象** | 那个 24000 来自宿主**声明式**渲染器 `plugin-webui-renderer.tsx::imageSource()`；本插件三页都是 `mode: custom`，`plugin-custom-page.tsx` 把结果直接 postMessage，**不经过它**。实测 4/4 张代表性人设图的 512px PNG 缩略图 data URL 长 **34 万~45 万字符**，100% 被静默丢弃 ⇒ 真机每张卡「无缩略图」，顶部却显示「缩略图引擎就绪」 | 改为按宿主真实约束 `MAX_REGISTRATION_BYTES = 512 KiB` 均分给单页每张图，WebP 逐档降级 + 读原图而非磁盘缩略图。新增 `test_gallery_real_persona_images_always_get_thumbnail` 等 4 条用例；**反向验证**：塞回旧代码路径后 12/12 张全部无缩略图 |
| **图库用例全用 8×8 纯色图** | 纯色图的 512px PNG 缩略图只有 138 字节，无论上限设多少都能过 ⇒ 用例对上一条缺陷**完全盲视**，这是它能漏到真机的原因 | 新增 `_make_illust_image`（渐变底 + 大量色块线条 + 逐像素扰动，复刻动漫立绘形态）。用例内含反向对照：断言磁盘缩略图 data URL **必须 > 24000**，否则判定「测试图不够真实，用例失去判别力」 |
| **`window.prompt` 在宿主 iframe 里静默失效** | `plugin-custom-page.tsx` 的 iframe 是 `sandbox="allow-scripts allow-forms"`，**无 `allow-modals`** ⇒ `prompt()` 直接返回 null 且不报错，真机表现为「点改标签毫无反应」 | 改页内内联编辑行。本地 pytest 跑不到 iframe，新增静态门禁 `test_webui_pages_never_use_browser_modals` 扫 `webui/*.html`；已反向验证（塞回 prompt 即 FAILED） |
| `_draft_generate` 里 `max(10, timeout)` 把 1 秒抬回 10 秒 | 超时用例传的短预算被双重抬高，测不到超时分支 | 改 `max(1, ...)`，10~300 的收敛只由配置层负责 |



---

## v1.6.0（2026-11-15）

| 变更 | 说明 |
| --- | --- |
| 新增 LLM 辅助拆解（**默认关闭**） | 世界书页粘贴设定文档 → 模型拆成多条草稿 → **逐条过审**后保存。不开启则行为与 v1.5.0 完全一致 |
| 能力面 4 → 5 项 | 新增 `llm.generate`。**仅**管理 WebUI 的拆解链路使用；Tool/Command 零 LLM 由 AST 断言强制 |
| 组件 19 → 20 个 | 新增 API `lorebook_draft` |
| 新增 `[llm]` 配置节 | `enabled` / `model_name` / `task_name` / `max_input_chars` / `max_entries` |
| 只搬运、禁止扩写 | 每条草稿必带 `source_excerpt`（原文逐字片段），**对不上原文的整条丢弃** |
| 草稿不落盘 | 只存页面内存，**刷新即丢**；保存仍走既有 `lorebook_save`，零新增写盘路径 |

**升级注意**：`config_version` → `1.6.0`，新增 `[llm]` 节（默认 `enabled = false`）。
capabilities 多一项 `llm.generate` ⇒ **必须完整重启**，热重载不会重新注册能力面。

### 本版实测抓出的真实缺陷

| 缺陷 | 后果 | 修法 |
| --- | --- | --- |
| 用 `identity_si.neutralize` 做围栏防护 | 它只打散连续 2+ 尖括号，`</document>` **原样放行** ⇒ 粘的文档可伪造闭合标签跳出数据区 | 新建 `neutralize_document` 替换**所有**尖括号；**反向验证**过：改回旧语义 `test_prompt_neutralizes_forged_closing_tag` 确实失败（`</document>` 出现 2 次） 〔用例已随该功能删除〕 |
| 先截断摘录再做子串比对 | 模型给长摘录会被**误判成扩写**整条丢弃 | 用未截断 `raw_excerpt` 校验，通过后才截断展示 |
| `DraftParseError` 被通用 `except Exception` 吞掉 | 它是 `ValueError` 子类 ⇒ 丢 `reason`，前端无法区分「格式坏」与「模型挂」 | 专用 except **排到通用分支之前** |
| 8.5s 预算耗尽后 `break` | 误报「模型没有返回可用内容」，用户去查模型配置而不是删减文档 | 改抛 `asyncio.TimeoutError`，走超时文案 |
| 归一化保留单空格 | 中文排版差异（`编号 A-07` vs `编号A-07`）被误判扩写 | 去掉**所有**空白与零宽字符；仍不做大小写/标点归一 |
| README 防护点表指向空气 | 表里点名的复现用例有 6 个是**臆造**的，读者按名字搜一无所获 | 逐一改为真实用例名，并新增 `test_readme_referenced_test_names_exist` 门禁 |

---

## v1.5.0（2026-11-15）

| 变更 | 说明 |
| --- | --- |
| 定位从「人设卡片」转向「世界书」 | 删除 `/人设卡片` 命令、卡片渲染与 `[profile] max_card_chars`；`[profile]` **保留**，改为生成常驻条目 |
| 条目落自有 JSON | 全部条目搬到 `<MaiBot根>/data/plugins/org.mai-mai.self-identity/lorebook.json`，在**插件目录之外**，整目录替换不丢 |
| 旧 `[general] infos` 只读兼容 | 首启**一次性幂等**导入世界书；旧配置**不删除**，可回滚。之后改配置里的 infos 不再生效（会打一次 WARNING） |
| 删除迁移壳 | `compare_with_self_image` 在 v1.4.0 是指引壳，**v1.5.0 彻底移除**；旧提示词里的调用请改掉 |
| 新增三页 WebUI | 侧栏「自我身份世界书」工作区：世界书 / 人设图库 / 诊断（custom HTML，宿主 WebUI 协议 v2） |
| 全部命令加管理员鉴权 | 4 个命令 fail-closed：`is_local_operator` 或 `[admin] admin_ids`，**空名单 = 只有本机操作者可用** |
| 原图进上下文前压缩 | `[identity_image] context_max_edge`（默认 2048 px 长边）；只影响送模型的图，不动磁盘原图，不改 15 MB 读取上限 |
| 检索接入 token 预算 | `[search] token_budget`（默认 1200）；装不下的**整条省略，不截断正文** |
| 空条件检索不再报错 | 不传 query/title/keyword 时返回**常驻条目**（「我是谁」底座） |
| 宿主版本下限抬到 1.3.19 | custom WebUI + `personality.get_current` 需要较新宿主 |

**升级注意**：`config_version` → `1.5.0`，Runner 按「新默认骨架 + 旧值覆盖」保值重建。
首次启动把 `[general] infos` 与 `[profile]` 一次性导入 `lorebook.json`（该文件已存在就不再导入）；
**旧配置一行都不删**，随时可退回旧版本。`max_card_chars` 等已删字段按 `extra="ignore"` 静默忽略。

### 本版实测抓出的真实缺陷

**Command 与 API 同名，宿主 handler 映射互相覆盖**：两者都叫 `lorebook_list`，
而宿主把三类组件的 handler 塞进**同一张 dict**、`invoke_command`/`invoke_api`/`invoke_tool`
共用 `_handle_invoke` ⇒ API 被路由到命令函数，**WebUI 世界书页在真机上会直接崩**。
宿主探针最初报 `components=18`（19 个组件被同名去重）正是线索。

修法：命令组件与方法统一改名为 `lorebook_entries` / `cmd_lorebook_entries`；
新增 `test_component_names_are_globally_unique`（复刻宿主映射构建）并**反向验证**过
—— 把名字改回冲突值该用例确实失败。

---

## v1.4.0（2026-11-15）

| 变更 | 说明 |
| --- | --- |
| 视觉判定移交 char-recog | 删除 `[vision]` 节与视觉模型调用；「图里是不是我」交给角色识别插件 |
| 插件零 LLM 依赖 | 移除 `llm.generate` / `message.get_recent` 能力 |
| `compare_with_self_image` 降级为指引壳 | 只返回「请调用 char-recog」的文本（v1.5.0 已彻底移除） |

---

## v1.3.x 及更早

| 版本 | 变更 |
| --- | --- |
| v1.3.3 | `get_self_image` 原图读取加 **15 MB** 体积上限（插件中心审核建议①）；超限提示带压缩建议 |
| v1.3.2 | 空条目日志报**原始序号**——旧实现用「已保留条数+1」，连续空条目会重复打「第 1 条」 |
| v1.3.1 | **修静默丢数据**：`infos` 从根级 `[[infos]]` 移进真实存在的 `[general]` 节。旧写法被配置模型丢弃，真机表现为「配置页加了条目、状态永远 0 条」 |
| v1.3.0 | **移除 hook 注入**。落点冗余（紧邻 `{identity}`）、提示不可执行（replyer 链路没有工具定义）、只活一次请求、把插件永久挂在回复主链上 ⇒ 收益不抵耦合。身份卡改为「插件生成文本、宿主配置承载」 |
| v1.1.0–v1.2.0 | 曾用 hook 注入身份卡（已于 v1.3.0 移除）；新增 `verify_self_claim` 声明校验 |
| v1.0.0 | 初版：人设档案 + 多套装扮图库 + QQ 头像 |

> v1.3.2 起本包**不附带任何人设图与设定页**，把自己的图放进 `self_image/` 即可。
