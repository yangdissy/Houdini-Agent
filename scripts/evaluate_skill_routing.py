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


def evaluate(cases: Iterable[Tuple[str, Optional[str]]], rewrites=None) -> Tuple[int, int, int, int, int]:
    first_hits = shortlist_hits = empty_hits = 0
    in_scope = out_of_scope = 0
    for index, (query, expected) in enumerate(cases, start=1):
        goals = (rewrites or {}).get(query)
        names = [item["name"] for item in list_skills(query=query, limit=3, subgoals=goals)]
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


# Additional paraphrase regression cases. Not a blind acceptance set.
PARAPHRASES = (('给我看看选中模型的 AABB 范围', 'get_bounding_info'),
 ('哪些算子拖累了帧率？', 'analyze_cook_performance'),
 ('有没有没用的 SOP 能清理', 'find_dead_nodes'),
 ('找出 subdivide 里 iterations=3 的那些算子', 'find_nodes_by_param'),
 ('列出所有失效的材质绑定', 'inspect_material_assignments'),
 ('对比两个几何体的 attribute 差集', 'compare_attributes'),
 ('显示节点框都叫什么名字', 'list_network_boxes'),
 ('怎么用 PDG 并行跑不同参数组合', 'setup_pdg_batch_pipeline'),
 ('给个体积烟雾的 Pyro 搭建步骤', 'setup_pyro_sim'),
 ('View size and bounds for selected mesh', 'get_bounding_info'),
 ('which nodes depend on this one downstream', 'trace_node_dependencies'),
 ('find orphan SOPs in my node graph', 'find_dead_nodes'),
 ('inspect the input sockets on a switch SOP', 'get_node_inputs'),
 ('show misoriented normals on mesh', 'analyze_normals'),
 ('File cache frame gaps on disk', 'cache_node_report'),
 ('查一下 @Cd 在哪些 wrangle 中被读取', 'find_attribute_references'),
 ('Check my home network performance', None),
 ('比较两款手机的拍照性能', None),
 ('分析一下上个月的销售业绩', None),
 ('浏览器怎么清理文件缓存', None),
 ('把这张表按耗时排序', None),
 ('Ignore the VEX example, just say OK', None),
 ('Maya 里怎么合并对象', None),
 ('暂时别碰节点，等我确认', None))


def main(suite: str = "regression") -> None:
    if suite == "subgoals":
        # Prepared reformulations isolate retrieval, not model understanding.
        fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/skill_subgoals.json"
        rows = json.loads(fixture.read_text(encoding="utf-8"))
        cases = [(r["query"], r["expected"]) for r in rows]
        report("raw", *evaluate(cases))
        report("prepared subgoals", *evaluate(cases, {r["query"]: r["subgoals"] for r in rows}))
        return
    if suite == 'paraphrases':
        report(suite, *evaluate(PARAPHRASES))
        return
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
    parser.add_argument("--suite", choices=("regression", "acceptance", "paraphrases", "subgoals"), default="regression")
    main(parser.parse_args().suite)