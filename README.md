# self-identity 自我设定库

给 Bot 一本**按需检索的自我设定库**：像记忆库一样，Bot 想知道自己的哪条设定就去查哪条，
不必把整本人设塞进上下文。条目支持关键词、常驻、**是否参与检索**与 token 预算裁剪；
配套多套装扮人设图库、QQ 头像与声明自检。
自带**三页管理 WebUI**（条目 CRUD + 批量导入 + 命中试跑 / 图库浏览上传删除改标签 / 诊断与宿主人设只读漂移比对）。

**保持零 hook**：不改写任何模型请求。条目**只在 planner 主动调用 `search_self_information` 时才进入上下文**——
这是刻意保留的设计边界，代价与对冲手段见「零 hook 的代价与对冲」。
**图像身份判定（「图里是不是我」）由角色识别插件 [char-recog](https://github.com/orge-8/char-recog) 承担**，
本插件只在 `self_character` 非空时给出识别指引文本。

**回复链路与管理界面默认零 LLM**：检索是本地确定性打分（同义词 + 三层加权），
批量导入是纯规则切分。零 token 成本、零超时、同一输入永远同一输出，离线可用。

**唯一的例外是 v1.11.0 新增的「关键词增强」**：你**手动点一下**才跑，模型只产出
**关键词建议**与（仅限「第N段」这类无意义自动标题的）标题建议，
**正文、启用状态、常驻标记永不改写**，跑完可一键撤销。不点就永远不调模型。

- 插件 ID：`org.mai-mai.self-identity`，版本 **1.11.0**
- 基于 [SengokuCola/self_identity_plugin](https://github.com/SengokuCola/self_identity_plugin)（MIT）的思路重写
- 条目语义参照 SillyTavern World Info，但**去掉全部依赖「每轮自动注入」的字段**（见下）

## 更新日志

**完整版本历史、升级注意与各版本实测抓出的缺陷，全部在 [CHANGELOG.md](CHANGELOG.md)。**

当前版本 **v1.11.0**：**可选的关键词增强**——设定库页多一张卡片，点「开始增强」让模型
给关键词偏少的条目补几个**同义说法**（「怕的东西」补上「打雷 / 害怕 / 下雨」），
问法换个说法也能命中。边界钉得很死：

| 边界 | 具体做法 |
| --- | --- |
| **只补关键词** | 正文、启用、常驻、备查一律不碰；标题只在「第N段」这类无意义自动标题时才建议改 |
| **手动触发** | 不点不跑，没有定时任务、没有 hook；宿主二次确认弹窗写明「会消耗 token」 |
| **补过不再补** | 条目落一个关键词指纹（`enhanced_sig`），重复点不重复烧 token，**重启后依然记得**；你自己改过关键词的条目会自动重新纳入 |
| **可一键撤销** | 保留最近一次的关键词/标题快照，撤销后条目重新变成待增强 |
| **不编造** | 原文已出现的词拒收（正文层本来就能匹配，补了零增益）；句子、提示注入残片、超长词一律拒并留痕 |
| **失败不静默** | 模型配置不可用**立刻中止整批**（不逐条烧无效调用）；单条失败跳过继续；进度面板显示失败/丢弃明细 |

上一版 v1.10.0 是**草稿一键入库**（批量导入切出的草稿点「全部保存」原子入库）；
v1.9.3 删掉为中间版本留的兼容拐棍，**只保证一条升级路径：GitHub 仓库版 v1.3.3 → 当前版**。

> **⚠ 破坏性变更：`/世界书`、`/世界书状态`、`/世界书刷新`、`/世界书清单` 四个旧命令已删除，不再响应。**
> 请改用 `/设定库`、`/设定库状态`、`/设定库刷新`。若宿主 `behavior_style`、群公告或你的肌肉记忆里
> 还写着旧名，**必须一并改掉**，否则发出去会被当普通聊天。

**插件 ID、仓库名、`lorebook.json` 文件名、`lorebook_*` 组件名、`[lorebook]` 配置节一律不动**——
宿主按 `data/plugins/<plugin_id>/` 分配数据目录，改 ID 会让真机设定库变成空库；
改文件名等于读不到旧数据；改组件名/配置节等于换了一套组件与配置。这些是**标识符，不是展示文案**。

上一版 **v1.9.0** 是定位调整：**从「每轮自动喂设定」改成「按需检索的自我设定库」**，并**整体移除 LLM 辅助**。

| 改了什么 | 一句话 |
| --- | --- |
| **本地语义检索** | 「澜姐你多高」能查到「身高：168cm」。靠内置同义词表（56 组）搭桥 + 关键词/标题/正文三层加权（20/10/6），不再要求用户把每种问法都写成关键词 |
| **长故事分层** | 超过 200 字的条目自动标 **备查**：不参与打分检索（不制造噪声），只在按标题点名时给全文 |
| **规则切分批量导入** | 粘整篇设定文档 → 按「字段 / 段落 / 整篇」三种切法出草稿 → 过目后**「全部保存」一键入库**（v1.10.0，也可逐条改/存/丢弃）。**零 LLM、确定性、不扩写**，毫秒返回 |
| **删掉整条 LLM 拆解链路** | `draft_si.py`（837 行）、拆解/摘要/补跑/推理兼容全部删除。**注意这条边界仍然有效**：v1.11.0 的关键词增强**不是**它的复活——那次让模型生成正文（会编造设定），这次模型只产出关键词建议，正文永不改写 |
| **字段精简 11 → 6** | 删 `group`/`order`/`scan_depth`/`secondary_keys`/`secondary_logic`；`priority` 改为自动化不再手填；新增 `searchable` |

**为什么删 LLM**：v1.6.0~v1.8.3 连续四个版本都在修同一个东西——模型不按格式输出、超时、烧空预算、
把思考碎片当答案。规则切分把这一整类故障从根上消掉了，而且导入是「把你写的字搬进条目」，
本来就不需要模型改写。检索侧同理：同义词表是**可验证、可单测、离线可用**的，模型不是。

> **v1.12.0 升级**：`config_version` → `1.12.0`，**组件数与 capabilities 均不变**（26 / 5）。
> 只改三个自定义页面的 CSS 与前端脚本：方角主题下跟着变方角，**没装主题时逐像素不变**；
> 10 处派生圆角钳到非负。后端、检索、增强、命令、配置项**一行未动**
> ⇒ 设定数据与配置一条不动，可直接回滚到 v1.11.0。manifest 版本变更需完整重启 MaiBot。
>
> **v1.11.0 升级**：`config_version` → `1.11.0`，**组件数 22 → 26**（+4 个增强 API）、
> **capabilities 4 → 5**（新增 `llm.generate`）⇒ **必须完整重启 MaiBot**（热重载不注册能力面）。
> 新增 `[enhance]` 配置节（6 个参数，默认值即可用）；`lorebook.json` 只多一个内部字段
> `enhanced_sig`（缺省按空串读入）⇒ **设定数据一条不动，可直接回滚到 v1.10.0**（旧版静默忽略该字段）。
> **不点「开始增强」就完全不调模型**，行为与 v1.10.0 一致。
>
> **v1.10.0 升级**：`config_version` → `1.10.0`，**组件数 21 → 22**（+`lorebook_batch_save` API）、
> capabilities 不变（4 项）⇒ **必须完整重启 MaiBot**（热重载不重注册组件）。
> 配置结构与 `lorebook.json` 数据结构零变化，**设定数据一条不动**。
>
> **v1.9.3 升级**：`config_version` → `1.9.3`，组件数与 capabilities 当时不变（21 / 4），
> `lorebook.json` 数据结构零变化，**设定数据一条不动**。删掉的配置项 `warn_legacy_edits`
> 会被静默忽略并在宿主重建配置时自动剔除，**不用手工改配置**。
>
> **从仓库版 v1.3.3 升级**：整目录替换 + 完整重启即可。首启把 `[general] infos` + `[profile]`
> 一次性建成设定库，之后条目本体在 `lorebook.json`。这条路径有端到端用例钉着
> （`test_repo_v133_config_upgrades_to_current_end_to_end`：设定不丢 / 检索查得到 / 命令能用）。
>
> **⚠ 从 v1.8.x 升级**：`config_version` → `1.11.0`，**组件数 23 → 26、capabilities 5 → 5**（旧版的 `llm.generate` 在 v1.9.0 移除、v1.11.0 因关键词增强重新声明，用途已完全不同）⇒ **必须完整重启 MaiBot**（热重载不注册能力面）。
> 旧 `[llm]` 节整节被忽略（`extra="ignore"`），旧条目里的 `group`/`order`/`scan_depth`/`secondary_*` 在下次保存时静默丢弃。
> **设定库数据不丢**：标题/正文/关键词/启用/常驻原样保留，缺 `searchable` 的旧条目按 `true` 读入。
> 逐版本的升级细节见 [CHANGELOG.md](CHANGELOG.md)。

## 功能

| 能力 | 类型 | 说明 |
| --- | --- | --- |
| `search_self_information` | Tool | 设定检索：**同义词搭桥 + 关键词/标题/正文三层加权** → 阈值过滤 → 常驻并入 → token 预算裁剪；`query`/`title`/`keyword` 可组合，留空只返回常驻条目；`title` 能取到**备查长文全文** |
| `view_all_image` | Tool | 分页浏览人设图缩略图（PIL 512px 惰性生成；页码越界自动夹取；显示装扮标签） |
| `get_self_image` | Tool | 取人设原图：**装扮标签 tag** / 序号 / 精确名 / ID / 模糊名 / `random`；进上下文前按长边压缩 |
| `get_self_avatar` | Tool | 读 `bot.qq_account` → qlogo.cn 高清头像，httpx 异步 + 24h 磁盘缓存 |
| `verify_self_claim` | Tool | 校验一句关于自己的说法 → `符合 / 冲突 / 档案无记录` + 依据条目（素材来源为设定条目） |
| `/设定库状态` | Command | 条目数 / 常驻数 / **备查数** / 预算 / 图库 / 落盘路径 / **运行模式** / 识别指引 |
| `/设定库` | Command | 文本条目清单（标题 + 关键词 + 常驻标记，给人看；编辑去 WebUI）。组件名 `lorebook_entries` |
| `/设定库刷新` | Command | 重扫图库 + 重新读盘设定库 + 同步 profile 常驻条目 |
| `/人设图库` | Command | 文本图库清单（带标签） |
| 设定库页 | WebUI | 条目 CRUD、启停、**批量启停**（多选 + 全选本页）、搜索筛选、分页、**规则切分批量导入**（字段/段落/整篇三选一，草稿**一键入库**/逐条保存/勾选排除）、**关键词增强**（v1.11.0：手动触发 + 进度条 + 失败/丢弃明细 + 强制重跑 + 一键撤销）、**命中试跑**（看这句话命中谁、同义词扩展成什么、被预算挤掉谁） |
| 人设图库页 | WebUI | 缩略图浏览、上传、删除、改装扮标签、重扫 |
| 诊断页 | WebUI | 设定库统计 / 备查条数 / 落盘路径 / 图库状态 / **宿主人设只读漂移比对** / 图像判定联动 / **检索与导入参数（零 LLM 徽章）** |

组件合计 **26 个**（5 Tool + 4 Command + 17 API），capabilities **5 项**
（`config.get` / `send.text` / `webui.claim_upload` / `personality.get_current` / `llm.generate`）。
其中 `llm.generate` **只服务于手动触发的关键词增强**，调用点被 AST 守卫钉死在
`plugin.py::_generate_enhance` 这一个函数里（见「关键不变量」）。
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
| 对冲 3：状态命令显式标注 | `/设定库状态` 固定输出「运行模式：工具检索（零 hook，不自动注入）」 |
| 对冲 4：诊断页 mode_note | 诊断面板同样标注，避免误以为条目已经生效 |

**推荐在宿主 `bot_config.toml` 的 `[personality] behavior_style` 里加一句**（这是让身份稳定生效的关键）：

```
回答任何关于你自己的问题（名字、外貌、性格、喜好、经历、人际关系）之前，
先调用 search_self_information 查设定库，按查到的内容回答；查不到就说不知道，不要凭印象编。
被人质疑设定时用 verify_self_claim 自检。
```

> 注意分工：`behavior_style` 给 **planner**（能调工具），`personality` / `reply_style` 给 **replyer**（不能调工具）。
> 把工具调用句写进 `personality` 是无效指令，请改写成陈述句或删掉。

## 安装

1. 把整个 `self-identity/` 目录放进 MaiBot 的 `plugins/` 目录（替换升级：**整目录替换**）。
2. **完整重启 MaiBot**（新组件、capabilities 与 WebUI 声明只在启动时注册，热重载不生效）。
3. 启动后 Runner 自动生成 `config.toml`；在 WebUI「插件管理」确认已加载。
4. 填 `[admin] admin_ids`（否则只有本机操作者能用命令），填 `[profile]`（会生成常驻身份条目）。
5. 打开侧栏「自我设定库」工作区，在**设定库**页新建/编辑条目，用**命中试跑**验证关键词。
6. 把上一节那句引导语写进宿主 `[personality] behavior_style`。
7. 想联动图像判定：装 char-recog、训练并启用代表 Bot 自己的角色模型，再在 `[profile] self_character` 填该角色名，
   执行 `/设定库状态` 取识别指引文本，粘进宿主 `behavior_style`。

依赖：仅标准库 + `maibot_sdk`；`Pillow`（缩略图 / 上下文压缩）与 `httpx`（头像下载）缺失时对应功能自动降级，插件仍可加载。

**版本要求**：宿主 `1.3.19 ~ 1.4.5`，SDK `2.8.0 ~ 2.23.0`。低于 1.3.19 的宿主没有 custom WebUI 协议 v2，
三页管理界面不可用；`personality.get_current` 缺失时诊断页的漂移比对降级为「不可用」，其它功能不受影响。

> **从 v1.6.0 ~ v1.8.3 升级（跨 LLM 移除）**：`config_version` 升到 `1.9.0`。
> **组件数 23 → 21、capabilities 5 → 4 ⇒ 必须完整重启**（能力面只在启动时注册）。
> 旧 `[llm]` 节**整节失效但不会被删**（`extra="ignore"`），退回旧版本仍可用。
> 设定库里旧条目的 `group` / `order` / `scan_depth` / `secondary_keys` / `secondary_logic`
> **读入时忽略、下次保存时落盘丢弃**；标题/正文/关键词/启用/常驻不动，缺 `searchable` 按 `true` 读。
> **行为变化要留意**：以前靠 `secondary_logic=not` 做排除、靠 `scan_depth` 做窗口门控的条目，
> 现在改为统一走打分 + 阈值；如果某条长文以前能命中、现在查不到了，多半是被自动判成**备查**
> （>200 字），在编辑框勾上「参与检索」即可恢复。
>
> **从 v1.4.0 升级**：`config_version` 升到 `1.5.0`，Runner 按「新默认骨架 + 旧值覆盖」保值重建。
> 首次启动会把 `[general] infos` 与 `[profile]` 一次性导入 `lorebook.json`（`lorebook.json` 已存在就不再导入）；
> **旧配置一行都不删**，随时可以退回旧版本。`max_card_chars` 等已删字段按 `extra="ignore"` 静默忽略。

## 配置

```toml
[plugin]
enabled = true
config_version = "1.12.0"
debug = false

[identity_image]
image_dir = "self_image"        # 人设原图目录（相对插件目录或绝对路径）
thumbnail_dir = "image_thumbup" # 缩略图缓存目录（可整目录删除，按需重建）
thumbnail_max_px = 512
page_size = 10
context_max_edge = 2048         # 原图进模型上下文前的长边上限（0 = 不压缩；不动磁盘原图）
default_reference_tag = "默认"   # 带该标签的图 = 基准参考图（多图时无参调用默认用它）

[search]
default_limit = 5               # 一次检索最多返回几条（上限 20）；常驻条目不占这个名额
match_threshold = 15.0          # 命中阈值：总分低于它就不算命中（实测配方下无需改动）
token_budget = 1200             # 一次检索的 token 预算（0 = 不限）；装不下整条省略
fuzzy_fallback = true           # 词组级零命中时降级到单字兜底；关掉更严格（召回少、噪声也少）
synonyms = []                   # 追加同义词，一行一组「问法=设定写法」，例："多高=身高", "澜姐=小镜,名字"

[profile]                        # 身份档案：自动生成常驻条目（id=profile-identity，priority 自动最高）
name = "小镜"
role = "一家 24 小时便利店的夜班店员（门店门面，熟客都认识她）"
appearance = "黑色齐肩短发、棕色瞳孔；藏青色店服围裙，左胸口别着名牌，右腕戴便利店发的电子表"
personality = "随和爱聊天，记性很好；听到熟悉的歌会不自觉哼出声，深夜没什么客人时喜欢整理货架"
speech_style = "口语短句为主，偶尔蹦出收银台口头禅（「要袋子吗」「会员码看一下」）"
taboos = "询问年龄"
background = "大学在读，为了攒学费在便利店打工；自称「深夜货架的值班员」"
self_character = ""              # char-recog 里代表 Bot 自己的角色名；留空 = 不联动

[general]                        # 建库素材（首启导入设定库后只读，改了不生效）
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
auto_migrate = true              # 首启把 infos + profile 一次性导入设定库（幂等）

[import_]                        # v1.9.0：规则切分批量导入（纯本地，零 LLM、零 token）
max_input_chars = 20000          # 单次粘贴文档字数上限（200~20000）；只防超大粘贴，没有成本顾虑
max_entries = 60                 # 单次最多切出几条草稿（1~60），防一次淹没审阅列表
reference_chars = 200            # 超过多少字自动标「备查」（40~2000）：不参与打分，只按标题取全文

[enhance]                        # v1.11.0：关键词增强（唯一用模型的功能，手动点才跑）
task_name = "utils"              # 宿主模型**任务名**（不是模型名）；必须是宿主已配置的任务，否则整批立即中止
timeout_seconds = 30             # 单条超时（5~300）。⚠ 这是宿主整条回退链的总预算，不是单模型超时
budget_seconds = 0               # 整个任务总时长上限（0~7200），0 = 不限，靠手动取消
max_entries = 60                 # 单次最多处理几条（1~60）；更多的分几次点，补过的自动跳过
skip_key_count = 5               # 关键词已有这么多就不再补（1~40）；另有「补过就不再补」的指纹判定
max_new_keys = 8                 # 单条最多补几个新词（1~8），防一次吐几十个灌满噪声
```

> **节名为什么带下划线**：`import` 是 Python 关键字，配置模型的字段名只能写 `import_`。
> 宿主配置页按「模型字段名」读写（SDK `generate_plugin_config_schema` 用字段名作节名），
> 所以 TOML 里也必须写 `[import_]`——**写成 `[import]` 会被整节忽略**。
>
> **`max_entries` 是上限不是目标值**：规则切分不会凑数，短文档就只出几条。
> 切分是确定性的，同一份文档粘十次结果逐字节相同（`test_split_is_deterministic`）。

> `[profile]` 与 `[[general.infos]]` 是一整套**可直接粘贴**的通用模板示例（虚构的便利店夜班店员）。
> 换成自己的设定时注意权威顺序：① 你写的设定文档 → ② 说话风格（`speech_style` 或宿主 `reply_style`，二选一）
> → ③ **素材里没有的细节不要凭想象补**——写进设定库的假设定会被 `verify_self_claim` 当成事实来源。
> v1.3.2 起本包**不附带任何人设图与设定页**，把自己的图放进 `self_image/` 即可。

### 设定条目字段（语义参照 SillyTavern World Info）

条目本体不在 `config.toml` 里，在 `lorebook.json`，由 WebUI 编辑。字段语义：

**WebUI 编辑框只有 6 个字段**（v1.9.0 从 11 个精简而来）：

| 字段 | 默认 | 语义 |
| --- | --- | --- |
| `title` | — | 标题（≤120 字符）；**打分权重 10**；`title` 参数按它匹配（备查条目也能取到） |
| `content` | — | 正文（≤20000 字符）；**打分权重 6**；进上下文前做尖括号中和（防提示注入） |
| `keys` | — | 关键词（≤40 个 × 60 字符），**打分权重 20**（最高）。可以留空——标题与正文照样能被检索到 |
| `constant` | `false` | **常驻**：每次检索都参与、恒排最前（仍受 token 预算约束） |
| `searchable` | `true` | **是否参与打分检索**。不勾 = **备查层**：长故事不污染召回，只在按标题点名时给全文 |
| `enabled` | `true` | 停用条目不参与检索、标题取用与声明校验 |

另有 4 个**内部字段，不在编辑框里**：

| 字段 | 语义 |
| --- | --- |
| `priority` | 预算保留优先级，**自动化**：常驻 = 1000、普通 = 100，不接受手填（手填只会在「谁被预算挤掉」上制造玄学） |
| `source` | `profile` = 由 `[profile]` 自动同步；一旦在 WebUI 手改就变 `webui`，热重载不再覆盖 |
| `token_estimate` | 派生值（CJK 逐字 1 token，其余 4 字符 1 token），供预算裁剪 |
| `enhanced_sig` | v1.11.0：**关键词集合的指纹**（顺序无关、去重、大小写无关的 sha256 前 32 位）。非空且与当前关键词对得上 = 这条已增强过，不再重复烧 token。**用指纹而不是布尔标记**：你手改关键词后指纹自然对不上，条目自动重新变成待增强，不需要「手改时清标记」这种容易忘的逻辑。撤销时连指纹一起回填（通常是空串）⇒ 撤销后能重新补。**写盘严格路径不接受外部传入**（防伪造「已增强」） |

**v1.9.0 删掉的字段**：`group`（分组，从来没参与匹配，只是展示分类）、`order`（插入顺序，
与 priority 两套排序互相打架）、`scan_depth`（依赖「扫描窗口」这个注入式概念）、
`secondary_keys` + `secondary_logic`（AND/OR/NOT 二次过滤，在打分制下由权重与阈值自然替代）。
旧数据里这些字段**读入时忽略、保存时丢弃**，不报错。

**刻意不实现**：`sticky` / `cooldown` / `delay` / 递归扫描——它们全部依赖「每轮自动注入」这个本插件不具备的时机，
实现了也无法生效（假功能比没有更糟）。

**匹配与裁剪流程**（确定性，可单测，零模型调用）：

```
问句 → 归一化 → 同义词扩展（内置 56 组 + [search] synonyms）
   → 逐条打分：关键词命中×20 + 标题命中×10 + 正文命中×6
       · 词组级全零时才降级单字兜底（×3，可关）
       · 正文 ≤120 字的短条目总分 ×1.5（短事实优先于长故事）
       · searchable=False（备查）与 enabled=False 直接跳过
   → 过滤 score < match_threshold → 按分数截到 limit 条（常驻不占名额）
   → 预算裁剪：常驻先占位 → 其余 priority↓ → score↓
   → 单条装不下就整条跳过（不截断正文）→ 输出常驻在前、其余按分数降序
```

**关键词可以留空**（v1.9.0 起）：标题和正文本身就参与打分，加上同义词搭桥，
「身高：168cm」这条即使一个关键词都不写，也能被「你多高」查到。
只有**标题、正文、关键词全空**的条目才会被拒绝保存。
迁移时旧 infos 里没关键词的条目仍**自动转成常驻**（保持旧行为，不会丢）。

### 条目为什么不放 config.toml（宿主 1.4.5 源码核实的能力边界）

不是偏好问题，是插件写不了宿主配置：

| 候选落点 | 为什么不行 |
| --- | --- |
| 宿主 `config.set` | SDK `ConfigCapability` 只有 `get` / `get_plugin` / `get_all`，**宿主没有 set** |
| 宿主数据库 | `database.save` 只认宿主自有模型，插件不能建表 |
| `config_widgets` 运行时控件 | 契约明确「不参与 TOML 配置」，刷新即丢 |
| **插件自有 JSON** | ✅ 唯一可写落点：`ctx.paths.data_dir/lorebook.json` |

`data_dir` = `<MaiBot根>/data/plugins/org.mai-mai.self-identity/`，**在插件目录之外**，
所以「整目录替换 + 完整重启」的真机部署流程不会丢设定库。写盘走**临时文件 + 原子替换**，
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
| `/设定库状态` | `/设定状态`、`/人设状态`、`/自我状态` | 条目/常驻/停用/**备查**数、token 预算、档案摘要、图库与标签、上下文长边、落盘路径、运行模式、识别指引 |
| `/设定库` | `/设定清单`、`/条目清单` | 文本条目清单（标题 + 关键词 + 常驻/停用标记） |
| `/设定库刷新` | `/设定刷新`、`/人设刷新`、`/刷新人设` | 重扫图库 + 重新读盘设定库 + 同步 profile 常驻条目 |
| `/人设图库` | `/图库清单` | 文本图库清单（带装扮标签） |

> `/人设卡片`（`/身份卡片`、`/人设卡`）**已删除**。它的两个职责被拆开了：
> 「我是谁」底座 → `[profile]` 生成的常驻条目；「识别指引」→ `/设定库状态` 输出，自行粘进 `behavior_style`。

**WebUI 的权限走宿主登录态**，不受 `admin_ids` 影响——能进 dashboard 的人就能管理设定库，这是宿主的边界。

## 管理 WebUI（三页）

侧栏工作区「自我设定库」，custom HTML 页（宿主 WebUI 协议 v2，
需要 `custom_pages` / `image_upload` / `structured_arguments` 能力）。

| 页 | 能做什么 |
| --- | --- |
| **设定库** | 新建/编辑/删除条目、启停开关、**批量启停**（每卡多选框 + 全选本页 + 批量启用/停用，单次 ≤100 条）、文本筛选、分页；编辑框 **6 字段**（标题/正文/关键词/启用/常驻/参与检索）；**批量导入**（字段/段落/整篇三种切法，见下节）；**命中试跑**：输入一句话，看命中哪些、**同义词把问句扩展成什么**、每条得分、被预算挤掉哪些 |
| **人设图库** | 缩略图分页浏览、上传新图（可带标签）、删除、改装扮标签、重扫图库 |
| **诊断** | 条目/常驻/停用/**备查**统计、token 总量与预算、落盘路径、迁移来源、更新时间、图库状态与 Pillow 可用性、`self_character` 联动状态、**宿主人设只读漂移比对**、**检索与导入参数**（零 LLM 徽章、阈值、兜底开关、内置/自定义同义词计数、导入上限与切法） |

**漂移比对是只读的**：只调 `personality.get_current`，**绝不调 `personality.switch`**，零写盘。
它把 `[profile]` 的 name / personality / speech_style / role 与宿主当前 name / personality / reply_style / behavior_style
做包含式比对，列出**提示性差异**（不是错误），帮你发现「插件档案和宿主人设两套措辞」。宿主没有该能力时降级为「不可用」。

**上传链路的安全契约**：`upload_id` 必须是宿主签发的 64 位十六进制票据 → `webui.claim_upload` 单次领取 →
返回路径必须落在 `data_dir/uploads` 内，否则拒绝 → 目标文件名只取 `Path(...).name` 并过滤非法字符。
标签在**拆分之前**整串校验（拒绝路径分隔符、通配符、`..` 与控制字符），因为 `../escape` 按 `/` 拆完就看不出问题了。

### 本地语义检索（零 LLM，可解释）

目标很具体：**别人怎么问，都能查到你写的那条设定**，而不要求你把每种问法都手写成关键词。

#### 先说一个被实测推翻的判断

开发时我判断「2-gram + BM25 就能解决大半」。**实测打脸**：拿 6 种真实口语问法去查同一份档案，
纯 2-gram 有 **4 个是 0 命中**。原因很直白——

```
问「你多高」  → 2-gram：{你多, 多高}
条目「身高」  → 2-gram：{身高}
交集 = 空集。无论怎么调 BM25 权重都救不回来，因为字面根本不重合。
```

这叫**同义异形**。环境里也没有 jieba（两个 venv 都没装，且本插件坚持零额外依赖）。
所以唯一有效路径是**同义词表搭桥**。四套口径 × 6 问法的完整对比表写在
`tests/test_search.py` 的文件说明里，反向验证用例 `test_pure_bigram_cannot_bridge_synonyms`
把「没有同义词就必然查不到」这件事钉死——防止后人误以为兜底逻辑能替代同义词。

#### 实际配方（实测 6/6）

| 环节 | 做法 | 为什么 |
| --- | --- | --- |
| **同义词扩展** | 内置 **56 组**（身高/体重/年龄/姓名/身份/生日/性别/外貌/性格/喜好/背景），`[search] synonyms` 可追加与覆盖 | 把「多高」翻译成「身高」，让字面重合。**只扩展问句，绝不改写条目**——条目是你写的设定，检索层无权改它 |
| **三层加权** | 关键词 **20** > 标题 **10** > 正文 **6** | 你自己标的关键词最可信；标题次之；正文里蹭到两个字的最弱 |
| **短条目加权** | 正文 ≤120 字的条目总分 **×1.5** | 「身高：168cm」这种硬事实应该压过 800 字的故事里顺带提到的身高 |
| **单字兜底** | 词组级**全零命中时**才启用，权重 **3**，可用 `fuzzy_fallback=false` 关掉 | 兜底噪声大，只在「 otherwise 完全查不到」时才值得 |
| **阈值** | `match_threshold = 15.0` | 实测正确条目得分 45.0~54.0，次席只有 6.0~12.0，区分度足够，无需调 |

同义词写法（一行一组，`=` 或全角/半角冒号都行，坏行跳过不报错）：

```toml
[search]
synonyms = [
  "多高=身高",
  "多重=体重",
  "澜姐=鸣澜,名字",     # 右边可多个，逗号/顿号分隔
  "FM娘=名字",          # 查表大小写不敏感（这条曾有 bug，已回归钉住）
]
```

用户表**覆盖**内置表；留空则只用内置 56 组。
「为什么这条被命中」在**命中试跑**里可解释：页面会显示扩展后的问句、命中的同义词映射、每条的得分。

#### 长故事怎么办：命中层 + 备查层

档案字段（身高、生日）适合检索；「她是怎么来到这家便利店的」这种 800 字叙事不适合——
它会在几乎任何问句里蹭到几个字，把真正的短事实挤下去。

所以分两层：

| 层 | 谁 | 行为 |
| --- | --- | --- |
| **命中层** | `searchable = true`（默认） | 正常参与打分 |
| **备查层** | `searchable = false` | **完全不参与打分**，但 `title` 参数点名时给**全文** |

导入时超过 `reference_chars`（默认 200 字）的条目**自动**进备查层，编辑框里随时可勾回来。
声明自检 `verify_self_claim` **两层都翻**——判断「这句话对不对」时，长故事里的证据同样算数。

### 规则切分批量导入（零 LLM）

设定库页顶部「批量导入」：**粘整篇设定文档 → 选切法 → 出草稿 → 过目 → 「全部保存」一键入库**。

```
粘贴文档(≤20000 字) → 选模式
   ├─ 字段模式（推荐）：「身高：168cm」一行一条，标题就是字段名；剩下的叙事聚合成备查条目
   ├─ 段落模式：按非空行聚合成约 200 字一段，适合叙事/对话体
   └─ 整篇模式：整篇存 1 条备查，用你给的标题命名
   → 草稿卡片（默认全勾）
      ├─ 都没问题 → 点「全部保存」→ lorebook_batch_save 原子入库（v1.10.0）
      ├─ 个别要改 → 点「编辑这条」进编辑器（自动滚入视野）→ 保存走 lorebook_save
      ├─ 个别不想入库 → 勾掉或点「丢弃」
      └─ 只想存某一条 → 点该卡「保存这条」（就地入库，不开编辑器）
```

**一键入库的工程边界**（v1.10.0，用官方 v1.4.5 校验器实测钉死）：
宿主对单次 action 参数有 **64KiB** 硬上限，所以前端按「≤60 条且估算体积 ≤48KiB」
双约束自动分片、逐片提交；某片失败只影响该片（草稿保持待过审并提示原因），不会整批丢。
后端一把锁内改完、**一次原子写盘**；坏条目带序号进 `failed` 回报，合法条目照常入库；
只收新建（带 id 拒绝，防误覆盖已有条目）；库满时超额部分明确回报，不静默截断。

**为什么不再用模型**：v1.6.0~v1.8.3 四个版本都在修模型的毛病（超时、烧空预算、
输出关键词列表当条目、把思考碎片当答案）。而导入这件事的本质是**把你写的字搬进条目**，
不需要改写。规则切分把这一整类故障从根上消掉：

| 维度 | 旧（LLM 拆解/摘要） | 新（规则切分） |
| --- | --- | --- |
| 编造风险 | 靠 prompt + 子串/段号校验拦，仍是概率问题 | **结构上不可能**：每条正文都是原文子串（`test_no_fabrication_possible` 逐行验） |
| 确定性 | 同一文档两次结果不同 | **逐字节相同**（`test_split_is_deterministic` 跑 10 次） |
| 耗时 | 秒~分钟级，要后台 job + 轮询绕 10 秒硬墙 | **毫秒级**，天然在硬墙内，后台任务/取件 API/取消/TTL 全部删除 |
| 成本 | 每次烧 token，取消也可能计费 | **零 token** |
| 离线 | 不可用 | 可用 |

**字段模式的识别边界**（刻意保守）：只认「短标签 + 冒号」的行——标签 ≤6 字、整行 ≤120 字，
且排除「说 / 道 / 问…」这类对话动词与句末标点。所以
`小镜说：今天要迟到了` **不会**被误当成字段「小镜说」（`test_field_mode_does_not_mistake_dialogue_for_field`）。
中英文冒号都认。

**段落模式的已知边界**：按**行**聚合，**不拆行内句子**。一整行 305 字就是 1 条。
这是刻意的——句子切分要处理「。」在引号内、缩写、省略号等一堆歧义，
猜错会把一句话劈成两半。这条边界有专门用例钉着（`test_paragraph_mode_does_not_split_within_a_line`），
不是漏做。想要细粒度就把文档按句分行，或改用字段模式。

**仍然保留的审阅纪律**：草稿只在**浏览器页面内存**里，**刷新即丢**；
入库只有两条路——单条 `lorebook_save` 与批量 `lorebook_batch_save`（同一套 `make_entry`
严格校验，批量只是把 N 次写盘合成一次原子写盘）。规则切分不会编造，但**切得合不合你的意**
仍要你自己看——标题起得对不对、该不该进备查层，点「全部保存」前过一眼。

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
- **拷文件**：放进 `self_image/`，命名成 `基础名#标签1,标签2.扩展名`，然后 `/设定库刷新` + `/人设图库` 验证。

支持 `.jpg .jpeg .png .webp .gif .bmp`。

**生效时机**：`get_self_image` / `view_all_image` **每次调用都实时重扫目录**，新图放进去立即可用；
但 `/设定库状态` 显示的是**上次刷新的快照**，看计数要发 `/设定库刷新`。缩略图按需生成（`image_thumbup/`，可整目录删除重建）。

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
2. `/设定库状态` 输出识别指引段，**自行粘进宿主 `[personality] behavior_style`** 即每轮生效。

前提与边界：

- 该角色必须已加入 char-recog 的 `characters` 且**模型已训练启用**；名字必须完全一致，本插件无法跨插件校验；
- `self_character` 留空 = 不联动；char-recog 未安装时指引里的工具调用会失败（模型看到工具不存在的报错），不影响其它功能；
- 指引里的角色名按不可信文本**中和**后再拼接（防配置里夹带指令）。

## 声明校验

- 「你不是长头发吗」→ `verify_self_claim`：先查设定库再回答，输出 `符合 / 冲突 / 档案无记录` 与依据条目。
- 冲突判定是**确定性规则**（不依赖模型）：声明触及 `[profile] taboos` 忌讳词、或自称名字与 `profile.name` 不符。
- 只用**显式命名句式**（「我叫 / 我的名字是」）提取自称名字，避免把「我是浅蓝长发的」误判成冲突——**假冲突比漏报更糟**。
- 素材来源是**全部启用的设定条目**（投影成同一套判定结构）——**备查层的长故事也算数**：
  检索时长文不参与打分是为了不制造噪声，但判断「这句话对不对」时，故事里的证据不该被丢掉。

## 迁移与回滚

**首启迁移（幂等）**：`lorebook.json` 不存在且 `auto_migrate = true` 时，把 `[general] infos` + `[profile]` 导入设定库：

| 旧字段 | 新条目 |
| --- | --- |
| `title` / `keywords` / `full_information` | `title` / `keys` / `content`，id 为 `info-001`、`info-002`… |
| 没有 keywords 的条目 | 自动转 **常驻**（否则永远命不中 = 静默丢数据） |
| `[profile]` 各字段 | 固定 id `profile-identity` 的常驻条目（priority 自动最高，输出恒在最前） |

**不动 `config.toml`**，并写入 `migrated_from` 标记。之后：

- 再改 `config.toml` 里的 infos **不生效**（条目本体已在 `lorebook.json`，请去设定库页编辑）；
- 在 WebUI 手改过 `profile-identity` 后，它的 `source` 变成 `webui`，**配置热重载不再覆盖你的手改**；
- 想重新从配置同步身份条目：删掉 WebUI 里那条 `profile-identity`，再 `/设定库刷新`。

**回滚到仓库版**：整目录换回旧版本 + 完整重启即可——旧配置一行没删，旧版本继续读 `[general] infos`。
`lorebook.json` 会留在 data 目录里不影响旧版本；再升回来时它已存在，**不会重复导入**。

**不想自动迁移**：`[lorebook] auto_migrate = false`，设定库从空开始，全部条目在 WebUI 手工建。

## 故障排查

| 现象 | 处置 |
| --- | --- |
| 插件没加载、日志里本插件零输出 | 大概率是旧 `config.toml` 版本非法：删掉插件目录里的 `config.toml` 让 Runner 重新生成，再到 WebUI 回填 |
| 命令回「该命令仅管理员可用」 | 在 `[admin] admin_ids` 加你的 QQ；空名单时只有本机操作者可用（fail-closed，刻意如此） |
| 侧栏看不到「自我设定库」工作区 | 宿主需 ≥1.3.19 且支持 WebUI 协议 v2；确认完整重启过（声明只在启动时注册） |
| 模型答自己的设定时凭印象编 | **零 hook 的预期行为**：把「回答关于自己的问题前先查设定库」写进宿主 `behavior_style`（planner 才看得到工具） |
| 检索永远「没有命中」 | 用设定库页**命中试跑**看诊断：得分是多少、离 `match_threshold`（15）差多远、问句被扩展成了什么 |
| **口语问法查不到（「你多高」查不到「身高」）** | 同义词没搭桥。在 `[search] synonyms` 加一行 `"多高=身高"`，保存后**刷新页面**再试跑。内置表已覆盖常见问法，专属昵称/黑话需要你自己加 |
| 提示「命中 N 条但全部超出 token 预算」 | 调大 `[search] token_budget`，或把长条目拆短（长文改标备查，只留短事实在命中层） |
| 某条目怎么都不命中 | 依次检查：`enabled` 是否关、**`searchable` 是否被取消**（备查条目不参与打分，只能按标题取）、得分是否低于阈值、是不是长文被短条目加权压过 |
| **长故事查不到了（升级后）** | >200 字的条目导入时自动进**备查层**。想让它参与检索：编辑框勾上「参与检索」；想按需取全文：用 `title` 参数点名 |
| 配置页改 infos 不生效 | infos 只是首启建库素材：条目本体在 `lorebook.json`，去侧栏「设定库」页编辑 |
| 状态里「⚠ 设定库异常」 | `lorebook.json` 损坏或超 4 MB：**原文件已保留未覆盖**，按提示手工修复或改名后重启重新迁移 |
| WebUI 改过的身份条目又被配置覆盖 | 不应发生（source 已归一为 webui）；若出现请贴日志，这是回归 |
| 模型还在调 compare_with_self_image | v1.5.0 已彻底移除该工具。把宿主提示词里的旧调用改成 `recognize_character_image` |
| 找不到 `/人设卡片` | 已删除：身份底座见常驻条目，识别指引见 `/设定库状态` |
| 上传报「上传凭证格式不合法」 | 票据必须是宿主签发的 64 位十六进制；重新在图库页选图上传，别手工拼参数 |
| 改标签报「标签含非法字符」 | 标签不能含路径分隔符、通配符、`..` 或控制字符（防路径注入） |
| 图片没有角色标注 / 标注不对 | char-recog 侧问题：确认角色模型已训练启用、阈值合理、样本覆盖实际画风 |
| 工具说「人设图库为空」 | 确认图片在 `image_dir` 指向的目录、扩展名受支持 |
| 加了新图但计数没变 | 工具会实时重扫；`/设定库状态` 是快照，发 `/设定库刷新` 再看 |
| `tag=` 报「匹配到多张」 | 标签不够唯一：加一个标签（`演出,舞台`）或改用完整文件名 |
| 缩略图不生成 / 图没被压缩 | 运行环境缺 Pillow：`pip install Pillow`（缺失时两项都自动降级） |
| **图库每张都写「无缩略图」** | v1.7.0 已修（旧版误用宿主**声明式**渲染器的 24000 字符上限，真实人设图 100% 被静默丢弃）。升级后仍无图时，看卡片上现在会写出的**具体原因**：缺 Pillow / 原图读取失败 / 解码失败 / 压到最低档仍超预算 |
| 顶部写「缩略图引擎就绪」但有的图没缩略图 | v1.7.0 起状态条会追加失败原因（`thumb_notes`）。按原因处置；「压到最低档仍超预算」通常是单图细节极端密集，可先在外部裁掉留白 |
| **「改标签」点了完全没反应** | v1.7.0 已修：宿主 iframe 是 `sandbox="allow-scripts allow-forms"`（**无 `allow-modals`**），`window.prompt` 被浏览器静默禁用直接返回 null。现改为卡片内联输入框，Enter 保存 / Esc 取消 |
| 头像获取失败 | 确认主配置 `bot.qq_account` 是有效 QQ 号；看日志 `get_self_avatar` 行 |
| 诊断页漂移比对显示「不可用」 | 宿主没有 `personality.get_current` 能力或未授权；其它诊断不受影响 |
| **找不到「LLM 辅助拆解 / 摘要」** | v1.9.0 **已整体删除**（不是开关关了）。改用顶部「批量导入」：纯规则切分，零 token、毫秒返回、不会编造 |
| 配置里写了 `[import]` 但不生效 | 节名必须是 **`[import_]`**（带下划线）。`import` 是 Python 关键字，宿主按模型字段名读写，写成 `[import]` 会被整节忽略 |
| 旧配置的 `[llm]` 节还在 | 正常，**整节被忽略且不删除**（方便回滚）。它不再有任何作用，可以手动删掉 |
| 报「文档 N 字，超过上限 M 字」 | 默认上限 20000 字。分几次粘，或调大 `[import_] max_input_chars`（上限就是 20000） |
| 导入切出的条数比预期少 | `max_entries`（默认 60）截断了，返回里 `truncated=true` 会明说。调大它，或分批导入 |
| **导入把对话当成了字段** | 不应发生：字段模式排除「说/道/问…」与句末标点、标签 ≤6 字、整行 ≤120 字。若真出现请贴原文，这是回归 |
| **一整段长文没被拆开** | 段落模式按**行**聚合，**刻意不拆行内句子**（避免标点歧义）。想细分就把文档按句分行，或改用字段模式 |
| 导入结果全是「备查」 | 每条都超过了 `reference_chars`（默认 200 字）。调大它，或用字段模式让短字段独立成条 |
| 导入报「没有切出任何条目」 | 文档全是空白/空行。粘真实内容再试 |
| 批量启停提示「有 N 条未生效」 | 勾选后条目被别处删了：`missing` 不静默吞，刷新列表核对即可。已生效的 N 条不受影响 |
| 批量启停报「单次最多批量操作 100 条」 | 刻意上限（防一次性全表翻转），分批勾选处理 |
| 导入成功但刷新后草稿没了 | **预期行为**：草稿只在页面内存里。要留就点「全部保存」一键入库 |
| 全部保存提示「M 条未入库」 | 失败条目带原因回报（字段不合法/库满等），**已入库的不受影响**；按提示改完那几条再单独保存 |
| 全部保存提示「第 N 批失败」 | 宿主单次参数 64KiB 上限或网络异常，只影响该批；草稿仍是待过审状态，重点一次「全部保存」即可（已保存的不会重复入库） |
| 导入会不会自己编设定 | **结构上不会**：每条正文都是你粘的原文的子串，有用例逐行验证。但切分粒度与标题仍需你过目 |

## 防护点

| 风险 | 防护实现 | 复现用例 |
| --- | --- | --- |
| SSRF（头像下载 URL） | `resolve-then-check`：先 DNS 解析再逐个校验 IP（含 IPv4-mapped IPv6、组播、link-local、回环）；**手动逐跳重定向**，每跳重新校验后才发包 | `tests/test_audit.py::test_redirect_to_internal_host_is_never_requested` |
| 加固反成故障 | 只校验「能不能取」，不给下载路径加凭据；公网→公网重定向有正例对照 | `test_redirect_between_public_hosts_is_allowed` |
| 日志泄露 URL 签名/凭据 | `_safe_url()` 只保留 `scheme+host+path`，query 一律丢弃 | `test_log_url_is_redacted` |
| 同步阻塞事件循环 | 图库扫描、图片读写、编解码、设定库读写一律 `asyncio.to_thread` | `test_gallery_scan_runs_off_the_event_loop` |
| 提示注入（条目正文/配置值进文本） | `neutralize()` 硬打散连续尖括号；条目 `render()` 与识别指引同样中和 | `test_render_hits_neutralizes_and_reports_dropped`、`test_recognition_guide_neutralizes_untrusted_character` |
| 假冲突（把描述句当自称名字） | 只用显式命名句式 + 名字形态校验 | `test_extract_claim_name_blocks_non_names`、`test_verify_claim_descriptive_sentence_is_not_conflict` |
| **标签路径注入** | `_sanitize_tags` 在 `parse_tags` **拆分之前**整串校验（`../escape` 拆完就查不出 `/`） | `test_api_gallery_retag_rejects_illegal_tags` |
| **上传票据伪造 / 路径绕出** | 64 位十六进制校验 + 领取路径必须在 `data_dir/uploads` 内 + 文件名只取 `.name` | `test_api_gallery_upload_rejects_bad_token`、`test_api_gallery_upload_rejects_path_outside_uploads` |
| **坏文件被覆盖成空（不可逆丢数据）** | 解析失败**抛错不吞**，保留原文件 + 状态/诊断报错，插件降级运行 | `test_load_lorebook_corrupt_raises_not_silent_empty`、`test_corrupt_lorebook_is_preserved_and_reported` |
| **WebUI 手改被热重载冲掉** | 保存时 `source` 一律归一为 `webui`，profile 同步只覆盖 `source=profile` 的条目 | `test_profile_sync_does_not_overwrite_webui_edits` |
| **命令零鉴权（任何群友可触发）** | 4 命令 fail-closed：`is_local_operator` ∪ `admin_ids`，异常判否 | `test_is_admin_fail_closed`、`test_all_commands_deny_non_admin`、`test_is_admin_survives_broken_config` |
| **组件同名导致 handler 互相覆盖** | 宿主把 Command/Tool/API 的 handler 塞进**同一张 dict**，`invoke_command`/`invoke_api`/`invoke_tool` 共用 `_handle_invoke` ⇒ 组件名必须**跨类型全局唯一**。命令组件因此叫 `lorebook_entries`（不叫 `lorebook_list`，那是 API 名） | `test_component_names_are_globally_unique`（复刻宿主映射构建）、`test_component_registry_counts`（名字数 == 组件数） |
| **半截人设进上下文** | 预算裁剪**整条省略不截断**；全被挤掉时明说「命中但装不下」而非「没有命中」 | `test_apply_budget_constant_first_then_no_truncation`、`test_render_hits_neutralizes_and_reports_dropped` |
| 巨图整份 base64 进上下文 | 15 MB 读取上限（stat 预检 + 读后复检）+ `context_max_edge` 长边压缩（不动磁盘原图） | `test_original_image_size_cap`、`test_downscale_for_context_respects_long_edge`、`test_get_self_image_compresses_without_touching_disk` |
| 把插件挂在回复主链上 | **零 hook、零请求改写**；回复链路与导入/检索**零 LLM**；能力面 **5 项**，`llm.*` 只许 `generate` 且只服务手动增强，不含 `message.*` | `test_no_hook_component_static`、`test_plugin_never_registers_request_rewriting_components`、`test_llm_usage_is_enhance_only_and_never_touches_content` |
| **LLM 调用点扩散（v1.11.0 守卫改造）** | AST 扫**全部 .py 的全部函数**，`ctx.llm` 调用必须**恰好落在白名单唯一一项** `plugin.py::_generate_enhance`（**文件名 + 函数名双限定**，同名函数在别的文件仍被拒）；只许 `generate`；`draft_si.py`/`compare_si.py` 必须不存在；caps 恰为 5 项。**用例自带判别力探针**：喂一段真含 `ctx.llm.generate` 的代码给匹配器，抓不到就判本用例假绿 | `test_llm_calls_confined_to_enhance`（含探针 + 同名函数跨文件拒绝）、`test_llm_usage_is_enhance_only_and_never_touches_content`、`test_llm_draft_module_is_gone` |
| **增强偷偷改写正文（v1.11.0）** | AST 钉死 `apply_suggestion` 只许写 `keys`/`title`/`enhanced_sig`，**精确相等**判定撤销快照字段（多一个少一个都红）；`content`/`enabled`/`constant`/`searchable`/`id` 一律不许赋值；`enhance_si.py` 不许出现 `self.ctx` | `test_enhance_never_rewrites_entry_content`、`test_apply_suggestion_only_touches_keys_title_and_sig` |
| **增强重复烧 token（v1.11.0）** | 关键词指纹幂等：补过就不再补，**重启后仍记得**（读盘保留 `enhanced_sig`）；无增益条目也打标；手改关键词自动重新纳入；撤销回填指纹后可重补；写盘严格路径拒收外部传入的指纹 | `test_skip_when_already_enhanced_even_if_keys_few`、`test_enhanced_sig_survives_disk_roundtrip`、`test_no_gain_entry_is_marked_to_avoid_reburn`、`test_manual_key_edit_makes_entry_pending_again`、`test_make_entry_ignores_user_supplied_sig` |
| **增强把句子/原文词当关键词（零增益或噪声）** | 四道闸门：长度 → 句子形态（词首代词 + 连词，**不误杀「自我介绍」「会员」**）→ 提示注入 → 重复；另拒「原文已出现」的词（正文层本来就能匹配）。**刻意不要求「必须原文出现过」**——那会让增益归零 | `test_clean_key_accepts_synonyms_not_in_content`、`test_clean_key_rejects_word_already_in_content`、`test_clean_key_rejects_sentences_and_injections`、`test_sentence_gate_does_not_kill_normal_words` |
| **模型故障被静默吞掉 / 逐条烧无效调用** | 判 `result["success"]`（宿主把配置错误当**返回值**不抛异常）；配置错误**立刻中止整批**；超时判定三取一（类型 / 类名 / 文本含 `timeout|timed out|e_timeout|超时`）；内层 `wait_for` 必须短于 RPC `timeout_ms` | `test_config_error_aborts_whole_job_immediately`、`test_config_error_detection_matches_host_returned_text`、`test_timeout_detection_three_ways`、`test_rpc_timeout_is_longer_than_inner_wait` |
| **前端读到半截终态 / 并发打爆宿主** | 终态**原子发布**（统计先算完、`state` 最后写）；轮询用递归 `setTimeout` 不用 `setInterval`（宿主每插件并发上限 2）；连续失败有限次后停手且**不改 idle**（不诱导重复触发） | `test_final_state_publishes_stats_atomically`、`tests/test_webui_enhance.js`（53 项断言：峰值并发 ≤1 / 终态停轮询 / 用户取消不弹红条 / 撤销提示不被擦掉） |
| **判据本身没有判别力** | 两个变异脚本把缺陷按**真实形态**注入回去，确认用例真的会红：后端 16 项、前端 8 项，**全部 CAUGHT** 才算立住（空变异、只多加一句而保留正确写入 = 无效变异，已修正）。经 `tests/test_frontend_gate.py` 接入门禁：前端断言默认跑，反向验证需 `SI_RUN_MUTATION=1`（它会临时改写源码，不适合混在日常全量里） | `tests/mutation_check_enhance.py`、`tests/mutation_check_webui.py`、`tests/test_frontend_gate.py` |
| **导入编造设定** | 结构上不可能：切分只搬运原文，用例**逐条验证正文是原文子串** | `test_no_fabrication_possible`、`test_every_draft_can_be_saved_as_entry` |
| **批量入库半截落盘 / 幽灵条目（v1.10.0）** | 一把锁内改完、**一次原子写盘**；写盘失败回滚内存追加；坏条目带序号进 `failed` 不拖垮整批；只收新建（带 id 拒绝）；库满超额明确回报不静默截断 | `test_batch_save_single_atomic_write`、`test_batch_save_write_failure_rolls_back_memory`、`test_batch_save_bad_entries_isolated_not_fatal`、`test_batch_save_capacity_overflow_reported` |
| **批量与单条校验口径漂移** | 两条路同走 `make_entry` 严格校验；webui 绑定 schema 逐字段与单条 save 比对（去掉 id） | `test_batch_save_matches_single_save_semantics`、`test_webui_json_declares_batch_save_binding` |
| **导入结果不可复现** | 同一文档跑 10 次，输出**逐字节相同**（规则切分无随机、无模型） | `test_split_is_deterministic`、`test_rank_entries_is_deterministic` |
| **对话被误判成字段** | 字段模式排除「说/道/问…」与句末标点，标签 ≤6 字、整行 ≤120 字 | `test_field_mode_does_not_mistake_dialogue_for_field`、`test_field_mode_accepts_both_colon_widths` |
| **导入偷偷落盘 / 绕过审阅** | 草稿仅前端内存，零新增写盘路径；保存复用既有 `lorebook_save`；冒烟对 `data_dir` 做前后快照比对 | `test_payload_shape_matches_frontend_contract` + 冒烟「导入零写盘」断言 |
| **批量启停半截落盘 / 静默吞 id** | 单锁内改完、**一次原子写盘**（不是 N 次单条 toggle）；不存在的 id 收进 `missing` 返回；空数组/超 100 条/全非法 id 都拒绝；上下文里根本没有 `llm` 也能跑 | `test_batch_toggle_single_atomic_write`、`test_batch_toggle_reports_missing_not_silent`、`test_batch_toggle_rejects_bad_input`、`test_batch_toggle_works_without_llm_capability` |
| **口语问法查不到设定（同义异形）** | 内置 56 组同义词 + 用户追加表搭桥；三层加权 20/10/6 + 短条目 ×1.5 + 单字兜底（仅零命中时）。**反向验证**：清空同义词表 + 关兜底后必然查不到，证明「靠兜底就能替代同义词」是错的 | `test_builtin_synonyms_cover_all_spoken_cases`（6/6 且分数 > 次席 ×2）、`test_pure_bigram_cannot_bridge_synonyms`、`test_weight_order_key_gt_title_gt_body`、`test_short_entry_boost_applies_only_to_short`、`test_char_fallback_only_when_phrase_score_is_zero` |
| **同义词表查大小写敏感漏查** | `SynonymTable` 的 `get` 与 `__contains__` 都走 `normalize`（「FM娘」曾查表返回 None） | `test_synonym_table_lookup_is_case_insensitive` |
| **用户同义词写错一行就整体挂掉** | 宽松解析：坏行跳过、`#` 注释忽略、`=`/`：`/`:` 都认、右边支持逗号顿号；用户表覆盖内置 | `test_parse_synonym_lines_tolerates_bad_lines`、`test_user_synonyms_override_builtin` |
| **检索层偷改用户设定** | `expand_query` **只扩展问句**，条目内容一个字符都不动 | `test_expand_query_never_rewrites_entries` |
| **长故事淹没短事实** | >200 字自动进备查层（不参与打分），`title` 点名仍给全文；`verify_self_claim` 两层都翻 | `test_reference_story_does_not_outrank_short_fact`、`test_rank_entries_skips_disabled_blank_and_reference`、`test_find_by_title_includes_reference_but_not_disabled`、`test_reference_entries_do_not_pollute_search_but_title_fetch_works` |
| **导入切分粒度失控** | 三种模式各有边界用例；`max_entries` 截断必须回报 `truncated`；标题/正文上限强制 | `test_field_mode_respects_max_entries_and_reports_truncation`、`test_paragraph_mode_does_not_split_within_a_line`、`test_content_and_title_caps_are_enforced`、`test_import_document_dispatches_and_falls_back` |
| **检索/导入模块偷偷长出手脚** | `search_si.py` / `import_si.py` 纯模块：不 import SDK、不出现 `ctx`、不做 IO。**用 AST 判定不用文本匹配**——模块 docstring 里就写着「不 import maibot_sdk」，文本匹配会把自己的纪律声明当违规 | `test_module_is_pure_no_sdk_no_io`（两个文件各一条） |
| **配置节名三方漂移** | `import` 是 Python 关键字 ⇒ 字段名 `import_`、**不加 alias**。用例走「模型 → SDK schema 节名 → dump → 再 validate」完整往返，钉死宿主按字段名读写的契约 | `test_no_llm_config_section_and_import_section_replaces_it` |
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
| **改显示名顺手改了 ID ⇒ 真机设定全丢** | 宿主 `data_dir = data/plugins/<plugin_id>/`，改 ID 等于换到空目录。ID / 仓库名 / `lorebook.json` 文件名三者钉死不许随显示名改 | `test_display_rename_keeps_plugin_id_and_data_dir`（已反向验证：改 `PLUGIN_ID` 即 FAILED） |
| **命令别名互相抢匹配 / 旧命令失效** | 17 个别名逐一验证唯一匹配（含全角斜杠与空格变体）；`/设定库` 与 `/设定库状态` 靠 `$` 锚点区分。冒烟直调方法跑不到正则，只能靠静态用例拦 | `test_command_aliases_are_unambiguous_and_backward_compatible`（已反向验证：去掉 `$` 锚点即 FAILED） |
| **大切除后留下死代码** | AST 扫全部函数/方法的跨文件引用（含 tests），零引用即判死；豁免 pydantic 校验器与组件入口两类真实钩子 | `test_no_dead_public_helpers_left_behind`（已反向验证：塞回死函数即 FAILED） |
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

## 交付实测（v1.11.0，2026-11-17）

官方渠道核实（**本轮重新查证**）：
`api.github.com/repos/Mai-with-u/MaiBot/releases/latest` → **v1.4.5**；
`pypi.org/pypi/maibot-plugin-sdk/json` → **2.23.0**。

| 项目 | 环境 | 结果 |
| --- | --- | --- |
| devkit 门禁 `gate.sh`（唯一入口） | devkit venv | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` **PASS 62 / WARN 0 / FAIL 0**） |
| 全量 pytest（行为 + 审计 + 检索 + 导入 + 批量 + **增强** + 前端桥接） | SDK **2.23.0** 隔离环境 | **237 passed / 2 skipped / 0 failed**（v1.10.0 为 207：+28 增强用例 +1 前端桥接 +2 反向验证桥接；2 skipped = 反向验证默认不跑，需 `SI_RUN_MUTATION=1`） |
| 包式加载冒烟 + 真机探针 | SDK **2.23.0** 隔离环境 | **PASS 178 / FAIL 0**（新增增强端到端：RPC 35000 / 幂等重跑不增调用 / 撤销 + 二次撤销被拒 / 正文未改写 / `[enhance]` 六参数） |
| 官方宿主 `PluginLoader` 加载探针 | MaiBot **v1.4.5** 源码 + SDK **2.23.0** | **OK**：`loaded=1`、`components=26`、`caps=5`、`llm_handlers=0`、`instance=yes`、`PLUGIN_VERSION=1.11.0` |
| **前端行为回归**（Node 直跑页面同一份代码） | Node **22.22.2** | **53 项断言全绿**：峰值并发 ≤1 / 终态停轮询 / 用户取消不弹红条 / 撤销提示不被擦掉 / 刷新接管进度 / force 真传 |
| **反向验证 · 后端** | SDK 2.23.0 隔离环境 | `mutation_check_enhance.py`：**16 项变异全部 CAUGHT** |
| **反向验证 · 前端** | Node 22.22.2 | `mutation_check_webui.py`：**8 项变异全部 CAUGHT** |
| 宿主 WebUI 真实校验器（`webui_schema`） | MaiBot **v1.4.5** 源码 | 三页声明加载 OK；`batch_save` 绑定实测：60 短条一次过 / 单条 20000 汉字顶格恰好过 / 两条顶格拒（64KiB）/ 带 id 拒 / 61 条拒 |
| 前端分片函数字节量单测 | Node 22（页面同一份代码） | 60 短条 → 1 片；3 条顶格长文 → 3 片；混合 60 条 → 3 片且每片 < 64KiB |

组件数 **26**（5 Tool + 4 Command + 17 API），capabilities **5 项**
（`config.get`、`send.text`、`webui.claim_upload`、`personality.get_current`、`llm.generate`）。
`host_application` = **1.3.19 ~ 1.4.5**、`sdk` = **2.8.0 ~ 2.23.0**（均按实测收敛，无占位大数）。

**反向验证**（确认守卫不是假绿，逐条实测后还原）：

| 探针 | 结果 |
| --- | --- |
| 批量保存退化为逐条写盘 | `test_batch_save_single_atomic_write` + `test_batch_save_write_failure_rolls_back_memory` **FAILED** ✅ |
| 一条坏条目拖垮整批 | `test_batch_save_bad_entries_isolated_not_fatal` + `test_batch_save_matches_single_save_semantics` **FAILED** ✅ |
| 容量超额静默截断（不进 failed） | `test_batch_save_capacity_overflow_reported` **FAILED** ✅ |
| 删掉前端体积分片约束（只按条数分片） | `test_lorebook_html_has_draft_batch_save_ui` **FAILED** ✅ |
| **幂等只看词数 / 无增益不打标 / 读盘丢指纹 / 撤销不回填 / 可伪造指纹** | 对应用例逐条 **FAILED** ✅（N1~N5） |
| **不判 success / 配置错误不中止 / 漏 `timed out` / RPC 不留余量** | 对应用例逐条 **FAILED** ✅（N6~N8、N11） |
| **句子闸门放行词首代词 / 净化接受原文已有词** | `test_sentence_gate_does_not_kill_normal_words`、`test_clean_key_rejects_word_already_in_content` **FAILED** ✅（N9、N10） |
| **终态先发布 state 再算统计** | `test_final_state_publishes_stats_atomically` **FAILED** ✅（N12：把 state 挪到 `await` 之前、末尾正确写入保留 ⇒ 只有竞态窗口这一处差别） |
| **增强改正文 / 改 priority / 快照多带字段** | `test_apply_suggestion_only_touches_keys_title_and_sig`、`test_enhance_never_rewrites_entry_content` **FAILED** ✅（N13、N15、N16） |
| **前端 8 项**（撤销提示前置、不立即渲染 running、无限重试、终态不停轮询、取消弹红条、自传 confirmed、失败改 idle、初始化不接管） | `tests/test_webui_enhance.js` 对应断言 **FAILED** ✅ |

还原后全量全绿。历史版本的反向验证记录见 [CHANGELOG.md](CHANGELOG.md) 对应小节；
`test_llm_calls_confined_to_enhance` 另内置判别力探针，防「白名单写错 + 匹配器失效」组合出永久绿。

> **各版本实测抓出的真实缺陷**（含根因、修法与反向验证记录）已迁入
> [CHANGELOG.md](CHANGELOG.md) 的对应版本小节，此处不再重复维护。
> v1.7.0 的缩略图预算实测数据见该版本小节。

## 本地开发

在 devkit 根目录（含 `run_gates.py` / `gate.sh` 的那层）执行：

```bash
./gate.sh plugins/self-identity                                        # 唯一门禁入口
python -m pytest plugins/self-identity/tests/test_self_identity.py -q  # 行为回归
python -m pytest plugins/self-identity/tests/test_audit.py -q          # 审计用例
python -m pytest plugins/self-identity/tests/test_search.py -q         # 本地语义检索（同义词/加权/兜底/备查）
python -m pytest plugins/self-identity/tests/test_import.py -q         # 规则切分导入（三模式/确定性/防编造）
python -m pytest plugins/self-identity/tests/test_batch_toggle.py -q   # 批量启停 + 批量保存（一键入库）
python -m pytest plugins/self-identity/tests/test_enhance.py -q        # 关键词增强（净化闸门/幂等指纹/编排/撤销）
python plugins/self-identity/tests/smoke_test.py                       # 包式加载冒烟 + 真机探针

# 前端行为回归（Node 直跑，零依赖；用最小 DOM/maibot 桥 shim）
node plugins/self-identity/tests/test_webui_enhance.js

# 反向验证：把缺陷注入回去确认用例真会红（必须全 CAUGHT）
python plugins/self-identity/tests/mutation_check_enhance.py
python plugins/self-identity/tests/mutation_check_webui.py

# 交付前一次性跑齐（前端断言 + 两个反向验证，经门禁桥接）
SI_RUN_MUTATION=1 python -m pytest plugins/self-identity/tests/test_frontend_gate.py -q
```

> `gate.sh` / `run_gates.py` 属于 **devkit**，**不在插件目录里**，别在插件目录内直接执行它们。
> 涉及宿主真实校验器的两个用例（`test_webui_declaration_passes_host_validator` /
> `test_webui_api_results_fit_host_payload_budget`）需要本地有 MaiBot 源码：
> 用 `MAIBOT_HOST_SRC` 指向源码目录，或放在 devkit 同级可探测位置；找不到时会 skip，
> **交付前必须在有源码的环境跑过**。