---
{"name":"explain_houdini_error","category":"docs","description":"按报错原文查文档，没有场景也可用。Look up Houdini, VEX, USD, Karma or Python error text in shipped documentation. Read-only.","risk_level":"low","parameters":{"error_text":{"type":"string","description":"Error or warning text copied from Houdini.","required":true},"top_k":{"type":"integer","description":"Maximum documentation matches. Defaults to 8.","required":false,"default":8}},"entrypoint":"scripts/main.py:run"}
---
# Explain Houdini Error

传入未经改写的报错文本。用检索到的文档解释可能原因；文档匹配不证明现场根因。要核对具体节点的参数或文件路径时，改用 `explain_node_error`。
