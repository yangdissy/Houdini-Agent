---
{"name":"inspect_material_assignments","category":"materials","description":"查看物体的材质绑定：列出各节点通过参数引用了哪个材质，以及缺失或未引用的材质路径。Read-only inspection of material nodes and assignment parameters.","risk_level":"low","parameters":{"root_path":{"type":"string","description":"Root network to scan, usually /, /obj, or /stage. Defaults to /.","required":false,"default":"/"},"max_nodes":{"type":"integer","description":"Maximum scanned nodes to avoid huge scene dumps. Defaults to 2000.","required":false,"default":2000}},"entrypoint":"scripts/main.py:run"}
---
# Inspect Material Assignments

按节点和参数报告绝对材质路径。空结果只表示扫描范围内没有找到此类引用；逐面材质属性和 USD 继承绑定需要单独检查。
