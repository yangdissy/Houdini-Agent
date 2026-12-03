---
{"name":"setup_cache_pipeline","category":"workflow","description":"为 SOP 搭建分版本的缓存流程，设计 File Cache 读写节点链。Return a blueprint with versioned path, frame range and OUT node; does not modify the scene or write files.","risk_level":"normal","parameters":{"source_node_path":{"type":"string","description":"Existing SOP node to cache.","required":true},"cache_name":{"type":"string","description":"Cache basename without extension.","required":true},"version":{"type":"integer","description":"Positive cache version; default 1.","required":false,"default":1},"frame_start":{"type":"integer","description":"First cache frame.","required":false,"default":1},"frame_end":{"type":"integer","description":"Last cache frame.","required":false,"default":240}},"entrypoint":"scripts/main.py:run"}
---
# Setup Cache Pipeline

用源 SOP 路径和缓存名生成蓝图。返回的路径是计划写入的位置，不是已生成的文件；要检查现场已有的缓存，使用 `cache_node_report`。
