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
