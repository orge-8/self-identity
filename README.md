# self-identity 自我身份档案

为 Bot 提供结构化的「我是谁」中枢：档案检索、人设图库与原图、QQ 头像，外加声明校验防漂移。
**图像身份判定（「图里是不是我」）由角色识别插件 [char-recog](https://github.com/orge-8/char-recog) 承担**——
本插件通过 `self_character` 配置在档案卡里生成识别指引，二者配置层联动、无运行时耦合。

主配置的 `[personality]` 管**每轮都在的人设与行为风格**，本插件管**结构化身份档案 / 图库 / 自我信息检索 / 自检**——
二者互补且不重复：插件**运行时完全被动、零 LLM 依赖**，不改写任何模型请求；`/人设卡片` 把档案渲染成文本，
由你决定要不要粘进宿主配置（见「与宿主 [personality] 的分工」）。

- 插件 ID：`org.mai-mai.self-identity`
- 基于 [SengokuCola/self_identity_plugin](https://github.com/SengokuCola/self_identity_plugin)（v1.3.1，MIT）的思路重写，修复其易用性窟窿（配置热重载不生效、ID 与路径耦合、无模糊匹配等）。

## 功能

| 能力 | 类型 | 说明 |
| --- | --- | --- |
| `search_self_information` | Tool | 检索自我档案：打分阈值 + 多关键词 AND + 空条目守卫 |
| `view_all_image` | Tool | 分页浏览人设图库缩略图（PIL 512px 惰性生成；页码越界自动夹取并提示；显示装扮标签） |
| `get_self_image` | Tool | 获取人设原图：**装扮标签 tag** / 序号 / 精确名 / ID / 模糊名 / `random` |
| `get_self_avatar` | Tool | 读 `bot.qq_account` → qlogo.cn 高清头像，httpx 异步 + 24h 磁盘缓存 |
| `verify_self_claim` | Tool | 校验一句关于自己的说法 → `符合 / 冲突 / 档案无记录` + 依据条目（防人设漂移） |
| `compare_with_self_image` | Tool（迁移指引壳） | **v1.4.0 起不再做视觉比对**：调用即返回迁移说明，指向 char-recog 的 `recognize_character_image`；计划 v1.5.0 移除 |
| `/人设状态` | Command | 条目数 / 图库数 / 装扮标签 / 基准参考图 / 档案卡长度 / **图像判定联动状态** |
| `/人设卡片`（别名 `/身份卡片`、`/人设卡`） | Command | 输出**可直接粘贴**到宿主配置的身份档案卡；`self_character` 非空时自动附识别指引段 |
| `/人设刷新` | Command | 重扫图库 + 重载配置（热生效，无需重启） |
| `/人设图库` | Command | 文本图库清单（带标签，给人看） |

图片 ID 为**纯内容哈希**（sha1 前 12 位）：改名/挪目录不换 ID，改内容才换。

## 与角色识别插件（char-recog）的分工（v1.4.0）

v1.3.x 的 `compare_with_self_image` 用 VLM 比对「这张图是不是我」：90s 级延迟、token 费用、
输出可能截断。而 char-recog 用**每角色一个本地二分类模型**做同样的判定：毫秒级、零 token、
收到图片自动附角色标注。两者能力重叠，v1.4.0 起判定整体移交 char-recog：

```
用户发图 → char-recog 自动标注角色（本地模型）
         → 模型看到标注「鸣澜」即知道「这是我自己」
         → 需要确认时调 recognize_character_image(message_id, character="鸣澜")
         → 档案细节查 search_self_information，口头声明用 verify_self_claim 自检
```

**联动方式（配置层，无运行时耦合）**：char-recog 没有「哪个角色是 Bot 自己」的标记，
两插件之间也没有运行时互调通道（工具只能由宿主 planner 调用）。所以联动靠两件事：

1. 本插件 `[profile] self_character` 填 char-recog 里代表 Bot 自己的角色名（如「鸣澜」）；
2. `/人设卡片` 自动在卡片末尾附一段识别指引（标注为该角色即是你 + 工具调用方法），
   随卡片粘进宿主 `[personality] behavior_style`（planner 能调工具）即每轮生效。

前提与边界：

- 该角色必须已加入 char-recog 的 `characters` 且**模型已训练启用**（每角色 ≥20 图组才能训，
  样本量与精确率的关系见 char-recog README）；名字必须与 char-recog 配置完全一致，本插件无法跨插件校验；
- `self_character` 留空 = 不联动，行为与旧版一致（老用户零感知）；
- char-recog 未安装/未启用时，指引里的工具调用会失败——模型会看到工具不存在的报错，不影响其它功能；
- 本插件不再调用任何视觉模型：`[vision]` 配置节、`llm.generate` / `message.get_recent` 能力已移除。

## 安装

1. 把整个 `self-identity/` 目录放进 MaiBot 的 `plugins/` 目录（替换升级：**整目录替换**）。
2. **完整重启 MaiBot**（新组件与 capabilities 只在启动时注册，热重载不生效）。
3. 启动后 Runner 会自动生成 `config.toml`；在 WebUI「插件管理」里确认插件已加载，并填写 `[profile]` 与 `infos`。
4. 想让身份**每轮都生效**：执行 `/人设卡片`，把输出粘进 `bot_config.toml` 的 `[personality]`（见下节）。
5. 想联动图像判定：安装 char-recog、训练并启用代表 Bot 自己的角色模型，然后在本插件
   `[profile] self_character` 填该角色名，重新执行 `/人设卡片` 并更新宿主配置里的卡片。

依赖：仅标准库 + `maibot_sdk`；`Pillow`（缩略图）与 `httpx`（头像下载）缺失时对应功能自动降级，插件仍可加载。

> 从 v1.3.x 升级：`config_version` 升到 `1.4.0`，Runner 按「新默认骨架 + 旧值覆盖」保值重建，
> `profile` / `[general].infos` 不会丢；残留的 `[vision]` 节被静默忽略。
> 旧卡片里「调用 compare_with_self_image」的指引请重新执行 `/人设卡片` 替换（旧工具名暂时保留为指引壳，
> 调用会返回迁移说明，v1.5.0 移除）。

## 配置

```toml
[plugin]
enabled = true
config_version = "1.4.0"
debug = false

[identity_image]
image_dir = "self_image"        # 人设原图目录（相对插件目录或绝对路径）
thumbnail_dir = "image_thumbup" # 缩略图缓存目录（可整目录删除，按需重建）
thumbnail_max_px = 512
page_size = 10
default_reference_tag = "默认"   # 带该标签的图 = 基准参考图（多图时无参调用默认用它）

[search]
default_limit = 5
match_threshold = 15.0          # 命中阈值：调低更宽松，调高更严格

[profile]                        # 结构化身份档案（身份卡素材，默认空模板）
name = "小镜"
role = "一家 24 小时便利店的夜班店员（门店门面，熟客都认识她）"
appearance = "黑色齐肩短发、棕色瞳孔；藏青色店服围裙，左胸口别着名牌，右腕戴便利店发的电子表"
personality = "随和爱聊天，记性很好；听到熟悉的歌会不自觉哼出声，深夜没什么客人时喜欢整理货架"
speech_style = "口语短句为主，偶尔蹦出收银台口头禅（「要袋子吗」「会员码看一下」）"
taboos = "询问年龄"
background = "大学在读，为了攒学费在便利店打工；自称「深夜货架的值班员」"
max_card_chars = 400             # /人设卡片 输出长度上限
self_character = ""              # char-recog 里代表 Bot 自己的角色名；留空 = 不联动（示例：填 "小镜"）

[general]                        # 自我信息（配置页里叫「自我信息」节）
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
```

### 示例档案：小镜（便利店夜班店员，通用模板）

上面 `[profile]` 与 `[[general.infos]]` 是一整套**可直接粘贴**的通用模板示例（完全虚构的便利店夜班店员），
换成你自己的设定时注意素材的权威顺序：

1. 你为 bot 写的设定文档——姓名、外貌、背景都以它为准；
2. 你希望 bot 的说话风格——写在 `speech_style` **或**宿主 `reply_style`（二选一，见下）；
3. 素材里没有的细节**不要凭想象补**——档案里写了假设定，`verify_self_claim` 会把它当成事实来源。

> v1.3.2 起**本包不附带任何人设图与设定页**（避免二创版权与隐私问题）；
> 把你自己的图放进 `self_image/` 即可，命名规则见下。

#### 自我信息为什么在 `[general]` 节（v1.3.1 修复的静默丢数据缺陷）

v1.3.0 之前 `infos` 是**根级字段**（`[[infos]]`），看起来更自然，但真机上「配置页加了条目、`/人设状态` 永远 0 条」。根因是三方契约不合：

| 环节 | 行为 |
| --- | --- |
| 宿主配置页 | 按「**节名 = 点号路径**」读写（`dashboard/src/routes/plugin-config/utils.ts` 的 `getNestedRecord` / `setNestedField`） |
| SDK Schema | 把**根级字段**归入一个**合成的 `general` 节**（`maibot_sdk/config.py::generate_plugin_config_schema`） |
| 根配置模型 | `PluginConfigBase` 是 `extra="ignore"` ⇒ 收到的 `{"general": {"infos": [...]}}` 整节被丢掉 |

修法是把 `infos` 声明进一个**真实存在的 `general` 节**（节名与宿主约定的落点一致），读写两侧就对上了。
同时保留向后兼容：旧 `config.toml` 的根级 `[[infos]]` 仍可用，
插件在归一化时会把它迁进 `[general]`（两处都有值时以 `[general]` 为准并打 WARNING，绝不静默覆盖）。

要点：

- `name` 必填——`verify_self_claim` 的名字冲突判定只依赖它；
- `taboos` 用逗号分隔多个忌讳词，命中即判「冲突」（示例模板里是「询问年龄」）；
- `appearance` 写得具体（发色/瞳色/服装/配饰），它是档案卡与自我检索的素材；
- `self_character` 与 char-recog 的角色名**完全一致**才有效；该角色模型须已训练启用；
- `speech_style` 建议**只写一套**：要么写在这里（用 `/人设卡片` 拷进宿主 `[personality] reply_style`），
  要么直接写在宿主 `reply_style` 里——两边都写风格就是两份措辞，模型可能同时执行两套约束；
- 带文字排版的设定页**别放进图库**——这类图放在插件目录外的文档位置即可，`image_dir` 只放要给模型看的图。
- 图库多于一张时，无参调用取**带「默认」标签**的那张；没有标记「默认」的图且多于一张时，
  必须显式给 `tag` / `image_index` / `image_name`（可传 `random`）——这是刻意设计：宁可要求指明，也不要拿错图。

### 与宿主 `[personality]` 的分工（v1.3.0：改由宿主承载，插件不再注入）

宿主自己就把人设每轮填进两个模型请求里（`prompts/<语言>/` 下的模板占位符）：

| 占位符 | 填充源 | 谁在看 | 作用 |
| --- | --- | --- | --- |
| `{identity}` | `[personality] personality` | replyer（写回复文本的模型） | 「你是谁」（模板里还会自动加「你的名字是{nickname}」） |
| `{reply_style}` | `[personality] reply_style` | replyer | 说话风格 |
| `{behavior_style}` | `[personality] behavior_style` | planner（决定做什么、能调工具的模型） | 行为风格 |
| 超短机制 | `[personality] multiple_reply_style` | replyer | 概率性极短回复 |

**v1.1.0–v1.2.0 里本插件用 hook 主动注入身份卡，v1.3.0 已移除**：注入落在紧邻 `{identity}` 的最冗余位置、
提示不可执行（replyer 链路没有工具定义）、只活一次请求、且把插件永久挂在回复主链上。
现在的关系是：**插件生成文本、宿主承载身份**，结构上不存在重复，也不碰回复主链。

#### 想让身份「每轮都生效」：用 `/人设卡片`

```
/人设卡片
```

输出形如（`self_character` 非空时末尾多一段识别指引）：

```
🪞 身份档案卡（复制下面分隔线之间的内容）
用途：粘进宿主 bot_config.toml 的 [personality]，每轮都会生效：
· 想让它影响「怎么说话」→ 填 personality（replyer 的 {identity}）
· 想让它影响「怎么决策」→ 填 behavior_style（planner 的 {behavior_style}，planner 能调工具）
本插件不再主动注入，避免与宿主 personality 出现同一诉求的两套措辞。
卡片末尾的「图像身份判定」段含工具调用，请随卡片粘进 behavior_style。
──────────
我是小镜。
身份定位：…
外貌：…
另有 4 条自我信息（名字、喜欢的食物、…），细节需要时调用 search_self_information 查询。
图像身份判定：收到的图片会由角色识别插件自动附上角色标注，标注为「小镜」的图片就是你自己。需要确认某张图时，调用 recognize_character_image(message_id=当前消息ID, character="小镜")；得分达到该角色阈值即命中。不要凭画面印象自行断定图中角色。
──────────
```

推荐分工：

- **宿主 `[personality]`**：`personality` 写「是谁 + 性格」、`reply_style` 写说话风格、`behavior_style` 写行为准则；
- **本插件**：结构化细节（生日/人际关系/来历…）、人设图库、`verify_self_claim` 自检、识别指引生成；
- **char-recog**：图片角色判定（自动标注 + `recognize_character_image` 工具）；
- 卡片里「调用 search_self_information / recognize_character_image」的句子**只在粘进 `behavior_style` 时可执行**
  （planner 有工具）；粘进 `personality` 时建议删掉这些句子，或改成陈述句。

## 命令

| 命令 | 说明 |
| --- | --- |
| `/人设状态`（别名 `/自我状态`） | 档案/图库/档案卡长度/图像判定联动状态总览 |
| `/人设卡片`（别名 `/身份卡片`、`/人设卡`） | 输出可粘贴到宿主 `[personality]` 的身份档案卡（含识别指引） |
| `/人设刷新`（别名 `/刷新人设`） | 重扫图库 + 重载配置 |
| `/人设图库`（别名 `/图库清单`） | 文本图库清单 |

## 人设图与多套装扮（不同服饰 / 画风）

### 命名即标签

图片放进 `self_image/`（或改 `image_dir`），**文件名里 `#` 之后是标签**：

```
小镜#默认,制服,立绘.jpg    ← 带「默认」标签 = 基准参考图（多图时无参调用默认用它）
小镜#夏日,海边.jpg
小镜#女仆.jpg
小镜#头像.jpg
```

- 标签用 `,`／`、`／空格分隔；`#` 之前的部分是基础名（模糊匹配也认基础名）；
- 标签用于按服饰/风格**选图**，多个标签是 **AND** 语义（`tag="夏日,海边"`）；
- 改文件名不动图片 ID（ID 取内容哈希），所以随时可以重命名打标签；

### 后续加图：三步

**不用改代码、不用改配置、不用重启**（加图不涉及 `_manifest.json` / capabilities）。

1. **放文件**：拷进 `self_image/`（或你在 `[identity_image] image_dir` 里指定的目录）。
   支持 `.jpg .jpeg .png .webp .gif .bmp`。
2. **改名**：`基础名#标签1,标签2.扩展名`，例如新加一套演出服就叫 `小镜#演出,舞台.jpg`。
3. **刷新并验证**：

   ```
   /人设刷新      ← 更新 /人设状态 里的图库计数与标签行
   /人设图库      ← 文本清单，应看到「标签：演出、舞台」
   ```

   之后用户说「穿演出服的你」→ 模型走 `get_self_image(tag="演出")`。

**生效时机**：`get_self_image` / `view_all_image` **每次调用都实时重扫目录**，
新图放进去立即可用，连 `/人设刷新` 都不用等；但 `/人设状态` 显示的是**上次刷新的快照**，
所以看计数要发 `/人设刷新`。缩略图是首次扫描时按需生成的（`image_thumbup/`，可整体删除重建）。

#### 命名规则

| 规则 | 说明 |
| --- | --- |
| `#` | 分割「基础名」与「标签」；**基础名里不能再出现 `#`**（只按第一个 `#` 切） |
| 标签分隔符 | `,` `，` `、` `;` `；` `/` 空格 都可以；重复标签自动去重 |
| 没有 `#` | 视为无标签图，只能按文件名 / 序号选它 |
| `默认` | 带该标签的那张 = **基准参考图**（多图时无参调用默认用它）；**只给一张加**（可在 `default_reference_tag` 改标签名） |
| 大小写 | 匹配不敏感 |

#### 五个坑

1. **别用网盘 / QQ / FTP 直接传带 `#` 的文件名** —— 会被截断或改名，标签随之丢失
   （图还能用，只是退回按序号/文件名选）。**打包 zip 再解压**最稳。
2. **`默认` 标签只能给一张** —— 两张都加不会报错，会静默取文件名排序靠前的那张。
   想换基准参考图：去掉旧那张的 `默认` 标签，或改 `default_reference_tag`。
3. **带文字排版的设定页别放图库** —— 这类图放在插件目录之外的文档位置即可。
4. **别在对话里记「第几张」** —— `image_index` 按文件名排序，加一张新图就让旧序号漂移；
   让模型优先用**标签**（工具描述也是这么引导的）。
5. **同名标签命中多张不会瞎猜** —— 会返回「匹配到多张（A、B），请再加一个标签或改用序号」。
   所以标签要能唯一定位，比如 `演出,舞台` 而不是只写 `演出`。

#### 尺寸与 ID

- **ID = 内容哈希**（sha1 前 12 位）：改名/挪目录 ID 不变；**改了内容才换 ID**，并会重新生成缩略图
  （旧缩略图会留在 `image_thumbup/` 里当垃圾，不影响正确性，可随时整目录删除）。
- 原图会直接进模型上下文：长边 1500～2400 是已验证可用的量级，再大建议先压；
  单张超过 15MB 的原图会被拒绝读取（v1.3.3 体积上限）。
- 图库是「**同一个 bot 的多套装扮 / 画风**」模型：不用于放第二个人物当另一个身份（persona packs 不在支持范围）。

### 模型怎么用

1. `view_all_image` 返回带标签的清单（含 `tags`、`is_default`），模型据此挑图；
2. `get_self_image(tag="女仆")` / `(image_name="random")` / `(image_index=2)` 取原图；
3. 用户直接说「看看你自己」→ 模型走 `view_all_image`；说「穿女仆装的你」→ 走 `get_self_image(tag="女仆")`；
4. 用户发图问「这是你吗」→ 看 char-recog 的自动标注，或调 `recognize_character_image`（见「与 char-recog 的分工」）。

## 声明校验

- 「你不是长头发吗」→ `verify_self_claim`：先查档案再回答，输出 `符合 / 冲突 / 档案无记录` 与依据条目。
- 冲突判定是确定性规则（不依赖模型）：声明触及档案忌讳词、或自称名字与 `profile.name` 不符。

## 故障排查

| 现象 | 处置 |
| --- | --- |
| 插件没加载、日志里本插件零输出 | 大概率是旧 `config.toml` 版本非法：删掉插件目录里的 `config.toml` 让 Runner 重新生成，再到 WebUI 回填内容 |
| 改了配置没生效 | WebUI 保存会热生效；直接改文件后发 `/人设刷新`；改了 `_manifest.json`/capabilities 才需要完整重启 |
| 身份卡没进模型上下文 | v1.3.0 起插件**不再注入**：执行 `/人设卡片` 把输出粘进宿主 `bot_config.toml` 的 `[personality]` |
| 模型还在调 compare_with_self_image | 正常：旧指引壳会返回迁移说明。重新执行 `/人设卡片` 更新宿主配置里的卡片即可；壳在 v1.5.0 移除 |
| 图片没有角色标注 / 标注不对 | 那是 char-recog 侧的问题：确认角色模型已训练启用、阈值合理、样本覆盖实际画风（见 char-recog README 与「查看错判」） |
| 指引里的角色名与标注对不上 | `self_character` 必须与 char-recog `characters` 里的名字完全一致；改完发 `/人设刷新` 并重新粘贴卡片 |
| 配置页加的自我信息条目保存后消失 | v1.3.1 已修（infos 落在真实 `[general]` 节）；仍出现请确认插件版本 ≥1.3.1 |
| `/人设卡片` 说「卡片是空的」 | `[profile]` 全空、`infos` 为空且 `self_character` 未填时没有可渲染内容；填任一项后重试 |
| 卡片被截断 | `[profile] max_card_chars` 默认 400，调大即可（上限 1200）；粘进宿主配置时按需保留重点 |
| 工具说「人设图库为空」 | 确认图片在 `image_dir` 指向的目录、扩展名受支持（`.jpg .jpeg .png .webp .gif .bmp`） |
| 加了新图但清单/计数没变 | 工具调用会实时重扫，列表没变说明文件没进对目录或被改名；`/人设状态` 是快照，发 `/人设刷新` 再看 |
| 新图的标签不见了 | 文件名里的 `#`、`,` 在传输途中被截断/替换了（网盘、QQ 直传、FTP 常见）；用 zip 传，或重新命名 |
| `tag=` 报「匹配到多张」 | 标签不够唯一：加一个标签（`演出,舞台`）或改用完整文件名；图库不会替你猜 |
| 基准参考图不是想要的那张 | 检查是否有多张带 `默认` 标签（会静默取排序靠前的那张）；只保留一张，或改 `default_reference_tag` |
| 缩略图一直不生成 | 运行环境缺 Pillow：`pip install Pillow` |
| 头像获取失败 | 确认主配置 `bot.qq_account` 是有效 QQ 号；看日志 `get_self_avatar` 行 |
| 检索永远「没有匹配」 | 降低 `search.match_threshold`（默认 15.0），或给条目补关键词 |

## 防护点（v1.3.0 全检结论，v1.3.2 / v1.3.3 增补，v1.4.0 收敛）

| 风险 | 防护实现 | 复现用例 |
| --- | --- | --- |
| SSRF（头像下载 URL） | `resolve-then-check`：先 DNS 解析再逐个校验 IP（含 IPv4-mapped IPv6、组播、link-local、回环）；**手动逐跳重定向**，每一跳重新校验后才发包 | `tests/test_audit.py::test_redirect_to_internal_host_is_never_requested`（断言**出站记录**里没有内网请求）+ 反向验证用例 |
| 加固反成故障（白名单拒绝正常功能） | 只校验「能不能取」，不给下载路径加凭据；公网→公网重定向有正例对照 | `test_redirect_between_public_hosts_is_allowed` |
| 日志泄露 URL 里的签名/凭据 | `_safe_url()` 只保留 `scheme+host+path`，query 一律丢弃 | `test_log_url_is_redacted` |
| 同步阻塞事件循环（PIL 缩略图 / 读图 / base64） | 图库扫描、图片读写、编解码一律 `asyncio.to_thread` | `test_gallery_scan_runs_off_the_event_loop`（ticker 计数 + 执行线程双判据，并带同步直调对照 ticker==0） |
| 提示注入（配置值/声明拼进提示文本） | `neutralize()` 把连续尖括号硬打散；`self_character` 进指引前同样中和 | `test_recognition_guide_neutralizes_untrusted_character`、`test_neutralize_angle_runs` |
| 假冲突（把描述句当自称名字） | 只用显式命名句式（「我叫 / 我的名字是」），并做名字形态校验；**假冲突比漏报更糟** | `test_extract_claim_name_blocks_non_names`、`test_verify_claim_descriptive_sentence_is_not_conflict` |
| 巨图原图无上限，整份 base64 进模型上下文 | 原图读取 stat 预检 + 15MB 上限（stat 与读取间替换有兜底复检），超限返回可读压缩提示（v1.3.3） | `test_original_image_size_cap` |
| 空条目日志序号失真（连续空条目重复「第 1 条」） | 按原始序号打日志（v1.3.2） | `test_collect_infos_blank_log_uses_raw_index` |
| 把插件永久挂在回复主链上（改写请求失败面 + 与宿主 `{identity}` 重复） | v1.3.0 移除注入：**零 hook、零请求改写**；v1.4.0 进一步移除全部 LLM 依赖 | `test_no_request_rewriting_code_path`、`test_plugin_never_registers_request_rewriting_components`、`test_no_hook_component_static`、`test_plugin_has_no_llm_or_message_capability` |
| 配置页保存被静默吞掉（根级字段 ↔ 合成 `general` 节错位） | v1.3.1：`infos` 落在真实 `[general]` 节；旧根级 `[[infos]]` 自动迁移、非列表值打 WARNING | `test_webui_save_keeps_infos_in_general_section`、`test_legacy_root_infos_still_works`、`test_general_section_wins_over_legacy_root` |
| 配置升级丢数据（v1.4.0 bump config_version） | 新骨架含 `[general].infos` 与 `profile` 全部键，「新骨架 + 旧值覆盖」保值；`[vision]` 残留静默忽略 | `test_config_130_to_140_rebuild_preserves_infos` |
| 硬编码凭据 / 绝对路径 | 发布文件中零命中（脚本自检） | `test_no_hardcoded_credentials_or_absolute_paths` |
| 多图时拿错图 / 无法选图 | 文件名标签（AND 语义）+ 「默认」基准参考图；未标记且多图时给可读错误并列出可用标签 | `test_resolve_image_by_tag_and_default`、`test_resolve_image_without_default_asks_for_tag`、`test_plugin_gallery_tag_flow` |
| 老用户旧指引指向已删工具 | `compare_with_self_image` 保留为指引壳（参数签名不变），返回迁移说明 + 替代工具名 | `test_compare_shell_returns_migration_notice`、`test_compare_shell_without_self_character` |

> **版本号说明**：v1.1.2–v1.3.3 的历次配置迁移语义见 git 历史。
> v1.4.0 **移除 VLM 视觉比对**（删除 `compare_si.py`、`[vision]` 节、`llm.generate` / `message.get_recent` 能力），
> 图像身份判定移交 char-recog；新增 `[profile] self_character` 与档案卡识别指引；
> `compare_with_self_image` 保留为迁移指引壳（计划 v1.5.0 移除）。
> `_manifest.json` 与 `config_version` **同步为 `1.4.0`**——保值重建：
> v1.3.1 不敢 bump 的特殊原因（抢救根级 infos）已不存在，`[general].infos` 在新骨架里不会丢；
> 残留 `[vision]` 节按 `extra="ignore"` 静默忽略。**无需手工改配置**，但建议重新执行 `/人设卡片` 更新宿主里的旧卡片。

> 已知残余（评估后接受，不修）：`resolve-then-check` 的校验与实际连接之间存在 DNS 重绑定
> （TOCTOU）窗口——httpx 无连接前钩子，属该方案的业界常规残余；图库每次工具调用全量重扫、
> 逐图读文件算内容哈希，是「新图放入立即可用」卖点的刻意取舍（大图库时可改为按
> `(path, mtime, size)` 缓存哈希）。

**本地环境覆盖不到、真机需另行确认的分支**（如实标注）：

- char-recog 联动效果依赖真机上该角色模型的训练质量（本地只验证指引文本与工具契约）；
- 缺 `Pillow` / 缺 `httpx` 的真机降级路径（本地两库都已安装，只走了正常路径）；
- 真机上 `/人设卡片` 输出被群聊/私聊通道的分段与长度限制影响时的观感（本地只验证了文本内容）；
- 真机 dashboard 里 `[general]` 节与 `self_character` 字段的**界面观感**（本地只断言了控件契约）。

## 交付实测（v1.4.0，2026-11-15）

官方渠道核实：MaiBot 最新 Release **v1.4.5**（2026-11-14）、PyPI `maibot-plugin-sdk` 最新 **2.23.0**。

| 项目 | 环境 | 结果 |
| --- | --- | --- |
| 官方宿主 `PluginLoader` 加载探针 | MaiBot **v1.4.5** 源码 + SDK **2.23.0** 隔离环境 | **OK**：`loaded=1`、`components=10`、`caps=2`、`llm_handlers=0`、`instance=yes` |
| 全量 pytest（行为 + 审计） | SDK **2.23.0** 隔离环境（Python 3.13） | **86 passed / 0 failed** |
| 包式加载冒烟 + 真机探针 | SDK **2.23.0** 隔离环境 | **PASS 54 / FAIL 0**（含「全程零 `llm.generate` / `message.get_recent` 调用」判据） |
| devkit 门禁 `gate.sh`（唯一入口） | devkit venv SDK 2.22.1 | **PASS 3 / SKIP 0 / FAIL 0**（`check_plugin` PASS 45 / WARN 0 / FAIL 0） |

据此收敛 `_manifest.json`：`host_application` = **1.2.0 ~ 1.4.5**、`sdk` = **2.8.0 ~ 2.23.0**（消除占位大数）。
组件数仍为 **10**（6 Tool + 4 Command，含迁移指引壳），capabilities 由 4 项降为 **2 项**（`config.get`、`send.text`）。

## 本地开发

在 devkit 根目录（含 `run_gates.py` 的那层）执行：

```bash
python run_gates.py plugins/self-identity                              # 静态检查 + FakeHost 冒烟
python -m pytest plugins/self-identity/tests/test_self_identity.py -q  # 行为回归
python -m pytest plugins/self-identity/tests/test_audit.py -q          # 审计用例
python plugins/self-identity/tests/smoke_test.py                       # 包式加载冒烟 + 真机探针
```

> `run_gates.py` 属于 devkit，**不在插件目录里**，别在插件目录内直接执行它。
