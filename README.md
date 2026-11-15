# self-identity 自我身份世界书

给 Bot 一本**可检索的自我设定世界书（Lorebook）**：条目支持主/次关键词（AND / OR / NOT）、常驻、
分组、优先级、插入顺序、扫描深度与 token 预算裁剪；配套多套装扮人设图库、QQ 头像与声明自检。
自带**三页管理 WebUI**（世界书条目 CRUD + 命中试跑 / 图库浏览上传删除改标签 / 诊断与宿主人设只读漂移比对）。

**保持零 hook**：不改写任何模型请求。条目**只在 planner 主动调用 `search_self_information` 时才进入上下文**——
这是刻意保留的设计边界，代价与对冲手段见「零 hook 的代价与对冲」。
**图像身份判定（「图里是不是我」）由角色识别插件 [char-recog](https://github.com/orge-8/char-recog) 承担**，
本插件只在 `self_character` 非空时给出识别指引文本。

**回复链路零 LLM**：5 个 Tool 与 4 个 Command 都不调模型。LLM 辅助拆解 / 摘要
**默认关闭**，且只作用于管理 WebUI（见「LLM 辅助拆解 / 摘要」）。

- 插件 ID：`org.mai-mai.self-identity`，版本 **1.8.3**
- 基于 [SengokuCola/self_identity_plugin](https://github.com/SengokuCola/self_identity_plugin)（MIT）的思路重写
- 世界书条目语义参照 SillyTavern World Info，但**去掉全部依赖「每轮自动注入」的字段**（见下）

## 更新日志

**完整版本历史、升级注意与各版本实测抓出的缺陷，全部在 [CHANGELOG.md](CHANGELOG.md)。**

当前版本 **v1.8.3** 修真机「已丢弃部分产出：不是对象 4 条」——思考碎片被当成最终答案：

| 改了什么 | 一句话 |
| --- | --- |
| **兜底只认对象数组** | reasoning 里外层数组被截断时，不再退取内层 `keys` 关键词数组（4 个词）或段号数组当答案 |
| **形态错纳入补跑** | 模型直接输出字符串数组时不再判成功：补跑一次 + 提示词写死「每个元素必须是对象」，仍不行报可操作错误 |
| **判据共用不漂移** | `has_entry_object` 由兜底与补跑共用（本次 bug 成因正是两处形态要求不一致） |
| **提示文案可读** | 「不是对象」→「不是条目对象（模型输出了关键词或段号列表）」 |

刻意不改：空数组 `[]` 仍是合法的「没什么可拆」（不补跑）；对象与脏元素混排只丢脏的那条。

上一版 **v1.8.2** 修「思考耗尽预算」被误杀（真机 680=680 实证）：烧满预算追加思考预算补跑、真双空才快速失败。**v1.8.1** 修「模型返回空内容」：reasoning 兜底抽取。**v1.8.0** 是管理效率升级：文档上限 4000 字、独立摘要链路、批量启停。

> **升级注意**：`config_version` → `1.8.3`，组件数不变（23），配置结构零变化。
> 从 v1.7.0 及更早升级：`[llm] max_input_chars` 默认 1500 → 4000，组件 21 → 23 ⇒ **必须完整重启 MaiBot**。`[llm] enabled` 仍默认 `false`。
> 逐版本的升级细节见 [CHANGELOG.md](CHANGELOG.md)。

## 功能

| 能力 | 类型 | 说明 |
| --- | --- | --- |
| `search_self_information` | Tool | 世界书检索：主关键词 OR → 次要逻辑过滤 → 常驻并入 → token 预算裁剪；`query`/`title`/`keyword` 可组合，留空只返回常驻条目 |
| `view_all_image` | Tool | 分页浏览人设图缩略图（PIL 512px 惰性生成；页码越界自动夹取；显示装扮标签） |
| `get_self_image` | Tool | 取人设原图：**装扮标签 tag** / 序号 / 精确名 / ID / 模糊名 / `random`；进上下文前按长边压缩 |
| `get_self_avatar` | Tool | 读 `bot.qq_account` → qlogo.cn 高清头像，httpx 异步 + 24h 磁盘缓存 |
| `verify_self_claim` | Tool | 校验一句关于自己的说法 → `符合 / 冲突 / 档案无记录` + 依据条目（素材来源为世界书条目） |
| `/世界书状态` | Command | 条目数 / 常驻数 / 分组 / 预算 / 图库 / 落盘路径 / **运行模式** / 识别指引 |
| `/世界书` | Command | 文本条目清单（标题 + 关键词 + 常驻标记，给人看；编辑去 WebUI）。组件名 `lorebook_entries` |
| `/世界书刷新` | Command | 重扫图库 + 重新读盘世界书 + 同步 profile 常驻条目 |
| `/人设图库` | Command | 文本图库清单（带标签） |
| 世界书页 | WebUI | 条目 CRUD、启停、**批量启停**（多选 + 全选本页）、分组/搜索筛选、分页、**命中试跑**（看这句话命中谁、被预算挤掉谁）、**LLM 辅助拆解 / 摘要**（可选，默认关） |
| 人设图库页 | WebUI | 缩略图浏览、上传、删除、改装扮标签、重扫 |
| 诊断页 | WebUI | 世界书统计 / 落盘路径 / 图库状态 / **宿主人设只读漂移比对** / 图像判定联动 / LLM 用量统计 |

组件合计 **23 个**（5 Tool + 4 Command + 14 API），capabilities **5 项**。
图片 ID 为**纯内容哈希**（sha1 前 12 位）：改名/挪目录不换 ID，改内容才换。

## 零 hook 的代价与对冲

这是本插件最需要理解的一件事，**不是 bug，是设计取舍**：

```
条目存在 lorebook.json  ──✗ 不会自动进上下文
                        └─✓ planner 调 search_self_information → 命中条目进上下文
```

| 方面 | 现状 |
| --- | --- |
| 模型不调工具时 | 条目**等于不存在**，Bot 会凭印象作答（人设漂移） |
| 为什么不加 hook | v1.1.0–v1.2.0 曾用 hook 注入身份卡：落点冗余、提示不可执行（replyer 链路没有工具定义）、只活一次请求、把插件永久挂在回复主链上。v1.3.0 已移除，v1.5.0 继续不回归 |
| 对冲 1：工具描述强引导 | `search_self_information` 描述首句就是「回答任何关于你自己的问题前必须先调用本工具」 |
| 对冲 2：宿主 behavior_style | **建议你自己写一句**（planner 能看工具，replyer 不能），见下 |
| 对冲 3：状态命令显式标注 | `/世界书状态` 固定输出「运行模式：工具检索（零 hook，不自动注入）」 |
| 对冲 4：诊断页 mode_note | 诊断面板同样标注，避免误以为条目已经生效 |

**推荐在宿主 `bot_config.toml` 的 `[personality] behavior_style` 里加一句**（这是让身份稳定生效的关键）：

```
回答任何关于你自己的问题（名字、外貌、性格、喜好、经历、人际关系）之前，
先调用 search_self_information 查世界书，按查到的内容回答；查不到就说不知道，不要凭印象编。
被人质疑设定时用 verify_self_claim 自检。
```

> 注意分工：`behavior_style` 给 **planner**（能调工具），`personality` / `reply_style` 给 **replyer**（不能调工具）。
> 把工具调用句写进 `personality` 是无效指令，请改写成陈述句或删掉。

## 安装

1. 把整个 `self-identity/` 目录放进 MaiBot 的 `plugins/` 目录（替换升级：**整目录替换**）。
2. **完整重启 MaiBot**（新组件、capabilities 与 WebUI 声明只在启动时注册，热重载不生效）。
3. 启动后 Runner 自动生成 `config.toml`；在 WebUI「插件管理」确认已加载。
4. 填 `[admin] admin_ids`（否则只有本机操作者能用命令），填 `[profile]`（会生成常驻身份条目）。
5. 打开侧栏「自我身份世界书」工作区，在**世界书**页新建/编辑条目，用**命中试跑**验证关键词。
6. 把上一节那句引导语写进宿主 `[personality] behavior_style`。
7. 想联动图像判定：装 char-recog、训练并启用代表 Bot 自己的角色模型，再在 `[profile] self_character` 填该角色名，
   执行 `/世界书状态` 取识别指引文本，粘进宿主 `behavior_style`。

依赖：仅标准库 + `maibot_sdk`；`Pillow`（缩略图 / 上下文压缩）与 `httpx`（头像下载）缺失时对应功能自动降级，插件仍可加载。

**版本要求**：宿主 `1.3.19 ~ 1.4.5`，SDK `2.8.0 ~ 2.23.0`。低于 1.3.19 的宿主没有 custom WebUI 协议 v2，
三页管理界面不可用；`personality.get_current` 缺失时诊断页的漂移比对降级为「不可用」，其它功能不受影响。

> **从 v1.8.0 / v1.8.1 / v1.8.2 升级**：`config_version` 升到 `1.8.3`，组件数不变（23），配置结构零变化，
> 世界书数据一行不动。建议完整重启以加载新代码。
>
> **从 v1.7.0 升级**：`config_version` 升到 `1.8.3`，`[llm] max_input_chars` 默认 1500 → **4000**
> （旧配置显式写了 1500 的保持不变，可手动抬高）。组件数 21 → 23 ⇒ **必须完整重启**。
> `enabled` 仍默认 false，世界书数据与旧配置一行不动。
>
> **从 v1.6.0 升级**：`config_version` 升到 `1.7.0`，`[llm]` 新增 `timeout_seconds`（默认 90）。
> 组件数 20 → 21 ⇒ **必须完整重启**。`enabled` 仍默认 false，世界书数据与旧配置一行不动。
>
> **从 v1.5.0 升级**：`config_version` 升到 `1.6.0`，新增 `[llm]` 节（默认 `enabled = false`，
> 升级后行为与 v1.5.0 完全一致）。capabilities 多一项 `llm.generate` ⇒ **必须完整重启**，
> 热重载不会重新注册能力面。世界书数据与旧配置一行不动。
>
> **从 v1.4.0 升级**：`config_version` 升到 `1.5.0`，Runner 按「新默认骨架 + 旧值覆盖」保值重建。
> 首次启动会把 `[general] infos` 与 `[profile]` 一次性导入 `lorebook.json`（`lorebook.json` 已存在就不再导入）；
> **旧配置一行都不删**，随时可以退回旧版本。`max_card_chars` 等已删字段按 `extra="ignore"` 静默忽略。

## 配置

```toml
[plugin]
enabled = true
config_version = "1.8.3"
debug = false

[identity_image]
image_dir = "self_image"        # 人设原图目录（相对插件目录或绝对路径）
thumbnail_dir = "image_thumbup" # 缩略图缓存目录（可整目录删除，按需重建）
thumbnail_max_px = 512
page_size = 10
context_max_edge = 2048         # 原图进模型上下文前的长边上限（0 = 不压缩；不动磁盘原图）
default_reference_tag = "默认"   # 带该标签的图 = 基准参考图（多图时无参调用默认用它）

[search]
default_limit = 5               # 检索窗口：也决定 scan_depth 的判定基准（上限 20）
match_threshold = 15.0          # 仅作用于 verify_self_claim 的证据打分，不影响世界书命中
token_budget = 1200             # 一次检索的 token 预算（0 = 不限）；装不下整条省略

[profile]                        # 身份档案：自动生成常驻条目（id=profile-identity, order=0, priority=1000）
name = "小镜"
role = "一家 24 小时便利店的夜班店员（门店门面，熟客都认识她）"
appearance = "黑色齐肩短发、棕色瞳孔；藏青色店服围裙，左胸口别着名牌，右腕戴便利店发的电子表"
personality = "随和爱聊天，记性很好；听到熟悉的歌会不自觉哼出声，深夜没什么客人时喜欢整理货架"
speech_style = "口语短句为主，偶尔蹦出收银台口头禅（「要袋子吗」「会员码看一下」）"
taboos = "询问年龄"
background = "大学在读，为了攒学费在便利店打工；自称「深夜货架的值班员」"
self_character = ""              # char-recog 里代表 Bot 自己的角色名；留空 = 不联动

[general]                        # 旧版自我信息（v1.5.0 起只读兼容，首启导入世界书后改了不生效）
# ⚠ 必须放在 [general] 节里，不能写回根级 [[infos]]（原因见「自我信息为什么在 [general] 节」）
[[general.infos]]
title = "名字"
keywords = ["名字", "称呼", "怎么叫"]
full_information = "小镜，店里的同事和熟客都这么叫她。"

[[general.infos]]
title = "喜欢的食物"
keywords = ["食物", "喜好", "吃"]
full_information = "最喜欢临期饭团打折的那个点；认为关东煮要用海带汤底才正宗。"

[[general.infos]]
title = "身份与工作"
keywords = ["身份", "工作", "职业", "做什么", "便利店"]
full_information = "24 小时便利店的夜班店员，负责补货、收银，以及把临期食品摆上打折区。"

[[general.infos]]
title = "形象细节"
keywords = ["形象", "外貌", "发型", "制服"]
full_information = "黑色齐肩短发、棕色瞳孔，藏青色店服围裙，左胸别名牌，右腕戴一只便利店发的电子表。"

[admin]
admin_ids = []                   # 允许用命令的管理员 QQ；留空 = 只有本机操作者可用（fail-closed）

[lorebook]
auto_migrate = true              # 首启把旧 infos + profile 一次性导入世界书（幂等）
warn_legacy_edits = true         # 迁移后仍改 config 里的 infos 时打一次 WARNING

[llm]                            # v1.6.0 新增 / v1.7.0 改后台跑 / v1.8.0 加摘要：仅管理界面用，回复链路永不触碰
enabled = false                  # 默认关。关着时 WebUI 整块不渲染，API 直接拒绝（不烧 token）
model_name = ""                  # 留空 = 跟随宿主默认模型；慢模型可用（拆解/摘要在后台跑）
task_name = "utils"              # 宿主任务名（计费用）
max_input_chars = 4000           # 粘贴文档上限（200~4000，v1.8.0 从 1500 抬高）；控成本与草稿质量
max_entries = 12                 # 拆解条数上限（1~12）。实际按文档长度自适应：161 字 → 约 3 条；摘要按段落数封顶 8
timeout_seconds = 90             # 后台拆解/摘要总时限（10~300，含最多 1 次补跑）。慢模型调到 180~300
```

> **慢模型怎么配**：`timeout_seconds` 调到 `180` 或 `300` 即可，不需要换模型。
> v1.7.0 起拆解在后台跑，**不再受宿主 10 秒限制**（原理见下一节）。
> `max_entries` 是上限不是目标值——短文档只会出 1~3 条，避免模型凑数扩写。

> `[profile]` 与 `[[general.infos]]` 是一整套**可直接粘贴**的通用模板示例（虚构的便利店夜班店员）。
> 换成自己的设定时注意权威顺序：① 你写的设定文档 → ② 说话风格（`speech_style` 或宿主 `reply_style`，二选一）
> → ③ **素材里没有的细节不要凭想象补**——写进世界书的假设定会被 `verify_self_claim` 当成事实来源。
> v1.3.2 起本包**不附带任何人设图与设定页**，把自己的图放进 `self_image/` 即可。

### 世界书条目字段（语义参照 SillyTavern World Info）

条目本体不在 `config.toml` 里，在 `lorebook.json`，由 WebUI 编辑。字段语义：

| 字段 | 默认 | 语义 |
| --- | --- | --- |
| `title` | — | 标题（≤120 字符）；`title` 参数按它模糊匹配，命中额外加分 |
| `content` | — | 正文（≤20000 字符）；进上下文前做尖括号中和（防提示注入） |
| `keys` | — | **主关键词，OR 语义**：任一出现在检索文本里即命中；命中越长权重越高（≤40 个 × 60 字符） |
| `secondary_keys` | `[]` | 次要关键词，二次过滤（没有则恒通过） |
| `secondary_logic` | `and` | `and` 全含 / `or` 任一含 / `not` 全不含（排除词） |
| `constant` | `false` | **常驻**：不依赖关键词，每次检索都参与（仍受 token 预算约束） |
| `priority` | `100` | **预算保留优先级，大的先保留**（与 order 相互独立） |
| `order` | `100` | **插入顺序，小的在前**（决定输出排列，不影响谁被保留） |
| `group` | `""` | 分组：WebUI 归类展示与筛选，**不参与匹配** |
| `scan_depth` | `0` | 扫描深度：检索窗口 > 该值时该条目不参与；`0` = 不限。窗口由 `limit`/`default_limit` 决定 |
| `enabled` | `true` | 停用条目不参与检索与声明校验 |
| `source` | `webui` | 来源标记；`profile` 表示由 `[profile]` 自动同步，一旦在 WebUI 手改就变 `webui`，热重载不再覆盖 |
| `token_estimate` | 派生 | 自动估算（CJK 逐字 1 token，其余 4 字符 1 token），供预算裁剪 |

**刻意不实现**：`sticky` / `cooldown` / `delay` / 递归扫描——它们全部依赖「每轮自动注入」这个本插件不具备的时机，
实现了也无法生效（假功能比没有更糟）。

**匹配与裁剪流程**（确定性，可单测）：

```
主关键词 OR 命中 → 次要逻辑过滤 → 常驻并入 → 按 score 排序截到窗口
   → 预算裁剪：常驻先占位(priority↓) → 普通条目 priority↓ → score↓ → order↑
   → 单条装不下就整条跳过（不截断正文）→ 输出按 order 升序
```

**空关键词条目会被拒绝保存**（除非勾 `constant`）——没有关键词又非常驻的条目永远命不中，等于静默丢数据。
迁移时旧 infos 里没关键词的条目会**自动转成常驻**，不会丢。

### 条目为什么不放 config.toml（宿主 1.4.5 源码核实的能力边界）

不是偏好问题，是插件写不了宿主配置：

| 候选落点 | 为什么不行 |
| --- | --- |
| 宿主 `config.set` | SDK `ConfigCapability` 只有 `get` / `get_plugin` / `get_all`，**宿主没有 set** |
| 宿主数据库 | `database.save` 只认宿主自有模型，插件不能建表 |
| `config_widgets` 运行时控件 | 契约明确「不参与 TOML 配置」，刷新即丢 |
| **插件自有 JSON** | ✅ 唯一可写落点：`ctx.paths.data_dir/lorebook.json` |

`data_dir` = `<MaiBot根>/data/plugins/org.mai-mai.self-identity/`，**在插件目录之外**，
所以「整目录替换 + 完整重启」的真机部署流程不会丢世界书。写盘走**临时文件 + 原子替换**，
坏文件**不覆盖**（保留原文件让你手工救回，插件降级运行并在状态/诊断里报错）。

容量护栏：文件 ≤4 MB、条目 ≤500 条、正文 ≤20000 字符、id 只允许 `[A-Za-z0-9_-]`（绝不参与路径拼接）。

#### 自我信息为什么在 `[general]` 节（v1.3.1 修复的静默丢数据缺陷）

v1.3.0 之前 `infos` 是**根级字段**（`[[infos]]`），真机上「配置页加了条目、状态永远 0 条」。根因是三方契约不合：

| 环节 | 行为 |
| --- | --- |
| 宿主配置页 | 按「**节名 = 点号路径**」读写（`dashboard/src/routes/plugin-config/utils.ts` 的 `getNestedRecord` / `setNestedField`） |
| SDK Schema | 把**根级字段**归入一个**合成的 `general` 节**（`maibot_sdk/config.py::generate_plugin_config_schema`） |
| 根配置模型 | `PluginConfigBase` 是 `extra="ignore"` ⇒ 收到的 `{"general": {"infos": [...]}}` 整节被丢掉 |

修法是把 `infos` 声明进一个**真实存在的 `general` 节**。v1.5.0 保留该节仅作**旧配置兼容与回滚**：
`lorebook.json` 存在后，这里改了也不生效（会打一次 WARNING 提示去 WebUI 编辑）。
旧 `config.toml` 的根级 `[[infos]]` 仍能被识别并迁进 `[general]`（两处都有值时以 `[general]` 为准并告警）。

## 命令

**4 个命令全部需要管理员权限**（fail-closed）。判定顺序：`is_local_operator`（控制台/本机操作者）直接过 →
否则把消息发送者 ID 与 `[admin] admin_ids` 比对（兼容 `qq:` 前缀形式）→ 任何异常判否。
非管理员会收到「该命令仅管理员可用」并被拦截，不让 Bot 自由发挥补话。

| 命令 | 别名 | 说明 |
| --- | --- | --- |
| `/世界书状态` | `/人设状态`、`/自我状态` | 条目/常驻/停用数、分组、token 预算、档案摘要、图库与标签、上下文长边、落盘路径、运行模式、识别指引 |
| `/世界书` | `/世界书清单`、`/条目清单` | 文本条目清单（标题 + 关键词 + 常驻/停用标记） |
| `/世界书刷新` | `/人设刷新`、`/刷新人设` | 重扫图库 + 重新读盘世界书 + 同步 profile 常驻条目 |
| `/人设图库` | `/图库清单` | 文本图库清单（带装扮标签） |

> `/人设卡片`（`/身份卡片`、`/人设卡`）**已删除**。它的两个职责被拆开了：
> 「我是谁」底座 → `[profile]` 生成的常驻条目；「识别指引」→ `/世界书状态` 输出，自行粘进 `behavior_style`。

**WebUI 的权限走宿主登录态**，不受 `admin_ids` 影响——能进 dashboard 的人就能管理世界书，这是宿主的边界。

## 管理 WebUI（三页）

侧栏工作区「自我身份世界书」，custom HTML 页（宿主 WebUI 协议 v2，
需要 `custom_pages` / `image_upload` / `structured_arguments` 能力）。

| 页 | 能做什么 |
| --- | --- |
| **世界书** | 新建/编辑/删除条目、启停开关、**批量启停**（v1.8.0：每卡多选框 + 全选本页 + 批量启用/停用，单次 ≤100 条）、按分组与文本筛选、分页；字段全开（主/次关键词、逻辑、常驻、priority、order、group、scan_depth）；**命中试跑**：输入一句话，看命中哪些、被预算挤掉哪些；**LLM 辅助拆解 / 摘要**（默认关，见下节） |
| **人设图库** | 缩略图分页浏览、上传新图（可带标签）、删除、改装扮标签、重扫图库 |
| **诊断** | 条目/常驻/停用统计、token 总量与预算、分组、落盘路径、迁移来源、更新时间、图库状态与 Pillow 可用性、`self_character` 联动状态、**宿主人设只读漂移比对** |

**漂移比对是只读的**：只调 `personality.get_current`，**绝不调 `personality.switch`**，零写盘。
它把 `[profile]` 的 name / personality / speech_style / role 与宿主当前 name / personality / reply_style / behavior_style
做包含式比对，列出**提示性差异**（不是错误），帮你发现「插件档案和宿主人设两套措辞」。宿主没有该能力时降级为「不可用」。

**上传链路的安全契约**：`upload_id` 必须是宿主签发的 64 位十六进制票据 → `webui.claim_upload` 单次领取 →
返回路径必须落在 `data_dir/uploads` 内，否则拒绝 → 目标文件名只取 `Path(...).name` 并过滤非法字符。
标签在**拆分之前**整串校验（拒绝路径分隔符、通配符、`..` 与控制字符），因为 `../escape` 按 `/` 拆完就看不出问题了。

### LLM 辅助拆解 / 摘要（默认关闭）

世界书页顶部「LLM 辅助拆解 / 摘要」：**粘一段设定文档 → 模型产出 N 条草稿 → 你逐条过审 → 点保存才落盘**。
它只是「帮你把长文档切成条目」的打字助手，**不是自动写设定的功能**。两种模式刻意分开：

```
粘贴文档(≤4000 字)
   ├─ 拆解（只搬运）→ 每条附原文逐字摘录 → 摘录对不上原文的整条丢弃
   └─ 生成摘要（允许改写）→ 每条标来源段号 → 段号对不上/事实锚点不足的整条丢弃
   → 草稿卡片(⚠ 未经核实) → 点「编辑这条」进现有单条编辑器 → 你改完点保存 → 走既有 lorebook_save 落盘
```

- **拆解**适合档案型文档（逐字段搬运，一个字都不许改）；
- **摘要**适合叙事型文档（「上班记」这类情节，逐字搬运没法当关键词条目用，必须概括）。
  摘要**允许改写但禁编造**：校验只查「与所标段落有事实锚点」，不查逐字一致。
  **改写可能失真，务必逐条核对后再保存**——最终事实责任在你点保存的那一下。

**六条刻意的设计边界**（都是源码核实后的取舍，不是偷懒）：

| 边界 | 事实与理由 |
| --- | --- |
| **拆解只搬运、禁止扩写** | prompt 明令「只能用文档里出现过的信息」，且每条必须带 `source_excerpt`（原文摘录）。代码做**原文子串强校验**：摘录不是原文子串的整条丢弃 —— 这是拦「模型编设定」的**真防线**，prompt 只是软约束 |
| **摘要独立校验（v1.8.0）** | 摘要天然对不上逐字原文，**不共用**拆解的子串校验。改为：每条必带 `source_paragraphs`（来源段号，按非空行切段、1 起），段号缺失/越界、或正文与任一所标段落共享 2-gram **< 3** 的整条丢弃。两条校验器互不混用 |
| **草稿不落盘** | 草稿只存在**浏览器页面内存**里，**刷新即丢失**。零新增写盘路径：保存复用既有单条编辑器与 `lorebook_save`。想留就先逐条保存 |
| **回复链路零 LLM** | `ctx.llm` 只出现在拆解/摘要管理链路（`_submit_llm_job` / `_draft_worker` / `_draft_generate`）里（AST 用例钉死）。工具、命令、检索渲染**一次都不调模型**，Bot 回消息的成本与延迟不受影响 |
| **默认关 + 只控 UI** | `[llm] enabled=false` 时整块不渲染、API 直接拒绝（**不调模型、不烧 token**）。但 `llm.generate` 能力**无条件声明** —— 宿主能力面只在启动时注册，做成动态声明会导致「开了开关必须重启」 |
| **条数自适应（v1.7.0）** | 拆解：`max_entries` 是**上限不是目标**，按「每条约 60 字原文」估算，161 字 → 3 条。摘要（v1.8.0）：按**段落数**封顶 8 条（7 段叙事不可能摘出 12 条真摘要）。既省输出 token，也从源头减少「为凑数而扩写」 |

#### v1.7.0：怎么绕过宿主 10 秒硬墙（慢模型可用）

**v1.6.0 的问题**：用户实测「161 字都超时」。当时是同步等模型，被宿主硬超时掐死。

宿主源码事实（1.4.5）：

| 环节 | 事实 |
| --- | --- |
| 后端路由 | `webui_extensions.py::_invoke` → `supervisor.invoke_api(..., timeout_ms=10000)`，外层 `asyncio.wait_for(timeout=11)` |
| 插件声明 | 在 `@API` 里写 `timeout_ms` **完全无效** —— 只作用于 planner 直调组件的路径 |
| 上传通道 | 最后同样调 `_invoke`，**也是 10 秒**，没有后门 |
| **关键突破口** | `runner_main.py::_handle_invoke` **没有取消机制** —— 超时后 handler 仍在后台跑完，只记一条 `rpc_completed_after_timeout` 诊断 |

最后一条意味着：**慢模型的结果其实算得出来，只是那次 HTTP 响应收不到**。于是 v1.7.0 改成：

```
点「拆解」→ 提交 API 校验+建 job（毫秒级返回 job_id）
              ↓ 后台任务慢慢调模型（默认 90 秒预算，可配 10~300）
页面每 2 秒 → 取件 API 查内存（毫秒级）→ running 显示进度 / done 渲染草稿
```

**10 秒只约束单次请求，不约束后台任务总时长。** 提交与每次取件都远不到 10 秒，
所以慢模型照样能用，`timeout_seconds` 调到 180~300 即可。

同时修了**真正的根因**：161 字输入只占约 200 token，**瓶颈在输出端**。
旧实现固定「最多 12 条 + 每条 400 字摘录 + `max_tokens=2000`」，模型按格式铺满输出。现在：

| 项 | v1.6.0 | v1.7.0 |
| --- | --- | --- |
| 条数 | 固定要求 ≤12 | **按文档长度自适应**：161 字 → 3 条，1500 字 → 12 条 |
| `max_tokens` | 固定 2000 | 按条数算：3 条 → **450**，12 条 → 1200 |
| 摘录上限 | 400 字 | **160 字**（够证明来源；防扩写用未截断摘录校验，强度不变） |
| 等待方式 | 同步死等 8.5s | 后台跑 + 轮询，默认 90s 可配 |

> **仍然诚实的边界**：
> - 后台 job **只在插件内存里**（最多 3 个、5 分钟过期），**MaiBot 重启就丢**，需重新拆解；
> - 页面**刷新会丢失未保存的草稿**（草稿本身从来不落盘）；
> - 点「取消拆解」会真正 `task.cancel()`，但**已经发出去的那次模型请求，供应商侧可能仍计费** ——
>   这不是插件能控制的，别指望取消能退回 token；
> - 同时只允许 **1 个**任务在跑（**拆解与摘要共享槽位**，重复点会提示「已有任务在跑」），防止狂点烧 token。

#### 注入防护与「⚠ 未经核实」水印

- 文档进 prompt 前包进 `<document>` 数据围栏，并把文档里**所有**尖括号换成 `‹ ›`。
  ⚠ 这里**不能复用** `identity_si.neutralize()`：它只打散「连续 2 个以上」的尖括号，
  而伪造闭合标签 `</document>` 只有单个尖括号会被原样放行 —— 粘的文档就能跳出数据区把后文变成真指令。
- 每条草稿卡片左侧一条**警示竖条** + **「⚠ 未经核实」黄标**，并排显示**依据 ↔ 生成条目**，方便你逐条对照：
  拆解模式右侧是**原文逐字摘录**；摘要模式右侧是**所标段号**（「摘要改写，依据段 N、M」），页面明示改写性质。
  点保存后标记转成「已保存」。**水印是提醒，不是保证**：拆解的子串校验只能证明「摘录出自原文」，
  摘要的段号 + 2-gram 校验只能证明「与所标段落有事实关联」，
  都不能证明「模型没在正文里加戏」—— 最终事实责任在你点保存的那一下。
- 归一化只去空白与零宽字符（容忍排版差异），**刻意不做**大小写折叠与标点归一，避免削弱防扩写强度。

#### 用量可见

返回里带宿主实测 token（`prompt_tokens` / `completion_tokens` / `total_tokens`，不是估算），
页面显示本次用量；诊断页给累计 `calls / tokens / timeouts / parse_failures / errors`。

## 人设图与多套装扮（不同服饰 / 画风）

### 命名即标签

图片放进 `self_image/`（或改 `image_dir`），**文件名里 `#` 之后是标签**：

```
小镜#默认,制服,立绘.jpg    ← 带「默认」标签 = 基准参考图（多图时无参调用默认用它）
小镜#夏日,海边.jpg
小镜#女仆.jpg
```

- 标签用 `,`／`，`／`、`／`;`／`；`／`/`／空格分隔，重复自动去重，匹配不区分大小写；
- 多标签是 **AND** 语义（`tag="夏日,海边"`）；`#` 之前是基础名（模糊匹配也认基础名）；
- 改文件名不动图片 ID（ID 取内容哈希），随时可以重命名打标签，也可以在图库页直接改。

### 后续加图：两条路

**不用改代码、不用改配置、不用重启**（加图不涉及 `_manifest.json` / capabilities）。

- **WebUI**：图库页「上传人设图」，填标签即可；
- **拷文件**：放进 `self_image/`，命名成 `基础名#标签1,标签2.扩展名`，然后 `/世界书刷新` + `/人设图库` 验证。

支持 `.jpg .jpeg .png .webp .gif .bmp`。

**生效时机**：`get_self_image` / `view_all_image` **每次调用都实时重扫目录**，新图放进去立即可用；
但 `/世界书状态` 显示的是**上次刷新的快照**，看计数要发 `/世界书刷新`。缩略图按需生成（`image_thumbup/`，可整目录删除重建）。

#### 命名规则与五个坑

| 规则 | 说明 |
| --- | --- |
| `#` | 分割「基础名」与「标签」；只按第一个 `#` 切，基础名里不要再出现 `#` |
| 没有 `#` | 无标签图，只能按文件名 / 序号选它 |
| `默认` | 带该标签的那张 = 基准参考图；**只给一张加**（可在 `default_reference_tag` 改标签名） |

1. **别用网盘 / QQ / FTP 直接传带 `#` 的文件名** —— 会被截断或改名，标签随之丢失。**打包 zip 再解压**最稳。
2. **`默认` 标签只能给一张** —— 两张都加不报错，会静默取文件名排序靠前的那张。
3. **带文字排版的设定页别放图库** —— 放在插件目录之外的文档位置即可，`image_dir` 只放要给模型看的图。
4. **别在对话里记「第几张」** —— `image_index` 按文件名排序，加一张新图旧序号就漂移；让模型优先用**标签**。
5. **同名标签命中多张不会瞎猜** —— 返回「匹配到多张（A、B），请再加一个标签或改用序号」。

#### 尺寸、压缩与 ID

- **ID = 内容哈希**（sha1 前 12 位）：改名/挪目录 ID 不变；改内容才换 ID 并重新生成缩略图
  （旧缩略图留在 `image_thumbup/` 当垃圾，不影响正确性，可整目录删除）。
- **上下文压缩**：`context_max_edge`（默认 2048）在**送给模型之前**按长边等比压缩，带透明通道的保持 PNG；
  **不改磁盘原图**、不改 15 MB 读取上限；Pillow 缺失时自动跳过压缩（原图直传）。设 `0` = 不压缩。
- **读取上限**：单张超过 **15 MB** 的原图拒绝读取（stat 预检 + 读取后复检）。
- 图库是「**同一个 bot 的多套装扮 / 画风**」模型，不用于放第二个人物当另一个身份。

## 与角色识别插件（char-recog）的分工

「这张图是不是我」由 char-recog 的**每角色本地二分类模型**判定：毫秒级、零 token、收到图片自动附角色标注。
本插件不再调用任何视觉模型（`[vision]` 节与 `llm.generate` / `message.get_recent` 能力在 v1.4.0 已移除）。

```
用户发图 → char-recog 自动标注角色（本地模型）
         → 模型看到标注「小镜」即知道「这是我自己」
         → 需要确认时调 recognize_character_image(message_id, character="小镜")
         → 设定细节查 search_self_information，口头声明用 verify_self_claim 自检
```

**联动方式（配置层，无运行时耦合）**：两插件之间没有运行时互调通道（工具只能由宿主 planner 调用），所以：

1. `[profile] self_character` 填 char-recog 里代表 Bot 自己的角色名；
2. `/世界书状态` 输出识别指引段，**自行粘进宿主 `[personality] behavior_style`** 即每轮生效。

前提与边界：

- 该角色必须已加入 char-recog 的 `characters` 且**模型已训练启用**；名字必须完全一致，本插件无法跨插件校验；
- `self_character` 留空 = 不联动；char-recog 未安装时指引里的工具调用会失败（模型看到工具不存在的报错），不影响其它功能；
- 指引里的角色名按不可信文本**中和**后再拼接（防配置里夹带指令）。

## 声明校验

- 「你不是长头发吗」→ `verify_self_claim`：先查世界书再回答，输出 `符合 / 冲突 / 档案无记录` 与依据条目。
- 冲突判定是**确定性规则**（不依赖模型）：声明触及 `[profile] taboos` 忌讳词、或自称名字与 `profile.name` 不符。
- 只用**显式命名句式**（「我叫 / 我的名字是」）提取自称名字，避免把「我是浅蓝长发的」误判成冲突——**假冲突比漏报更糟**。
- 素材来源是世界书条目（投影成同一套判定结构），`[search] match_threshold` 只作用于这里的证据打分。

## 迁移与回滚

**首启迁移（幂等）**：`lorebook.json` 不存在且 `auto_migrate = true` 时，把 `[general] infos` + `[profile]` 导入世界书：

| 旧字段 | 新条目 |
| --- | --- |
| `title` / `keywords` / `full_information` | `title` / `keys` / `content`，id 为 `info-001`、`info-002`… |
| 没有 keywords 的条目 | 自动转 **常驻**（否则永远命不中 = 静默丢数据） |
| `[profile]` 各字段 | 固定 id `profile-identity` 的常驻条目（order=0, priority=1000, group=身份） |

**不动 `config.toml`**，并写入 `migrated_from` 标记。之后：

- 再改 `config.toml` 里的 infos **不生效**，插件按指纹检测到改动会打**一次** WARNING（`warn_legacy_edits`）；
- 在 WebUI 手改过 `profile-identity` 后，它的 `source` 变成 `webui`，**配置热重载不再覆盖你的手改**；
- 想重新从配置同步身份条目：删掉 WebUI 里那条 `profile-identity`，再 `/世界书刷新`。

**回滚到 v1.4.0**：整目录换回旧版本 + 完整重启即可——旧配置一行没删，旧版本继续读 `[general] infos`。
`lorebook.json` 会留在 data 目录里不影响旧版本；再升回来时它已存在，**不会重复导入**。

**不想自动迁移**：`[lorebook] auto_migrate = false`，世界书从空开始，全部条目在 WebUI 手工建。

## 故障排查

| 现象 | 处置 |
| --- | --- |
| 插件没加载、日志里本插件零输出 | 大概率是旧 `config.toml` 版本非法：删掉插件目录里的 `config.toml` 让 Runner 重新生成，再到 WebUI 回填 |
| 命令回「该命令仅管理员可用」 | 在 `[admin] admin_ids` 加你的 QQ；空名单时只有本机操作者可用（fail-closed，刻意如此） |
| 侧栏看不到「自我身份世界书」工作区 | 宿主需 ≥1.3.19 且支持 WebUI 协议 v2；确认完整重启过（声明只在启动时注册） |
| 模型答自己的设定时凭印象编 | **零 hook 的预期行为**：把「回答关于自己的问题前先查世界书」写进宿主 `behavior_style`（planner 才看得到工具） |
| 检索永远「没有命中」 | 给条目补更贴近口语的主关键词；用世界书页**命中试跑**看具体原因（次要关键词/scan_depth 都会挡） |
| 提示「命中 N 条但全部超出 token 预算」 | 调大 `[search] token_budget`，或把长条目拆短、给重要条目调高 `priority` |
| 某条目怎么都不命中 | 检查：`enabled` 是否关、`keys` 是否空且非常驻、`secondary_logic=not` 是否误排除、`scan_depth` 是否小于当前窗口 |
| 配置页改 infos 不生效 | v1.5.0 起 infos 只读兼容：去世界书页编辑。日志里应有一次「请改到 WebUI」的 WARNING |
| 状态里「⚠ 世界书异常」 | `lorebook.json` 损坏或超 4 MB：**原文件已保留未覆盖**，按提示手工修复或改名后重启重新迁移 |
| WebUI 改过的身份条目又被配置覆盖 | 不应发生（source 已归一为 webui）；若出现请贴日志，这是回归 |
| 模型还在调 compare_with_self_image | v1.5.0 已彻底移除该工具。把宿主提示词里的旧调用改成 `recognize_character_image` |
| 找不到 `/人设卡片` | 已删除：身份底座见常驻条目，识别指引见 `/世界书状态` |
| 上传报「上传凭证格式不合法」 | 票据必须是宿主签发的 64 位十六进制；重新在图库页选图上传，别手工拼参数 |
| 改标签报「标签含非法字符」 | 标签不能含路径分隔符、通配符、`..` 或控制字符（防路径注入） |
| 图片没有角色标注 / 标注不对 | char-recog 侧问题：确认角色模型已训练启用、阈值合理、样本覆盖实际画风 |
| 工具说「人设图库为空」 | 确认图片在 `image_dir` 指向的目录、扩展名受支持 |
| 加了新图但计数没变 | 工具会实时重扫；`/世界书状态` 是快照，发 `/世界书刷新` 再看 |
| `tag=` 报「匹配到多张」 | 标签不够唯一：加一个标签（`演出,舞台`）或改用完整文件名 |
| 缩略图不生成 / 图没被压缩 | 运行环境缺 Pillow：`pip install Pillow`（缺失时两项都自动降级） |
| **图库每张都写「无缩略图」** | v1.7.0 已修（旧版误用宿主**声明式**渲染器的 24000 字符上限，真实人设图 100% 被静默丢弃）。升级后仍无图时，看卡片上现在会写出的**具体原因**：缺 Pillow / 原图读取失败 / 解码失败 / 压到最低档仍超预算 |
| 顶部写「缩略图引擎就绪」但有的图没缩略图 | v1.7.0 起状态条会追加失败原因（`thumb_notes`）。按原因处置；「压到最低档仍超预算」通常是单图细节极端密集，可先在外部裁掉留白 |
| **「改标签」点了完全没反应** | v1.7.0 已修：宿主 iframe 是 `sandbox="allow-scripts allow-forms"`（**无 `allow-modals`**），`window.prompt` 被浏览器静默禁用直接返回 null。现改为卡片内联输入框，Enter 保存 / Esc 取消 |
| 头像获取失败 | 确认主配置 `bot.qq_account` 是有效 QQ 号；看日志 `get_self_avatar` 行 |
| 诊断页漂移比对显示「不可用」 | 宿主没有 `personality.get_current` 能力或未授权；其它诊断不受影响 |
| 世界书页看不到「LLM 辅助拆解 / 摘要」 | `[llm] enabled` 默认 **false**：改 true 保存后**刷新页面**（开关随 `lorebook_list` 下发，不另开请求） |
| 拆解/摘要报「未启用」 | 同上。开着仍报则确认改的是本插件 `config.toml` 的 `[llm]` 节，并已完整重启 |
| 报「文档超过 4000 字」 | v1.8.0 上限已抬到 4000 字；仍超就**分几次粘**。调大 `max_input_chars` 会被 `le=4000` 拒绝。旧配置显式写了 1500 的需手动改 |
| **拆解/摘要很慢 / 报超时** | v1.7.0 已在后台跑，不再受 10 秒限制。调大 `[llm] timeout_seconds`（慢模型设 180~300）；仍超时再考虑换快模型或删减文档 |
| 一直显示「拆解中…/摘要中…」不结束 | 前端兜底时限是「后端预算 + 15 秒」。检查诊断页 `llm_assist.job_running`；点「取消任务」后重试 |
| 提示「已有一个拆解/摘要任务在跑」 | 同时只允许 1 个 job（**拆解与摘要共享槽位**，防狂点烧 token）。等它完成或点「取消任务」 |
| 取件报「任务不存在或已过期」 | job 只在内存存 5 分钟，**MaiBot 重启也会丢**。重新提交即可（草稿不落盘是刻意设计） |
| 拆解/摘要报「模型输出无法解析」 | 已自动补跑 1 次仍失败：换个指令跟随更好的模型；诊断页看 `parse_failures` 计数 |
| **报「模型没有输出正文（推理模型常见…）」** | 你配的是推理模型（deepseek-r1 / qwq / glm-z1 等）。v1.8.2 起：首跑烧满预算会**自动追加思考预算补跑一次**，仍失败才报这个错（文案含「已追加预算重试仍耗尽」+ token 对比）。**换成非推理模型**最省事——拆解/摘要是搬运任务，不需要思考链 |
| **报「已丢弃部分产出：不是条目对象…」** | 模型只输出了关键词列表（如 `["身高","多高"]`）或段号列表，没给条目对象。v1.8.3 起：整批全是非对象会**自动补跑一次**并强化「每个元素必须是对象」的约束，两次都如此才报错；混排时只丢脏的那条。仍频繁出现就换指令跟随更好的模型 |
| 拆解草稿全部被丢弃 | 模型没按要求给 `source_excerpt`，或摘录不是原文原句（防扩写强校验）。换模型或把文档写得更「陈述句」一些 |
| 摘要全部被丢弃 | 模型没给 `source_paragraphs`、段号越界，或摘要与所标段落共享 2-gram < 3（视为编造）。换模型，或把叙事文档按情节分行写 |
| 批量启停提示「有 N 条未生效」 | 勾选后条目被别处删了：`missing` 不静默吞，刷新列表核对即可。已生效的 N 条不受影响 |
| 批量启停报「单次最多批量操作 100 条」 | 刻意上限（防一次性全表翻转），分批勾选处理 |
| 拆解/摘要成功但刷新后草稿没了 | **预期行为**：草稿只在页面内存里。要留就逐条点保存 |
| 草稿标着「⚠ 未经核实」 | 刻意的水印：拆解只保证摘录出自原文、摘要只保证与所标段落有事实关联，**都不保证正文没加戏**。对照依据核实后再保存 |
| 点了取消但 token 还是扣了 | **已发出的那次模型请求，供应商侧可能仍计费**，插件无法退回。取消只保证不再继续等与不再补跑 |
| 拆解/摘要慢得离谱（几分钟） | 模型本身慢。调大 `timeout_seconds` 只是让它别被判死，**不会变快**；要快就换模型 |

## 防护点

| 风险 | 防护实现 | 复现用例 |
| --- | --- | --- |
| SSRF（头像下载 URL） | `resolve-then-check`：先 DNS 解析再逐个校验 IP（含 IPv4-mapped IPv6、组播、link-local、回环）；**手动逐跳重定向**，每跳重新校验后才发包 | `tests/test_audit.py::test_redirect_to_internal_host_is_never_requested` |
| 加固反成故障 | 只校验「能不能取」，不给下载路径加凭据；公网→公网重定向有正例对照 | `test_redirect_between_public_hosts_is_allowed` |
| 日志泄露 URL 签名/凭据 | `_safe_url()` 只保留 `scheme+host+path`，query 一律丢弃 | `test_log_url_is_redacted` |
| 同步阻塞事件循环 | 图库扫描、图片读写、编解码、世界书读写一律 `asyncio.to_thread` | `test_gallery_scan_runs_off_the_event_loop` |
| 提示注入（条目正文/配置值进文本） | `neutralize()` 硬打散连续尖括号；条目 `render()` 与识别指引同样中和 | `test_render_hits_neutralizes_and_reports_dropped`、`test_recognition_guide_neutralizes_untrusted_character` |
| 假冲突（把描述句当自称名字） | 只用显式命名句式 + 名字形态校验 | `test_extract_claim_name_blocks_non_names`、`test_verify_claim_descriptive_sentence_is_not_conflict` |
| **标签路径注入** | `_sanitize_tags` 在 `parse_tags` **拆分之前**整串校验（`../escape` 拆完就查不出 `/`） | `test_api_gallery_retag_rejects_illegal_tags` |
| **上传票据伪造 / 路径绕出** | 64 位十六进制校验 + 领取路径必须在 `data_dir/uploads` 内 + 文件名只取 `.name` | `test_api_gallery_upload_rejects_bad_token`、`test_api_gallery_upload_rejects_path_outside_uploads` |
| **坏文件被覆盖成空（不可逆丢数据）** | 解析失败**抛错不吞**，保留原文件 + 状态/诊断报错，插件降级运行 | `test_load_lorebook_corrupt_raises_not_silent_empty`、`test_corrupt_lorebook_is_preserved_and_reported` |
| **WebUI 手改被热重载冲掉** | 保存时 `source` 一律归一为 `webui`，profile 同步只覆盖 `source=profile` 的条目 | `test_profile_sync_does_not_overwrite_webui_edits` |
| **命令零鉴权（任何群友可触发）** | 4 命令 fail-closed：`is_local_operator` ∪ `admin_ids`，异常判否 | `test_is_admin_fail_closed`、`test_all_commands_deny_non_admin`、`test_is_admin_survives_broken_config` |
| **组件同名导致 handler 互相覆盖** | 宿主把 Command/Tool/API 的 handler 塞进**同一张 dict**，`invoke_command`/`invoke_api`/`invoke_tool` 共用 `_handle_invoke` ⇒ 组件名必须**跨类型全局唯一**。命令组件因此叫 `lorebook_entries`（不叫 `lorebook_list`，那是 API 名） | `test_component_names_are_globally_unique`（复刻宿主映射构建）、`test_component_registry_counts`（名字数 == 组件数） |
| **半截人设进上下文** | 预算裁剪**整条省略不截断**；全被挤掉时明说「命中但装不下」而非「没有命中」 | `test_apply_budget_priority_then_no_truncation`、`test_render_hits_neutralizes_and_reports_dropped` |
| 巨图整份 base64 进上下文 | 15 MB 读取上限（stat 预检 + 读后复检）+ `context_max_edge` 长边压缩（不动磁盘原图） | `test_original_image_size_cap`、`test_downscale_for_context_respects_long_edge`、`test_get_self_image_compresses_without_touching_disk` |
| 把插件挂在回复主链上 | **零 hook、零请求改写、回复链路零 LLM**；`ctx.llm` 唯一调用点在 `_draft_generate`（拆解/摘要共用），白名单 `api_lorebook_draft` / `_draft_worker` / `_draft_generate`（AST 遍历函数名栈判定），**取件 API 与摘要提交 API 不在白名单**（只建 job / 只查内存，一旦长出模型调用就会重新撞上 10s 硬墙）；Tool/Command 函数体零命中；能力面 5 项，不含 `message.*` | `test_no_hook_component_static`、`test_plugin_never_registers_request_rewriting_components`、`test_llm_calls_confined_to_draft_api`、`test_llm_capability_is_management_only` |
| **拆解时模型编造设定** | 每条必须带 `source_excerpt`，用**未截断**摘录做原文子串强校验，不合格整条丢弃并计入 `reject_reasons`；先截断再比对会把长摘录误判成扩写 | `test_validate_rejects_fabricated_excerpt`、`test_validate_caps_content_and_excerpt_length`、`test_api_all_drafts_rejected_gives_actionable_error` |
| **摘要时模型编造设定（v1.8.0）** | 摘要允许改写，**不共用**拆解的子串校验（会误杀合法改写）。独立校验：每条必带 `source_paragraphs`，段号缺失/越界、或正文与任一所标段落共享 2-gram < 3 的整条丢弃；通过条目标「依据段 N」供人工核对 | `test_validate_summaries_rejects_fabrication`、`test_validate_summaries_requires_valid_paragraph_refs`、`test_summary_api_rejects_fabricated_and_missing_refs`、`test_summary_api_all_rejected_gives_actionable_error` |
| **摘要校验误杀合法改写 / 与拆解混用** | 2-gram 事实锚点对「事实词被改写拆散」鲁棒（最长公共子串 DP 会误杀「要迟到了」→「迟到了」）；两条校验器互不混用，用例内含反向对照 | `test_validate_summaries_accepts_rewritten_fact`（同一条 content 走拆解校验必被丢）、`test_split_paragraphs_uses_nonempty_lines` |
| **批量启停半截落盘 / 静默吞 id（v1.8.0）** | 单锁内改完、**一次原子写盘**（不是 N 次单条 toggle）；不存在的 id 收进 `missing` 返回；空数组/超 100 条/全非法 id 都拒绝；零 LLM | `test_batch_toggle_single_atomic_write`、`test_batch_toggle_reports_missing_not_silent`、`test_batch_toggle_rejects_bad_input`、`test_batch_toggle_never_calls_llm` |
| **摘要/拆解并发烧 token（v1.8.0）** | 两种模式共享同一个 job 槽位，任一在跑时另一方提交返回 busy | `test_summary_and_draft_share_job_slot` |
| **粘的文档伪造 `</document>` 跳出数据区** | `neutralize_document` 替换**所有**尖括号（`identity_si.neutralize` 只打散连续 2+，单个尖括号会漏） | `test_prompt_neutralizes_forged_closing_tag`（已反向验证：改回旧语义该用例失败） |
| **拆解偷偷落盘 / 绕过审阅** | 草稿仅前端内存，零新增写盘路径；保存复用既有 `lorebook_save` | `test_api_does_not_write_any_file`（`data_dir.rglob` 前后对比） |
| **关着开关仍烧 token** | `enabled=false` 与超长文档都在**调模型之前**拒绝 | `test_api_disabled_by_default_returns_readable_error`、`test_api_rejects_overlong_document`、`test_llm_assist_defaults_off` |
| **LLM 输出坏 JSON 直接 500** | 宽松抽取（剥 json 围栏 / 截首 `[` 末 `]` / 兼容 `{"entries":[]}`）+ 最多补跑 1 次；`DraftParseError` 的 except **排在通用分支之前**，否则丢 `reason` 字段 | `test_extract_strips_json_fence`、`test_extract_accepts_wrapped_object`、`test_api_retries_once_on_bad_json`、`test_api_fails_after_two_bad_replies` |
| **推理模型空回复误判 + 白烧补跑（v1.8.1）** | 宿主对「content 空 + reasoning 非空」返回 success=True；response 空时从 reasoning 兜底抠**最后一个**完整 JSON 数组（raw_decode，思考举例不误取），兜底文本走同一套防扩写/溯源校验；补跑叠加思考预算，首跑预算不变 | `test_api_reasoning_only_payload_recovers_drafts`、`test_reasoning_fallback_takes_last_array_not_example`、`test_api_reasoning_fabrication_still_rejected`、`test_api_retry_adds_thinking_budget` |
| **思考耗尽预算被误杀（v1.8.2）** | 真机 680=680 实证：烧满预算（completion≥max_tokens）是「加量能救」型，追加 max(4096, 当前预算) 补跑一次；真双空（没烧满也没正文）才快速失败；两次耗尽才报错并明示已追加预算 | `test_api_budget_exhausted_retries_with_thinking_budget`、`test_api_exhausted_twice_fails_with_retry_note`、`test_api_both_empty_fails_fast_without_retry`、`test_thinking_budget_adapts_to_current_budget` |
| **思考碎片被当成最终答案（v1.8.3）** | 真机「不是对象 4 条」实证：外层数组截断时兜底会退取内层 `keys`（4 词）/`source_paragraphs`（`[2]`）。现兜底只认**含对象元素**的数组，判据 `has_entry_object` 与补跑共用防漂移；response 给字符串数组时按形态错补跑一次（提示词写死「元素必须是对象」），仍不行报含元素个数的可操作错误。空数组仍算合法「没什么可拆」、混排只丢脏的 | `test_reasoning_fallback_rejects_truncated_outer_keys_array`、`test_reasoning_fallback_rejects_truncated_outer_paragraphs_array`、`test_api_string_array_response_retries_then_recovers`、`test_api_string_array_twice_fails_with_actionable_error`、`test_api_empty_array_still_means_nothing_to_split`、`test_api_mixed_array_keeps_valid_objects`（已反向验证：回退修复后 7 条用例变红） |
| **宿主 10s 硬墙掐死慢模型** | 提交 API 只建 job 立即返回，模型在后台任务跑，取件 API 只查内存 ⇒ 两类请求都是毫秒级 | `test_submit_returns_immediately_without_waiting_model`、`test_status_api_never_calls_llm` |
| **短文档也要求铺满输出** | 条数与 `max_tokens` 按文档长度自适应；摘录上限 160 字 | `test_short_document_gets_small_entry_limit`、`test_short_document_output_budget_is_small` |
| **后台任务失控烧 token** | 同时只允许 1 个 job；job 表 ≤3 个 + 5 分钟 TTL；关开关/卸载自动取消 | `test_only_one_job_runs_at_a_time`、`test_job_slots_are_bounded`、`test_expired_jobs_are_pruned`、`test_disabling_switch_cancels_running_job`、`test_unload_cancels_running_job` |
| **取消后状态卡在 running** | 取消状态与计数由**发起方**落，不依赖 worker 的 `except CancelledError`（协程体未启动就被取消时该分支不执行） | `test_cancel_stops_running_job`（已反向验证：去掉发起方落状态该用例失败） |
| **后台超时不可读** | 总预算含补跑，超时返回结构化 `reason=timeout` 与「调大时限/删减/换模型」文案 | `test_api_timeout_returns_structured_error`、`test_api_reports_model_failure` |
| **拆解逻辑偷偷长出手脚** | `draft_si.py` 纯模块：不 import SDK、不出现 `ctx`、不做 IO（AST 断言，不用文本匹配以免文档字符串假阳性） | `test_draft_module_is_pure` |
| 漂移检测误改宿主人设 | 只调 `personality.get_current`，源码中**不得出现** `personality.switch` | `test_api_diagnostics_readonly_drift`、`test_manifest_capabilities_match_literal_ctx_calls` |
| 配置页保存被静默吞掉 | `infos` 落在真实 `[general]` 节；旧根级写法自动迁移、非列表值告警 | `test_webui_save_keeps_infos_in_general_section`、`test_legacy_root_infos_still_works` |
| 配置升级丢数据 | 「新骨架 + 旧值覆盖」保值重建；已删字段按 `extra="ignore"` 忽略 | `test_config_130_to_140_rebuild_preserves_infos` |
| 迁移重复执行 / 误删旧配置 | `lorebook.json` 存在即不再导入；迁移**不写 config.toml** | `test_first_load_migrates_and_is_idempotent`、`test_migration_does_not_touch_config_toml` |
| WebUI 声明不合宿主契约 | 用**宿主真实校验器** `load_webui_extension` 验证声明与上传绑定；返回体过 `validate_json` 预算 | `test_webui_declaration_passes_host_validator`、`test_webui_api_results_fit_host_payload_budget` |
| **真实人设图缩略图被静默丢弃** | 不再借用宿主**声明式**渲染器的 24000 字符上限（custom 页不经它）；按真实约束 512 KiB 返回体预算均分给单页每张，WebP 逐档降级；失败原因随 `thumb_note` 下发 | `test_gallery_real_persona_images_always_get_thumbnail`、`test_gallery_full_page_of_persona_images_fits_host_budget`（均已反向验证：塞回旧代码路径后 12/12 张全无缩略图） |
| **测试用纯色小图对真机缺陷盲视** | 图库用例改用高频细节图（渐变+色块+逐像素扰动），并断言磁盘缩略图 data URL **必须 > 24000**，否则判定用例失去判别力 | `test_gallery_real_persona_images_always_get_thumbnail` 内的反向对照段 |
| **缩略图失败无声无息** | 缺 Pillow / 读不到原图 / 解码失败 / 压到最低档仍超预算，四类原因分别可读，页面与状态条都显示 | `test_gallery_thumbnail_failure_is_reported_not_silent` |
| **缩略图缓存无界 / 换图后拿旧图** | LRU 上限 48 条、键含 mtime 与配额；卸载与配置热重载清空；纯内存零写盘 | `test_gallery_thumbnail_cache_is_bounded_and_invalidated` |
| **宿主 iframe 禁用弹窗导致按钮静默失效** | `sandbox` 无 `allow-modals` ⇒ `alert/confirm/prompt` 直接返回 null 不报错。WebUI 一律用页内内联控件，二次确认走宿主 `binding.confirmation` | `test_webui_pages_never_use_browser_modals`（已反向验证：塞回 `prompt` 即 FAILED） |
| 硬编码凭据 / 绝对路径 | 发布文件零命中（脚本自检） | `test_no_hardcoded_credentials_or_absolute_paths` |
| 文档腐烂 | README 首个 toml 示例必须可解析且与配置模型逐节对齐；点名的用例必须真实存在 | `test_readme_config_example_is_valid_and_current`、`test_readme_referenced_files_exist`、`test_readme_referenced_test_names_exist` |
| **更新日志与 manifest 版本漂移** | CHANGELOG 最新小节 == `manifest.version` == `SUPPORTED_CONFIG_VERSION`，且版本降序、README 必须有链接 | `test_changelog_matches_manifest_version`、`test_changelog_referenced_test_names_exist` |

> **已知残余（评估后接受，不修）**：`resolve-then-check` 的校验与实际连接之间存在 DNS 重绑定（TOCTOU）窗口——
> httpx 无连接前钩子，属该方案的业界常规残余；图库每次工具调用全量重扫、逐图算内容哈希，
> 是「新图放入立即可用」的刻意取舍（大图库时可改为按 `(path, mtime, size)` 缓存哈希）；
> token 估算是量级估算而非精确分词（刻意不引入 tiktoken，保持零额外依赖）。

**本地环境覆盖不到、真机需另行确认的分支**（如实标注）：

- 三页 WebUI 在真机 dashboard 里的**实际渲染与交互观感**（本地只验证了声明契约与 API 返回体）；
- 上传链路依赖宿主 `upload_store` 的真实票据签发（本地用桩验证格式校验与路径边界）；
- char-recog 联动效果依赖真机上该角色模型的训练质量（本地只验证指引文本与工具契约）；
- 缺 `Pillow` / 缺 `httpx` 的真机降级路径（本地两库都已安装，压缩降级用 monkeypatch 覆盖）；
- 命令输出在群聊/私聊通道被分段与长度限制影响时的观感（本地只验证文本内容）。

## 交付实测（v1.8.3，2026-11-15）

官方渠道核实（**本轮重新查证**）：
`api.github.com/repos/Mai-with-u/MaiBot/releases/latest` → **v1.4.5**（`published_at` 2026-11-14T15:27:40Z）；
`pypi.org/pypi/maibot-plugin-sdk/json` → **2.23.0**。

| 项目 | 环境 | 结果 |
| --- | --- | --- |
| devkit 门禁 `gate.sh`（唯一入口） | devkit venv SDK 2.22.1 / Python 3.13.14 | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` **PASS 59 / WARN 0 / FAIL 0**） |
| 全量 pytest（行为 + 审计 + 拆解/摘要/批量 + 推理兼容 + 形态判定） | SDK **2.23.0** 隔离环境 / Python 3.13.14 | **269 passed / 0 failed**（v1.8.2 为 256，新增 13 条形态用例） |
| 包式加载冒烟 + 真机探针 | SDK **2.23.0** 隔离环境 | **PASS 172 / FAIL 0**（v1.8.2 为 165，新增 7 条形态断言） |
| 官方宿主 `PluginLoader` 加载探针 | MaiBot **v1.4.5** 源码 + SDK **2.23.0** | **OK**：`loaded=1`、`components=23`、`caps=5`、`llm_handlers=0`、`instance=yes`、`PLUGIN_VERSION=1.8.3` |

组件数 **23**（5 Tool + 4 Command + 14 API），capabilities **5 项**
（`config.get`、`send.text`、`webui.claim_upload`、`personality.get_current`、`llm.generate`）。
`host_application` = **1.3.19 ~ 1.4.5**、`sdk` = **2.8.0 ~ 2.23.0**（均按实测收敛，无占位大数）。

> **各版本实测抓出的真实缺陷**（含根因、修法与反向验证记录）已迁入
> [CHANGELOG.md](CHANGELOG.md) 的对应版本小节，此处不再重复维护。
> v1.7.0 的缩略图预算实测数据见该版本小节。

## 本地开发

在 devkit 根目录（含 `run_gates.py` / `gate.sh` 的那层）执行：

```bash
./gate.sh plugins/self-identity                                        # 唯一门禁入口
python -m pytest plugins/self-identity/tests/test_self_identity.py -q  # 行为回归
python -m pytest plugins/self-identity/tests/test_audit.py -q          # 审计用例
python -m pytest plugins/self-identity/tests/test_draft.py -q          # LLM 拆解/摘要 + 批量启停 + 推理兼容用例（v1.6.0~v1.8.1）
python plugins/self-identity/tests/smoke_test.py                       # 包式加载冒烟 + 真机探针
```

> `gate.sh` / `run_gates.py` 属于 **devkit**，**不在插件目录里**，别在插件目录内直接执行它们。
> 涉及宿主真实校验器的两个用例（`test_webui_declaration_passes_host_validator` /
> `test_webui_api_results_fit_host_payload_budget`）需要本地有 MaiBot 源码：
> 用 `MAIBOT_HOST_SRC` 指向源码目录，或放在 devkit 同级可探测位置；找不到时会 skip，
> **交付前必须在有源码的环境跑过**。