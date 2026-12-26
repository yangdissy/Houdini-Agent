"""Offline tool path timings. Run from the repository root, without Houdini."""
import contextlib
import io
import statistics
import sys
import timeit
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path.cwd()))
for dependency in ("requests", "trafilatura"):
    sys.modules.setdefault(dependency, MagicMock())

from houdini_agent.utils import tool_registry
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.mcp import client, hou_core


class Node:
    def __init__(self, index, graph):
        self.index = index
        self.graph = graph

    def name(self):
        return "node_" + str(self.index)

    def path(self):
        return "/obj/" + self.name()

    def position(self):
        return (0.0, -2.0 * self.index)

    def inputs(self):
        return self.graph.children()[max(0, self.index - 1):self.index]

    def outputs(self):
        return self.graph.children()[self.index + 1:self.index + 2]

    def parent(self):
        return self.graph


class Graph:
    def __init__(self, size):
        self.nodes = [Node(i, self) for i in range(size)]

    def children(self):
        return self.nodes

    def node(self, path):
        assert path == "/obj"
        return self


def measure(label, function, count):
    with contextlib.redirect_stdout(io.StringIO()):
        result = function()
        if isinstance(result, dict) and "success" in result:
            assert result["success"], result
        times = timeit.repeat(function, number=count, repeat=5)
    print(f"{label:25} {statistics.median(times) * 1e6 / count:12.2f} us", flush=True)


def main():
    registry = tool_registry.ToolRegistry()
    registry.register_core_tools(HOUDINI_TOOLS)
    tool_registry._instance = registry
    mcp = client.HoudiniMCP()
    print(sys.version, len(HOUDINI_TOOLS), "tools")
    measure("core registration", lambda: tool_registry.ToolRegistry().register_core_tools(HOUDINI_TOOLS), 20)
    measure("streaming profile", registry.build_streaming_executor_profile, 100)
    measure("catalog filter", lambda: registry.get_tool_schemas(list(registry._tools)), 100)
    measure("contract search", lambda: registry.search_contracts("geometry", mode="agent", limit=5), 30)
    measure("contract miss", lambda: registry.search_contracts("xxyyzz"), 30)
    for size in (32, 1024):
        client.hou = Graph(size)
        data = hou_core.snapshot_node_layout(client.hou.children())
        measure(f"plan {size}", lambda: hou_core.plan_node_layout(*data), 5 if size == 32 else 1)
        measure(f"preview dispatch {size}", lambda: mcp.execute_tool("preview_layout_nodes", {"parent_path": "/obj"}),
                5 if size == 32 else 1)

    # A layered graph with long cross-layer links and several incoming wires.
    ids = [f"/obj/n{i}" for i in range(256)]
    edges = [(ids[i - 16], ids[i], 0) for i in range(16, len(ids))]
    edges.extend((ids[i - 31], ids[i], 1) for i in range(32, len(ids), 3))
    positions = {n: ((i * 7 % 16) * 3.5, -(i // 16) * 2.5) for i, n in enumerate(ids)}
    measure("branched plan 256", lambda: hou_core.plan_node_layout(ids, edges, positions), 1)

    coincident = dict.fromkeys(ids, (0.0, 0.0))
    chain = [(a, b, 0) for a, b in zip(ids, ids[1:])]
    measure("coincident plan 256", lambda: hou_core.plan_node_layout(ids, chain, coincident), 1)

    text = "\n".join(f"node_{i} -> node_{i + 1}" for i in range(50000))
    measure("paginate first page", lambda: mcp._paginate_tool_result(
        text, "get_network_structure:/obj", "", 1), 20)

    def read(page):
        return mcp.execute_tool("get_network_structure", {"network_path": "/obj", "page": page})

    def first_then(page):
        mcp._paginate_tool_result(text, "get_network_structure:/obj", "", 1)
        return read(page)

    measure("first + dispatch 2", lambda: first_then(2), 10)
    measure("first + dispatch 500", lambda: first_then(500), 10)
    measure("dispatch cached page", lambda: read(500), 20)

    # Model a host returning a fresh mapping on each nodeTypes call.
    types = dict.fromkeys([f"sop{i}" for i in range(1000)] + ["cache::2.0"])
    category = SimpleNamespace(name=lambda: "Sop", nodeTypes=types.copy)
    parent = SimpleNamespace(path=lambda: "/obj/geo", children=lambda: (), childTypeCategory=lambda: category)
    client.hou = SimpleNamespace(node=lambda path: parent)
    for hint in ("sop42", "cache"):
        plan = dict(parent_path=parent.path(), nodes=[dict(type=hint) for _ in range(25)], dry_run=True)
        measure("batch dry run " + hint, lambda: mcp.execute_tool("create_nodes_batch", plan), 10)


if __name__ == "__main__":
    main()
