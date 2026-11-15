# 更新日志 · self-identity 自我身份世界书

本文件记录**每个版本改了什么**、**升级要注意什么**，以及**实测抓出的真实缺陷**。
功能说明与配置参考见 [README.md](README.md)。

版本号与 `_manifest.json` 的 `version`、`plugin.py` 的 `SUPPORTED_CONFIG_VERSION` 三处保持一致
（由 `test_changelog_matches_manifest_version` 门禁强制）。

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
| `test_reasoning_fallback_rejects_truncated_outer_keys_array` | ★ 真机复现：外层截断时不得退取内层 keys 4 词 |
| `test_reasoning_fallback_rejects_truncated_outer_paragraphs_array` | ★ 同源变体：内层 `[2]` 段号数组同样不得取用 |
| `test_reasoning_fallback_rejects_example_keys_array` | ★ 思考里只有举例关键词数组 → 不得当答案 |
| `test_reasoning_fallback_still_takes_object_array_after_fragments` | 反向：碎片在前、真答案在后 → 仍取到对象数组 |
| `test_has_entry_object_judgement` | 判据边界：含对象为真、纯标量/空/非数组为假、混排为真 |
| `test_retry_prompts_demand_object_elements` | 两条链路补跑提示词都写死「元素必须是对象」 |
| `test_api_string_array_response_retries_then_recovers` | ★ 字符串数组 → 补跑拿到对象数组（attempts=2、预算叠加、提示词带约束） |
| `test_api_string_array_twice_fails_with_actionable_error` | ★ 两次形态错 → 明确失败含「4 个非对象元素」，只调 2 次 |
| `test_summary_api_string_array_response_retries` | 摘要链路同样修复（共享 `_draft_generate`） |
| `test_api_empty_array_still_means_nothing_to_split` | 反向：`[]` 不补跑、沿用既有零草稿提示（语义不得改） |
| `test_api_mixed_array_keeps_valid_objects` | 反向：对象 + 脏字符串混排 → 保留合法条目、只丢脏的、不补跑 |
| `test_api_truncated_reasoning_falls_back_to_exhausted_retry` | ★ 端到端：外层截断 + 烧满预算 → 不取碎片，改走加量补跑并成功 |
| `test_not_object_notice_is_readable` | notice 不再是内部术语「不是对象」 |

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
| `test_api_budget_exhausted_retries_with_thinking_budget` | ★ 真机场景复现：摘要首跑 680 烧满 → 补跑 680+4096=4776 成功 |
| `test_api_exhausted_twice_fails_with_retry_note` | 两次都烧满 → 失败且文案含「已追加预算重试仍耗尽」；最多补跑 1 次纪律不变 |
| `test_api_exhausted_draft_mode_also_retries` | 拆解链路同样生效（共享 `_draft_generate`） |
| `test_api_exhausted_retry_reasoning_fallback_still_works` | 补跑后答案写进思考末尾 → reasoning 兜底接力 |
| 既有用例语义更新 | `test_api_both_empty_fails_fast_without_retry` / `test_summary_api_both_empty_fails_fast` 改用 completion=50（真双空）；`test_thinking_budget_adapts_to_current_budget` 覆盖自适应加量 |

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
| **reasoning 兜底被嵌套数组截胡** | 逐字符扫描 `[` 时，条目内部 `"keys": ["夜班", "工作"]` 的起始位置比外层数组更靠后，被误当成「最后一个数组」⇒ 兜底抽出 keys 数组、草稿全丢 | `raw_decode` 解析成功后**跳过整个数组跨度**再找下一个 `[`，嵌套数组永远不是候选。`test_reasoning_fallback_extracts_trailing_array` 等 3 条纯模块用例在修复前失败、修复后通过 |

### 复现与反向验证（新增 14 条用例）

| 用例 | 验证点 |
| --- | --- |
| `test_api_reasoning_only_payload_recovers_drafts` | ★ 真机场景复现：response 空 + reasoning 含最终数组 → 修复后成功、只调 1 次 |
| `test_reasoning_fallback_takes_last_array_not_example` | 思考举例数组不混入（取最后一个） |
| `test_reasoning_fallback_handles_multiple_arrays_with_prose` | 多数组夹散文：raw_decode 逐个试解析，首末截取必坏的场景 |
| `test_api_response_takes_priority_over_reasoning` | response 有正文时绝不用 reasoning |
| `test_api_reasoning_fabrication_still_rejected` | reasoning 里编造的内容同样被防扩写校验丢弃 |
| `test_api_both_empty_fails_fast_without_retry` | 双空只调 1 次，文案含换模型建议 + token 诊断 |
| `test_api_retry_adds_thinking_budget` | 首跑预算不变、补跑 +4096 |
| `test_summary_api_reasoning_only_recovers` / `..._both_empty_fails_fast` | 摘要链路同样生效（共享 `_draft_generate`） |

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
| **按空行切段对真实文档失效** | 鸣澜.txt 35 行无空行 ⇒ 整篇被当 1 段，摘要上限退化为 1、溯源失去粒度 | `split_paragraphs` 改按**非空行**切段（空行只作分隔丢弃）。`test_split_paragraphs_uses_nonempty_lines` 钉死 |
| **最长公共子串 DP 误杀合法摘要** | 「要迟到了」→「迟到了」LCS=3 被丢；事实词被改写拆散时 LCS 天然偏低 | 弃用 LCS，改**共享 2-gram 计数 ≥3**（O(n) 且对拆散鲁棒）。`test_validate_summaries_accepts_rewritten_fact` 内含反向对照（同一条走拆解校验必被丢） |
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
| 用 `identity_si.neutralize` 做围栏防护 | 它只打散连续 2+ 尖括号，`</document>` **原样放行** ⇒ 粘的文档可伪造闭合标签跳出数据区 | 新建 `neutralize_document` 替换**所有**尖括号；**反向验证**过：改回旧语义 `test_prompt_neutralizes_forged_closing_tag` 确实失败（`</document>` 出现 2 次） |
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