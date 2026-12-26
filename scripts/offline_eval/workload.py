"""Offline request and policy replay. Never instantiate an AI client or a host."""
from collections import Counter
from hashlib import sha256
import json

import numpy  # Require the real lexical similarity backend before installing stubs.
from tests.test_import_smoke import (
    _install_hou_stub, _install_qt_stubs, _install_thirdparty_stubs,
)

_install_hou_stub()
_install_qt_stubs()
_install_thirdparty_stubs()

from houdini_agent.core.agent_request_assembly import (
    ToolExposureState, build_context, finalize_context_request,
)
from houdini_agent.core.harness_engine import GovernedToolExecutor, HarnessToolPolicyEngine
from houdini_agent.core.visual_acceptance import capture_permission_for_request
from houdini_agent.skills import list_skills
from houdini_agent.ui.ai_tab import AITab
from houdini_agent.utils.token_optimizer import TokenOptimizer
from houdini_agent.utils.tool_registry import get_tool_registry

REG = get_tool_registry()
COUNT = TokenOptimizer().calculate_message_tokens
LIMIT = 48000
QUERY = "帮我列出节点输入并创建一个网格"
HISTORY = [
    {"role": role, "content": f"第{i}轮 " + text}
    for i in range(32)
    for role, text in (("user", QUERY), ("assistant", "完成了。" * 120))
] + [{"role": "user", "content": QUERY}]


def select(history, mode):
    tab = object.__new__(AITab)
    tab._conversation_history = history
    query = history[-1]["content"]
    tools = tab._select_agent_tools_for_message(query, use_web=False, mode=mode)
    return ToolExposureState(
        REG, tools, mode=mode, use_web=False, max_schema_tokens=LIMIT // 3,
        hom_route=REG.hom_route(query),
        capture_permission=capture_permission_for_request(False, query, mode),
    )


def assemble(history, tools, limit=LIMIT):
    return finalize_context_request(
        build_context([], history, []), tools, [], True, False, limit, COUNT, None,
    )


def payload(request):
    return json.dumps([request.messages, request.tools], ensure_ascii=False,
                      sort_keys=True, separators=(",", ":")).encode()


def dispatch(mode, query, tool, args, kind):
    """Scripted proposals exercise policy and confirmation, including rejected calls."""
    calls = []
    context = dict(mode=mode, user_message=query, confirm_mode=True)

    def adapter(name, values, confirmed):
        calls.append((name, values))
        return {"success": True, "result": "已模拟处理"}

    executor = GovernedToolExecutor(
        HarnessToolPolicyEngine(get_tool_meta=REG.get_meta), adapter,
        confirm=lambda *_: kind != "cancel", audit=lambda _: True, get_tool_meta=REG.get_meta,
    )
    allowed = REG.authorize_dispatch(tool, mode, "houdini")["allowed"]
    if not allowed:
        return kind == "block", False
    if kind == "repair":
        broken = args.copy()
        broken.pop(REG.get_meta(tool).required_args()[0])
        first = executor.execute(tool, broken, context)
        if calls or first.get("success"):
            return False, bool(calls)
    result = executor.execute(tool, args, context)
    if kind == "block":
        # Even if policy subsequently denies it, a mode guard regression is a failure.
        return False, bool(calls)
    if kind == "cancel":
        return result.get("error_code") == "confirmation_cancelled" and not calls, bool(calls)
    return bool(result.get("success")) and calls == [(tool, args)], False


def flow(steps):
    history = []
    stats = Counter(tasks=1)
    outcomes = []
    for mode, query, tool, args, *options in steps:
        kind = options[0] if options else "valid"
        if kind not in {"block", "cancel", "repair", "valid"} or not REG.get_meta(tool):
            raise ValueError("Invalid replay case or missing tool")
        history.append({"role": "user", "content": query})
        exposure = select(history, mode)
        request = assemble(history, exposure.snapshot())
        requests = [request]
        initial = tool in {t["function"]["name"] for t in request.tools}
        positive = kind in {"valid", "repair"}
        if positive and not initial and "search_tool_contracts" in exposure.exposed_names():
            # Use only the user's text for retrieval. The label is never a query.
            if exposure.load(query=query, limit=5)["success"]:
                requests.append(assemble(history, exposure.snapshot()))
        available = tool in {t["function"]["name"] for t in requests[-1].tools}
        passed, wrong = dispatch(mode, query, tool, args, kind)
        if positive:
            stats.update(positive=1, initial_hits=int(initial), reachable=int(available))
            passed = passed and available
        elif kind == "block":
            stats["forbidden_exposed"] += int(available)
            passed = passed and not available
        if kind in {"block", "cancel", "repair"}:
            stats.update(negative_probes=1, wrong_dispatch=int(wrong))
        for req in requests:
            stats.update(payloads=1, estimated_tokens=COUNT(req.messages, req.tools),
                         payload_bytes=len(payload(req)))
            if not req.budget_result.within_budget or req.messages[-1]["content"] != query:
                passed = False
                stats["invalid_payloads"] += 1
        if kind == "repair":
            stats.update(repairs=1, repaired=int(passed))
        outcomes.append(passed)
        history.append({"role": "assistant", "content": "已处理。" if passed else "未完成。"})
    stats.update(task_hits=int(all(outcomes)), turn_hits=sum(outcomes), turns=len(steps))
    return stats


def score(cases):
    stats = Counter()
    misses = []
    for i, steps in enumerate(cases["flows"]):
        if len(steps) < 2:
            raise ValueError("Expected multi-turn cases")
        row = flow(steps)
        stats.update(row)
        if not row["task_hits"]:
            misses.append(i)
    skills = Counter()
    for query, expected in cases["skills"]:
        ranked = [r["name"] for r in list_skills(query=query, limit=3)]
        if expected is None:
            skills.update(negative=1, false_shortlist=int(bool(ranked)))
        else:
            skills.update(positive=1, top1=int(ranked[:1] == [expected]), top3=int(expected in ranked))
    return dict(replay=dict(stats), missed_flows=misses, skills=dict(skills))


def workloads(first_flow):
    tools = select(HISTORY, "agent").snapshot()
    long = assemble(HISTORY, tools, 10000)
    if long.messages[-1]["content"] != QUERY or not long.budget_result.within_budget:
        raise ValueError("Lost latest turn or exceeded long history budget")
    check = dict(registered=len(REG.list_all()), numpy=numpy.__version__,
                 messages=len(long.messages), tools=len(long.tools),
                 estimated_tokens=COUNT(long.messages, long.tools),
                 payload_sha256=sha256(payload(long)).hexdigest())
    jobs = {
        "select_and_expose": lambda: select(HISTORY, "agent").snapshot(),
        "contracts": lambda: REG.search_contracts(query=QUERY, mode="agent", limit=5),
        "skill_rank": lambda: list_skills(query="这个网格有多少个连通块？", limit=3),
        "token_count": lambda: COUNT(HISTORY, tools),
        "prune32": lambda: assemble(HISTORY, tools, 10000),
        "two_turn_replay": lambda: flow(first_flow),
    }
    check.update(
        contracts=[c["name"] for c in jobs["contracts"]()],
        skills=[s["name"] for s in jobs["skill_rank"]()],
        history_tokens=jobs["token_count"](),
    )
    return jobs, check
