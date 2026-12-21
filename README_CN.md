# Houdini Agent

**[English](README.md)** | **[中文](README_CN.md)**

Houdini Agent 是运行在 SideFX Houdini 进程内的 AI 助手。它直接操作场景图：读节点、建网络、改参数、跑 VEX、查文档，而不是生成一堆代码让你自己粘贴。

## 项目定位

本仓库基于上游 v1.5.x 的 Houdini 内嵌版本，保留自然语言操作场景、节点读写、VEX、文档检索及 Ask/Agent/Plan 等基础能力。上游原始功能、使用场景和通用说明请查看 [原项目](https://github.com/Kazama-Suichiku/Houdini-Agent)。本文重点记录本 fork 的安装差异、生产增强和近期改动。

## OF3D 用量观察

只统计本插件通过 OF3D 发起的模型调用。观察期不会限额或阻止操作。公司网关账单用于最终核对，未收到的用量在报表中标为未知。

- 管理员从项目根目录运行一次 `python scripts/of3d_usage_report.py --start`。开启后 14 天停止接收新请求，重复启动不会覆盖旧数据。已打开的 Houdini 需要重新加载插件。其他提供商和连接探测不统计。
- 运行 `python scripts/of3d_usage_report.py --days 7 --out D:/Reports/OF3D-week1` 导出前 7 天，改为 `--days 14` 并换一个输出目录即可导出全期。运行时尚未到期则只汇总当前数据。请将报表保存在有访问限制的本地目录。
- `cache/of3d_observe` 下的文件不进入 Git，按写入进程拆分。每次调用记录北京时间对应时间戳、项目账号的加盐代号、随机请求与任务编号、模型、模式、重试、状态及用量。不记录聊天、附件、节点、密钥或错误正文。代号可关联同一账号，能读取盐值的人可比对已知账号。请限制共享目录的读取权限。
- 将 `pilot.json` 的 `enabled` 设为 false 可暂停采集，配置缓存最长 60 秒。观察截止后日志保留用于复核，按团队制度归档或清理。共享目录不可用、进程异常关闭和旧版客户端会造成缺失。客户端数据仅用于配额评估。

## 连续调整与中断恢复

Agent 用 \`set_node_parameter\` 改动参数后，在输入框上方的待确认操作中选择参数。需要保留版本时，先不要点「全部保留」。

- **再强一点 / 再弱一点** 沿首次变化方向走四分之一步。例如从 2 降到 1，再强一点会预览 0.75。点击「应用」才会写入。仅支持可写的普通浮点参数和浮点向量，范围为原变化幅度的 25% 至 200%。这表示数值变化，实际视觉强弱请看视口。
- **对比修改前** 列出原值、各版数值与当前值。需要画面对照时，先记录视口 A，调整并应用后再打开对比记录 B。截图只在本地显示，切换参数或会话即清除。没有事先记录的画面无法追溯。
- **恢复上一版** 每次回退一步。原卡片的撤销仍直接恢复到本次修改前。手动修改、动画、引用或节点替换导致校验失败时，请先核对现场。版本只保留在当前打开会话的未决操作卡中，不随聊天记录存盘。
- **任务中断** 后会显示工具成功和未确认次数。点「只读检查」会向当前模型发送检查请求，结合会话记录分析剩余工作，不自动重放操作。Ask 任务可点「重新回答」。不会发送输入框中尚未提交的草稿或附件。

## 快速开始

### 环境要求

- SideFX Houdini 19.5 或更高（主力测试：20.0 / 20.5）
- Windows、macOS 或 Linux
- 至少一个 AI Provider 的 API Key（或使用本地 Ollama）

无需 `pip install`——所有运行时依赖已打包在 `lib/` 目录。

### 安装与启动

1. 把仓库放到稳定路径，例如 `C:\tools\Houdini-Agent` 或团队共享盘固定位置。
2. 在 Houdini 中打开 Python Shell（Windows → Python Shell），运行：

```python
import sys, os, importlib.util

# 修改为你的实际路径
launcher_file = r"C:\tools\Houdini-Agent\houdini_agent_launcher.py"

spec = importlib.util.spec_from_file_location("houdini_agent_launcher", launcher_file)
mod = importlib.util.module_from_spec(spec)
sys.modules["houdini_agent_launcher"] = mod
spec.loader.exec_module(mod)
mod.show_tool()
```

3. 首次启动会出现登录对话框，输入用户名即可（用于多用户隔离配置）。
4. 验证：面板正常打开，左下角显示版本号，输入"你好"能收到回复。

**Shelf 按钮**：把上面代码保存为 Shelf Tool 方便一键启动。创建后不要移动仓库目录——启动代码引用绝对路径。现成的 Shelf 代码见 [QUICK_SHELF_CODE.py](QUICK_SHELF_CODE.py)。

### 配置 API Key

推荐在启动 Houdini 前设置用户环境变量（PowerShell）：

```powershell
[Environment]::SetEnvironmentVariable('DEEPSEEK_API_KEY', 'sk-xxx', 'User')
[Environment]::SetEnvironmentVariable('GLM_API_KEY', 'xxx.xxx', 'User')
```

也可在面板右上角菜单 → 设置 → API Key 中临时输入（仅当前会话有效，除非已登录用户名）。支持的所有环境变量见下方 Provider 表格。

## 选中节点后快速操作

面板可见且空闲时，节点栏约每 0.65 秒读取选区的路径、类型和身份。选中 Wrangle、Pyro、POP、缓存节点或多个节点，操作按钮会随之改变。不选节点时使用当前网络。存在多个不同的可见网络且目标不明确时，请直接选中节点。

- **本地检查** 展开连接数、已有错误和警告，部分节点还会显示代码或参数原文。未选节点时列出直接子节点。不会主动 cook、写场景或发送给模型，已有报错可能来自上次计算。
- **只读分析** 点击中间按钮（如“解释 VEX”）直接向当前模型发送带目标路径的问题，沿用当前会话历史。使用 Ask 权限，不附带输入区的草稿与图片。
- **修改预览** 编辑目标并点“生成方案”。Plan 会先检查现状，再给出拟修改项。核对后点击确认才进入原有 Agent 执行流程。预览是计划，无法代替实际参数回读或画面验收。

选中超过 12 个节点时，仅展开前 12 个供本地检查，请缩小选区后再使用模型操作。确认快捷方案时应保持原选区。目标被换掉或重新启动 Houdini 后请拒绝旧方案并重新生成。未完成的方案不会被新的快捷方案覆盖。

## 三种模式

| 模式 | 它能做什么 | 什么时候用 |
|------|-----------|-----------|
| **Ask** | 读场景、查文档、分析错误、给建议 | 只想问问题，不想让它改场景。例如："这个 foreach 为什么报错？" |
| **Agent** | 直接操作：建节点、改参数、跑代码、保存文件 | 明确知道要什么，让它动手。例如："把选中的节点都转成 polygon 并加个 subdivide" |
| **Plan** | 先出方案让你确认，再分步执行 | 复杂任务需要审查。例如："搭建一个带碰撞的 pyro 模拟流程" |

切换方式：面板底部输入框左侧的模式按钮。

**Ask 模式是只读的**——它会拒绝任何修改操作。这是安全特性，不是 bug。

## 本 Fork 的主要功能

节点操作、场景检查、VEX/Python、内置 Skills、基础 Plan 模式、Provider 能力及视觉输入等上游通用能力不在此重复展开，详情见 [原项目说明](https://github.com/Kazama-Suichiku/Houdini-Agent)。以下是本 fork 重点维护的增强功能。

### 长期记忆
三层存储（语义/事件/流程），带奖励驱动学习和反思，按用户隔离并跨 Houdini 重启保留。

- 使用 `/remember <内容>` 显式保存偏好、规则或方法；模型也可在你明确要求“记住”时调用 `remember_memory`
- 写入前展示待保存内容并要求人工确认；Ask 模式、普通问答和“你还记得吗”不会触发写入
- `/memory` 查看记忆状态，`/memories` 打开长期记忆管理器，可筛选、编辑或删除记录
- 执行过工具的回答支持“有用 / 有问题”反馈，用于强化或削弱对应任务经验
- 个人记忆数据库位于 `cache/users/<用户名>/memory/agent_memory.db`；发现历史残留库时会安全恢复或提示处理冲突

### Team Memory
成员可主动发布符合共享资格的 semantic/procedural 经验，由管理员重建团队知识库。导入过程校验文档版本、成员身份、资源上限、向量元数据和共享资格；损坏或全部无效的导出不会覆盖现有团队记忆，成员撤回全部导出后重建则会正确清空旧数据。

### 上下文压缩
在右上角菜单 → 上下文压缩中选择 `Aggressive`、`Balanced` 或 `Conservative`。所选策略同时控制手动压缩和自动裁剪：激进策略释放更多上下文，保守策略保留更多近期对话；工具调用与返回结果会按完整轮次保护，不会被拆散。

### 插件、规则与界面
支持社区插件、Markdown 持久规则及面板内规则编辑器；提供多会话、流式输出、Plan/确认卡片、节点路径跳转、Token 统计、斜杠命令补全和中英双语界面。

### 自动视觉验收
在 Agent 或 Plan 执行模式中，整理节点或调整镜头后不必再说“截图检查”。任务收尾时，助手会把相关 Houdini 面板的截图发给本轮所选的视觉模型，结合原始要求说明实际效果。例如，节点坐标正确但连线仍有交叉，会分别报告这两个结论。截图不能替代连接、参数和几何结果的技术验证。

团队默认开启；个人可在 **右上角 ··· → 工具 → 自动视觉验收** 中关闭，也可以在单次请求里说“这次不要截图”。只修改缓存文件路径不会触发视口截图。模型不支持视觉、目标镜头不在对应视口、或无法取得所需图片时，助手会说明哪些结果未完成视觉验收，不会自行切换镜头补拍。

### 可靠的会话与 Plan 恢复
会话文件采用事务式提交：先写各会话，最后发布 manifest，失败时回滚旧工作区。空工作区标记可防止已清空对话重新出现；用户切换后旧窗口不能覆盖新用户数据；Plan 按会话恢复，未验证的 `running` 步骤不会被自动标记完成。

## 项目结构与运行流程

```text
Houdini-Agent/
├── QUICK_SHELF_CODE.py          # Houdini Shelf 按钮入口
├── houdini_agent_launcher.py    # 检查宿主环境，调用包内入口
├── houdini_agent/
│   ├── main.py                  # 处理登录和白名单检查，打开主窗口
│   ├── ui/ai_tab.py             # 对话面板：接收输入、连接工具回调、显示回复
│   ├── core/
│   │   ├── main_window.py       # 创建主窗口并挂载对话面板
│   │   ├── send_orchestrator_mixin.py  # 发起后台请求，组装历史与上下文
│   │   ├── agent_execution.py   # 选择直接回复或工具调用循环
│   │   ├── tool_execution_mixin.py     # 调度工具，切换到 Houdini 主线程
│   │   └── workspace_persistence.py    # 保存会话文件与索引
│   ├── utils/
│   │   ├── ai_client.py         # 对接模型服务，处理流式回复与工具调用
│   │   └── mcp/                 # client.py 分发内部工具；server.py 提供外部接口
│   ├── prompts/                 # 模型提示词
│   └── skills/                  # 按需加载的技能与工作流
├── shared/                      # 公共模块，如用户存储路径解析
├── config/                      # 项目配置与工具安全策略
├── plugins/                     # 插件示例与开发指南
├── Doc/                         # 供助手检索的 Houdini 参考资料与节点目录
├── docs/adr/                    # 供开发者查阅的架构决策记录
└── tests/                       # 回归测试
```

一次面板对话经过三个环节：

1. **启动面板**：Shelf 按钮调用启动器的 `show_tool()`，启动器进入 `houdini_agent.main`。登录检查通过后，`MainWindow` 创建对话面板 `AITab`。
2. **请求模型**：发送消息时，面板先记录本轮的模型、模式和场景上下文，再由后台线程组装对话历史。未启用工具的 Ask 请求直接流式返回；需要工具时，`AIClient` 进入模型与工具之间的调用循环。
3. **执行并反馈**：工具调用受注册表与安全策略约束，由进程内的 `HoudiniMCP` 分发。需要访问 Houdini 场景的操作切回主线程，结果交还模型，回复通过 Qt 信号显示在面板中。面板使用内部工具时不需要启动外部 MCP 服务。

## Fork 差异说明

本项目 fork 自 [Kazama-Suichiku/Houdini-Agent](https://github.com/Kazama-Suichiku/Houdini-Agent)，基于其 v1.5.x 嵌入 Houdini 分支。未采用上游 v2.0 的独立桌面应用方向。

本 fork 保留“直接嵌入 Houdini、操作当前场景”的产品方向，并针对多人共享环境、长时间运行和生产安全持续深化。主要差异如下：

### 多用户与数据隔离

- 登录用户名决定配置、会话、Plan、规则和个人记忆的存储边界，并支持管理员维护用户白名单。
- 用户切换后，旧面板实例会失去工作区写权限，避免 stale writer 覆盖新用户数据。
- 个人记忆权威库固定在 `cache/users/<用户名>/memory/agent_memory.db`；历史错误路径中的 SQLite 数据可在启动时安全恢复，冲突时由用户选择保留哪一份。

### 工具治理与执行安全

- Tool Registry 是工具 schema、handler、owner、启用状态、运行模式和风险元数据的唯一权威；插件和 MCP 工具不能绕过 Registry 直接执行。
- Harness 在执行前统一完成参数规范化、风险判定和 `allow` / `deny` / `ask` / `retry` 决策；batch 中每一项都独立经过同一治理链。
- 修改场景、文件或长期记忆等操作支持人工确认；确认超时、回调异常、策略歧义和授权失败均 fail closed。
- 主线程执行、Cook Guard、撤销语义、结果清洗和 append-only 审计由统一执行边界协调。
- 工具风险、模式白名单、确认条件和输入安全规则集中在 `config/security_policy.json`。配置损坏时全部工具拒绝执行；修改后需重启 Houdini 或重新加载模块，不在运行中热更新。
- 工具审计不可写时，仅明确声明为低风险只读的工具可降级并返回告警；写操作在执行前被拒绝。已经执行、但结果日志写入失败的操作保留真实结果并禁止自动重放，本轮后续写操作也会被阻止。
- `HOUDINI_AGENT_HARNESS_V2=false` 不再关闭统一治理与审计。

### 会话与 Plan 可靠性

- 会话工作区采用 staging、逐文件发布、manifest-last commit 和失败回滚，避免退出或共享盘写入失败留下部分更新状态。
- clear marker 防止已删除会话被旧孤儿文件恢复；Agent 结果始终写回发起请求的 session。
- Plan 的确认、拒绝、步骤状态和恢复投影均由持久化状态驱动；没有完成证据的 `running` 步骤不会自动变成 `done`。
- Plan quality gate 只允许当前 Registry 中已启用且符合 mode/runtime 的工具。

### 上下文与模型请求

- 普通发送、手动压缩和 HTTP 413 恢复共用 round-safe 裁剪，不会拆散 assistant tool call 与对应 tool result。
- `Aggressive`、`Balanced`、`Conservative` 同时控制自动裁剪目标和近期轮次保护比例，而不只是界面选项。
- 工具 schema 计入最终 token budget；当前轮图片受保护，旧轮图片可按预算剥离。
- 工具定义按单次运行加载，不再跨整个会话累积。缺少工具时，Agent 可调用 `search_tool_contracts(load=true)` 搜索并加载，下一轮才可使用；原生工具调用与 JSON 回退遵守相同的模式、Web、视觉和预算约束。
- 发送边界会捕获本轮用户消息快照，后台 Harness 不再从可变历史中误读上一轮意图。

### 个人记忆、反馈与 Team Memory

- 显式记忆提供 `/remember` 和 `remember_memory`；写入前检查用户本轮明确意图、敏感信息、重复内容和单请求调用次数，并强制人工确认。
- L0 手动核心记忆优先于自动经验；长期记忆管理器支持 semantic、episodic、procedural 记录的查看、筛选、编辑和删除。
- 执行过工具的回答提供“有用 / 有问题”反馈，直接调整对应 episodic memory 的 reward、importance 和标签。
- Team Memory 使用版本化导出文档和统一共享资格策略，校验成员身份、资源上限、向量 provenance 及条目结构。
- 全部导出无效时保留现有团队库；成员撤回所有导出时发布空库，避免旧共享经验永久残留。

### 插件、规则与文档检索

- 插件首次加载、重新启用和 reload 共用注册路径；失败时按 owner 回滚已注册的 hook、工具和按钮，防止半注册状态污染运行时。
- Rules 编辑器同时管理内置用户规则和文件规则，并显示实际来源路径。
- 离线 Houdini Help 通过统一 Help Source 读取；文档检索采用多因子评分、查询类型重排和结果多样性约束。
- 本地文档覆盖 Houdini 节点、VEX、HOM、Labs、Terrain、Copernicus、ML 和 MPM，并支持统一缓存失效。

### 宿主兼容与界面

- 保持嵌入式 Qt/PySide 面板和 Houdini 主线程执行模型，未切换到上游 v2.0 独立桌面架构。
- 针对 Houdini 宿主中的 Qt/GPU 生命周期、输入法、长 Cook、窗口销毁和热重载增加防护。
- 提供多会话、模式切换、Plan 卡片、工具状态、确认卡片、记忆管理、斜杠命令补全和中英双语 UI。

### 最近更新（2026-08）

- **08-17～18**：深化事务式会话保存、Plan 生命周期、Registry/Harness 单一执行链、Memory embedding provenance、上下文预算和插件回滚。
- **08-19～24**：加入显式核心记忆、长期记忆管理器、写入前确认、用户反馈奖惩、个人记忆数据库恢复和斜杠命令解析。
- **08-25**：强化 Team Memory 导出文档信任边界，使自动裁剪真正服从压缩策略，并修复记忆管理器布局、规则来源路径和发送边界用户消息快照。

最新更新：[2026-08-25 Team Memory、显式记忆与上下文压缩](changelog/CHANGELOG_2026-08-25.md)。详细历史见 [changelog/](changelog/)。

## 故障排查

**面板打不开，报错"模块找不到"**
- 检查 `sys.path` 是否包含仓库根目录
- 确认路径中没有中文或特殊字符
- 在 Python Shell 先测试 `import houdini_agent_launcher`

**提示"API Key 未配置"或 401 错误**
- 检查环境变量名拼写（区分大小写）
- 改环境变量后必须重启 Houdini
- 面板设置里临时输入 Key 测试，确认 Key 有效

**Ask 模式下提示"工具被拦截"**
- 这是设计如此：Ask 模式只读。切到 Agent 或 Plan 模式执行修改。

**发送图片后模型说"看不到"**
- 确认当前 Provider 支持视觉（OpenAI、多接/OpenRouter 的 Claude/Gemini）
- 检查模型是否选错（如选了 `deepseek-chat` 而非视觉模型）

**Plan 模式执行到一半停止**
- 有自动续接机制，等几秒看是否继续
- 若仍停止，切 Agent 模式说"从最后完成的步骤继续"

**批量创建节点后 Houdini 崩溃**
- 已知问题：Houdini 20.5 高频节点操作可能触发 Qt 崩溃。升级到最新版本，或分批执行。

**记忆/配置没有保存**
- 确认启动时登录了用户名
- 检查 `cache/users/<用户名>/` 目录是否存在且有写入权限
- 显式保存需使用 `/remember <内容>`，或明确要求 Agent“记住/长期保存”；写入前还需在确认卡片中批准
- 个人记忆数据库应位于 `cache/users/<用户名>/memory/agent_memory.db`

**Team Memory 重建失败**
- 检查成员导出文件是否为受支持的 schema，且文档中的用户名与扫描来源一致
- 如果发现了导出文件但全部无效，系统会保留现有团队记忆库，这是防止数据丢失的安全行为
- 重建结果对话框会显示拒绝文件、无效条目和不合共享资格条目数量

## 开发

运行测试：

```powershell
python -m pytest tests -q
```

使用 Houdini 自带 Python 或 `hython` 运行涉及 `hou` 模块的测试。

开发热重载（改代码后无需重启 Houdini）：

```powershell
$env:HOUDINI_AGENT_DEV_RELOAD = "1"
```

更新器框架保留在 [houdini_agent/utils/updater.py](houdini_agent/utils/updater.py)，但用户界面已禁用。

## 作者

KazamaSuichiku（上游）· fork 适配由 yangdi 完成

## 许可证

Houdini-Agent 自有代码采用 [GNU 通用公共许可证](LICENSE) 第 3 版，或由你选择的任何后续版本（`GPL-3.0-or-later`）。第三方组件保留各自的许可证。

**此前按 MIT 分发的版本：** 对于本 fork 截至提交 `fc5ee1793e68b7c8676d10e8280cdaeba9b09d55`（含）已按 MIT 分发的版本，维护者现就其本人的贡献追加 `GPL-3.0-or-later` 授权。接收者可任选其一使用这些贡献（`MIT OR GPL-3.0-or-later`），已持有的副本同样适用。原有 MIT 权利不变。追加授权不改变其他贡献者作品或第三方组件的许可；请保留其原有许可证和版权声明。