---
{"name":"find_dead_nodes","category":"graph","description":"清理节点网络前，列出指定网络下一层没有下游接线、且未设显示或渲染标志的节点，区分孤立节点和分支末端。仅提供复核候选，不检查路径或表达式引用，不能据此判定可删除。","risk_level":"low","parameters":{"network_path":{"type":"string","description":"网络路径，如 /obj/geo1","required":true}},"entrypoint":"scripts/main.py:run"}
---
# Find Dead Nodes

按照参数合同执行此 Skill；保持返回结构与既有行为不变。
