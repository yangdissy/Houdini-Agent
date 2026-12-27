"""Execute a prepared request using the client's existing tool dispatch."""

from dataclasses import dataclass
from typing import Callable, Optional

from .agent_request_assembly import AgentRequest, ToolExposureState
from .visual_acceptance import VisualAcceptance, capture_permission_for_request


@dataclass(frozen=True)
class ExecutionEvents:
    generating: Callable[[], None]
    content: Callable[[str], None]
    thinking: Callable[[str], None]
    tool_call: Callable[[str, dict], None]
    tool_result: Callable[[str, dict, dict], None]
    delta: Callable[[str, str, str], None]
    iteration: Callable[[int], None]
    compacted: Callable[[dict], None]
    attempt: Optional[Callable[[bool], None]] = None


def _single_agent_resume_callback(evidence=None, exposure=None):
    previous = -1
    reviews = 0

    def _check_incomplete():
        nonlocal previous, reviews
        revision = evidence.writes if evidence is not None else 0
        if reviews >= 2 or revision == previous:
            return None
        previous = revision
        reviews += 1
        if evidence is not None:
            prompt = evidence.review_prompt()
            if (isinstance(exposure, ToolExposureState) and evidence.writes == evidence.executed == 1
                    and not evidence.uncertain and not evidence.checks
                    and (evidence.last_write or {}).get("tool") == "create_nodes_batch"):
                # Identity, never a model-supplied string, marks this host review turn.
                exposure.batch_review = (prompt, evidence)
            return prompt
        return (
            "[Execution Check] Re-check the user's original request against the tool results. "
            "If every requested change is complete and verified, give the final answer now. "
            "If anything remains, continue immediately by calling the required tools; "
            "do not only describe the next step."
        )

    return _check_incomplete


def execute_agent_request(client, request: AgentRequest, *, mode: str, model: str, provider: str,
                          enable_thinking: bool, supports_vision: bool, context_limit: int,
                          events: ExecutionEvents, tool_exposure: ToolExposureState, run_limits: dict,
                          plan_resume: Optional[Callable], initial_actual_tokens: int, state_context: str,
                          auto_visual_review: bool = True, user_message: str = '', evidence=None,
                          reasoning_effort: Optional[str] = None) -> dict:
    attempt = events.attempt if isinstance(events, ExecutionEvents) else None
    reasoning = {'reasoning_effort': reasoning_effort} if reasoning_effort else {}
    if mode == 'ask' and not request.tools:
        events.generating()
        result = {'ok': True, 'content': '', 'tool_calls_history': [], 'iterations': 1, 'usage': {}}
        # A UI that supports rollback can stream. Other callers get only committed text.
        if attempt:
            attempt(False)
        pending = []
        for chunk in client.chat_stream(messages=request.messages, model=model, provider=provider,
                                        tools=None, max_tokens=None, enable_thinking=enable_thinking,
                                        **reasoning):
            kind = chunk.get('type')
            if client.is_stop_requested() or kind == 'stopped':
                return {'ok': False, 'stopped': True}
            if kind == 'attempt_reset':
                if attempt:
                    attempt(True)
                pending.clear()
                result.update(content='', usage={})
            elif kind == 'content':
                content = chunk.get('content', '')
                result['content'] += content
                if attempt:
                    events.content(content)
                else:
                    pending.append((events.content, content))
            elif kind == 'thinking':
                if attempt:
                    events.thinking(chunk.get('content', ''))
                else:
                    pending.append((events.thinking, chunk.get('content', '')))
            elif kind == 'done' and chunk.get('usage'):
                result['usage'] = chunk['usage']
            elif kind == 'error':
                return {'ok': False, 'error': chunk.get('error')}
        for emit, value in pending:
            emit(value)
        return result

    if mode == 'ask':
        options = {'max_iterations': 15}
    elif mode == 'plan_planning':
        options = {'max_iterations': 20, 'on_plan_incomplete': None}
    elif mode == 'plan_executing':
        options = dict(run_limits, on_plan_incomplete=plan_resume)
    elif mode == 'agent':
        options = dict(run_limits)
        options['on_incomplete'] = _single_agent_resume_callback(evidence, tool_exposure)
    else:
        raise ValueError('Unknown execution mode: %s' % mode)
    if mode in ('agent', 'plan_executing') and auto_visual_review:
        permission = tool_exposure.capture_permission if isinstance(tool_exposure, ToolExposureState) else None
        if permission is None:  # Legacy prepared requests have no snapshot.
            permission = capture_permission_for_request(auto_visual_review, user_message, mode)
        if permission.auto_gate:
            from ..utils.fx_direction import direction
            context = getattr(tool_exposure, "fx_message", None)
            fx_message = context if isinstance(context, str) and context else user_message
            hooks = {}
            if isinstance(tool_exposure, ToolExposureState) and direction(fx_message):
                hooks['record_fx'] = tool_exposure.record_fx_review
            options['visual_gate'] = VisualAcceptance(
                supports_vision, fx_message, allowed_tools=permission.allowed_tools, **hooks
            )
            gate = options['visual_gate']
            if isinstance(tool_exposure, ToolExposureState) and direction(fx_message):
                tool_exposure.fx_iterations = gate.fx.iterations
            if supports_vision and direction(fx_message) and gate.vision and gate.fx.route:
                ref = getattr(tool_exposure, 'fx_reference', None)
                if isinstance(ref, dict) and ref:
                    gate.fx.comparator.ref = ref
                else:
                    gate.fx.comparator.attach(request.messages)
    if mode != 'ask':
        options['on_tool_args_delta'] = events.delta
    if attempt:
        options['on_attempt_reset'] = lambda: attempt(True)
    return client.agent_loop_auto(
        messages=request.messages, model=model, provider=provider, max_tokens=None,
        tools_override=request.tools, tool_exposure=tool_exposure, context_limit=context_limit,
        enable_thinking=enable_thinking, supports_vision=supports_vision,
        initial_actual_tokens=initial_actual_tokens, state_context=state_context,
        on_content=events.content, on_thinking=events.thinking, on_tool_call=events.tool_call,
        on_tool_result=events.tool_result, on_iteration_start=events.iteration,
        on_compacted=events.compacted, **reasoning, **options,
    )
