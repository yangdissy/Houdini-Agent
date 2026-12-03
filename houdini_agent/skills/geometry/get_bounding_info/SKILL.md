---
{"name":"get_bounding_info","category":"geometry","description":"测量模型的包围盒尺寸（bounding box）：几何体的长宽高、中心、最小和最大坐标。返回边界盒的对角线、体积、表面积、长宽比及最长和最短轴，用于对齐和缩放。","risk_level":"low","parameters":{"node_path":{"type":"string","description":"节点路径，如 /obj/geo1/box1","required":true}},"entrypoint":"scripts/main.py:run"}
---
# Get Bounding Info

按照参数合同执行此 Skill；保持返回结构与既有行为不变。
