# -*- coding: utf-8 -*-
"""
Token 优化管理器
系统化减少 token 消耗的多种策略

对齐 Cursor 的 token 统计：
- tiktoken 精准计数（可用时），否则改良估算
- 每模型定价（USD / 1M tokens）
- 费用计算 calculate_cost()
"""

import json
import os
import re
from typing import List, Dict, Any, Optional, Tuple, Callable
from dataclasses import dataclass, field, replace
from enum import Enum

# ============================================================
# tiktoken 精准计数（可选依赖）
# ============================================================
_tiktoken = None
_encoding_cache: Dict[str, Any] = {}
_ENCODING_UNAVAILABLE = object()
_CJK_RUN = re.compile(r'[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+')
_CODE_SYMBOL = re.compile(r'[{}\[\]:,;()=<>+\-*/|&^~!@#$%]')

def _get_encoding(model: str):
    """获取 tiktoken 编码器（带缓存）"""
    global _tiktoken, _encoding_cache
    if os.environ.get('HOUDINI_AGENT_USE_TIKTOKEN', '').strip().lower() not in {
        '1', 'true', 'yes', 'on',
    }:
        return None
    if _tiktoken is None:
        try:
            import tiktoken as _tk  # type: ignore
            _tiktoken = _tk
        except ImportError:
            _tiktoken = False
    if _tiktoken is False:
        return None
    # 模型名 → 编码映射
    try:
        key = model or 'gpt-5.2'
        if key not in _encoding_cache:
            try:
                _encoding_cache[key] = _tiktoken.encoding_for_model(key)
            except KeyError:
                # 未知模型回退 cl100k_base（GPT-4 / Claude 通用）
                if 'cl100k' not in _encoding_cache:
                    _encoding_cache['cl100k'] = _tiktoken.get_encoding('cl100k_base')
                _encoding_cache[key] = _encoding_cache['cl100k']
            except Exception:
                _encoding_cache[key] = _ENCODING_UNAVAILABLE
                _tiktoken = False
        encoding = _encoding_cache[key]
        return None if encoding is _ENCODING_UNAVAILABLE else encoding
    except Exception:
        _encoding_cache[key] = _ENCODING_UNAVAILABLE
        _tiktoken = False
        return None


def count_tokens(text: str, model: str = '') -> int:
    """精准计算 token 数量
    
    优先使用 tiktoken（如果可用），否则使用改良估算。
    """
    if not text:
        return 0
    enc = _get_encoding(model)
    if enc is not None:
        try:
            return len(enc.encode(text))
        except Exception:
            pass
    # ---- 改良启发式估算 ----
    # ASCII symbols and CJK ranges are disjoint. Strip whole runs instead of
    # allocating one matched string per Chinese character.
    remaining = text if text.isascii() else _CJK_RUN.sub('', text)
    chinese_chars = len(text) - len(remaining)
    code_chars = len(_CODE_SYMBOL.findall(remaining))
    other_chars = len(remaining) - code_chars
    tokens = chinese_chars / 1.5 + code_chars + other_chars / 3.8
    return max(1, int(tokens))


def message_content_text(content: Any) -> str:
    """提取消息中的纯文本；多模态图片及未知内容块不会进入摘要。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(
            part.get('text', '')
            for part in content
            if isinstance(part, dict)
            and part.get('type') == 'text'
            and isinstance(part.get('text'), str)
        )
    return ''


# ============================================================
# 每模型定价（USD / 1M tokens）—— 对齐 Cursor
# ============================================================

# 格式: {model_pattern: {input, input_cache, output, reasoning(可选)}}
# input_cache: 缓存命中时的输入价格
# reasoning: 推理 token 的输出价格（若无则用 output）
MODEL_PRICING: Dict[str, Dict[str, float]] = {
    # ---- DeepSeek ----
    'deepseek-flash':       {'input': 1.00,  'input_cache': 0.02,  'output': 2.00},           # DeepSeek-V4.1-Flash（非思考/思考模式均适用）
    'deepseek-v4-flash':    {'input': 1.00,  'input_cache': 0.02,  'output': 2.00},           # 非思考/思考模式均适用
    'deepseek-v4-pro':      {'input': 3.00,  'input_cache': 0.025, 'output': 6.00, 'reasoning': 6.00},  # 默认思考模式
    'deepseek-chat':        {'input': 0.27,  'input_cache': 0.07,  'output': 1.10},           # 将于 2026/07/24 弃用
    'deepseek-reasoner':    {'input': 0.55,  'input_cache': 0.14,  'output': 2.19, 'reasoning': 2.19},  # 将于 2026/07/24 弃用
    # ---- OpenAI ----
    'gpt-5.2':              {'input': 2.50,  'input_cache': 1.25,  'output': 10.00},
    'gpt-5.3-codex':        {'input': 3.00,  'input_cache': 1.50,  'output': 12.00},
    # GPT-5.6 Terra Standard，短上下文（<=272K），USD / 1M tokens。
    'gpt-5.6':              {'input': 2.00,  'input_cache': 0.20, 'output': 12.00},
    'o3':                   {'input': 10.00, 'input_cache': 2.50,  'output': 40.00, 'reasoning': 40.00},
    'o3-mini':              {'input': 1.10,  'input_cache': 0.55,  'output': 4.40,  'reasoning': 4.40},
    'o4-mini':              {'input': 1.10,  'input_cache': 0.275, 'output': 4.40,  'reasoning': 4.40},
    # ---- Claude (via Duojie) ----
    'claude-opus-4-5':      {'input': 15.00, 'input_cache': 1.50,  'output': 75.00, 'reasoning': 75.00},
    'claude-opus-4-5-kiro': {'input': 15.00, 'input_cache': 1.50,  'output': 75.00, 'reasoning': 75.00},
    'claude-opus-4-5-max':  {'input': 15.00, 'input_cache': 1.50,  'output': 75.00, 'reasoning': 75.00},
    'claude-opus-4-6-normal': {'input': 15.00, 'input_cache': 1.50, 'output': 75.00, 'reasoning': 75.00},
    'claude-opus-4-6-kiro': {'input': 15.00, 'input_cache': 1.50,  'output': 75.00, 'reasoning': 75.00},
    'claude-opus-4-6-gemini': {'input': 15.00, 'input_cache': 1.50, 'output': 75.00, 'reasoning': 75.00},
    'claude-opus-4-6-max': {'input': 15.00, 'input_cache': 1.50, 'output': 75.00, 'reasoning': 75.00},
    'claude-sonnet-4-5':    {'input': 3.00,  'input_cache': 0.30,  'output': 15.00, 'reasoning': 15.00},
    'claude-sonnet-4-6':    {'input': 3.00,  'input_cache': 0.30,  'output': 15.00, 'reasoning': 15.00},
    'claude-haiku-4-5':     {'input': 0.80,  'input_cache': 0.08,  'output': 4.00},
    # ---- Gemini ----
    'gemini-3-pro-image-preview': {'input': 1.25, 'input_cache': 0.30, 'output': 10.00},
    'gemini-3-flash':       {'input': 0.50,  'input_cache': 0.125, 'output': 3.00},
    'gemini-3.1-pro':       {'input': 1.25,  'input_cache': 0.30,  'output': 10.00},
    # ---- GLM (智谱清言) ----
    'glm-4.7':              {'input': 0.50,  'input_cache': 0.50,  'output': 0.50},
    'glm-5-turbo':          {'input': 0.50,  'input_cache': 0.50,  'output': 0.50},
    'glm-5.1':              {'input': 0.50,  'input_cache': 0.50,  'output': 0.50},
    # ---- Kimi Code（订阅套餐，非按 token 计费；此处仅作参考估算，前缀匹配 k3*/kimi-for-coding*） ----
    'k3.1-pro':             {'input': 0.0,   'input_cache': 0.0,   'output': 0.0},
    'k3':                   {'input': 0.0,   'input_cache': 0.0,   'output': 0.0},
    'k3-256k':              {'input': 0.0,   'input_cache': 0.0,   'output': 0.0},
    'kimi-for-coding':      {'input': 0.0,   'input_cache': 0.0,   'output': 0.0},
    # ---- MiniMax ----
    'MiniMax-M2.5':         {'input': 1.00,  'input_cache': 0.25,  'output': 4.00},
    'MiniMax-M2.7':         {'input': 1.00,  'input_cache': 0.25,  'output': 4.00},
    'MiniMax-M2.7-highspeed': {'input': 1.00, 'input_cache': 0.25, 'output': 4.00},
    # ---- Qwen ----
    'qwen3.5-plus':         {'input': 0.80,  'input_cache': 0.20,  'output': 2.00},
    'qwen-plus':            {'input': 0.80,  'input_cache': 0.20,  'output': 2.00},
    'qwen-max':             {'input': 2.00,  'input_cache': 0.50,  'output': 6.00},
    'qwen-turbo':           {'input': 0.30,  'input_cache': 0.05,  'output': 0.60},
    # ---- Ollama 本地 (免费) ----
    # 通配匹配见 _match_pricing
}

# 默认定价（无法匹配时使用，按 DeepSeek-chat 计价）
_DEFAULT_PRICING = {'input': 0.27, 'input_cache': 0.07, 'output': 1.10}


def _match_pricing(model: str) -> Dict[str, float]:
    """模型名 → 定价字典（支持模糊匹配）"""
    if not model:
        return _DEFAULT_PRICING
    m = model.lower().strip()
    # 精确匹配
    if m in MODEL_PRICING:
        return MODEL_PRICING[m]
    # 前缀匹配（如 claude-sonnet-4-5-xxx → claude-sonnet-4-5）
    for key in sorted(MODEL_PRICING.keys(), key=len, reverse=True):
        if m.startswith(key):
            return MODEL_PRICING[key]
    # Ollama 本地模型：免费
    # 通过 provider 判断更靠谱，但这里没有 provider 信息
    # 作为回退，包含 ':' 的模型名通常是 ollama 格式（如 qwen2.5:14b）
    if ':' in m:
        return {'input': 0.0, 'input_cache': 0.0, 'output': 0.0}
    return _DEFAULT_PRICING


def calculate_cost(
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_hit: int = 0,
    cache_miss: int = 0,
    reasoning_tokens: int = 0,
    cache_write: int = 0,
) -> float:
    """计算单次 API 调用费用（USD）
    
    Args:
        model: 模型名
        input_tokens: 总输入 token（prompt_tokens）
        output_tokens: 总输出 token（completion_tokens，含 reasoning）
        cache_hit: 缓存命中 token
        cache_miss: 缓存未命中 token
        reasoning_tokens: 推理 token（是 output_tokens 的子集）
        cache_write: 缓存写入 token（cache creation）
    
    Returns:
        估算费用（USD）
    """
    p = _match_pricing(model)
    M = 1_000_000.0
    
    # 输入费用：拆分 cache_hit / cache_write / cache_miss；
    # 若调用方传了 input_tokens 与 cache_hit 但省略 cache_miss（常见于 OpenAI/CPA），
    # 自动补算未命中输入，避免未命中部分被漏算。
    if cache_hit > 0 or cache_write > 0 or cache_miss > 0:
        effective_miss = cache_miss if cache_miss > 0 else max(0, input_tokens - cache_hit - cache_write)
        cache_write_price = p.get('input_cache_write', p['input'])
        in_cost = (
            cache_hit * p.get('input_cache', p['input'])
            + cache_write * cache_write_price
            + effective_miss * p['input']
        ) / M
    else:
        in_cost = input_tokens * p['input'] / M
    
    # 输出费用
    reasoning_price = p.get('reasoning', p['output'])
    normal_out = max(0, output_tokens - reasoning_tokens)
    out_cost = (normal_out * p['output'] + reasoning_tokens * reasoning_price) / M
    
    return in_cost + out_cost


def calculate_cost_from_stats(model: str, stats: dict) -> float:
    """从聚合统计字典中计算费用"""
    return calculate_cost(
        model=model,
        input_tokens=stats.get('input_tokens', 0),
        output_tokens=stats.get('output_tokens', 0),
        cache_hit=stats.get('cache_read', stats.get('cache_hit', stats.get('cache_hit_tokens', 0))),
        cache_miss=stats.get('cache_miss', stats.get('cache_miss_tokens', 0)),
        reasoning_tokens=stats.get('reasoning_tokens', 0),
        cache_write=stats.get('cache_write', stats.get('cache_write_tokens', 0)),
    )


# ============================================================
# 压缩策略 & Token 预算
# ============================================================

class CompressionStrategy(Enum):
    """压缩策略"""
    NONE = "none"  # 不压缩
    AGGRESSIVE = "aggressive"  # 激进压缩（最大节省）
    BALANCED = "balanced"  # 平衡压缩（默认）
    CONSERVATIVE = "conservative"  # 保守压缩（保留更多细节）


@dataclass(frozen=True)
class AutomaticPruningPolicy:
    """自动压缩时的目标占用与近期轮次保护比例。"""
    target_ratio: float
    protect_ratio: float


@dataclass
class TokenBudget:
    """Token 预算配置"""
    max_tokens: int = 128000  # 最大 token 数
    warning_threshold: float = 0.7  # 警告阈值（70%）
    compression_threshold: float = 0.8  # 压缩阈值（80%）
    emergency_threshold: float = 0.9  # 紧急压缩阈值（90%）
    keep_recent_messages: int = 4  # 保留最近 N 条消息
    strategy: CompressionStrategy = CompressionStrategy.BALANCED

    def automatic_pruning_policy(
        self,
        strategy: Optional[CompressionStrategy] = None,
    ) -> AutomaticPruningPolicy:
        """返回所选策略对应的自动上下文裁剪参数。"""
        policies = {
            CompressionStrategy.AGGRESSIVE: AutomaticPruningPolicy(0.55, 0.4),
            CompressionStrategy.BALANCED: AutomaticPruningPolicy(0.65, 0.6),
            CompressionStrategy.CONSERVATIVE: AutomaticPruningPolicy(0.75, 0.8),
        }
        return policies.get(strategy or self.strategy, policies[CompressionStrategy.BALANCED])


@dataclass
class TokenEstimate:
    """消息 token 估算分解。"""
    text_tokens: int = 0
    image_tokens: int = 0
    tool_call_tokens: int = 0
    message_overhead_tokens: int = 0
    tool_definition_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.text_tokens
            + self.image_tokens
            + self.tool_call_tokens
            + self.message_overhead_tokens
            + self.tool_definition_tokens
        )


@dataclass
class CompressionStats:
    """消息压缩统计。"""
    compressed: int = 0
    kept: int = 0
    original_tokens: int = 0
    compressed_tokens: int = 0
    saved_tokens: int = 0
    saved_percent: float = 0.0
    strategy: str = ''

    @classmethod
    def from_counts(
        cls,
        compressed: int,
        kept: int,
        original_tokens: int,
        compressed_tokens: int,
        strategy: str = '',
    ) -> 'CompressionStats':
        saved_tokens = original_tokens - compressed_tokens
        saved_percent = (saved_tokens / original_tokens * 100) if original_tokens > 0 else 0.0
        return cls(
            compressed=compressed,
            kept=kept,
            original_tokens=original_tokens,
            compressed_tokens=compressed_tokens,
            saved_tokens=saved_tokens,
            saved_percent=saved_percent,
            strategy=strategy,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            'compressed': self.compressed,
            'kept': self.kept,
            'original_tokens': self.original_tokens,
            'compressed_tokens': self.compressed_tokens,
            'saved_tokens': self.saved_tokens,
            'saved_percent': self.saved_percent,
            'strategy': self.strategy,
        }


@dataclass
class ContextCompressionResult:
    """统一压缩结果：历史与摘要分离，统计同时覆盖轮次和消息。"""
    messages: List[Dict[str, Any]]
    summary: str
    stats: Dict[str, Any]


@dataclass
class ContextRoundPlan:
    """按 user 消息切分后的上下文轮次计划。"""
    old_rounds: List[List[Dict[str, Any]]] = field(default_factory=list)
    protected_rounds: List[List[Dict[str, Any]]] = field(default_factory=list)

    @property
    def rounds(self) -> List[List[Dict[str, Any]]]:
        return self.old_rounds + self.protected_rounds

    @property
    def messages(self) -> List[Dict[str, Any]]:
        return [msg for round_messages in self.rounds for msg in round_messages]

    @property
    def old_messages(self) -> List[Dict[str, Any]]:
        return [msg for round_messages in self.old_rounds for msg in round_messages]

    @property
    def protected_messages(self) -> List[Dict[str, Any]]:
        return [msg for round_messages in self.protected_rounds for msg in round_messages]

    @property
    def old_round_count(self) -> int:
        return len(self.old_rounds)

    @property
    def protected_round_count(self) -> int:
        return len(self.protected_rounds)


@dataclass
class DynamicContextSection:
    """命名的动态上下文 section，数字越小越先在预算压力下降级。"""
    name: str
    messages: List[Dict[str, Any]] = field(default_factory=list)
    degrade_priority: int = 0


@dataclass
class ContextAssembly:
    """可发送上下文的唯一结构：稳定 prefix、history rounds、命名 suffix。"""
    prefix_messages: List[Dict[str, Any]] = field(default_factory=list)
    history_rounds: List[List[Dict[str, Any]]] = field(default_factory=list)
    dynamic_sections: List[DynamicContextSection] = field(default_factory=list)
    summary_message: Optional[Dict[str, Any]] = None
    operation_note: str = ""

    def suffix_messages(self) -> List[Dict[str, Any]]:
        return [msg for section in self.dynamic_sections for msg in section.messages]

    def messages(self) -> List[Dict[str, Any]]:
        return assemble_context_messages(
            self.history_rounds,
            prefix_messages=self.prefix_messages,
            summary_message=self.summary_message,
            suffix_messages=self.suffix_messages(),
        )


@dataclass
class ContextPruneResult:
    removed_rounds: int
    final_tokens: int
    target_tokens: int

    @property
    def within_budget(self) -> bool:
        return self.final_tokens <= self.target_tokens


def build_context_assembly(
    prefix_messages: Optional[List[Dict[str, Any]]] = None,
    history_messages: Optional[List[Dict[str, Any]]] = None,
    dynamic_sections: Optional[List[DynamicContextSection]] = None,
) -> ContextAssembly:
    """从三个显式输入构建上下文，dynamic section 不参与 history round 规划。"""
    return ContextAssembly(
        prefix_messages=list(prefix_messages or []),
        history_rounds=plan_context_rounds(list(history_messages or []), 0).rounds,
        dynamic_sections=list(dynamic_sections or []),
    )


def prune_context_assembly_to_token_target(
    assembly: ContextAssembly,
    target_tokens: int,
    count_tokens_fn: Callable[[List[Dict[str, Any]], Optional[List[Dict[str, Any]]]], int],
    tools: Optional[List[Dict[str, Any]]] = None,
    min_rounds: int = 2,
    summarize_fn: Optional[Callable[[str, int], str]] = None,
    keep_current_image: bool = True,
    *,
    render_messages: Optional[Callable[[ContextAssembly], List[Dict[str, Any]]]] = None,
    count_round_tokens: Optional[Callable[[List[Dict[str, Any]]], int]] = None,
) -> ContextPruneResult:
    """压缩旧图片与工具结果，裁剪整轮历史，按优先级降级动态上下文。"""
    tools = tools or []

    def count(current=assembly) -> int:
        messages = render_messages(current) if render_messages is not None else current.messages()
        return count_tokens_fn(messages, tools)

    messages = flatten_context_rounds(assembly.history_rounds)
    user_indices = [i for i, msg in enumerate(messages) if msg.get('role') == 'user']
    protected_image_index = user_indices[-1] if keep_current_image and user_indices else -1
    for idx, msg in enumerate(messages):
        content = msg.get('content')
        if not isinstance(content, list) or idx == protected_image_index:
            continue
        text_parts = [
            part.get('text', '') for part in content
            if isinstance(part, dict) and part.get('type') == 'text'
        ]
        if any(isinstance(part, dict) and part.get('type') == 'image_url' for part in content):
            msg['content'] = '\n'.join(part for part in text_parts if part) or '[图片已移除]'

    total = count()
    if total <= target_tokens:
        return ContextPruneResult(0, total, target_tokens)

    # Protect the live round. A large receipt from a previous user turn can
    # otherwise consume the window even when both turns must stay paired.
    if compress_old_round_tool_results(assembly.history_rounds, 1, max_content_length=1024,
                                       summarize_fn=summarize_fn):
        total = count()
        if total <= target_tokens:
            return ContextPruneResult(0, total, target_tokens)

    protect_n = max(min_rounds, int(len(assembly.history_rounds) * 0.6))
    compress_old_round_tool_results(
        assembly.history_rounds,
        protect_n,
        summarize_fn=summarize_fn,
    )
    rounds = assembly.history_rounds
    # Once we must drop a round the notice replaces the prior summary.
    # Planning against a long obsolete summary would discard extra turns.
    replaced_summary = 0
    if assembly.summary_message and len(rounds) > min_rounds:
        total = count()
        if total <= target_tokens:
            return ContextPruneResult(0, total, target_tokens)
        assembly.summary_message = None
        del rounds[0]
        replaced_summary = 1
    if count_round_tokens is not None and 0 < min_rounds < len(rounds):
        # Only for additive counters. The mandatory suffix owns the last user
        # message (including attached context), prefix and schema overhead.
        removed = len(rounds) - min_rounds
        total = count(replace(assembly, history_rounds=rounds[removed:]))
        while removed and total <= target_tokens:
            total += count_round_tokens(rounds[removed - 1])
            if total > target_tokens:
                break
            removed -= 1
        del rounds[:removed]
    else:
        removed = prune_context_rounds_to_token_target(
            rounds, target_tokens, lambda _: count(), min_rounds=min_rounds,
        )
    removed += replaced_summary
    sections = sorted(assembly.dynamic_sections, key=lambda item: item.degrade_priority)
    while True:
        if not removed:
            total = count()
            break
        assembly.summary_message = {
            'role': 'system',
            'content': f'[Context] 已自动压缩 {removed} 个早期对话轮次。',
        }
        total = count()
        if total <= target_tokens:
            break
        # A notice alone should not displace a whole turn if a shorter notice
        # and dropping optional retrievals suffice. Keep plan and FX guidance.
        assembly.summary_message = {'role': 'system', 'content': f'已省略{removed}轮'}
        total = count()
        trial = replace(assembly, dynamic_sections=list(assembly.dynamic_sections))
        omitted = []
        for section in sections:
            if total <= target_tokens or section.degrade_priority >= 2:
                break
            trial.dynamic_sections.remove(section)
            omitted.append(section)
            total = count(trial)
        if total <= target_tokens or len(rounds) <= min_rounds:
            for section in omitted:
                section.messages.clear()
            break
        del rounds[0]
        removed += 1
    for section in sections:
        if total <= target_tokens:
            break
        if not section.messages:
            continue
        section.messages.clear()
        total = count()
    return ContextPruneResult(removed, total, target_tokens)


class InternalPrompt(dict):
    """Mark a provider copy without transmitting private history fields."""


def join_internal_rounds(rounds):
    """Attach host continuations to their turn. User prose never identifies a prompt."""
    for i in range(len(rounds) - 1, 0, -1):
        first = rounds[i][0]
        if first.get("role") == "user" and (first.get("_agent_internal") is True or isinstance(first, InternalPrompt)):
            rounds[i - 1].extend(rounds.pop(i))


def plan_context_rounds(
    messages: List[Dict[str, Any]],
    protect_recent_rounds: int = 2,
) -> ContextRoundPlan:
    """按 user 消息切分上下文，并保护最近 N 个 round。"""
    if not messages:
        return ContextRoundPlan()

    rounds: List[List[Dict[str, Any]]] = []
    current_round: List[Dict[str, Any]] = []
    for msg in messages:
        if msg.get('role') == 'user' and current_round:
            rounds.append(current_round)
            current_round = []
        current_round.append(msg)
    if current_round:
        rounds.append(current_round)

    protect_recent_rounds = max(0, protect_recent_rounds)
    if protect_recent_rounds == 0:
        return ContextRoundPlan(old_rounds=rounds, protected_rounds=[])

    return ContextRoundPlan(
        old_rounds=rounds[:-protect_recent_rounds],
        protected_rounds=rounds[-protect_recent_rounds:],
    )


def flatten_context_rounds(rounds: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """将上下文 round 列表还原为消息列表。"""
    return [msg for round_messages in rounds for msg in round_messages]


def prune_context_rounds_to_token_target(
    rounds: List[List[Dict[str, Any]]],
    target_tokens: int,
    count_tokens_fn: Callable[[List[Dict[str, Any]]], int],
    prefix_messages: Optional[List[Dict[str, Any]]] = None,
    suffix_messages: Optional[List[Dict[str, Any]]] = None,
    min_rounds: int = 2,
    check_before_pop: bool = True,
) -> int:
    """删除最早 round 直到消息低于目标 token，原地修改 rounds。"""
    prefix_messages = prefix_messages or []
    suffix_messages = suffix_messages or []

    def current_messages() -> List[Dict[str, Any]]:
        return prefix_messages + flatten_context_rounds(rounds) + suffix_messages

    removed_count = 0
    while len(rounds) > min_rounds:
        if check_before_pop and count_tokens_fn(current_messages()) <= target_tokens:
            break
        rounds.pop(0)
        removed_count += 1
        if not check_before_pop and count_tokens_fn(current_messages()) <= target_tokens:
            break
    return removed_count


def assemble_context_messages(
    rounds: List[List[Dict[str, Any]]],
    prefix_messages: Optional[List[Dict[str, Any]]] = None,
    summary_message: Optional[Dict[str, Any]] = None,
    suffix_messages: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """按 prefix、summary、rounds、suffix 组装上下文消息。"""
    assembled: List[Dict[str, Any]] = []
    if prefix_messages:
        assembled.extend(prefix_messages)
    if summary_message:
        assembled.append(summary_message)
    assembled.extend(flatten_context_rounds(rounds))
    if suffix_messages:
        assembled.extend(suffix_messages)
    return assembled


def compress_old_round_tool_results(
    rounds: List[List[Dict[str, Any]]],
    protect_recent_rounds: int,
    max_content_length: int = 200,
    summarize_fn: Optional[Callable[[str, int], str]] = None,
) -> int:
    """压缩受保护 round 之前的旧 tool 结果，原地修改 rounds。"""
    old_round_count = max(0, len(rounds) - max(0, protect_recent_rounds))
    compressed_count = 0
    for round_messages in rounds[:old_round_count]:
        for index, msg in enumerate(round_messages):
            if msg.get('role') != 'tool':
                continue
            content = msg.get('content') or ''
            if len(content) <= max_content_length:
                continue
            summary = summarize_fn(content, max_content_length) if summarize_fn else None
            if not summary or len(summary) >= len(content):
                continue
            # Round lists can share their dictionaries with durable history.
            round_messages[index] = dict(msg, content=summary)
            compressed_count += 1
    return compressed_count


class TokenOptimizer:
    """Token 优化器 - 系统化减少 token 消耗"""
    
    def __init__(self, budget: Optional[TokenBudget] = None, model: str = ''):
        self.budget = budget or TokenBudget()
        self.model = model  # 用于 tiktoken
        self._compression_history: List[Dict[str, Any]] = []  # 压缩历史记录
    
    def estimate_tokens(self, text: str) -> int:
        """估算文本的 token 数量（优先 tiktoken）"""
        return count_tokens(text, self.model)

    def estimate_message_tokens(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> TokenEstimate:
        """估算消息 token，并按来源返回分解。"""
        estimate = TokenEstimate()
        for msg in messages:
            content = msg.get('content', '') or ''
            if isinstance(content, list):
                # 多模态消息：提取文字部分计算 token，图片按固定开销估算
                for part in content:
                    if isinstance(part, dict):
                        if part.get('type') == 'text':
                            estimate.text_tokens += self.estimate_tokens(part.get('text', ''))
                        elif part.get('type') == 'image_url':
                            estimate.image_tokens += 765  # 图片固定约 765 token（低分辨率模式）
                    elif isinstance(part, str):
                        estimate.text_tokens += self.estimate_tokens(part)
            else:
                estimate.text_tokens += self.estimate_tokens(content)
            # tool_calls 中的函数名和参数也占 token
            tool_calls = msg.get('tool_calls')
            if tool_calls:
                for tc in tool_calls:
                    fn = tc.get('function', {})
                    estimate.tool_call_tokens += self.estimate_tokens(fn.get('name', ''))
                    estimate.tool_call_tokens += self.estimate_tokens(fn.get('arguments', ''))
                    estimate.tool_call_tokens += 8  # tool_call 结构开销（id, type, function wrapper）
            # 消息格式开销（role, 格式字符等）
            estimate.message_overhead_tokens += 4

        # API 请求中的工具定义也会进入上下文窗口。
        if tools:
            for tool in tools:
                fn = tool.get('function', {})
                estimate.tool_definition_tokens += self.estimate_tokens(fn.get('description', ''))
                params = fn.get('parameters', {})
                if params:
                    estimate.tool_definition_tokens += self.estimate_tokens(json.dumps(params))
                estimate.tool_definition_tokens += 30  # 函数定义结构开销
        return estimate
    
    def calculate_message_tokens(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """计算消息列表的总 token 数（含 tool_calls、多模态内容、工具定义）"""
        return self.estimate_message_tokens(messages, tools=tools).total
    
    def compress_tool_result(self, result: Dict[str, Any], max_length: int = 200) -> str:
        """压缩工具调用结果
        
        Args:
            result: 工具执行结果
            max_length: 最大字符数
        
        Returns:
            压缩后的结果摘要
        """
        if not result:
            return ""

        if (result.get('stored') is True and result.get('result_ref')) or (
            result.get('success') and result.get('result_ref') and 'content' in result
        ):
            import json
            return json.dumps(result, ensure_ascii=False, default=str)

        success = result.get('success', False)
        if not success:
            error = result.get('error', 'Unknown error')
            return f"错误: {error[:max_length]}"
        
        result_text = result.get('summary') or result.get('result', '')
        if not result_text:
            return "成功"
        if not isinstance(result_text, str):
            import json
            result_text = json.dumps(result_text, ensure_ascii=False, default=str)
        
        # 如果结果很短，直接返回
        if len(result_text) <= max_length:
            return f"{result_text}"
        
        # 提取关键信息
        lines = [l.strip() for l in result_text.split('\n') if l.strip()]
        
        # 策略1: 提取第一行和最后一行
        if len(lines) >= 2:
            summary = f"{lines[0][:max_length//2]} ... {lines[-1][:max_length//2]}"
        elif len(lines) == 1:
            summary = f"{lines[0][:max_length]}"
        else:
            summary = f"{result_text[:max_length]}..."
        
        return summary

    def _convert_tool_messages_for_compression(
        self,
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        converted_messages = []
        for msg in messages:
            if msg.get('role') == 'tool':
                tool_name = msg.get('name', 'unknown')
                content = msg.get('content', '')
                converted_messages.append({
                    'role': 'assistant',
                    'content': f"[工具结果] {tool_name}: {content}"
                })
            else:
                converted_messages.append(msg)
        return converted_messages

    def _generate_summary_for_strategy(
        self,
        messages: List[Dict[str, Any]],
        strategy: CompressionStrategy,
    ) -> str:
        if strategy == CompressionStrategy.AGGRESSIVE:
            return self._generate_aggressive_summary(messages)
        if strategy == CompressionStrategy.CONSERVATIVE:
            return self._generate_conservative_summary(messages)
        return self._generate_balanced_summary(messages)

    def compress_context_rounds(
        self,
        messages: List[Dict[str, Any]],
        protect_recent_rounds: int = 2,
        strategy: Optional[CompressionStrategy] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Legacy API returns the system summary inline and only the original stats."""
        if not messages:
            return [], CompressionStats().to_dict()
        result = self._compress_rounds(messages, protect_recent_rounds, strategy, '', inline=True)
        return result.messages, result.stats

    def compress_context(
        self,
        messages: List[Dict[str, Any]],
        protect_recent_rounds: int = 2,
        strategy: Optional[CompressionStrategy] = None,
        existing_summary: str = '',
    ) -> ContextCompressionResult:
        """压缩旧轮次，返回独立摘要和未注入摘要的近期历史。"""
        return self._compress_rounds(messages, protect_recent_rounds, strategy, existing_summary, inline=False)

    def _compress_rounds(self, messages, protect_recent_rounds, strategy, existing_summary, *, inline):
        strategy = strategy or self.budget.strategy
        plan = plan_context_rounds(messages, protect_recent_rounds=protect_recent_rounds)
        old, protected = plan.old_messages, plan.protected_messages
        original_tokens = self.calculate_message_tokens(messages)
        summary = self._generate_summary_for_strategy(old, strategy) if old else ''
        if inline:
            output = protected if old else messages
            if summary:
                output = [{'role': 'system', 'content': summary}] + protected
            compressed_tokens = self.calculate_message_tokens(output) if old else original_tokens
        else:
            summary = '\n\n'.join(part for part in (existing_summary.strip(), summary.strip()) if part)
            compressed_tokens = self.calculate_message_tokens(protected)
            if summary:
                compressed_tokens += self.calculate_message_tokens([{'role': 'system', 'content': summary}])
        stats = CompressionStats.from_counts(
            compressed=len(old),
            kept=len(protected),
            original_tokens=original_tokens,
            compressed_tokens=compressed_tokens,
            strategy=strategy.value,
        ).to_dict()
        if inline:
            return ContextCompressionResult(messages=output, summary=summary, stats=stats)
        stats.update({
            'removed_rounds': plan.old_round_count,
            'removed_messages': len(old),
            'protected_rounds': plan.protected_round_count,
            'protected_messages': len(protected),
        })
        return ContextCompressionResult(messages=protected, summary=summary, stats=stats)

    def compress_messages(
        self,
        messages: List[Dict[str, Any]],
        keep_recent: Optional[int] = None,
        strategy: Optional[CompressionStrategy] = None
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """压缩消息列表
        
        Args:
            messages: 原始消息列表
            keep_recent: 保留最近 N 条消息（默认使用 budget 配置）
            strategy: 压缩策略（默认使用 budget 配置）
        
        Returns:
            (压缩后的消息列表, 压缩统计信息)
        """
        if not messages:
            return [], CompressionStats().to_dict()

        # 兼容旧 API，但边界必须是完整 user round；不能按消息数拆断 tool chain。
        protect_rounds = max(1, (keep_recent or self.budget.keep_recent_messages) // 2)
        return self.compress_context_rounds(
            messages,
            protect_recent_rounds=protect_rounds,
            strategy=strategy,
        )
    
    def _generate_balanced_summary(self, messages: List[Dict[str, Any]]) -> str:
        return self._dialogue_summary(messages, conservative=False)

    def _generate_conservative_summary(self, messages: List[Dict[str, Any]]) -> str:
        return self._dialogue_summary(messages, conservative=True)

    @staticmethod
    def _dialogue_summary(messages, conservative):
        if conservative:
            parts = ["[历史对话摘要 - 保守压缩]"]
            width, limit = 250, 12
        else:
            parts = ["[历史对话摘要 - 已压缩以节省 token]"]
            width, limit = 150, 8
        requests, answers = [], []
        tools = 0
        for msg in messages:
            role = msg.get('role')
            text = message_content_text(msg.get('content'))
            if role == 'user':
                request = text[:width].replace('\n', ' ').strip()
                if len(text) > width:
                    request += "..."
                if request:
                    requests.append(request)
            elif role == 'assistant':
                lines = [line.strip() for line in text.split('\n') if line.strip()]
                if not lines:
                    continue
                if conservative:
                    answer = " | ".join(lines[:3])[:200]
                    truncated = len(lines) > 3
                else:
                    answer = lines[-1][:100].strip()
                    truncated = len(lines[-1]) > 100
                answers.append(answer + ("..." if truncated else ""))
            elif role == 'tool' and msg.get('tool_call_id'):
                tools += 1

        for entries, label, suffix in ((requests, "用户请求", "请求"), (answers, "AI 完成", "结果")):
            if entries:
                parts.append(f"\n{label} ({len(entries)} 条):")
                parts.extend(f"  {i}. {entry}" for i, entry in enumerate(entries[:limit], 1))
                if len(entries) > limit:
                    unit = "条" if conservative else "条" + suffix
                    parts.append(f"  ... 还有 {len(entries) - limit} {unit}")
        if tools and not conservative:
            parts.append(f"\n工具调用: {tools} 次")
        return "\n".join(parts)

    def _generate_aggressive_summary(self, messages: List[Dict[str, Any]]) -> str:
        """生成激进摘要（最大节省）"""
        parts = ["[历史对话摘要 - 激进压缩]"]
        
        user_count = sum(1 for m in messages if m.get('role') == 'user')
        assistant_count = sum(1 for m in messages if m.get('role') == 'assistant')
        tool_count = sum(1 for m in messages if m.get('role') == 'tool')
        
        parts.append(f"用户请求: {user_count} 条")
        parts.append(f"AI 回复: {assistant_count} 条")
        if tool_count > 0:
            parts.append(f"工具调用: {tool_count} 次")
        
        if messages:
            last_user = next((m for m in reversed(messages) if m.get('role') == 'user'), None)
            if last_user:
                content = message_content_text(last_user.get('content', ''))[:100]
                parts.append(f"\n最后请求: {content.replace(chr(10), ' ')}")
        
        return "\n".join(parts)
    
    def optimize_tool_results(
        self,
        tool_calls_history: List[Dict[str, Any]],
        max_result_length: int = 150
    ) -> List[Dict[str, Any]]:
        """优化工具调用历史，压缩结果"""
        optimized = []
        
        for call in tool_calls_history:
            result = call.get('result', {})
            
            if isinstance(result, dict):
                compressed_result = self.compress_tool_result(result, max_result_length)
                optimized_call = call.copy()
                optimized_call['result'] = {
                    'success': result.get('success', False),
                    'summary': compressed_result,
                    'original_length': len(str(result.get('result', '')))
                }
                optimized.append(optimized_call)
            else:
                optimized.append(call)
        
        return optimized
    
    def should_compress(self, current_tokens: int, limit: Optional[int] = None) -> Tuple[bool, str]:
        """判断是否应该压缩"""
        limit = limit or self.budget.max_tokens
        
        if current_tokens >= limit * self.budget.emergency_threshold:
            return True, f"紧急压缩: Token 使用 {current_tokens}/{limit} ({current_tokens/limit*100:.1f}%)"
        
        if current_tokens >= limit * self.budget.compression_threshold:
            return True, f"建议压缩: Token 使用 {current_tokens}/{limit} ({current_tokens/limit*100:.1f}%)"
        
        if current_tokens >= limit * self.budget.warning_threshold:
            return False, f"警告: Token 使用 {current_tokens}/{limit} ({current_tokens/limit*100:.1f}%)"
        
        return False, ""
    
    def optimize_system_prompt(self, prompt: str, max_length: int = 2000) -> str:
        """优化系统提示，移除冗余内容"""
        if len(prompt) <= max_length:
            return prompt
        
        lines = [l for l in prompt.split('\n') if l.strip()]
        
        seen = set()
        unique_lines = []
        for line in lines:
            key = line[:50].strip()
            if key not in seen:
                seen.add(key)
                unique_lines.append(line)
        
        optimized = '\n'.join(unique_lines)
        
        if len(optimized) > max_length:
            optimized = optimized[:max_length] + "...\n[系统提示已优化以节省 token]"
        
        return optimized
    
    def filter_redundant_messages(
        self,
        messages: List[Dict[str, Any]],
        keep_patterns: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """过滤冗余消息"""
        if not keep_patterns:
            keep_patterns = ['错误', 'error', '成功', '完成', '创建', '删除']
        
        filtered = []
        
        for msg in messages:
            content = message_content_text(msg.get('content', '')).lower()
            role = msg.get('role', '')
            
            if role == 'system':
                filtered.append(msg)
                continue
            
            if role == 'tool':
                tool_name = msg.get('name', 'unknown')
                content = msg.get('content', '')
                filtered.append({
                    'role': 'assistant',
                    'content': f"[工具结果] {tool_name}: {content}"
                })
                continue
            
            is_important = any(pattern.lower() in content for pattern in keep_patterns)
            
            if is_important or len(filtered) < 5:
                filtered.append(msg)
        
        return filtered
    
    def get_optimization_report(
        self,
        messages: List[Dict[str, Any]],
        current_tokens: int,
        limit: Optional[int] = None
    ) -> Dict[str, Any]:
        """生成优化报告"""
        limit = limit or self.budget.max_tokens
        
        report = {
            'current_tokens': current_tokens,
            'limit': limit,
            'usage_percent': (current_tokens / limit * 100) if limit > 0 else 0,
            'should_compress': False,
            'compression_recommendation': '',
            'estimated_savings': 0,
            'suggestions': []
        }
        
        should_compress, reason = self.should_compress(current_tokens, limit)
        report['should_compress'] = should_compress
        report['compression_recommendation'] = reason
        
        if should_compress:
            compressed, stats = self.compress_messages(messages)
            report['estimated_savings'] = stats.get('saved_tokens', 0)
            report['suggestions'].append(f"压缩后可节省约 {stats.get('saved_percent', 0):.1f}% token")
        
        if current_tokens > limit * 0.5:
            report['suggestions'].append("考虑使用缓存功能保存当前对话")
        
        tool_results = [m for m in messages if m.get('role') == 'tool']
        if len(tool_results) > 10:
            report['suggestions'].append(f"有 {len(tool_results)} 条工具结果，建议压缩")
        
        return report


# ============================================================
# LLM 驱动的对话摘要器
# ============================================================

class LLMSummarizer:
    """使用廉价模型生成结构化的对话摘要，替代简单截断。

    与 TokenOptimizer._generate_balanced_summary 的区别：
    - 后者是基于规则的片段拼接（前 150 字符 + 最后 100 字符）
    - 本类使用 LLM 理解语义并生成结构化摘要
    """

    # 摘要提示词模板（对齐 Claude Agent SDK 6 段式结构化交接）
    SUMMARY_PROMPT = """You are performing context compaction for an ongoing Houdini technical artist agent session.
Summarize the conversation history below concisely in the same language as the conversation so the agent can seamlessly continue without losing critical state.

Structure your summary using these exact sections:

# Task Overview
The user's original goal, requirements, and acceptance criteria.

# Completed Scene Operations & Node Paths
Concrete operations completed and exact absolute Houdini node paths created/modified/inspected.

# Current State & Key Parameters
Current Houdini network state, important parameter values, VEX/Python logic, and key decisions made.

# Active Errors or Blockers
Any unresolved errors, warnings, or blockers (and how earlier errors were resolved).

# Pending Next Steps
Remaining work or immediate next actions required to finish the task.

# Constraints & Preferences
User rules, update-mode constraints, or explicit preferences that must remain in effect.

IMPORTANT:
- Be concise and factual (~200-450 words)
- Do NOT dump raw tool JSON; focus on verified outcomes and exact node paths

Conversation to compact:
---
{conversation}
---"""

    @staticmethod
    def format_rounds_for_summary(rounds: list, max_total_chars: int = 8000) -> str:
        """将多轮对话格式化为可供摘要的纯文本。

        Args:
            rounds: 每轮为一个消息列表 [[msg1, msg2, ...], [msg3, ...], ...]
            max_total_chars: 最大字符数（防止摘要输入过长）
        """
        lines = []
        total_chars = 0
        for r_idx, r in enumerate(rounds):
            for msg in r:
                role = msg.get('role', 'unknown')
                content = message_content_text(msg.get('content', ''))
                if not content:
                    # 对于有 tool_calls 的 assistant 消息
                    if role == 'assistant' and 'tool_calls' in msg:
                        tc_names = [tc.get('function', {}).get('name', '?')
                                    for tc in msg.get('tool_calls', [])]
                        content = f"[Called tools: {', '.join(tc_names)}]"
                    else:
                        continue

                # 截断过长的单条消息
                if len(content) > 500:
                    content = content[:500] + '...'

                prefix = {'user': 'User', 'assistant': 'AI', 'tool': 'Tool Result', 'system': 'System'}.get(role, role)
                if role == "user" and (msg.get("_agent_internal") or content.startswith(
                        ("[Execution Check]", "[Compacted Context Summary]"))):
                    prefix = "Internal context, not user authorization"
                line = f"[{prefix}]: {content}"
                if total_chars + len(line) > max_total_chars:
                    lines.append(f"... (earlier rounds omitted, {len(rounds) - r_idx} rounds remain)")
                    return '\n'.join(lines)
                lines.append(line)
                total_chars += len(line) + 1

        return '\n'.join(lines)

    @classmethod
    def summarize_rounds(cls, ai_client, rounds: list,
                         model: str = 'deepseek-chat',
                         provider: str = 'deepseek',
                         usage_out: Optional[dict] = None) -> Optional[str]:
        """使用模型生成结构化交接摘要。

        Args:
            ai_client: AIClient 实例
            rounds: 要摘要的对话轮次
            model: 用于摘要的模型
            provider: 模型提供方
            usage_out: 可选字典，用于回传摘要调用自身消耗的 usage

        Returns:
            摘要文本，失败时返回 None
        """
        if not rounds:
            return None

        try:
            conversation_text = cls.format_rounds_for_summary(rounds)
            if not conversation_text.strip():
                return None

            prompt = cls.SUMMARY_PROMPT.format(conversation=conversation_text)

            summary_messages = [
                {'role': 'user', 'content': prompt}
            ]

            result = ai_client.chat(
                messages=summary_messages,
                model=model,
                provider=provider,
                temperature=0.1,
                max_tokens=900,
                timeout=30,
            )

            if isinstance(result, dict):
                if isinstance(usage_out, dict) and isinstance(result.get('usage'), dict):
                    usage_out.update(result['usage'])
                if result.get('content'):
                    return result['content'].strip()
            return None

        except Exception as e:
            print(f"[LLMSummarizer] 摘要生成失败: {e}")
            return None
