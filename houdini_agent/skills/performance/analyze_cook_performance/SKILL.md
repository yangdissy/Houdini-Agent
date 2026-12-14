---
{"name":"analyze_cook_performance","category":"performance","description":"播放时间线卡顿时，检查哪些节点拖慢了运算：按指定网络直接子节点最近一次 cook 耗时排名，列出点数突增和错误或警告的位置。默认不强制重新 cook；不递归统计子网，也不测量整段动画耗时。","risk_level":"low","parameters":{"network_path":{"type":"string","description":"网络路径，如 /obj/geo1","required":true},"top_n":{"type":"integer","description":"返回最慢的前 N 个节点（默认 10）","required":false},"force_cook":{"type":"boolean","description":"分析前是否强制重新 cook 以获取最新数据（默认 false）","required":false}},"entrypoint":"scripts/main.py:run"}
---
# Analyze Cook Performance

按照参数合同执行此 Skill；保持返回结构与既有行为不变。
