---
{"name":"explain_node_error","category":"scene","description":"节点报红或出现黄色警告：按节点路径追查现场原因，检查可疑参数和缺失文件。Diagnose errors and warnings on one scene node. Read-only.","risk_level":"low","parameters":{"node_path":{"type":"string","description":"要诊断的节点路径，例如 /obj/geo1/file1。","required":true},"cook":{"type":"boolean","description":"Force a read-only cook first so upstream errors surface. Default true. Set false on heavy nodes to only read already-present errors.","required":false,"default":true}},"entrypoint":"scripts/main.py:run"}
---
# Explain Node Error

传入现场节点的路径。默认会 cook；重型节点先用 `cook=false` 读取已有错误。仅有报错原文时，改用 `explain_houdini_error`。整网检查用 `validate_network_contract`。
