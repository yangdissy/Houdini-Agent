---
{"name":"inspect_operation_receipt","description":"已有操作回执 ID，想确认上次操作成功还是失败时，读取此指引，再用只读回执工具查询状态、工具名、时间和错误详情。此 Skill 不直接查询，也不重试或重放操作。","category":"docs","risk_level":"low","parameters":{}}
---
# Inspect Operation Receipt

Use the read-only operation receipt lookup tool with the known receipt ID. Report the recorded status, tool name, timestamps, and error details. Do not retry or replay the recorded operation unless the user explicitly requests it.