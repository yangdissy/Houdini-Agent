"""Offline cross-checks for tool search, indexed pages and layout pruning."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from random import Random
from unittest.mock import Mock, patch

from houdini_agent.utils.mcp import hou_core
from houdini_agent.utils.mcp.client import HoudiniMCP
from houdini_agent.utils.tool_registry import ToolRegistry


def test_batch_catalog_is_local_to_one_validation_and_category():
    sop, obj = Mock(), Mock()
    sop.name.return_value, obj.name.return_value = "Sop", "Object"
    sop.nodeTypes.return_value = dict.fromkeys(["cache::2.0", "cache::3.0"])
    obj.nodeTypes.return_value = {"cache": None}
    plan = dict(parent_path="/obj", dry_run=True, nodes=[
        {"type": hint} for hint in ("Sop/cache", "Sop/cache", "Object/cache", "Sop/cache")
    ])
    with patch("houdini_agent.utils.mcp.client.hou") as host:
        host.nodeTypeCategories.return_value = {"Sop": sop, "Object": obj}
        parent = host.node.return_value
        parent.childTypeCategory.return_value = obj
        client = HoudiniMCP()
        ok, text = client.create_network(plan)
        assert ok and "Sop/cache::2.0, Sop/cache::2.0, Object/cache, Sop/cache::2.0" in text
        assert sop.nodeTypes.call_count == 2 and obj.nodeTypes.call_count == 1
        sop.nodeTypes.return_value["cache"] = None
        assert "cache::" not in client.create_network(plan)[1]
        sop.nodeTypes.side_effect = [RuntimeError("unavailable"), {}, {}]
        ok, text = client.create_network(plan)
        assert not ok and "unavailable" in text and text.count("中不存在") == 2
        parent.createNode.assert_not_called()


def test_batch_rolls_back_in_reverse_creation_order():
    with patch("houdini_agent.utils.mcp.client.hou") as host, patch.object(hou_core, "layout_nodes"):
        parent = host.node.return_value
        category = parent.childTypeCategory.return_value
        category.name.return_value = "Sop"
        category.nodeTypes.return_value = {"null": None}
        first, second = Mock(), Mock()
        parent.createNode.side_effect = [first, second]
        second.setSelected.side_effect = RuntimeError("selection failed")
        destroyed = []
        first.destroy.side_effect = lambda: destroyed.append("z")
        second.destroy.side_effect = lambda: destroyed.append("a")
        plan = dict(parent_path="/obj/geo", nodes=[dict(type="null", id=n) for n in ("z", "a")])
        ok, message = HoudiniMCP().create_network(plan)
        assert not ok and "selection failed" in message
        assert destroyed == ["a", "z"]


def test_search_materializes_only_winners_and_sees_live_changes():
    registry = ToolRegistry()
    for name in ("z", "m", "b", "a"):
        registry.register(name, {"function": {"name": name, "description": "demo"}},
                          modes={"ask"}, tags={"readonly"})
    registry.set_enabled("a", False)
    with patch.object(registry, "_contract_hash", wraps=registry._contract_hash) as hashed:
        found = registry.search_contracts("demo", mode="ask", tags={"readonly"}, limit=2, enabled_only=True)
        assert [item["name"] for item in found] == ["b", "m"]
        assert hashed.call_count == 2
    registry.get_meta("b").schema["function"]["description"] = "different"
    assert registry.contract_version("b") != found[0]["contract_version"]
    assert [c["name"] for c in registry.search_contracts("demo", enabled_only=True)] == ["m", "z"]
    assert registry.get_tool_schemas(["a", "b", "m", "b"]) == [
        registry.get_meta(n).schema for n in ("m", "b")
    ]


def test_cached_pages_match_split_including_blank_lines_and_concurrent_jumps():
    client = HoudiniMCP()
    text = "甲\r\nβ\n\n😀\n" * 102
    lines = text.split("\n")
    with patch.object(HoudiniMCP, "_tool_page_cache", OrderedDict()):
        client._paginate_tool_result(text, "key", "", 1, 8)

        def check(page):
            answer = client._cached_page("key", f"read(page={page})", page)
            assert (answer["page"], answer["total_pages"]) == (page, 52)
            if page > 52:
                assert not answer["success"] and "result" not in answer
                return
            page_text = answer["result"]
            content = "\n".join(lines[(page - 1) * 8:page * 8])
            header = f"[第 {page}/52 页, 共 409 行]\n\n"
            assert page_text.startswith(header + content + "\n\n[")
            if page == 52:
                assert page_text.endswith("[第 52/52 页 - 最后一页]")
            else:
                assert f"read(page={page + 1})" in page_text

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(check, [20, 5, 51, 55, *range(2, 53)]))
        assert client._paginate_tool_result("updated", "key", "") == "updated"
        assert client._cached_page("key", "", 50)["error_code"] == "page_out_of_range"


def test_network_text_reads_once_and_keeps_box_order():
    client = HoudiniMCP()
    data = {
        "network_path": "/obj", "node_count": 2, "network_type": "obj",
        "nodes": [{"path": "a", "type": "Sop/box"}, {"path": "b", "type": "Sop/null"}],
        "connections": [], "boxed_node_paths": ["a", "b"],
        "network_boxes": [
            {"name": "one", "nodes": ["b", "a"], "comment": "", "node_count": 2},
            {"name": "two", "nodes": ["b"], "comment": "", "node_count": 1},
        ],
    }
    with patch.object(client, "get_network_structure", return_value=(True, data)) as fetch, \
            patch.object(HoudiniMCP, "_tool_page_cache", OrderedDict()):
        result = client._tool_get_network_structure({"network_path": "/obj"})
        fetch.assert_called_once_with("/obj")
        assert "[box×1, null×1]" in result["result"]
        assert "[null×1]" in result["result"]
        assert result["page"] == result["total_pages"] == 1
        beyond = client._tool_get_network_structure({"network_path": "/obj", "page": 2})
        assert beyond["error_code"] == "page_out_of_range"
        assert fetch.call_count == 1


def test_invalid_page_is_rejected_before_any_work_and_cold_misses_do_not_clamp():
    client = HoudiniMCP()
    with patch.object(HoudiniMCP, "_tool_page_cache", OrderedDict()), \
            patch.object(client, "list_children", return_value=(True, "line")) as read:
        for page in (False, True, None, [], 0, -1, "2", 1.5):
            for call in (client._tool_get_network_structure, client._tool_list_children,
                         client._tool_perf_stop_and_report, client._tool_get_houdini_node_doc):
                assert call({"page": page, "node_type": "box"})["error_code"] == "invalid_page"
        read.assert_not_called()
        assert client._tool_list_children({"page": 3})["error_code"] == "page_out_of_range"
        assert read.call_count == 1
        assert not client._tool_list_children({"page": 2, "show_flags": False})["success"]
        assert read.call_count == 2


def test_document_and_profile_continuations_report_exact_page_without_replay():
    client = HoudiniMCP()
    with patch("houdini_agent.utils.mcp.client.hou") as host, \
            patch.object(client, "_doc_page_cache", {"sop/box": "x" * 2501}), \
            patch.object(HoudiniMCP, "_tool_page_cache", OrderedDict()):
        doc = client._tool_get_houdini_node_doc
        assert doc(dict(node_type="box", page=2))["page"] == 2
        assert doc(dict(node_type="box", page=3))["error_code"] == "page_out_of_range"
        profile = client._active_perf_profile = Mock()
        profile.stats.return_value = {"scriptStats": {"sample": "row\n" * 80}}
        report = client._tool_perf_stop_and_report
        assert not report({"page": 2})["success"]
        profile.stop.assert_not_called()
        assert report({})["total_pages"] == 2
        assert report({"page": 2, "save_path": "unused"})["page"] == 2
        assert report({"page": 3})["error_code"] == "page_out_of_range"
        profile.stop.assert_called_once()
        host.perfMon.saveProfile.assert_not_called()
        assert client._tool_perf_start_profile({})["success"]
        assert not report({"page": 2})["success"]
        host.perfMon.startProfile.return_value.stop.assert_not_called()


def test_spatial_candidates_match_pairwise_oracle():
    rng = Random(141)
    for _ in range(30):
        rects = [(rng.randrange(-20, 21), rng.randrange(-20, 21) / 5, rng.uniform(3, 25))
                 for _ in range(40)]
        expected = {(i, j) for i, j in combinations(range(len(rects)), 2)
                    if abs(rects[i][0] - rects[j][0]) < (rects[i][2] + rects[j][2]) / 2
                    and abs(rects[i][1] - rects[j][1]) < 1.2}
        assert sorted(hou_core.overlapping_pairs(rects, 1.2)) == sorted(expected)
        lines = [(i, j, rects[i][:2], rects[j][:2]) for i, j in
                 (rng.sample(range(40), 2) for _ in range(50))]

        def side(a, b, p):
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

        count = sum(1 for (i, j, a, b), (k, m, c, d) in combinations(lines, 2)
                    if {i, j}.isdisjoint({k, m})
                    and side(a, b, c) * side(a, b, d) < 0
                    and side(c, d, a) * side(c, d, b) < 0)
        assert hou_core._crossing_count(lines) == count


def test_lru_eviction_and_disabling_prevent_cached_dispatch():
    from houdini_agent.utils import tool_registry

    client = HoudiniMCP()
    registry = ToolRegistry()
    name = "get_network_structure"
    registry.register(name, {"function": {"name": name}}, modes={"ask"}, tags={"readonly"})
    cache = OrderedDict()
    with patch.object(tool_registry, "_instance", registry), \
            patch.object(HoudiniMCP, "_tool_page_cache", cache), \
            patch.object(HoudiniMCP, "_TOOL_PAGE_CACHE_MAX", 2):
        key = name + ":/obj"
        client._paginate_tool_result("first\nsecond", key, "", page_lines=1)
        client._paginate_tool_result("unused", "other", "")
        assert "second" in client._cached_page(key, "", 2)["result"]
        client._paginate_tool_result("new", "new", "")
        assert list(cache) == [key, "new"]
        registry.set_enabled(name, False)
        with patch.object(client, "_cached_page", side_effect=AssertionError) as read:
            result = client.execute_tool(name, {"network_path": "/obj", "page": 2}, mode="ask")
            assert not result["success"] and "已禁用" in result["error"]
            read.assert_not_called()


def test_position_readback_resolves_each_requested_path_once():
    with patch.object(hou_core, "hou") as host:
        node = host.node.return_value
        node.position.return_value = (1.23456, -1.23456)
        node.name.return_value = "A"
        node.path.return_value = "/obj/A"
        node.type.return_value.name.return_value = "geo"
        ok, _, rows = hou_core.get_node_positions(node_paths=["/obj/A"])
        assert ok and rows == [
            {"name": "A", "path": "/obj/A", "type": "geo", "x": 1.235, "y": -1.235}
        ]
        host.node.assert_called_once_with("/obj/A")


def test_dense_bounds_and_zero_length_links_keep_exact_metrics():
    rects = [(0.0, 0.0, 3.2), (-1.5, 0.3, 4.0), (1.5, -0.3, 3.2)]
    assert list(hou_core.overlapping_pairs(rects, 1.2)) == [(0, 1), (0, 2), (1, 2)]
    # Equality at the boundary does not count as overlap.
    assert list(hou_core.overlapping_pairs([(0, 0, 3.2), (3.2, 0, 3.2)], 1.2)) == []
    ids = list("abcdef")
    edges = [("a", "b", 0), ("c", "d", 0), ("e", "f", 0)]
    positions = dict(zip(ids, [(0, 0), (0, 0), (-5, -4), (5, 4), (-5, 4), (5, -4)]))
    before = hou_core.plan_node_layout(ids, edges, positions)["metrics_before"]
    assert before["crossing_count"] == 1
    assert before["overlap_count"] == 1
