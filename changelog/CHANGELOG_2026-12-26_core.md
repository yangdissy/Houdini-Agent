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
