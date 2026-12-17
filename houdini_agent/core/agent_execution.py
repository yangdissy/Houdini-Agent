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


def _single_agent_resume_callback():
    resumed = False

    def _check_incomplete():
        nonlocal resumed
        if resumed:
            return None
        resumed = True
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
                          auto_visual_review: bool = True, user_message: str = '') -> dict:
    if mode == 'ask' and not request.tools:
        events.generating()
        result = {'ok': True, 'content': '', 'tool_calls_history': [], 'iterations': 1, 'usage': {}}
        for chunk in client.chat_stream(messages=request.messages, model=model, provider=provider,
                                        tools=None, max_tokens=None):
            kind = chunk.get('type')
            if client.is_stop_requested() or kind == 'stopped':
                return {'ok': False, 'stopped': True}
            if kind == 'content':
                content = chunk.get('content', '')
                result['content'] += content
                events.content(content)
            elif kind == 'thinking':
                events.thinking(chunk.get('content', ''))
            elif kind == 'done' and chunk.get('usage'):
                result['usage'] = chunk['usage']
            elif kind == 'error':
                return {'ok': False, 'error': chunk.get('error')}
        return result

    if mode == 'ask':
        options = {'max_iterations': 15}
    elif mode == 'plan_planning':
        options = {'max_iterations': 20, 'on_plan_incomplete': None}
    elif mode == 'plan_executing':
        options = dict(run_limits, on_plan_incomplete=plan_resume)
    elif mode == 'agent':
        options = dict(run_limits)
        if client._supports_function_calling(provider, model):
            options['on_incomplete'] = _single_agent_resume_callback()
    else:
        raise ValueError('Unknown execution mode: %s' % mode)
    if mode in ('agent', 'plan_executing') and auto_visual_review:
        permission = tool_exposure.capture_permission if isinstance(tool_exposure, ToolExposureState) else None
        if permission is None:  # Legacy prepared requests have no snapshot.
            permission = capture_permission_for_request(auto_visual_review, user_message, mode)
        if permission.auto_gate:
            options['visual_gate'] = VisualAcceptance(
                supports_vision, user_message, allowed_tools=permission.allowed_tools,
            )
    if mode != 'ask':
        options['on_tool_args_delta'] = events.delta
    return client.agent_loop_auto(
        messages=request.messages, model=model, provider=provider, max_tokens=None,
        tools_override=request.tools, tool_exposure=tool_exposure, context_limit=context_limit,
        enable_thinking=enable_thinking, supports_vision=supports_vision,
        initial_actual_tokens=initial_actual_tokens, state_context=state_context,
        on_content=events.content, on_thinking=events.thinking, on_tool_call=events.tool_call,
        on_tool_result=events.tool_result, on_iteration_start=events.iteration,
        on_compacted=events.compacted, **options,
    )