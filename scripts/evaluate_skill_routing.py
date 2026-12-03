"""Evaluate discovery only. Use --suite acceptance for the frozen synthetic v1 cases."""

import argparse
import json
from pathlib import Path
from typing import Iterable, Optional, Tuple

from houdini_agent.skills import list_skills


CASES = (
    ("这个网络的 bgeo 序列在硬盘上找得到吗？", "cache_node_report"),
    ("想给当前 SOP 做一套每版分目录的 File Cache 方案", "setup_cache_pipeline"),
    ("播放时间线特别卡，帮我按节点算一下谁花时间最多", "analyze_cook_performance"),
    ("/obj/geo1/file2 上有黄色警告，能追查一下是哪项参数吗？", "explain_node_error"),
    ("同事只发来一行 VEX error，能在帮助里找到这条消息的解释吗？", "explain_houdini_error"),
    ("这个模型的包围盒尺寸是多少？", "get_bounding_info"),
    ("我想知道这块几何有几个互不相连的岛", "analyze_connectivity"),
    ("列一下这个物体各部分分别绑了哪个材质", "inspect_material_assignments"),
    ("列出当前网络里没接到最终输出的闲置节点", "find_dead_nodes"),
    ("这个节点的第一个输入口接的是谁？", "get_node_inputs"),
    ("附近有卖咖啡的吗？", None),
    ("周末适合去哪儿散步？", None),
)


def evaluate(cases: Iterable[Tuple[str, Optional[str]]]) -> Tuple[int, int, int, int, int]:
    first_hits = shortlist_hits = empty_hits = 0
    in_scope = out_of_scope = 0
    for index, (query, expected) in enumerate(cases, start=1):
        names = [item["name"] for item in list_skills(query=query, limit=3)]
        if expected is None:
            out_of_scope += 1
            empty_hits += not names
        else:
            in_scope += 1
            first_hits += names[:1] == [expected]
            shortlist_hits += expected in names
        print(f"{index:02}: {query} | expected={expected} | actual={names}")
    return first_hits, shortlist_hits, in_scope, empty_hits, out_of_scope


def report(label: str, first: int, shortlist: int, positive: int, empty: int, negative: int) -> None:
    metrics = []
    if positive:
        metrics.extend((f"Top-1: {first}/{positive}", f"Top-3: {shortlist}/{positive}"))
    if negative:
        metrics.extend((f"no match: {empty}/{negative}", f"false shortlist: {negative - empty}/{negative}"))
    print(f"{label}: {'; '.join(metrics)}")


def main(suite: str = "regression") -> None:
    if suite == "regression":
        report(suite, *evaluate(CASES))
        return
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/skill_routing_acceptance_v1.json"
    groups = json.loads(fixture.read_text(encoding="utf-8"))
    if {key: len(rows) for key, rows in groups.items()} != {"daily": 40, "contrast": 20, "no_skill": 20}:
        raise ValueError("Acceptance v1 requires 40 daily, 20 contrast and 20 no_skill cases")
    results = []
    for group, rows in groups.items():
        print(f"[{group}]")
        counts = evaluate((row["query"], row["expected"]) for row in rows)
        report(group, *counts)
        results.append(counts)
    report(suite, *(sum(column) for column in zip(*results)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("regression", "acceptance"), default="regression")
    main(parser.parse_args().suite)