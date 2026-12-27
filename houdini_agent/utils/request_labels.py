"""Standalone test annotations shared by intent and FX routing, never by permission checks."""
import re


# Require both boundaries so that "after test 2" and "smoke test emitter"
# remain part of the instruction. A case ID may also stand on its own.
TEST_LABEL = re.compile(
    r"(?:^|(?<=[,，;；。\n(（]))\s*(?:"
    r"(?:(?:用于|供)?(?:离线|本地|回归|冒烟|功能|单元|自动化)?(?:测试|调试)用?|用于演示|演示用|"
    r"(?:for\s+)?(?:(?:local|offline|smoke|regression|unit)\s+)?(?:tests?|testing|debugging|demo|case))"
    r"(?:\s*(?:(?:编号|#|no\.?)\s*)?[a-z]?\d+)?|(?:编号|#)\s*[a-z]?\d+|[a-z]\d+|v\s+\d+|第\s*\d+\s*[次轮版]"
    r")\s*(?:[:：]|(?=$|[,，;；。\n)）]))", re.I | re.ASCII)
