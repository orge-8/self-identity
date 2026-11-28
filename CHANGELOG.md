# 更新日志 · self-identity 自我设定库

本文件记录**每个版本改了什么**、**升级要注意什么**，以及**实测抓出的真实缺陷**。  
功能说明与配置参考见 [README.md](README.md)。

版本号与 `_manifest.json` 的 `version`、`plugin.py` 的 `SUPPORTED_CONFIG_VERSION` 三处保持一致  
（由 `test_changelog_matches_manifest_version` 门禁强制）。

> **关于〔用例已随该功能删除〕标注**：历史小节若引用已退役的用例，须在该行标注此标记，
> 否则 `test_changelog_referenced_test_names_exist` 门禁 FAILED（最新小节不享受豁免）。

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


### 已归档：v1.4.0 ~ v1.11.0（2026-11-15 ~ 2026-11-17）

> 本区间 11 个版本的更新记录已按维护者要求移除，完整内容见 `git log` 与仓库历史提交。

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
