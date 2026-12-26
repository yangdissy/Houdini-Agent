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
