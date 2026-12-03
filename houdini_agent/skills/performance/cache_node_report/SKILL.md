---
{"name":"cache_node_report","category":"performance","description":"列出现有缓存节点的输出路径和帧范围，检查硬盘上是否有 bgeo.sc 等几何缓存序列。Report cache and export paths, frame ranges, disk existence and modification times without cooking or writing files.","risk_level":"low","parameters":{"root_path":{"type":"string","description":"扫描缓存与导出节点的根路径，如 /obj 或 /out。","required":false,"default":"/"},"recursive":{"type":"boolean","description":"是否扫描所有后代节点。","required":false,"default":true},"check_disk":{"type":"boolean","description":"是否检查输出路径对应的磁盘文件；关闭时只报告节点配置。","required":false,"default":true},"max_nodes":{"type":"integer","description":"最多检查的节点数量，超过后截断报告。","required":false,"default":3000}},"entrypoint":"scripts/main.py:run"}
---
# Cache Node Report

只查配置路径和帧范围时传 `check_disk=false`；要确认是否落盘时保留磁盘检查。匹配到文件只证明有输出，不证明整个帧范围完整。
