# Synapse 对照：哪些值得借鉴

基线：[Synapse v5.104.2](https://github.com/JosephOIbrahim/Synapse/releases/tag/v5.104.2)。以下是源码与维护者验证记录的对照，不是本项目在 Houdini 中的实测。

| 优先级 | 可借鉴设计 | 在本项目里怎么试、怎么判定有效 |
| --- | --- | --- |
| 1 | [Solaris 建图器](https://github.com/JosephOIbrahim/Synapse/blob/v5.104.2/python/synapse/server/handlers_solaris_graph.py#L1349-L1385)在建图收尾时从目标输入读回上游路径和输出索引，不拿原请求充当已验证结果。 | 我们的 [connect_nodes](../houdini_agent/utils/mcp/client.py#L3522) 在 `setInput` 后按请求报成功；[verify_network](../houdini_agent/utils/mcp/client.py#L1345) 关注网络健康。先在一个 Blueprint 的现有验收点核对预期连线，不为读线额外 cook。测试让同一上游的输出从 1 换成 0；即使节点没有报错，验收也必须指出具体端口不符。 |
| 2 | [Scatter 配方](https://github.com/JosephOIbrahim/Synapse/blob/v5.104.2/docs/releases/v5.94.0.md)把读取场景与修改场景分开，执行时重新解析绑定。缺失或歧义返回 `UNKNOWN`，不创建节点。它只认特定的场景结构。 | [现有约定](workflow_guide_migration_matrix.md)已把指南、Blueprint 和工具授权分开。选一个需要唯一输入的 Blueprint：预览成功后改变选择或使输入有歧义，执行应说明缺什么、创建零节点，不用历史记忆猜路径。 |
| 3 | [Identify](https://github.com/JosephOIbrahim/Synapse/blob/v5.104.2/docs/releases/v5.86.0.md)直接使用所选节点事实和本地帮助，不调用模型。 | 利用[已有离线 Help 与只读模式](../README_CN.md)，先做面板内选中节点摘要：类型、非默认参数、已有错误。断开模型也能查看，不触发 cook、不写节点注释；先不用移植网络编辑器浮层。 |

不建议照搬默认 worker 的免询问策略。[Synapse 自己列出的边界](https://github.com/JosephOIbrahim/Synapse/blob/v5.104.2/README.md)包括单 TOP cook 仍可能渲染；我们应保留[现有 Harness 和逐项授权](../README_CN.md)。也不要把[回执 Revert](https://github.com/JosephOIbrahim/Synapse/blob/v5.104.2/python/synapse/panel/turn_revert.py)宣传为事务：用户后来编辑会阻止撤销，磁盘文件不在撤销范围内。[上游原生验证记录](https://github.com/JosephOIbrahim/Synapse/blob/v5.104.2/docs/releases/v5.97.2.md)基于 H22.0.400；本项目试点应在自己的主力版本验收。