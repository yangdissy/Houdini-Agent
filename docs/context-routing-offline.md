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
