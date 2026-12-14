---
{"name":"analyze_normals","category":"geometry","description":"检查 SOP 几何的点法线（point N）是否含 NaN/Inf、零向量或未归一化值；有点 N 时，还会按共享点的面法线夹角提示疑似翻面。缺少点 N 不等于缺少顶点法线，夹角异常也不能单独证明面已翻转。","risk_level":"low","parameters":{"node_path":{"type":"string","description":"节点路径，如 /obj/geo1/box1","required":true},"tolerance":{"type":"number","description":"归一化容差（默认 0.001，长度偏离 1.0 超过此值视为未归一化）","required":false},"flip_angle_threshold":{"type":"number","description":"翻转检测角度阈值（度，默认 120，相邻面法线夹角超过此值视为翻转）","required":false},"max_sample":{"type":"integer","description":"最大采样数（默认 200000，超过时随机采样）","required":false}},"entrypoint":"scripts/main.py:run"}
---
# Analyze Normals

按照参数合同执行此 Skill；保持返回结构与既有行为不变。
