# 上下文与工具预选的离线回归

基线为 `146876b86b60ad670cec6428abc02a6adbf98566`。在 Windows、Python 3.8.16 的隔离环境安装 pytest 8.3.5、numpy 1.24.4、requests、PyYAML。两版均在仓库根目录使用本分支的同一份 `tests/test_context_routing.py` 运行基准。只在新版跑新增回归断言。

```powershell
$env:HOUDINI_AGENT_USE_TIKTOKEN='0'
$env:PYTHONUTF8='1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
python -m tests.test_context_routing
python -m pytest -q -rs -p no:cacheprovider `
    tests/test_agent_tool_selection.py tests/test_agent_request_assembly.py tests/test_token_optimizer.py tests/test_provider_adapters.py `
    tests/test_provider_normalization.py tests/test_prompt_manager.py tests/test_memory_write_gate.py tests/test_runtime_session_ownership.py `
    tests/test_harness_execution_boundary.py tests/test_ai_client_thinking.py tests/test_tool_contracts.py tests/test_execution_upgrades.py `
    tests/test_explicit_memory.py tests/test_plan_execution_prompt.py tests/test_context_routing.py tests/test_model_catalog.py `
    tests/test_model_catalog_ui.py tests/test_model_features.py tests/test_reasoning_effort.py tests/test_geometry_validation_signals.py `
    tests/test_visual_acceptance.py tests/test_memory_activation.py tests/test_memory_recall_eval.py tests/test_semantic_memory.py `
    tests/test_search_memory_tool_result.py tests/test_tool_result_store.py tests/test_manual_update_mode_directive.py tests/test_scoped_validation.py `
    tests/test_plan_quality_runtime.py tests/test_import_smoke.py
```

| 合成用例 | 基线 | 优化后 |
| --- | ---: | ---: |
| 12 组多轮请求，所需工具齐全且指定无关工具未出现 | 1/12 | 12/12 |
| 12 组初始工具定义合计估算 Token | 78,750 | 65,468 |
| 12 组预选、权限过滤、快照与估算合计 ms | 63.594 | 42.289–44.236 |
| 7 类故障 × 2 种推理提示，摘要保留恢复动作且没有直接重试指令 | 0/14 | 14/14 |
| 14 项恢复检查合计 ms | 3.296 | 0.916–1.059 |
| 384 轮中文长历史，预算 12,000，组装请求 ms | 7,690.007 | 7.990–12.427 |
| 中文非思考模式首轮 / 续轮系统提示估算 Token，不含 Labs 目录 | 10,727 / 5,292 | 8,680 / 5,049 |
| Anthropic 适配器合并 4,000 条连续用户消息 ms | 32.218 | 4.435–5.017 |

每项计时预热一次取五次中位数，适配器取九次中位数。基线记录一次，新版列出三次运行范围。长历史两版都删除 351 轮并保留 11,975 估算 Token。这个压力用例包含大量连续中文且需删去大多数轮次，收益受语种、裁剪比例、机器负载和计数器影响。

离线估算沿用 TokenOptimizer。每段文本按中日韩指定字符区间数除以 1.5、代码符号数、其余字符数除以 3.8 相加取整，非空最少 1。每条消息加 4，每张图加 765，每个工具调用计名称、参数并加 8，每个定义计描述、参数 JSON 并加 30。工具选择与故障检查针对已知问题设计，仅衡量本地候选集与提示内容。未测试模型实际选择、计费、宿主或生产镜头。

## 第二轮差分

在各版本的隔离源码副本使用第二轮的 `tests/test_context_routing.py` 与 `tests/test_context_parity.py`。为同一环境安装 tiktoken 0.7.0，并预先在 `TIKTOKEN_CACHE_DIR` 准备通过该库校验的 cl100k_base。将下面的 `revision` 换为每版独立的临时文件前缀。该命令依次切换回退估算和真实分词，若分词器不可用会中止。每组先预热工具预选，再计三次完整请求构造取中位数，序列化与重新计数排除在计时外。

```powershell
python -m tests.test_context_parity "$env:TEMP/revision"
python -m pytest -q -m "not houdini_integration"
```

| 同机串行复测 | 146876b | 4532e6c | 第二轮 |
| --- | ---: | ---: | ---: |
| 384 轮回退估算 ms | 12637.699 | 9.751 | 9.438 |
| 384 轮 cl100k_base ms | 13700.433 | 78.138 | 86.393 |
| 新增 16 条多轮变体满足正反条件 | 5 | 14 | 14 |
| 首轮六个 Python 文件物理行 | 10329 | 10403 | 10008 |
| 加上 context_manager_mixin 与 memory_mixin | 11402 | 11476 | 11008 |

比较同一模式下 `.long.0.json` 或 `.long.1.json` 的完整内容，三版的每条消息、顺序、角色、工具定义与预算结果均一致。回退保留 68 条消息，估算 11975 Token。真实分词保留 32 条，计 11749 Token。真实分词仅替换文本计数，结构开销仍按项目规则估算。第二轮真实分词耗时比首轮高约 11%，三次样本不足以判断稳定变化。

逐项比较 `.0.json` 和 `.1.json`。每种模式针对 4 种图像与推理组合、4 个历史长度、预算临界值及上下 1 Token 各测 48 例。检查工具调用与逆序返回的配对、系统角色、临时记忆、旧图片及隐藏字段。两轮优化版 96 例完全一致。相对原基线，每种模式有 8 例为计入压缩通知而多移除一个完整旧轮，保留了记忆与检索。回退超限均为 0 例，真实分词超限从 20 例降至 12 例，剩余均已触及两轮保护下限，应拒绝发送。

新增变体独立于首轮 12 题，未用来调整规则。第二轮 16 条排除项都通过，仍漏选“照刚才说的办”和“给两个节点连根线”的预期工具。首轮六文件为 agent_request_assembly、prompt_manager、send_orchestrator_mixin、ai_client、provider_adapters、token_optimizer。为保持兼容，保留 OF3D 独立计量、分协议结束条件、原有摘要接口、模板缺失时的提示与工具契约。未达到源码减半。

第二轮全套离线回归 1944 项通过，排除 20 项宿主集成。另在启用真实分词器后运行两份上下文测试文件，15 项通过。在工作树复跑差分命令得到 13.936 / 80.952 ms，输出与隔离副本相同。未调用模型或加载生产场景。

## 第三轮续接与预算边界

以 `4838356` 为对照。使用同一份第三轮测试语料，在两个隔离源码目录中运行上面的差分命令。第三轮新增的回归断言只在新版本执行。以下均为本地工具预选和权限过滤结果，未查看独立评测保留题。

| 合成检查 | 4838356 | 第三轮 |
| --- | ---: | ---: |
| 原始多轮 / 恢复 | 12/12、14/14 | 12/12、14/14 |
| 原始 12 题工具定义回退估算 Token | 65468 | 65468 |
| 第二轮变体 | 14/16 | 16/16 |
| 带修饰的续接 | 1/6 | 6/6 |
| 口语连线 | 0/3 | 3/3 |
| 否定、切题、无有效前文及风险拒识 | 10/18 | 18/18 |

用 `test_context_parity` 的 `FOLLOW_UPS`、`WIRING`、`BLOCKED` 复现。续接要求出现参数界面工具，连线要求出现 `connect_nodes`。拒识要求与空历史相比候选集不变，且不出现连线、删除和保存。当前句本身触发的其他工具仍可能出现。运行时只在主线程为续接记录会话、场景标识和进程内文本散列，同路径重载或清空也会失效。缺失有效指代时，Agent 的预选与发现限制为 Ask 范围。口语连线只补足初始意图分类，通用契约检索未改动。模拟请求检查了连线必填路径与先核实端口的提示，未产生调用。规则可能保守拒识，模型能否正确追问仍需独立验证。

两种计量分别比较 48 个边界请求，各 28 个完全相同。其余各 20 个使用短系统通知，必要时按检索、记忆顺序降级，各 8 个保住了第三轮，另各 12 个仍保留两轮。回退超限保持 0，真实分词从 12 降至 0。检查了完整角色、逆序工具结果、计量与通用重算路径。旧摘要被压缩通知替换时也不再按旧摘要长度多删历史。若必需内容仍超预算，继续拒发。384 轮请求两种模式的完整快照都与第二轮相同，最终三次中位数为 10.428 / 80.162 ms。

复测 cl100k_base 时按首轮、二轮、本轮循环轮换起始版本，每轮每版用独立进程预热后计 9 次。最终扩展修饰语之前，三批中位数依次为 76.851 / 89.225 / 166.452 ms、114.648 / 78.569 / 83.548 ms、81.920 / 82.017 / 112.168 ms。各版有明显波动，未据此重写分词器。

```powershell
$env:HOUDINI_AGENT_USE_TIKTOKEN='1'
python -c "from tests.test_context_routing import long_request; from houdini_agent.utils.token_optimizer import _get_encoding; import statistics,timeit; assert _get_encoding('').name=='cl100k_base'; f=lambda:long_request(complete=True); f(); print(1000*statistics.median(timeit.repeat(f,number=1,repeat=9)))"
python -m pytest -q tests/test_context_parity.py tests/test_context_routing.py tests/test_agent_tool_selection.py tests/test_agent_request_assembly.py tests/test_harness_execution_boundary.py tests/test_session_manifest.py tests/test_runtime_session_ownership.py
```

回退全套 1948 项通过，排除 20 项宿主集成。启用真实分词的上述 122 项通过。未启动 Houdini、模型或生产镜头。

## 第四轮局部更正、否定和工具预算

基准为专用临时目录内的 `7de23a4` 源码，覆盖 `236bd06` 的 main_window、send_orchestrator_mixin、token_optimizer 和上下文测试。对照副本仅再覆盖本轮两份核心文件和测试，未读取冻结题。两边使用同一份 `test_context_corrections.py` 的 `misses` 统计所需工具齐全、指定无关工具未出现的请求。合成题只衡量候选集。

| 合成组 | 集成基准 | 本轮 |
| --- | ---: | ---: |
| 续接和本轮修正 | 2/10 | 10/10 |
| 明确否定及范围 | 0/14 | 14/14 |
| 第二组混合变体 | 0/12 | 12/12 |
| 追加变体 | 2/12 | 12/12 |

整句匹配遗漏了局部更正，布局修饰词也可能触发参数写入。现在仅在有效前文上续接局部修正，保留其他明确要求。否定分句剔除后，共享工具组仍可能带回相关写工具，因此预选再按范围过滤。当前句及历史原文、执行策略、工具注册和检索保持不变。自然语言规则可能误判复杂并列或隐含指代，预选层无法保证实际执行安全。

原 12/12、16/16 和 14/14 保持，12 题回退工具估算由 65468 降至 65124。两种模式下共 96 个边界请求及两份 384 轮请求的序列化快照完全相同。三次中位耗时回退 10.053 → 9.391 ms，真实分词 72.384 → 71.090 ms，未据此判断性能提升。

合成工具定义校准至 10781 Token。cl100k_base 下固定全量组装加系统指令共 10795，超过 10000 时 `within_budget=False`，保持原有拒发。另测可选工具预选，预算同为 10000，旧版仅余发现工具 31 Token，新版保留指定的连线工具、依赖和发现工具共 155 Token。生产路径固定本轮点名且通过预选的工具，可由调用者显式指定 `required_tools`。必需工具超限或依赖不可用会报错。未点名的能力仍可能需要按需发现。上述数字来自合成定义，不代表真实工具的固定开销。

```powershell
$env:HOUDINI_AGENT_USE_TIKTOKEN='0'
python -m pytest -q -p no:cacheprovider -m "not houdini_integration"
# 集成副本中分别设置 0 和 1 运行
python -m pytest -q -p no:cacheprovider tests/test_context_corrections.py tests/test_context_parity.py tests/test_context_routing.py tests/test_agent_tool_selection.py tests/test_agent_request_assembly.py tests/test_harness_execution_boundary.py tests/test_runtime_session_ownership.py tests/test_tool_contracts.py
```

分支全套 1951 项通过，排除 20 项宿主集成。集成副本上述两种模式各 144 项通过。未启动真实模型、宿主或生产镜头，独立保留题分数仍待验证。

## 第五轮更正节点目标

使用新合成的 `tests/test_context_parity.py` 中 `TARGETS` 和 `UNRELATED`。每条历史由前轮用户要求、助手回复“可以”和当前更正构成。比较同一会话、同一场景、Agent 模式的候选工具，按每题第三列指定工具判定。未使用独立验收保留题。

| 预选检查 | 146876b | d4b33a7 叠加 0ff6bc0 | 3bdfb0d | 3bdfb0d 加本轮路由 |
| --- | ---: | ---: | ---: | ---: |
| 目标更正保留原任务工具 | 12/12 | 1/12 | 1/12 | 12/12 |
| 负例误带原任务工具 | 10/10 | 0/10 | 0/10 | 0/10 |

原基线无条件拼入前轮，后续版本没有把单独的目标更正识别为续接。最新集成版 12 条均未取得有效前轮提示，仅一条靠当前路径中的 stage 触发所需工具。修复后只在既有场景和历史校验通过时从前轮用户要求提取意图，显式旧路径必须匹配，多目标需明确连线上下游。路径和更正词仅从预选用的副本移除，原始消息与执行限制保留。无法识别的相对路径、复杂交错指代仍可能需要澄清。

直接用当前原句调用 `search_contracts(query, mode="agent", limit=5, enabled_only=True)`，最新集成前后都只命中 2/12。另用预选提示做诊断查询可命中 11/12，生产重载仍使用原始查询。未改变契约排序、重载、执行或 GUI。

在 3bdfb0d 临时源码副本上，以 0ff6bc0 为共同基线三方合入本轮 send_orchestrator_mixin，再使用本轮测试文件复跑。仅模拟发送，模型入口被替换为桩。使用第四轮相同命令，分支离线 1951 项通过，排除 20 项宿主集成，临时集成副本两种计量各 148 项通过。未启动模型、宿主或生产镜头。
