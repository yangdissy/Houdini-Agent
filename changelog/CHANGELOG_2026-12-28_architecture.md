# 2026-12-28 工具契约与验证事务去重

以 `83094f5` 为起点，仅改工具定义、流式执行器回退名单和旧 MCP 验证入口。

- 86 份工具定义的 105 个必填字段在声明处用 `_Required` 标注，按参数顺序收集，避免同时维护两份名称。不同字段顺序或需要保留特殊键序的 4 份定义继续显式构造。扩展工具时，若参数名与构造函数关键字冲突，使用原有 `_tool` 或 `_function`。
- 两份内容相同的只读回退名单复用一个不可变集合，实例仍分别复制，实时注册配置保持独立。
- 旧 MCP 验证入口保留本地结果类、事务类和回调签名，继承通用事务实现。旧事务现在也是通用事务的子类。恢复失败、原错误和副作用顺序保持不变。

## 离线差分

在两个版本的隔离副本中运行同一份新增测试文件。旧版可从本提交单独复制该文件。使用相同的 Python 和安全策略，比较两个输出文件的字节。

```powershell
$env:PYTHONUTF8='1'
python -m tests.test_tool_architecture_parity > "$env:TEMP/tool-snapshot-$label.json"
python scripts/generate_external_mcp_manifest.py --check
foreach ($mode in '0','1') {
    $env:HOUDINI_AGENT_USE_TIKTOKEN=$mode
    python -m pytest -q -p no:cacheprovider -m 'not houdini_integration'
}
```

`$label` 分别设为 `before`、`after`，用 `Get-FileHash` 对照。快照含 90 个核心工具的有序契约、273 次参数校验、1,456 次授权判断、两份回退名单及 14 组事务调用轨迹。未涉及真实宿主或模型。
