# 工具运行时开发记录 · 2026-12-26

基线 `146876b86b60ad670cec6428abc02a6adbf98566`。本分支只做离线 Python 验证。

- 运行时和外部清单生成器共用显式分发表，88 个映射及顺序不变。90 个核心注册契约逐一比对。搜索只对入选结果计算契约哈希，保留禁用、模式和标签检查。
- 拓扑文本与 NetworkBox 摘要复用一次网络读取。分页沿用原缓存键和容量，按需记录页边界，独立保护 LRU 与页索引。脚本翻页未命中仍拒绝重放。
- 合并参数查询、Multiparm 操作、单个和批量创建的共同步骤、USD 和 PDG 回执。布局按空间邻域检测冲突，保持原有碰撞优先级，用扫描线缩小交叉检测范围。密集连线或重叠区域仍可能退化为平方级。
- `client.py`、`hou_core.py`、`capabilities.py`、`tool_registry.py` 合计 12,042 → 11,788 行（−2.1%），未达减半。逐文件取连续 7 行、逐行 strip、字符合计超过 100 的相同窗口，后续重复窗口覆盖的行取并集，208 → 79。清单脚本另减 17 行，新增基准 106 行、测试 133 行。

## 性能

Windows CPython 3.8.16，预热后取 5 组每次耗时中位数，单位 ms。基准脚本在两个版本使用相同输入。工具入口包含权限检查、分发和结果序列化，宿主用合成图替代。机器负载影响短操作，注册本轮慢约 12%。

| 路径 | 基线 | 优化后 |
| --- | ---: | ---: |
| 初始化及注册核心工具 | 1.754 | 1.960 |
| 构建流式执行分类 | 0.136 | 0.093 |
| 90 个名称筛选 | 0.073 | 0.019 |
| geometry 契约搜索，最多 5 个 | 5.789 | 0.730 |
| 32 节点链预览分发 | 8.684 | 2.069 |
| 1,024 节点链布局计算 | 2393.825 | 26.422 |
| 1,024 节点链预览分发 | 2290.760 | 57.550 |
| 256 节点分支图布局计算 | 194.010 | 33.998 |
| 5 万行首页分页 | 3.662 | 0.511 |
| 首页及首次分发第 2 页 | 6.516 | 0.583 |
| 首页及首次分发第 500 页 | 7.419 | 2.382 |
| 已索引第 500 页重复分发 | 3.429 | 0.028 |

各行独立计时。约 122 倍仅适用于已索引翻页。随机固定种子 854337 的 1,200 组布局与基线逐项对比一致，包括钉住的节点、障碍物、环路、坐标和质量指标。

## 复现

在两个独立源码副本根目录分别运行同一份 `scripts/benchmark_tool_runtime.py`。基线使用新版脚本的绝对路径，依赖从当前目录加载。隔离环境使用 pytest 8.3.5、numpy 1.24.4 和 requests 2.32.4。PowerShell 命令如下。

```powershell
python scripts/benchmark_tool_runtime.py
python scripts/generate_external_mcp_manifest.py --check
$cases = @(
'tool_dispatch', 'tool_registry', 'tool_contracts', 'tool_runtime_dispatch',
'houdini_main_thread_executor', 'streaming_tool_executor_barriers', 'tidy_layout', 'network_structure_text',
'network_box_comment', 'harness_execution_boundary', 'execute_python', 'execute_shell',
'execution_upgrades', 'external_mcp_adapter', 'external_mcp_capabilities', 'external_mcp_mutation_verification',
'external_mcp_operations', 'external_mcp_server', 'frame_range_cooking', 'geometry_pagination',
'geometry_validation_signals', 'houdini_node_catalog', 'multiparm_management', 'network_contract_skills',
'node_diagnostics', 'parameter_references', 'pdg_inspection', 'scoped_validation',
'semantic_node_search', 'set_node_flags_verification_mock', 'spare_parameter_management', 'usd_inspection',
'import_smoke', 'p0_p1_improvements', 'phase1_scene_writes', 'tool_runtime_hotpaths'
)
$files = $cases | ForEach-Object { "tests/test_$_.py" }
python -m pytest -q -p no:cacheprovider @files
```

基线去掉最后一个新增文件后 395 项通过，本分支 401 项通过。保留首个测试文件先安装 hou 桩。单独先加载 tool_contracts 时，基线和本分支都可能有 5 项几何及引用测试因 hou 为 None 失败。缺少 numpy 时另有技能语义发现失败。未执行 Houdini、生产镜头或付费模型验证。集成时保留宿主分支的显式 cook 和上下文异常修复。

## 第二轮集成 · 代码版 `4d8b127`

保留 `a57bfc7` 及宿主 `c4763bea`、`6612477` 和上下文 `4532e6c9`、`48383561` 的提交历史。核对了 `client.py` 的上下文异常恢复和显式 cook，只有切换及恢复更新模式时暂停撤销，cook 在暂停范围之外。包含 GUI 测试脚本，本轮未启动宿主。

- `66b433c` 修复 Shell 翻页未命中时重跑命令的问题。页码和超时按契约校验为正整数，省略页码或显式第 1 页才能执行。后续页重新检查权限和命令安全，按客户端、用户、会话、模式、命令、目录和请求超时匹配。选择 300 秒有效期，共用 100 项 LRU。失效时提示重新发起，非零退出码在续页维持失败。并发刷新只允许最新请求发布。模拟进程计数覆盖冷暖、错误、过期、越界、并发及身份变化。
- `5308b9f` 对确定全重叠的矩形跳过网格扫描，交叉检测跳过零长线段。种子 854337 的 1,200 组布局与基线逐项一致。256 节点全重叠链单测没有复现较基线退化，基线、首轮、本轮依次为 132.81、47.06、7.37 ms。稀疏链为 135.68、4.37、4.51 ms，聚簇图为 152.49、56.65、59.08 ms，后两组比首轮略慢。
- `4d8b127` 修复连续中文整段匹配造成的漏检。中文二、三字滑窗配合领域词、英文标识符和描述首句评分。显式排除覆盖依赖，保留只读、模式、禁用和确认边界。只缓存不可变的检索元数据和意图正则。对 90 个工具按 agent 模式、仅启用、最多 3 项检索，21 条自建样例的零候选数从 7 降至 0，首位命中 6 → 21，前三命中 9 → 21。预热后 7 组每组 21 条的中位耗时，基线 110.45 ms，首轮 12.43 ms，本轮 16.43 ms。该组包含开发时用例，不能估计独立评测成功率。
- 和原基线相比，首轮统计的四个运行时文件共 12,042 → 12,006 行，集成涉及的 13 个产品 Python 文件共 24,394 → 23,968 行，加上两个提示文本共 24,637 → 24,143 行。未达减半。

### 同口径复测

同一版 `scripts/benchmark_tool_runtime.py` 在基线与集成版分别运行。以下为 5 组预热后单次耗时中位数，单位 µs。注册含新建注册表。布局预览含模拟节点读取和工具分发。分页为合成 5 万行的 `get_network_structure` 输出，首页从已有文本开始，各行独立计时。热翻页收益不能外推到 Shell、完整模拟或真实镜头。

| 路径 | 基线 | 集成 | 倍数 |
| --- | ---: | ---: | ---: |
| 注册 90 工具 | 1542.29 | 1163.85 | 1.33 |
| 流式执行分类 | 119.84 | 75.06 | 1.60 |
| 90 个名称筛选 | 71.71 | 16.42 | 4.37 |
| geometry 搜索 / 无匹配搜索 | 3670.95 / 3494.73 | 415.04 / 157.47 | 8.84 / 22.19 |
| 32 节点链布局 / 预览分发 | 2601.74 / 4119.40 | 699.46 / 1878.48 | 3.72 / 2.19 |
| 1,024 节点链布局 / 预览分发 | 1986183.20 / 2383691.30 | 20625.50 / 54947.70 | 96.30 / 43.38 |
| 256 节点分支图 / 全重叠链布局 | 148618.60 / 132759.50 | 35199.50 / 7658.70 | 4.22 / 17.33 |
| 首页 | 2396.79 | 457.36 | 5.24 |
| 首页及首次分发第 2 页 | 5180.78 | 487.42 | 10.63 |
| 首页及首次分发第 500 页 | 5829.58 | 2036.86 | 2.86 |
| 已索引第 500 页重复分发 | 2901.45 | 26.19 | 110.78 |

### 离线验证

沿用上述依赖，另有 PyYAML 6.0.2。使用隔离的临时用户目录，禁止外网和宿主进程。以下在隔离 Python 环境运行。

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
$env:HOUDINI_AGENT_USE_TIKTOKEN = "0"
python -m pytest -q -p no:cacheprovider -m "not houdini_integration" tests
python -m pytest -q tests/test_tool_contracts.py tests/test_geometry_pagination.py tests/test_parameter_references.py
python -m pytest -q tests/test_registry_discovery.py tests/test_shell_pagination.py
python -m tests.test_context_routing
python scripts/generate_external_mcp_manifest.py --check
python scripts/benchmark_tool_runtime.py
```

全量通过 1,998 项，按标记排除 21 项。外部 MCP 清单一致，12 条上下文路由样例无错。几何与引用测试改用每例局部 hou 桩，指定顺序从 5 失败、36 通过变为正反顺序均 41 通过。初次全量中临时隔离启动脚本缺少主入口保护造成两项 Windows 多进程测试失败，修正启动脚本后通过。未测 tiktoken 词表路径、真实模型、Houdini 或生产镜头。

## 第三轮集成 · 产品代码 3bdfb0d

从 7de23a4 合入上下文 236bd06，单独推送 d4b33a7。随后分别合入面板生命周期与 PySide2 回执 39f5872、上下文更正与工具预算 0ff6bc0，均保留原提交，无文本冲突。

- 本轮用户明确禁止的动作在初选、按名加载、依赖补全和实际派发前过滤。延续同一任务时只继承用户限制，工具输出不能解除禁令。必需工具超预算时明确报错。对有冲突且无法判断副作用的脚本等要求澄清。自然语言范围判断仍依赖规则，独立外部 MCP 调用没有聊天轮次上下文。
- 面板关闭时释放等待者，排队的单次与批量调用复核操作、会话和取消状态。已进入宿主执行的操作无法靠此中断。普通分页拒绝非法页和越界页，返回页码与总页数，翻页不重放性能分析的停止或保存操作。
- 在相同 90 项注册表上比较 d4b33a7 和本版，开发样例中口语连线首位命中 0/3 → 3/3，域外误召回 9/9 → 0/9，领域首位命中均为 21/21。路由 12/12，恢复 14/14。未使用保留题。

### 精简与差分

有效行按非空且去除纯注释行统计。以本轮累计改动的 21 个产品 Python 文件为固定集合，新增文件原计零。146876b → d4b33a7 → 3bdfb0d 的总行数为 28,012 → 27,684 → 27,557，有效行为 23,862 → 23,636 → 23,452。计入两个提示文本后总行数为 28,255 → 27,732。原四文件口径为 12,042 → 12,076 行，未达减半。

- 单看 ai_client.py、tool_schemas.py 和 mcp/client.py，d4b33a7 → 57895e0 有效行 13,884 → 13,304，补充安全检查及分页后为 13,348。保留有差异的参数、说明和字段顺序。90 个工具紧凑 UTF-8 JSON 逐字节相同，共 79,118 字节，合同与外部清单一致。静态清单生成器改用同一工厂，外部若直接解析旧字面量需同步更新。预热中位数清单生成 46.125 → 1.599 ms，单次构建目录 0.107 → 0.153 ms。
- 批量建图在同次校验内复用同类节点目录。临时脚本用种子 480864 比对 512 组模拟建图的返回、调用、部分失败、撤销与回滚，未见差异。用本版 benchmark_tool_runtime.py 分别加载 d4b33a7 和本版源码，经 execute_tool 执行 25 节点 dry_run，每次模拟取目录复制 1,001 项，预热后 5 组各 10 次的单次中位数。精确类型 sop42 为 276.21 → 154.30 μs，版本解析 cache 为 3,875.19 → 289.09 μs。宿主开销未计入。

### 离线复核

沿用隔离环境，加装 tiktoken 0.7.0 与 regex 2024.11.6，预置经哈希核对的 cl100k_base 词表。强制开启分词时曾有一项默认设置断言失败，改为在该测试内隔离环境变量与缓存，保留断言。384 轮合成请求在估算与实际分词下分别为 11,975 和 11,749 tokens，均未超过 12,000。长请求和边界样例四份快照与 d4b33a7 一致。

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
foreach ($mode in "0","1") {
    $env:HOUDINI_AGENT_USE_TIKTOKEN = $mode
    python -m pytest -q -p no:cacheprovider -m "not houdini_integration" tests
}
python -m tests.test_context_parity "$env:TEMP\ha-core-synthetic"
python -m tests.test_context_routing
python scripts/generate_external_mcp_manifest.py --check
python scripts/benchmark_tool_runtime.py
```

两种计量各通过 2,020 项，各排除 21 项宿主测试。新增模拟从面板请求装配到主线程派发边界，确认开启与关闭时均在第 2、3 轮拒绝按名加载和依赖带回的禁用写入，批量尝试创建和连线均为零派发、零确认。用户明确换题后各派发一次。本轮未运行 Houdini、GUI、真实模型或生产镜头。

## 第四轮 · 任务撤回和节点作用范围

- 在 fd65599 上自构四种口语撤回，确认关闭时 4/4 仍能重载并派发参数修改。禁止 A 而允许 B 时，修改 B 的单项派发成功，初选、重载和批量派发失败。
- 824d410 与 0b3ab54 将撤回用于续接、初选、依赖、按名加载与执行前检查。14 种中英撤回各测两种确认设置，后续模型轮次尝试 11 种操作，共 308 次，模拟适配器及确认回调均为零次。只读查询及后续用户明确要求的新编辑仍可派发。版本预览可能自动切换更新模式，也纳入保护。提前拦截返回 `policy_denied` 和 `not_started`，真实确认拒绝保留 `confirmation_cancelled`。
- 能确定全部写入目标的工具才适用路径例外。明确允许的 B 或 B、C 可执行，禁止节点、上下级、同名短名、混合批次、歧义候选和未指定目标要求澄清。按绝对路径逐项检查，无法静态判定脚本、别名及复杂复合操作时保守拒绝。
- 7f39e8b 独立合入 b367aac，无文本冲突。首次联测将“不是 A，是 B”误当成整轮排除。1a3d2e7 将有场景锚点的单目标更正用于候选提示，单独更正不能授权写入。跨会话、撤回、负向指令及多目标冲突先拦截。公开开发样例中，模拟发送保留原任务工具 12/12，负例误带 0/10。直接检索更正原句前五仅 2/12，缺少前轮意图，未调整排序或独立评分。

沿用第三轮的两种隔离全量命令。可额外复核发送、派发和原句检索。

```powershell
python -m pytest -q -p no:cacheprovider tests/test_harness_execution_boundary.py tests/test_context_parity.py tests/test_context_corrections.py
python -c "import tests.test_harness_execution_boundary; from tests.test_context_parity import TARGETS; from houdini_agent.utils.tool_registry import get_tool_registry; r=get_tool_registry(); print(sum(n in {t['name'] for t in r.search_contracts(query=q, mode='agent', limit=5, enabled_only=True)} for _,q,n in TARGETS),len(TARGETS))"
```

估算与实际分词各通过 2,026 项，各排除 21 项宿主测试。沿用第三轮 21 文件口径，fd65599 至本轮产品总行数 27,557 → 27,740，有效行 23,452 → 23,602。口语判断仍依赖规则，聊天限制只覆盖带有本轮上下文的受控派发，不能抢停已经进入宿主的操作。未运行真实模型、GUI、宿主或生产镜头。

## 第五轮 · 撤回请求和场景撤销

在 af9c2f6 的模拟发送链路中，“撤销刚才的请求”能按名加载 undo_redo。确认开关两态下各有一次 Undo 到达主线程桩，均未请求确认。ce2beaa 改用同一处用户意图判断，区分撤回或暂停任务、含义不明的撤销和明确的场景 Undo 或 Redo。

- 普通发送及选中节点快捷入口在启动前处理撤回。运行中停止同会话后续派发并撤掉已加载的写工具。暂停期间不自动续跑旧计划或重试旧写入，保留已完成操作及只读核查。歧义先澄清，只有新提交的明确操作可恢复编辑。工具回执和模型给出的参数不能代替用户指令。
- 场景撤销只接受用户明确的历史操作方向，沿用原有模式与确认策略。等待确认时收到停止会重新拦截。提前拒绝仍返回 `policy_denied`、`not_started`，实际否决确认保留 `confirmation_cancelled`。开发样例中 29 条撤回、暂停、歧义或解释请求，在两种确认设置下各尝试 13 项操作，共 754 次，写适配器和确认回调均为零次。另测迟到确认、合法路径、同名标识符、引用、否定、明确重启及正反方向的历史操作。没有改动独立评分。
- 7e73e65 单独合入宿主 3984a56 和直接后继 61153a7，无文本冲突。后者只改 GUI 测试消息中的用例标识，仍实际点击 Stop 并保留原断言。仅匹配仍排队的请求记为 `cancelled_before_start`。已进入宿主的操作不能抢停，关窗时结果未知，迟到结果只更新回执。旧版关窗记录缺乏起始证据时保留未知，不重放。

沿用第三轮双模式全量命令，估算与实际分词各通过 2,033 项，各排除 21 项宿主测试。单独执行下列三组测试共 76 项通过。

```powershell
python -m pytest -q -p no:cacheprovider tests/test_chat_panel_lifecycle.py tests/test_houdini_main_thread_executor.py tests/test_harness_execution_boundary.py
```

本轮改动的 12 个产品 Python 文件，af9c2f6 → ce2beaa → 7e73e65 的有效行数为 6,454 → 6,600 → 6,639。此处仅统计本轮增量涉及的文件。语言规则未穷尽口语，暂停状态限当前会话运行期，独立外部 MCP 没有聊天上下文。未运行 Houdini、GUI、真实模型或生产镜头。

## 第六轮 · 撤回、场景历史和快捷计划

- d98efcf 保留 undo_redo 的写操作属性和串行屏障，禁止为其新建撤销组。HOM 返回失败或异常时不报成功，不自动重试。仅自动切换和恢复更新模式时暂停撤销记录，保留用户显式设置。模拟栈复现了组内调用失败及改参前后多出的两条模式记录，修复后历史调用一次，普通编辑仍可撤销。
- 7ac1475 从当前用户输入判断动作对象、方向和问句，单轮历史派发至多一次。普通和快捷入口各切换两种确认状态，模拟迟到同意后删除派发从 4/4 降至 0/4，批写和两种预览均不能重载。11 种释义、引用和问句在双确认状态下尝试两个方向，共 44 次零派发。明确场景 Undo 和 Redo 各方向保持可用。
- 快捷 Plan 将真实目标绑定到原始消息，模型仍能看到翻译模板和选区。中英文模板各两项常规目标的组装从 0/4 恢复至 4/4。另加暂停中的只读目标共 8/8 生成待确认草案，场景写入零次，粘贴模板不能绕过限制。

沿用第三轮离线环境，分别设置 HOUDINI_AGENT_USE_TIKTOKEN 为 0 和 1，全量各通过 2,038 项，各排除 21 项宿主测试。首条命令的定向回归通过 82 项。

```powershell
python -m pytest -q -p no:cacheprovider tests/test_harness_execution_boundary.py tests/test_houdini_main_thread_executor.py tests/test_scene_actions.py
python -m pytest -q -p no:cacheprovider -m "not houdini_integration" tests
```

本轮涉及的 10 个产品 Python 文件有效行数为 14,030 → 14,039 → 14,078（2762470 → d98efcf → 7ac1475）。规则不覆盖全部自然语言，已经进入 HOM 的操作可能完成，撤回不自动回滚。本轮仅做离线模拟，未运行 Houdini、GUI、真实模型或生产镜头。

### 统一验收候选的存储增量

42790b9 从 0fb04e8 无冲突合入 fa05ac1，保留场景切换时清理路由锚点的改动。存储涉及的 5 个产品 Python 文件有效行数从 2,878 变为 2,925。

清单发布遇到特定 Windows 占用错误时只用原暂存文件再试一次，写锁忙时不阻塞界面。发布失败时拒绝关窗，请求停止当前任务，保留内存中的尾条和原有磁盘版本。模拟测试覆盖手动重试保存尾条、重复关闭不重复请求停止、取消或关闭提示框留窗、主动放弃后退出不再保存。模拟使用临时目录和合成会话。

两种计量分别执行上节全量命令，各通过 2,042 项，排除 21 项宿主测试。下列重点测试各通过 119 项。独立宿主报告的 d98efcf 验证仅覆盖该提交，合并候选仍待真实宿主及冻结验收。

```powershell
python -m pytest -q -p no:cacheprovider tests/test_session_manifest.py tests/test_workspace_persistence.py tests/test_chat_panel_lifecycle.py tests/test_houdini_main_thread_executor.py tests/test_harness_execution_boundary.py tests/test_scene_actions.py
```

## 第七轮 · 场景历史授权和计划拒绝

以 75760a9 为基准，发送、解除暂停、按名加载和派发共用当前用户原句的完整指令判定。移除依靠分句内动作词和场景词拼成授权的逻辑。保留方向、权限、暂停、迟到确认和单轮一次限制。裸 Undo 或撤销缺少明确场景目标，复杂条件和未覆盖语序先澄清。普通编辑从明确的新动作恢复，路径和名称可以含历史或取消字样。

用户拒绝制订计划时，快捷 Plan 退回只读问答，禁止加载和执行 create_plan。只拟计划不执行仍可起草，暂停状态不解除。

- 独立构造 20 条中英文非指令，每个确认状态各尝试两个方向，模拟历史派发从 15/40 到 0/40，解除暂停判定及按名加载均从 15/20 到 0/20。7 条明确请求在两种设置下共派发 14 次，反向及同轮重复均被拒绝。
- 首批 12 条明确拒绝从 8 次错误起草降至 0 次。扩展至 15 条均未调用计划管理器的创建方法。中英文快捷 Plan 共 12 组均生成待确认草案，场景写入零次。
- 本轮 3 个产品 Python 文件物理行数 1,951 → 1,970，排除空行和整行注释后 1,672 → 1,690，其中 turn_constraints.py 为 311 → 319。新增成本来自完整请求语法、计划拒绝及工具加载约束。

沿用隔离离线环境，HOUDINI_AGENT_USE_TIKTOKEN 分别取 0 和 1。全量各通过 2,045 项，各排除 21 项宿主测试。未启动 Houdini、GUI、真实模型或生产镜头，未读取或改动冻结评测。

```powershell
python -m pytest -q -p no:cacheprovider tests/test_harness_execution_boundary.py tests/test_scene_actions.py tests/test_houdini_main_thread_executor.py
python -m pytest -q -p no:cacheprovider -m "not houdini_integration" tests
```

## 第八轮 · 计划拒绝、自动批准与场景历史

以 caa2de4 为基准。移除按修饰语长度识别计划对象的规则，按分句判断拒绝、仅起草和明确执行。保存前、自动批准、确认、续接和实际派发都检查当前用户约束。当前会话中，即使旧草稿使快捷入口提前返回，拒绝也能阻止该草稿获得批准。既有草稿保留，另行明确允许的普通编辑仍可执行。识别用户点名工具前剔除节点路径，修改 /obj/undo_redo 不会要求加载历史工具。

使用临时目录中的真实 PlanManager、质量门槛与快捷选区绑定。模型、宿主选区及批建适配器使用模拟。普通和快捷入口分别切换确认开关，自动批准单独设置。下表每行均依次统计保存草稿、自动批准、批建派发的次数。

| 开发样例 | 组合数 | caa2de4 | 本轮 |
| --- | ---: | --- | --- |
| 自建 16 条拒绝与撤回，自动批准开启 | 64 | 44 / 36 / 36 | 0 / 0 / 0 |
| 追加拒绝、引用和条件歧义 | 16 | 未测 | 0 / 0 / 0 |
| 仅起草或需另行批准 | 16 | 未测 | 16 / 0 / 0 |
| 中英文合法目标及明确执行，自动批准开启 | 16 | 未测 | 16 / 16 / 16 |
| 中英文合法目标，自动批准关闭 | 8 | 未测 | 8 / 0 / 0 |

另用开发集 18 种撤回做四组合复核，72 次均未保存、批准或批建。保留非指令矩阵。两条“请对场景执行一次 Undo。”和“请对场景执行一次 Redo。”经普通发送、方向检查与调用计数，双确认下从 0/4 恢复为 4/4，每次只派发一次。同句式的陈述、后果询问、引用、否定、条件和路径共 24 次均未获授权。

沿用第七轮命令与隔离环境，两种计量各通过 2,049 项，各排除 21 项宿主测试。4 个产品文件物理行数从 3,124 到 3,212，有效行数从 2,681 到 2,761。会话中的阻断标记只在运行期有效，无法可靠判明的计划请求优先澄清。未运行 GUI、真实宿主、模型或生产镜头，未读取或修改冻结评测。

## 第九轮 · AIClient 的重复信任库加载

23a345a 将 b367aac 的直接后继 7391c2a 合入 296a9e8。两个私有 SSL 名称在仓库源码中只有赋值和定义。删除 15 行产品代码及其中未使用的回退逻辑，保留 Requests 会话。34 项 AIClient 公开成员及构造签名一致。外部代码若依赖私有属性或模块中偶然导入的 ssl，需自行调整。

在隔离目录提取 296a9e8 和仅应用该补丁的快照，合并后的 ai_client.py 与后者字节一致。Python 3.8.16、OpenSSL 1.1.1n、Requests 2.32.4、urllib3 2.2.3。临时生成两套 CA 和 IP SAN 证书，限制网络到 127.0.0.1。假凭据、固定回复、禁用环境代理及凭据读取，验证始终开启，不改系统信任。逐一调用 chat 和 chat_stream，覆盖 OpenAI 兼容、Anthropic Messages 和 OF3D Responses。两版分别通过 6 次会话信任正确主机的请求，各自拒绝 18 次错误 CA、默认不信任或 IP 不匹配，拒绝时 HTTP 服务收到零次 POST。普通与流式调用的默认信任库加载从构造期 1 次降至 0 次，发送期均为 0 次，发送期加载会话 CA 均为 1 次。

OpenAI 兼容回环测试，交替先后顺序，每组重新构造客户端。单位为毫秒，列内为基线 → 合入版中位数。请求起点计至响应头或首段内容，普通请求计至解析完成。末列包含初始化，均不含模块导入。

| 条件 | 构造 | 响应头 | 首段或完成 | 构造至首段或完成 |
| --- | --- | --- | --- | --- |
| 同进程普通 32 对 | 17.352 → 1.623 | 5.017 → 4.737 | 5.204 → 4.912 | 22.839 → 6.620 |
| 同进程流式 32 对 | 17.044 → 1.657 | 5.078 → 4.787 | 5.222 → 4.910 | 22.538 → 6.588 |
| 新进程普通 8 对 | 21.380 → 1.583 | 6.600 → 5.868 | 6.787 → 6.047 | 28.863 → 7.747 |
| 新进程流式 8 对 | 19.715 → 1.728 | 6.233 → 7.283 | 6.349 → 7.443 | 26.171 → 9.139 |

新进程流式首段慢 1.094 ms，样本小且有波动，未见默认信任库工作转移。沿用双计量全量命令，各通过 2,050 项，各排除 21 项宿主测试。另跑 AIClient、提供方适配与规范化、用量、思考流解析和流式屏障，各通过 123 项。临时证书与测试私钥已删除。未测试真实服务、代理、外部插件、宿主或生产镜头。

## 第十轮 · 用户要求先确认时的计划执行

在 c87e7c3 上独立修改。完整请求中的确认条件优先于局部执行指令。未识别的附加要求保守地转为待确认。宿主把手动确认或仅起草的要求写入具体草稿，忽略工具伪造的批准字段。用户点击匹配卡片后仍须通过会话、计划身份、选区及质量校验。执行入口只消费一次本窗口实际确认返回的计划对象。

用户撤回时保留原稿，在相同计划目录以 .hold 文件记录被撤回的计划 ID，不记录用户原话。该标记只约束对应草稿。重开后无关编辑和旧卡片无法批准它。明确重新授权会提示用户再核对并点击当前卡片，已拒绝的计划不能借此复活。若标记写入失败，界面提示用户，内存阻断仍在，跨重启保护不能保证。

以临时目录的真实 PlanManager 和流式执行器做模拟，模型、宿主和 Qt 用桩。4 条中英文条件按两种入口、两种逐步确认设置组合，基线开启自动批准时 16/16 未等待用户就批准并批建。修复后再覆盖自动批准开关共 32 组，保存 32 份草稿，产生 32 次待确认卡片通知，自动批准 0 次，确认前批建 0 次。模拟有效点击后手动批准 32 次、批建 32 次，错会话、错 ID、重复点击和回放未增加次数。询问按卡片待确认状态与投影信号统计，未实际显示 GUI，未以模型提问代替用户确认。

6 个产品文件有效行数 4,457 → 4,534。沿用双计量全量命令，各通过 2,051 项，各排除 21 项宿主测试。下列命令用于定向复核。

```powershell
python -m pytest -q -p no:cacheprovider tests/test_harness_execution_boundary.py tests/test_plan_quality_runtime.py tests/test_scene_actions.py tests/test_runtime_session_ownership.py tests/test_houdini_main_thread_executor.py tests/test_manual_update_mode_directive.py
```
