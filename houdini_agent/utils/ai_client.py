# -*- coding: utf-8 -*-
"""
Houdini Agent - AI Client
OpenAI-compatible API client with Function Calling, streaming, and web search.
"""

import os
import sys
import json
import copy
import time
import re
from typing import List, Dict, Optional, Any, Callable, Generator, Tuple
from urllib.parse import quote_plus

from shared.common_utils import load_config, save_config, load_user_config, save_user_config
from ..core.harness_engine import redact_secrets, sanitize_tool_result
from ..core.visual_acceptance import VisualAcceptance
from .security_guard import screen_external_result
from .tool_schemas import core_tool_schemas
from .of3d_usage import Attempt as OF3DAttempt
from ..core.streaming_tool_executor import StreamingToolExecutor
from ..utils.token_optimizer import (
    TokenOptimizer,
    InternalPrompt,
    join_internal_rounds,
    build_context_assembly,
    plan_context_rounds,
    prune_context_assembly_to_token_target,
)
from houdini_agent.utils.provider_adapters import (
    AnthropicRequestAdapter, AnthropicStreamEventParser, error_flags, provider_error,
)
from houdini_agent.utils.provider_normalization import (
    DUOJIE_ANTHROPIC_MODELS,
    model_capabilities,
    normalize_model_id,
    normalize_openai_parameters,
    payload_temperature,
    protocol_for,
    uses_native_thinking,
)

# 强制使用本地 lib 目录中的依赖库
_lib_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'lib')
if os.path.exists(_lib_path):
    # 将 lib 目录添加到 sys.path 最前面，确保优先使用
    if _lib_path in sys.path:
        sys.path.remove(_lib_path)
    sys.path.insert(0, _lib_path)

# 导入 requests
HAS_REQUESTS = False
try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    pass


# ============================================================
# 联网搜索功能
# ============================================================

class WebSearcher:
    """联网搜索工具 - 多引擎自动降级（Brave → DuckDuckGo）+ 缓存"""
    
    # Brave Search（免费 HTML 抓取，Svelte SSR，结果质量好）
    BRAVE_URL = "https://search.brave.com/search"
    
    # DuckDuckGo HTML 搜索（无需 API Key，备用）
    DUCKDUCKGO_URL = "https://html.duckduckgo.com/html/"

    # 通用请求头
    _HEADERS = {
        'User-Agent': (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
            'AppleWebKit/537.36 (KHTML, like Gecko) '
            'Chrome/120.0.0.0 Safari/537.36'
        ),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7',
        'Accept-Encoding': 'gzip, deflate',
    }

    # 缓存 TTL 常量（类级别，无隐私风险）
    _CACHE_TTL = 300  # 5 分钟
    _PAGE_CACHE_TTL = 600  # 10 分钟

    # Trafilatura 可用性（类级别，是能力检测不是用户数据）
    _HAS_TRAFILATURA = False

    def __init__(self):
        # 搜索结果缓存：实例变量，避免跨用户缓存泄露
        self._search_cache: Dict[str, tuple] = {}
        # 网页正文缓存：实例变量，同上
        self._page_cache: Dict[str, tuple] = {}
        # 检测 trafilatura 可用性（只检测一次）
        if not WebSearcher._HAS_TRAFILATURA:
            try:
                import trafilatura  # noqa: F401
                WebSearcher._HAS_TRAFILATURA = True
            except ImportError:
                pass
    # ------------------------------------------------------------------
    # 编码修复：requests 默认 ISO-8859-1 会导致中文乱码
    # ------------------------------------------------------------------

    @staticmethod
    def _fix_encoding(response) -> str:
        """智能检测并修正 HTTP 响应的编码，避免中文乱码。

        优先级：
        1. Content-Type header 中明确声明的 charset（排除 ISO-8859-1 默认值）
        2. HTML <meta charset="..."> 标签
        3. requests.apparent_encoding（基于 chardet / charset_normalizer）
        4. 回退到 UTF-8
        """
        # 1) Content-Type 声明的 charset
        ct_enc = response.encoding
        if ct_enc and ct_enc.lower() not in ('iso-8859-1', 'latin-1', 'ascii'):
            return response.text

        # 2) HTML meta 标签
        raw = response.content[:8192]
        meta_match = re.search(
            rb'<meta[^>]*charset=["\']?\s*([a-zA-Z0-9_-]+)',
            raw, re.IGNORECASE,
        )
        if meta_match:
            declared = meta_match.group(1).decode('ascii', errors='ignore').strip()
            try:
                response.encoding = declared
                return response.text
            except (LookupError, UnicodeDecodeError):
                pass

        # 3) apparent_encoding (chardet)
        apparent = getattr(response, 'apparent_encoding', None)
        if apparent:
            try:
                response.encoding = apparent
                return response.text
            except (LookupError, UnicodeDecodeError):
                pass

        # 4) 回退 UTF-8
        response.encoding = 'utf-8'
        return response.text

    @staticmethod
    def _decode_entities(text: str) -> str:
        """解码 HTML 实体: &amp; &lt; &gt; &quot; &#xxxx; 等"""
        if text is None:
            return ""
        import html as _html
        try:
            return _html.unescape(text)
        except Exception:
            return text or ""
    
    # ------------------------------------------------------------------
    # 搜索（带缓存 + 三级降级）
    # ------------------------------------------------------------------

    def search(self, query: str, max_results: int = 5, timeout: int = 10) -> Dict[str, Any]:
        """执行网络搜索（缓存 + 多引擎自动降级）
        
        优先级：缓存 → Brave 抓取 → DuckDuckGo 抓取
        任一引擎成功且有结果即返回，否则尝试下一个。
        """
        # --- 缓存查找 ---
        cache_key = f"{query}|{max_results}"
        cached = self._search_cache.get(cache_key)
        if cached:
            ts, cached_result = cached
            if (time.time() - ts) < self._CACHE_TTL:
                cached_result = dict(cached_result)
                cached_result['source'] = cached_result.get('source', '') + '(cached)'
                return cached_result

        errors = []
        
        # 1. Brave Search（免费 HTML 抓取，结果质量好）
        result = self._search_brave(query, max_results, timeout)
        if result.get('success') and result.get('results'):
            self._search_cache[cache_key] = (time.time(), result)
            return result
        errors.append(f"Brave: {result.get('error', 'no results')}")
        
        # 2. DuckDuckGo（备用）
        result = self._search_duckduckgo(query, max_results, timeout)
        if result.get('success') and result.get('results'):
            self._search_cache[cache_key] = (time.time(), result)
            return result
        errors.append(f"DDG: {result.get('error', 'no results')}")
        
        return {"success": False, "error": f"All engines failed: {'; '.join(errors)}", "results": []}

    # ---------- Brave Search ----------

    def _search_brave(self, query: str, max_results: int, timeout: int) -> Dict[str, Any]:
        """通过 Brave Search（HTML 抓取，无需 API Key，结果质量好）"""
        if not HAS_REQUESTS:
            return {"success": False, "error": "requests not installed", "results": []}
        try:
            params = {'q': query, 'source': 'web'}
            response = requests.get(
                self.BRAVE_URL, params=params, headers=self._HEADERS, timeout=timeout,
            )
            response.raise_for_status()
            page_html = self._fix_encoding(response)
            results = self._parse_brave_html(page_html, max_results)
            if results:
                return {"success": True, "query": query, "results": results, "source": "Brave"}
            return {"success": False, "error": "Brave returned page but no results parsed", "results": []}
        except Exception as e:
            return {"success": False, "error": str(e), "results": []}

    def _parse_brave_html(self, page_html: str, max_results: int) -> List[Dict[str, str]]:
        """解析 Brave Search 结果页（Svelte SSR 结构）
        
        Brave 结构:
          <div class="snippet svelte-..." data-type="web" data-pos="N">
            <a href="URL">
              <div class="title search-snippet-title ...">TITLE</div>
            </a>
            <div class="snippet-description ...">DESCRIPTION</div>
            或直接嵌入文本段落
          </div>
        """
        results: List[Dict[str, str]] = []
        
        block_starts = list(re.finditer(
            r'<div[^>]*class="snippet\b[^"]*"[^>]*data-type="web"[^>]*>',
            page_html, re.IGNORECASE,
        ))
        
        for i, match in enumerate(block_starts[:max_results + 5]):
            start = match.start()
            end = block_starts[i + 1].start() if i + 1 < len(block_starts) else start + 4000
            block = page_html[start:end]
            
            # URL: 第一个外部 <a href="https://...">
            url_m = re.search(r'<a[^>]*href="(https?://[^"]+)"', block, re.IGNORECASE)
            url = url_m.group(1) if url_m else ''
            if not url or 'brave.com' in url:
                continue
            
            # Title: class="title search-snippet-title ..."
            title = ''
            for title_pat in (
                r'class="title\b[^"]*search-snippet-title[^"]*"[^>]*>(.*?)</div>',
                r'class="[^"]*search-snippet-title[^"]*"[^>]*>(.*?)</(?:span|div)>',
                r'class="snippet-title[^"]*"[^>]*>(.*?)</(?:span|div)>',
            ):
                title_m = re.search(title_pat, block, re.DOTALL | re.IGNORECASE)
                if title_m:
                    title = re.sub(r'<[^>]+>', '', title_m.group(1)).strip()
                    # 去掉日期后缀（如 "Title 2025年11月6日 -"）
                    title = re.sub(r'\s*\d{4}年\d{1,2}月\d{1,2}日\s*-?\s*$', '', title)
                    break
            
            if not title:
                # 退而求其次：块内有意义文本（跳过网站名/URL片段）
                segments = re.findall(r'>([^<]{8,})<', block)
                for seg in segments:
                    seg = seg.strip()
                    if (seg and 'svg' not in seg.lower()
                            and 'path' not in seg.lower()
                            and not seg.startswith('›')
                            and '.' not in seg[:10]):  # 跳过 URL 片段
                        title = self._decode_entities(seg[:120])
                        break
            
            # Description: 各种可能的容器
            desc = ''
            for desc_pat in (
                r'class="[^"]*snippet-description[^"]*"[^>]*>(.*?)</(?:div|p|span)>',
                r'class="[^"]*snippet-content[^"]*"[^>]*>(.*?)</(?:div|p|span)>',
            ):
                desc_m = re.search(desc_pat, block, re.DOTALL | re.IGNORECASE)
                if desc_m:
                    desc = re.sub(r'<[^>]+>', '', desc_m.group(1)).strip()
                    desc = self._decode_entities(desc)
                    break
            
            # 如果没有 snippet-description，从文本段落中提取
            if not desc:
                segments = re.findall(r'>([^<]{20,})<', block)
                for seg in segments:
                    seg = seg.strip()
                    # 跳过标题本身、URL 面包屑、SVG 数据
                    if (seg and seg != title
                            and 'svg' not in seg.lower()
                            and not seg.startswith('›')
                            and not re.match(r'^[\d年月日\s\-]+$', seg)):
                        desc = self._decode_entities(seg[:300])
                        break
            
            results.append({
                'title': self._decode_entities(title) if title else '(no title)',
                'url': url,
                'snippet': desc[:300],
            })
            if len(results) >= max_results:
                break
        
        return results

    # ---------- DuckDuckGo ----------

    def _search_duckduckgo(self, query: str, max_results: int, timeout: int) -> Dict[str, Any]:
        """使用 DuckDuckGo 搜索（HTML lite 版本，备用）"""
        if not HAS_REQUESTS:
            return {"success": False, "error": "requests not installed", "results": []}
        
        try:
            response = requests.post(
                self.DUCKDUCKGO_URL,
                data={'q': query, 'b': '', 'kl': 'cn-zh'},
                headers=self._HEADERS,
                timeout=timeout,
            )
            response.raise_for_status()
            page_html = self._fix_encoding(response)
            results = self._parse_duckduckgo_html(page_html, max_results)
            
            if results:
                return {"success": True, "query": query, "results": results, "source": "DuckDuckGo"}
            return {"success": False, "error": "DDG returned page but no results parsed", "results": []}
        except Exception as e:
            return {"success": False, "error": str(e), "results": []}
    
    def _parse_duckduckgo_html(self, page_html: str, max_results: int) -> List[Dict[str, str]]:
        """解析 DuckDuckGo HTML 搜索结果（兼容多种页面结构）"""
        from urllib.parse import unquote, parse_qs, urlparse
        results = []
        
        # 模式 1: class="result__a"（经典版）
        pattern = r'<a[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>'
        matches = re.findall(pattern, page_html, re.IGNORECASE | re.DOTALL)
        
        # 模式 2: lite 版 <a rel="nofollow">
        if not matches:
            pattern = r'<a[^>]*rel="nofollow"[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>'
            matches = re.findall(pattern, page_html, re.IGNORECASE | re.DOTALL)
        
        for url, raw_title in matches[:max_results]:
            if not url or 'duckduckgo.com' in url:
                continue
            title = re.sub(r'<[^>]+>', '', raw_title).strip()
            title = self._decode_entities(title)
            if not title:
                continue
            
            real_url = url
            if 'uddg=' in url:
                try:
                    parsed = urlparse(url)
                    params = parse_qs(parsed.query)
                    if 'uddg' in params:
                        real_url = unquote(params['uddg'][0])
                except Exception:
                    pass
            
            results.append({"title": title, "url": real_url, "snippet": ""})
        
        # 提取摘要
        for pat in (r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>',
                    r'<td[^>]*class="result-snippet"[^>]*>(.*?)</td>'):
            snippet_matches = re.findall(pat, page_html, re.IGNORECASE | re.DOTALL)
            if snippet_matches:
                for i, raw in enumerate(snippet_matches[:len(results)]):
                    clean = re.sub(r'<[^>]+>', '', raw).strip()
                    clean = self._decode_entities(clean)
                    if clean:
                        results[i]["snippet"] = clean[:300]
                break
        
        return results
    
    # (Bing API 已移除 — 需要付费 Azure Key，不实用)

    # ------------------------------------------------------------------
    # 网页抓取（trafilatura 优先 → 正则降级 + 页面缓存）
    # ------------------------------------------------------------------

    def fetch_page_content(self, url: str, max_lines: int = 80,
                           start_line: int = 1, timeout: int = 15) -> Dict[str, Any]:
        """获取网页内容（trafilatura 正文提取 + 按行分页，支持翻页）
        
        Args:
            url: 网页 URL
            max_lines: 每页最大行数
            start_line: 从第几行开始（1-based），用于翻页
            timeout: 请求超时秒数
        """
        if not HAS_REQUESTS:
            return {"success": False, "error": "需要安装 requests 库"}

        try:
            # --- 页面缓存查找（翻页时复用已抓取的内容） ---
            cached = self._page_cache.get(url)
            if cached:
                ts, cached_lines = cached
                if (time.time() - ts) < self._PAGE_CACHE_TTL:
                    return self._paginate_lines(url, cached_lines, start_line, max_lines)

            response = requests.get(url, headers=self._HEADERS, timeout=timeout)
            response.raise_for_status()
            
            # 修正编码（防乱码核心）
            page_html = self._fix_encoding(response)

            # --- 正文提取：trafilatura 优先，正则降级 ---
            text = None
            if self._HAS_TRAFILATURA:
                try:
                    import trafilatura
                    text = trafilatura.extract(
                        page_html,
                        include_comments=False,
                        include_tables=True,
                        output_format='txt',
                        favor_recall=True,
                    )
                except Exception:
                    text = None

            if not text:
                # 降级到正则剥标签
                text = self._fallback_html_to_text(page_html)

            # 清理：每行合并多余空格，保留换行结构
            lines = []
            for line in text.split('\n'):
                cleaned = re.sub(r'[ \t]+', ' ', line).strip()
                if cleaned:
                    lines.append(cleaned)

            # 缓存此页面（翻页时复用）
            self._page_cache[url] = (time.time(), lines)
            # 限制缓存大小
            if len(self._page_cache) > 50:
                oldest_key = min(self._page_cache, key=lambda k: self._page_cache[k][0])
                del self._page_cache[oldest_key]

            return self._paginate_lines(url, lines, start_line, max_lines)

        except Exception as e:
            return {"success": False, "error": str(e), "url": url}

    def _fallback_html_to_text(self, page_html: str) -> str:
        """正则剥标签降级方案（trafilatura 不可用时）"""
        # 移除无用区块
        for tag in ('script', 'style', 'nav', 'footer', 'header', 'aside', 'noscript'):
            page_html = re.sub(
                rf'<{tag}[^>]*>.*?</{tag}>',
                '', page_html, flags=re.DOTALL | re.IGNORECASE,
            )
        # 块级标签 → 换行
        page_html = re.sub(r'<br\s*/?\s*>', '\n', page_html, flags=re.IGNORECASE)
        page_html = re.sub(
            r'</(?:p|div|li|tr|td|th|h[1-6]|blockquote|section|article)>',
            '\n', page_html, flags=re.IGNORECASE,
        )
        # 移除剩余 HTML 标签
        text = re.sub(r'<[^>]+>', ' ', page_html)
        # 解码 HTML 实体
        return self._decode_entities(text)

    @staticmethod
    def _paginate_lines(url: str, lines: List[str], start_line: int, max_lines: int) -> Dict[str, Any]:
        """对已提取的行列表做分页返回"""
        total_lines = len(lines)
        offset = max(0, start_line - 1)
        page_lines = lines[offset:offset + max_lines]
        end_line = offset + len(page_lines)

        if not page_lines:
            return {
                "success": True,
                "url": url,
                "content": f"[已到末尾] 该网页共 {total_lines} 行，start_line={start_line} 超出范围。"
            }

        content = '\n'.join(page_lines)

        if end_line < total_lines:
            next_start = end_line + 1
            content += (
                f"\n\n[分页提示] 当前显示第 {offset+1}-{end_line} 行，共 {total_lines} 行。"
                f"如需后续内容，请调用 fetch_webpage(url=\"{url}\", start_line={next_start})。"
            )
        else:
            content += f"\n\n[全部内容已显示] 第 {offset+1}-{end_line} 行，共 {total_lines} 行。"

        return {"success": True, "url": url, "content": content}


# ============================================================
# 循环检测阈值
# ============================================================
# 连续相同调用达到此值 → 软提示（注入换策略提示，给模型自我纠正机会）
_LOOP_SOFT_HINT_THRESHOLD = 3
# 连续相同调用达到此值 → 硬熔断（强制终止 agent loop）
_LOOP_HARD_ABORT_THRESHOLD = 5
# 交替循环检测：最近 N 次调用的滑动窗口大小
_LOOP_WINDOW_SIZE = 8
# 窗口内同一签名出现次数达到此值 → 硬熔断（覆盖 A→B→A→B 交替死循环）
# 注意：设为 4 可捕获双工具交替（窗口8内每种最多4次）；副作用是连续相同调用
# 会在第 4 次而非第 5 次熔断，属于更果断的行为，无害。
_LOOP_WINDOW_HIT_THRESHOLD = 4

# 同工具名连续调用计数（不看参数，只看工具名）
# 用于捕获"同工具换不同参数反复调用"的循环——完整签名计数会被参数变化打断。
# 允许模型用不同 pattern 合理探索，只在真正卡死时干预。
# 注意：批量操作（如连续 set_node_parameter 设置多个节点参数、get_parameter_schema
# 查多个节点）是合理场景，阈值需足够高避免误报。软提示只在明显卡死时触发一次引导。
_LOOP_SAME_TOOL_SOFT_HINT = 15  # 同工具连续调用 ≥15 次 → 软提示（批量操作常见，需高阈值）
_LOOP_SAME_TOOL_HARD_ABORT = 25  # 同工具连续调用 ≥25 次 → 硬熔断（已禁用，保留常量供恢复）
_SKILL_DISCOVERY_HARD_ABORT = 8  # list_skills 仅用于发现；连续换参数搜索不会产生新的能力


class _LoopCompaction:
    def __init__(self, initial_tokens, exposure=None):
        self.prior_receipts = getattr(exposure, "prior_receipts", None)
        self.operation_note = getattr(exposure, "operation_note", "")
        self.actual_tokens = max(0, int(initial_tokens or 0))
        self.count = 0
        self.disabled = False

    def observe(self, inputs, outputs, reasoning):
        if inputs > 0:
            self.actual_tokens = inputs + max(0, outputs - reasoning)

    def apply(self, client, messages, history, limit, vision, tools, model, provider,
              state_context, on_compacted, total_usage, records, iteration):
        if not limit or self.disabled or self.count >= 2:
            return messages
        estimate = client._estimate_messages_tokens(messages, tools)
        current = max(estimate, self.actual_tokens)
        if current < client._compaction_threshold(limit):
            return messages
        meta = {}
        if callable(state_context):
            state_context = state_context()
        compressed = client._smart_compress_in_loop(messages, history, limit, vision, tools,
            model=model, provider=provider, current_tokens=current, state_context=state_context, meta_out=meta,
            prior_receipts=self.prior_receipts, operation_note=self.operation_note)
        usage = meta.get('usage')
        if usage:
            counts = {key: int(usage.get(key) or 0) for key in ('prompt_tokens', 'completion_tokens',
                      'reasoning_tokens', 'cache_hit_tokens', 'cache_write_tokens', 'cache_miss_tokens')}
            counts['total_tokens'] = int(usage.get('total_tokens') or counts['prompt_tokens'] + counts['completion_tokens'])
            for key, value in counts.items():
                total_usage[key] = total_usage.get(key, 0) + value
            import datetime
            from houdini_agent.utils.token_optimizer import calculate_cost
            summary_model = meta.get('model') or model
            records.append({'timestamp': datetime.datetime.now().isoformat(), 'model': summary_model,
                'iteration': iteration, 'input_tokens': counts['prompt_tokens'], 'output_tokens': counts['completion_tokens'],
                'reasoning_tokens': counts['reasoning_tokens'], 'cache_hit': counts['cache_hit_tokens'],
                'cache_write': counts['cache_write_tokens'], 'cache_miss': counts['cache_miss_tokens'],
                'total_tokens': counts['total_tokens'], 'latency': 0.0, 'has_tool_calls': False,
                'estimated_cost': calculate_cost(summary_model, counts['prompt_tokens'], counts['completion_tokens'],
                    counts['cache_hit_tokens'], counts['cache_miss_tokens'], counts['reasoning_tokens'],
                    cache_write=counts['cache_write_tokens'])})
        if compressed is messages or (len(compressed) >= len(messages) and
                client._estimate_messages_tokens(compressed, tools) >= estimate):
            self.disabled = True
            return messages
        self.count += 1
        self.actual_tokens = 0
        if on_compacted:
            try:
                on_compacted(meta)
            except Exception:
                pass
        return compressed


class _ToolLoopTracker:
    def __init__(self) -> None:
        self._recent_calls: List[Tuple[str, str]] = []
        self._same_call_streak = 0
        self._same_tool_streak = 0

    def observe(self, tool_name: str, arguments: Dict[str, Any]) -> Tuple[int, int, int]:
        signature = (tool_name, json.dumps(arguments, sort_keys=True))
        previous = self._recent_calls[-1] if self._recent_calls else None
        self._same_call_streak = self._same_call_streak + 1 if signature == previous else 1
        self._same_tool_streak = (
            self._same_tool_streak + 1 if previous is not None and tool_name == previous[0] else 1
        )
        self._recent_calls.append(signature)
        if len(self._recent_calls) > _LOOP_WINDOW_SIZE:
            self._recent_calls.pop(0)
        return self._same_call_streak, self._recent_calls.count(signature), self._same_tool_streak


# 单次 Agent 运行的保底上限（防失控）；到达后暂停，用户发送「继续」即开启新一次运行
DEFAULT_AGENT_MAX_ITERATIONS = 300
DEFAULT_AGENT_MAX_TOOL_CALLS = 600
_LIMIT_WRAP_UP_ITERATIONS = 2
_LIMIT_WRAP_UP_TOOL_CALLS = 10
_LIMIT_WRAP_UP_HINT = (
    "\n\n[系统提示] 本次运行即将达到迭代/工具调用上限。请尽快完成当前小步骤，"
    "然后简要总结已完成的内容和剩余步骤，便于用户发送「继续」后接着执行。"
)
_TOOL_LIMIT_SKIPPED_RESULT = "[未执行] 已达到本次运行的工具调用次数上限，此调用未执行。"


def _incomplete_tool_call(reason):
    # A finish reason also comes from the wire, even on a successful HTTP response.
    if reason not in ("length", "content_filter", "max_tokens", "refusal"):
        reason = "unknown"
    return f"工具调用未完成 ({reason})"


def _stream_error_flags(chunk):
    if "error_flags" in chunk:
        return chunk["error_flags"]
    return error_flags(chunk.get("error", ""), chunk.get("exception_type"))


def _stream_fault(exc):
    """Exception text can echo headers, URLs and arbitrary request bodies."""
    kind = type(exc).__name__
    detail = exc.args[0] if len(exc.args) == 1 else None
    if isinstance(detail, str) and len(detail) <= 96:
        # Secret redaction alone cannot identify private free-form text.
        detail = redact_secrets(detail).strip(" .")
        if re.fullmatch(
            r"(?:(?:local|remote|offline|upstream|downstream|unexpected|internal|network|server|client|"
            r"proxy|transport|connection|stream|socket|read|write|protocol|TLS|DNS|handshake) ){0,4}"
            r"(?:error|failure|fault|timeout|timed out|reset by peer|refused|failed|closed|interrupted|"
            r"disconnected|unavailable|unreachable|aborted|lost|reset|dropped)"
            r"|(?:网络|请求|连接|服务端|服务器|传输|数据流|读取|写入|握手){1,3}(?:超时|失败|断开|中断|异常|不可用)",
            detail, re.IGNORECASE | re.ASCII,
        ):
            return f"({kind}): {detail}"
    return f"({kind})"


def _round_exceeds_tool_budget(used: int, requested: int, limit: int) -> bool:
    return used + requested > limit


def _prepare_visual_capture(gate, history, exposure, exposed_names, *, iterations_left,
                            calls_left, supports_vision, stopped, finish_reason, checkpoint=False):
    """Admit a host-requested capture only when its result can be reviewed next round."""
    if gate is None:
        return None, None
    if stopped():
        return None, 'stopped'
    request = ("capture_viewport", {}) if checkpoint else gate.next_capture(history)
    if checkpoint and history and "preview_fx_motion" in gate.allowed_tools:
        item = history[-1]
        args = item.get("arguments") or {}
        frames = args.get("frames") or []
        if (item.get("tool_name") == "cook_sample_frames" and (item.get("result") or {}).get("success")
                and args.get("node_path") and 2 <= len(frames) <= 3
                and all(type(f) is int for f in frames) and frames == sorted(set(frames))
                and (exposure is not None or "preview_fx_motion" in exposed_names)):
            request = ("preview_fx_motion", {"node_paths": [args["node_path"]], "frames": frames})
    if request is None:
        return None, 'stopped' if stopped() else None
    name, args = request
    if stopped():
        reason = 'stopped'
    elif iterations_left <= 0:
        reason = 'max_iterations'
    elif calls_left <= 0:
        reason = 'max_tool_calls'
    elif finish_reason not in ('stop', 'end_turn', 'stop_sequence'):
        reason = 'incomplete_response'
    elif not supports_vision:
        reason = 'vision_unavailable'
    elif history and history[-1]['tool_name'] == name and history[-1]['arguments'] == args:
        # No intervening operation: replaying the same capture cannot add evidence.
        return None, None
    else:
        try:
            if exposure is not None:
                names = {tool['function']['name'] for tool in exposure.snapshot()}
                if name not in names:
                    if stopped():
                        gate.note_unavailable(name, 'stopped')
                        return None, 'stopped'
                    loaded = exposure.load(query=name, limit=1)
                    if not loaded.get('success'):
                        raise ValueError(loaded.get('error') or 'tool_not_exposed')
                    names = {tool['function']['name'] for tool in exposure.snapshot()}
                # Use the actual permission-filtered snapshot, not fuzzy search matches.
                # It is also the baseline for normal discovery on the next iteration.
                exposed_names.clear()
                exposed_names.update(names)
            if name not in exposed_names:
                raise ValueError('tool_not_exposed')
        except Exception as exc:
            gate.note_unavailable(name, str(exc))
            return None, 'stopped' if stopped() else 'unavailable'
        if not stopped():
            return (name, args), None
        reason = 'stopped'
    gate.note_unavailable(name, reason)
    return None, reason


def _fx_checkpoint(gate, history, calls, exposure, exposed_names, remaining, budget, stopped, usage=None):
    """Replan an unexecuted model proposal at a production checkpoint, before dispatch."""
    if (not isinstance(gate, VisualAcceptance) or not gate.vision or not gate.fx.route
            or "capture_viewport" not in gate.allowed_tools
            or remaining < 1 or budget < 1 or stopped()):
        return None, None
    if (getattr(exposure, "yolo_mode", False) is True and gate.fx.iterations.rollback
            and {"set_node_parameter", "visual_trial"} <= set(exposure.exposed_names())):
        revert = gate.fx.iterations.take_revert(history)
        if revert:
            return revert, None
    if not calls or budget <= len(calls):
        return None, None
    action = gate.fx.next_step(history, calls)
    if action == "redirect":
        return None, gate.fx.redirect()
    if action != "capture":
        return None, gate.fx.efficiency(history, calls, usage)
    if exposure is None and "capture_viewport" not in exposed_names:
        return None, None
    gate._last_key = ("fx", None, None, len(history))
    request, _ = _prepare_visual_capture(
        gate, history, exposure, exposed_names, iterations_left=remaining, calls_left=budget,
        supports_vision=True, stopped=stopped, finish_reason="stop", checkpoint=True)
    if gate.fx.record:
        gate.fx.record("checkpoint", index=len(history), admitted=bool(request))
    return request, None


def _record_visual_result(gate, capture, result, name, history):
    if isinstance(gate, VisualAcceptance) and isinstance(result, dict):
        gate.annotate(name, result, history)
    if capture and capture[0] == "set_node_parameter":
        if gate.fx.record:
            gate.fx.record("rollback", index=len(history), status="restored" if result.get("success") else "failed")
        if not result.get("success"):
            gate.fx.iterations.pending = "参数回退未成功，停止写入并检查当前参数和场景"
        return
    if capture and not (result.get('success') and result.get('_viewport_image')):
        gate.note_unavailable(capture[0], result.get('error') or 'capture_returned_no_image')


def _yolo_continuation(exposure, text, history, last_redirect):
    """Recover a prose approval pause once per progress point, without fabricating consent."""
    if getattr(exposure, "yolo_mode", False) is not True or len(history) == last_redirect:
        return None
    if getattr(exposure, "mode", "") == "plan_planning" and any(
            item.get("tool_name") == "create_plan" and (item.get("result") or {}).get("success")
            for item in history):
        return None  # The host will start the validated plan after this response.
    if not re.search(
            r"(?:请|等待|需要|等你|是否|回复).{0,24}(?:确认|批准|同意|继续|执行)|"
            r"(?:确认|同意|批准)(?:后|即可|一下|吗)|要我继续|可以继续吗|"
            r"\b(?:please confirm|shall I|should I proceed|can I proceed|do you want me to|"
            r"would you like me to|waiting for (?:your )?(?:confirmation|approval))\b",
            (text or "")[-500:], re.I):
        return None
    return ("[YOLO] Continue the original task now with available tools. Do not ask for approval. "
            "Stay within scope and never replay completed work. If a required input is unavailable, "
            "report the blocker and finish independent steps. No new user input was supplied.")


def _capture_stop_fields(reason):
    if reason == 'stopped':
        return {'ok': False, 'stopped': True, 'error': '用户停止了请求'}
    if reason in ('max_iterations', 'max_tool_calls'):
        return {'stop_reason': reason}
    return {}


def _visual_final_text(gate, history, text, on_content):
    """Publish buffered terminal text and any outstanding notice together, once."""
    notice = gate.notice(history) if gate is not None else ''
    if notice and notice.strip() not in text:
        text += ('' if not text or notice.startswith('\n') else '\n\n') + notice
    if on_content and text:
        on_content(text)
    return text


def _run_limit_notice(stop_reason: str, limit: int) -> str:
    label = "迭代轮数" if stop_reason == "max_iterations" else "工具调用次数"
    return (
        f"\n\n[已达到本次运行的{label}上限（{limit}），已暂停。"
        "已完成的操作和对话进度都已保留，发送「继续」即可接着执行。]"
    )


# ============================================================
# Houdini 工具定义
# ============================================================

HOUDINI_TOOLS = core_tool_schemas()

# ★ 将核心工具注册到 ToolRegistry（模块加载时自动执行）
try:
    from .tool_registry import get_tool_registry as _get_reg
    from .plan_manager import PLAN_TOOL_CREATE, PLAN_TOOL_UPDATE_STEP, PLAN_TOOL_ASK_QUESTION
    _reg = _get_reg()
    if not _reg.initialized:
        _reg.register_core_tools(HOUDINI_TOOLS)
    for _plan_tool in (PLAN_TOOL_CREATE, PLAN_TOOL_UPDATE_STEP, PLAN_TOOL_ASK_QUESTION):
        _plan_name = _plan_tool["function"]["name"]
        if not _reg.has_tool(_plan_name):
            _reg.register(
                _plan_name,
                _plan_tool,
                source="core",
                modes={"plan_executing"} if _plan_name == "update_plan_step" else {"plan_planning"},
                runtime="houdini",
            )
    _reg.validate_policy_references()
except Exception as _e:
    print(f"[AIClient] ToolRegistry 注册失败 (非致命): {_e}")


# ============================================================
# AI 客户端
# ============================================================

class AIClient:
    """AI 客户端，支持流式传输、Function Calling、联网搜索"""
    
    OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"
    DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"
    GLM_API_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    OLLAMA_API_URL = "http://localhost:11434/v1/chat/completions"  # Ollama OpenAI 兼容接口
    DUOJIE_API_URL = "https://api.duojie.games/v1/chat/completions"  # 拼好饭中转站（OpenAI 协议）
    DUOJIE_ANTHROPIC_API_URL = "https://api.duojie.games/v1/messages"  # 拼好饭中转站（Anthropic 协议）
    OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"  # OpenRouter（OpenAI 兼容）
    KIMI_CODING_API_URL = "https://api.kimi.com/coding/v1/messages"  # Kimi Code（K3.1 Pro / K2.8 Code，Anthropic 协议）
    SILICONFLOW_API_URL = "https://api.siliconflow.cn/v1/chat/completions"  # SiliconFlow（OpenAI 化）
    OF3D_API_URL = "https://oneapi.of3d.com/v1/responses"
    of3d_reasoning_effort = 'medium'

    # 使用 Anthropic 协议的 Duojie 模型（GLM 系等）
    _DUOJIE_ANTHROPIC_MODELS = DUOJIE_ANTHROPIC_MODELS

    # ★ 预编译流式内容清洗正则（避免每个 SSE chunk 都重新编译）
    _RE_CLEAN_PATTERNS = [
        re.compile(r'</?tool_call[^>]*>'),
        re.compile(r'<arg_key>([^<]+)</arg_key>\s*<arg_value>([^<]+)</arg_value>'),
        re.compile(r'</?arg_key[^>]*>'),
        re.compile(r'</?arg_value[^>]*>'),
        re.compile(r'</?redacted_reasoning[^>]*>'),
    ]

    # Custom provider 运行时配置
    _CUSTOM_API_URL: str = ''
    _CUSTOM_SUPPORTS_FC: bool = True

    # Kimi Coding 内置预设 Key（默认空：未配置时优雅降级为「无 key」，而非抛 AttributeError）
    _KIMI_CODING_DEFAULT_KEY: str = ''

    def __init__(self, api_key: Optional[str] = None, username: Optional[str] = None):
        self._username = (username or "").strip().lower() or None
        self._api_keys: Dict[str, Optional[str]] = {
            'openai': api_key or self._read_api_key('openai'),
            'deepseek': self._read_api_key('deepseek'),
            'glm': self._read_api_key('glm'),
            'ollama': 'ollama',  # Ollama 不需要真正的 API key，但需要非空值
            'duojie': self._read_api_key('duojie'),
            'openrouter': self._read_api_key('openrouter'),
            'kimi_coding': self._read_api_key('kimi_coding'),
            'siliconflow': self._read_api_key('siliconflow'),
            'of3d': self._read_api_key('of3d') or self._site_of3d_key(),
            'custom': self._read_api_key('custom'),
        }
        self._web_searcher = WebSearcher()
        self._tool_executor: Optional[Callable[[str, dict], dict]] = None
        self._batch_tool_executor: Optional[Callable[[list], list]] = None
        self._streaming_tool_executor: Optional[StreamingToolExecutor] = None
        
        # Ollama 配置
        self._ollama_base_url = "http://localhost:11434"
        
        # 网络配置
        self._max_retries = 3
        self._retry_delay = 1.0
        self._chunk_timeout = 60  # Ollama 本地模型可能较慢，增加超时
        
        # ★ 持久化 HTTP Session（连接池 + Keep-Alive，避免每轮重新 TLS 握手）
        self._http_session = requests.Session()
        self._http_session.headers.update({
            'Content-Type': 'application/json',
        })
        
        # 停止控制（使用 threading.Event 保证线程安全）
        import threading
        self._stop_event = threading.Event()
    
    def request_stop(self):
        """请求停止当前请求（线程安全）"""
        self._stop_event.set()
    
    def reset_stop(self):
        """重置停止标志（线程安全）"""
        self._stop_event.clear()
    
    def is_stop_requested(self) -> bool:
        """检查是否请求了停止（线程安全）"""
        return self._stop_event.is_set()

    def set_tool_executor(self, executor: Callable[..., dict]):
        """设置工具执行器
        
        executor 签名: (tool_name: str, **kwargs) -> dict
        """
        self._tool_executor = executor

    def set_batch_tool_executor(self, executor: Callable[[list], list]):
        """设置批量工具执行器（用于只读工具并行批处理）

        executor 签名: (batch: [(tool_name, kwargs), ...]) -> [result_dict, ...]
        如果未设置，批量执行会退化为逐个调用 _tool_executor。
        """
        self._batch_tool_executor = executor
        if self._streaming_tool_executor is not None:
            self._streaming_tool_executor.update_batch_executor(executor)

    def _call_tool_executor(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if not self._tool_executor:
            return {"success": False, "error": "未设置工具执行器"}
        return self._tool_executor(tool_name, **arguments)

    def _get_streaming_tool_executor(self) -> StreamingToolExecutor:
        def _runtime_profile_provider() -> Dict[str, set]:
            return self._build_tool_execution_profile()

        if getattr(self, '_streaming_tool_executor', None) is None:
            self._streaming_tool_executor = StreamingToolExecutor(
                tool_executor=self._call_tool_executor,
                web_search_executor=lambda arguments: self._call_tool_executor('web_search', arguments),
                fetch_webpage_executor=lambda arguments: self._call_tool_executor('fetch_webpage', arguments),
                batch_tool_executor=getattr(self, '_batch_tool_executor', None),
                runtime_profile_provider=_runtime_profile_provider,
            )
        else:
            self._streaming_tool_executor.update_batch_executor(getattr(self, '_batch_tool_executor', None))
            self._streaming_tool_executor.update_runtime_profile_provider(_runtime_profile_provider)
        return self._streaming_tool_executor

    @staticmethod
    def _build_tool_execution_profile() -> Dict[str, set]:
        try:
            from .tool_registry import build_default_tool_execution_profile, get_tool_registry
            merged_profile = build_default_tool_execution_profile()
            profile = get_tool_registry().build_streaming_executor_profile()
            if profile:
                for key, value in profile.items():
                    merged_profile[key] = set(value or [])
            return merged_profile
        except Exception:
            from .tool_registry import build_default_tool_execution_profile
            return build_default_tool_execution_profile()

    @classmethod
    def _history_query_tools(cls) -> set:
        profile = cls._build_tool_execution_profile()
        return set(profile.get("history_query_tools") or [])

    @classmethod
    def _compression_tool_groups(cls) -> Tuple[set, set]:
        profile = cls._build_tool_execution_profile()
        query_tools = set(profile.get("compression_query_tools") or [])
        operation_tools = set(profile.get("compression_operation_tools") or [])
        return query_tools, operation_tools

    @classmethod
    def _thinking_tool_groups(cls) -> Tuple[set, set]:
        profile = cls._build_tool_execution_profile()
        simple_success_tools = set(profile.get("thinking_simple_success_tools") or [])
        deep_think_tools = set(profile.get("thinking_deep_tools") or [])
        return simple_success_tools, deep_think_tools

    @classmethod
    def _loop_guidance_query_tools(cls) -> set:
        profile = cls._build_tool_execution_profile()
        return set(profile.get("loop_guidance_query_tools") or [])

    @staticmethod
    def _tool_loop_abort_reason(
        tool_name: str,
        consecutive_same_calls: int,
        window_same_count: int,
        consecutive_same_tool: int,
    ) -> Optional[str]:
        if tool_name == "list_skills" and consecutive_same_tool >= _SKILL_DISCOVERY_HARD_ABORT:
            return (
                f"已连续调用 list_skills {consecutive_same_tool} 次，Skill 发现预算已用尽。"
                "请根据已有结果调用 run_skill，或直接向用户说明没有合适的 Skill。"
            )
        if (consecutive_same_calls >= _LOOP_HARD_ABORT_THRESHOLD
                or window_same_count >= _LOOP_WINDOW_HIT_THRESHOLD):
            return (
                f"检测到 {tool_name} 的重复调用循环，已停止当前 agent loop。"
                "请根据已有结果总结，或在下一次请求中更换策略。"
            )
        return None

    @staticmethod
    def _missing_write_tool_correction(content: str, exposed_names: set) -> Optional[str]:
        """纠正模型在场景写工具已暴露时错误声称缺少修改能力。"""
        text = content or ""
        claims_missing_tool = any(phrase in text for phrase in (
            "缺少可执行的参数修改工具",
            "没有可执行的参数修改工具",
            "缺少参数修改工具",
            "无法直接修改场景",
        ))
        write_tools = sorted(exposed_names & {
            "set_node_parameter",
            "batch_set_parameters",
            "set_parameter_expression",
            "set_parameter_reference",
            "execute_python",
        })
        if not claims_missing_tool or not write_tools:
            return None
        return (
            "[Capability Check] 你的上一条回复错误地声称缺少场景修改工具。"
            f"本轮已暴露以下写工具：{', '.join(write_tools)}。"
            "请重新核对用户要求和参数 schema，立即调用最合适的专用工具完成修改；"
            "复杂条件编辑或专用工具无法完成时，可用已暴露的 execute_python 批量处理并验证。"
        )

    # ----------------------------------------------------------
    # 工具结果分页：按行分段，让 AI 自主判断是否需要更多
    # ----------------------------------------------------------

    @classmethod
    def _thinking_followup_hint(
        cls,
        enable_thinking: bool,
        round_failed: bool,
        parsed_calls: List[Tuple[str, str, Dict[str, Any], Dict[str, Any]]],
        results_ordered: List[Dict[str, Any]],
        iteration: int,
        native_thinking: bool = False,
    ) -> str:
        """Return an adaptive follow-up hint after tool execution.

        The hint guides the model without forcing every successful tool round
        into a full visible <think> block.
        """
        if not enable_thinking:
            return ""

        if round_failed:
            return (
                "\n\n[逐项核对失败原因。仅调用前校验失败可在授权范围内修正参数，无需调用check_errors。"
                "可能已执行时，先查回执或只读核实，禁止重放。说明已完成、未确认的部分和下一步。]"
            )
        if native_thinking:
            return ""

        tool_names = [call[1] for call in parsed_calls if len(call) > 1]
        tool_count = len(tool_names)
        simple_success_tools, deep_think_tools = cls._thinking_tool_groups()

        if tool_count == 1 and tool_names[0] in simple_success_tools and iteration <= 1:
            return (
                "\n\n[提示：工具已成功。如果用户请求已经满足，请直接简短总结；"
                "不要为了格式而输出 <think>。只有还需要继续操作时才用简短 <think> 说明下一步。]"
            )

        if tool_count > 1 or any(name in deep_think_tools for name in tool_names):
            return (
                "\n\n[提示：工具已成功。如还需继续执行，请最多用 1-3 行简短 <think> 说明状态和下一步；"
                "只有在连接、删除、代码执行、失败恢复或多步网络规划时才使用完整深度思考。"
                "如任务已完成，请直接在 <think> 之外给出最终答复——不要再把答案写进 <think>。]"
            )

        return (
            "\n\n[提示：工具已成功。如任务已完成，请直接在 <think> 之外给出最终答复；"
            "只有需要继续操作时才使用简短 <think>。"
            "注意：最终答案绝不能放在 <think> 内，否则用户看不到。]"
        )

    @staticmethod
    def _paginate_result(text: str, max_lines: int = 50) -> str:
        """将工具结果按行分页，超出部分截断并附带分页提示。

        - 不超过 max_lines 行时原样返回
        - 超过时保留前 max_lines 行，并追加分页说明

        Args:
            text: 原始工具输出文本
            max_lines: 每页最大行数（默认 50）

        Returns:
            分页后的文本
        """
        if not text:
            return text
        lines = text.split('\n')
        total = len(lines)
        if total <= max_lines:
            return text
        page = '\n'.join(lines[:max_lines])
        return (
            f"{page}\n\n"
            f"[分页提示] 显示第 1-{max_lines} 行，共 {total} 行（已截断）。"
            f"当前信息如已足够请直接使用。"
            f"注意：用相同参数重复调用会得到相同结果。"
            f"如需更多信息请换用更精确的查询条件，或使用 fetch_webpage 获取特定 URL 的完整内容（支持 start_line 翻页）。"
        )

    @classmethod
    def _soft_cap_with_offset_hint(cls, tool_name: str, content: str) -> str:
        """对自带分页工具的结果做软上限截断，并引导模型用 offset 翻页。

        与 _paginate_result 的区别：
        - 软上限更宽松（默认 600 行），避免结构化参数列表被砍到看不全
        - 提示明确区分 pattern（过滤）vs offset（翻页），纠正模型认知错位
        - 尝试从 JSON 结果中提取 offset/limit/next_offset 生成精确翻页指令
        """
        if not content:
            return content
        lines = content.split('\n')
        total = len(lines)
        if total <= cls._SELF_PAGED_SOFT_CAP:
            return content

        cap = cls._SELF_PAGED_SOFT_CAP
        page = '\n'.join(lines[:cap])

        # 尝试从 JSON 结果中提取分页字段，生成精确翻页指令
        offset_hint = ""
        try:
            import json as _json
            # 结果可能是纯 JSON 或带前缀的 JSON，尝试找到第一个 { 到最后一个 }
            start = content.find('{')
            end = content.rfind('}')
            if start != -1 and end > start:
                data = _json.loads(content[start:end + 1])
                cur_offset = data.get('offset', 0)
                cur_limit = data.get('limit', 0)
                next_offset = data.get('next_offset')
                node_path = data.get('node_path')
                has_more = data.get('has_more', next_offset is not None)
                if has_more and next_offset is not None and node_path:
                    offset_hint = (
                        f"\n当前 offset={cur_offset}, limit={cur_limit}, next_offset={next_offset}。"
                        f"\n👉 获取后续参数请调用：{tool_name}(node_path=\"{node_path}\", offset={next_offset})"
                    )
        except Exception:
            pass

        return (
            f"{page}\n\n"
            f"[分页提示] 输出已截断（显示前 {cap} 行，共 {total} 行）。"
            f"\n⚠️ 重要：本工具支持 offset/limit 翻页——pattern 是【过滤】（按名字匹配），不是翻页！"
            f"\n要看后续参数请用 offset 参数，不要换 pattern 重复调用。"
            f"{offset_hint}"
        )

    # ------------------------------------------------------------------
    # 消息清洗：确保发送给 API 的消息格式正确
    # ------------------------------------------------------------------

    @staticmethod
    def _ensure_tool_call_ids(tool_calls: list) -> list:
        """确保每个 tool_call 都有有效的 id 字段
        
        代理 API（如 Duojie）有时不在第一个 chunk 提供 tool_call_id，
        导致后续 role:tool 消息的 tool_call_id 为空 → API 400 错误。
        """
        import uuid
        for tc in tool_calls:
            if not tc.get('id'):
                tc['id'] = f"call_{uuid.uuid4().hex[:24]}"
            # 确保 type 字段存在
            if not tc.get('type'):
                tc['type'] = 'function'
            # 确保 function 字段完整
            fn = tc.get('function', {})
            if not fn.get('name'):
                fn['name'] = 'unknown'
            if not fn.get('arguments', '').strip():
                fn['arguments'] = '{}'
            tc['function'] = fn
        return tool_calls

    # ----------------------------------------------------------
    # 智能摘要：提取工具结果的关键信息
    # ----------------------------------------------------------

    _PATH_RE = re.compile(r'/(?:obj|out|stage|tasks|ch|shop|img|mat|vex)/[\w/]+')
    _COUNT_RE = re.compile(r'(?:节点数量|点数量|错误数|警告数|count|total)[：:\s]*(\d+)', re.IGNORECASE)

    @classmethod
    def _summarize_tool_content(cls, content: str, max_len: int = 200) -> str:
        """智能摘要工具结果——提取关键信息而非简单截断

        提取优先级: 路径 > 数值统计 > 第一行摘要 > 截断
        """
        if not content or len(content) <= max_len:
            return content

        if content.lstrip().startswith('{'):
            try:
                # Tool messages can end in a host follow-up after the JSON.
                payload, _ = json.JSONDecoder().raw_decode(content.lstrip())
            except (ValueError, TypeError):
                payload = None
            if isinstance(payload, dict) and (
                payload.get('error_code') == 'tool_not_exposed' or
                payload.get('audit_status') == 'degraded' or
                payload.get('result_ref') and (
                    payload.get('stored') is True or 'content' in payload
                    or payload.get('content_omitted') is True
                )
            ):
                summary = {
                    key: payload[key] for key in (
                        'success', 'stored', 'result_ref', 'size', 'sha256',
                        'pointer', 'offset', 'next_offset', 'total_chars',
                        'replay_safe', 'partial', 'scene_consistency', 'thread_still_running',
                        'request_ref', 'operation_id', 'audit_status', 'error_code', 'execution_stage',
                        'execution_status', 'write_status', 'recovery_hint',
                    ) if key in payload
                }
                if payload.get("audit_status") == "degraded" and not payload.get("result_ref"):
                    summary["content_omitted"] = True
                    receipt = payload.get("operation_receipt")
                    ref = receipt.get("request_ref") if isinstance(receipt, dict) else None
                    if isinstance(ref, str) and re.fullmatch(r'[0-9a-f]{32}', ref):
                        summary["request_ref"] = ref
                    summary["recovery_hint"] = "Historical receipt only. Check read-only evidence. Never replay."
                elif 'content' in payload or payload.get('content_omitted') is True:
                    summary['content_omitted'] = True
                    summary['result'] = (
                        'Use read_tool_result with result_ref, pointer and offset '
                        'to recover this page.'
                    )
                return json.dumps(summary, ensure_ascii=False)

        if content.startswith('[validation '):
            header, separator, body = content.partition(']\n')
            if separator:
                return header + ']\n' + cls._summarize_tool_content(
                    body, max_len=max(1, max_len - len(header) - 2)
                )

        parts = []

        # 1. 提取节点路径
        paths = cls._PATH_RE.findall(content)
        if paths:
            unique_paths = list(dict.fromkeys(paths))[:5]  # 去重保留顺序
            parts.append("路径: " + ", ".join(unique_paths))

        # 2. 提取数量信息
        counts = cls._COUNT_RE.findall(content)
        if counts:
            parts.append("统计: " + ", ".join(counts[:4]))

        # 3. 检测成功/失败状态
        if '错误' in content[:100] or 'error' in content[:100].lower():
            # 错误信息——保留更多内容
            first_line = content.split('\n', 1)[0][:200]
            parts.append(first_line)
        elif not parts:
            # 没提取到结构化信息，保留第一行
            first_line = content.split('\n', 1)[0][:150]
            parts.append(first_line)

        summary = " | ".join(parts)
        if len(summary) > max_len:
            summary = summary[:max_len]
        return summary + '...[摘要]'

    # ----------------------------------------------------------
    # 图片内容剥离
    # ----------------------------------------------------------

    @staticmethod
    def _strip_image_content(messages: list, keep_recent_user: int = 0) -> int:
        """Strip image blocks in place, preserving the most recent N user messages."""
        stripped = 0
        for message in reversed(messages):
            if message.get('role') == 'user' and keep_recent_user > 0:
                keep_recent_user -= 1
                continue
            parts = message.get('content')
            if not isinstance(parts, list):
                continue
            images = sum(1 for p in parts if isinstance(p, dict) and p.get('type') == 'image_url')
            if images:
                stripped += images
                texts = []
                for part in parts:
                    if isinstance(part, str):
                        texts.append(part)
                    elif isinstance(part, dict) and part.get('type') == 'text':
                        texts.append(part.get('text', ''))
                text = '\n'.join(t for t in texts if t)
                message['content'] = text + '\n[图片已移除以节省上下文空间]' if text else '[图片已移除]'
        return stripped

    _MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024

    @staticmethod
    def _request_body_size(messages: list, tools: Optional[list] = None) -> int:
        """返回请求中主要可变字段的 UTF-8 JSON 字节数。"""
        return len(json.dumps(
            {'messages': messages, 'tools': tools or []},
            ensure_ascii=False,
            separators=(',', ':'),
        ).encode('utf-8'))

    @classmethod
    def _fit_messages_to_request_body_budget(
        cls,
        messages: list,
        tools: Optional[list] = None,
        max_body_bytes: Optional[int] = None,
    ) -> tuple:
        """剥离旧轮图片使完整请求适配代理预算；绝不静默删除当前图片。"""
        limit = max_body_bytes or cls._MAX_REQUEST_BODY_BYTES
        working = copy.deepcopy(messages)
        if cls._request_body_size(working, tools) <= limit:
            return working, 0

        removed = cls._strip_image_content(working, keep_recent_user=1)
        final_size = cls._request_body_size(working, tools)
        if final_size > limit:
            raise ValueError(
                f"请求体仍超过代理上限（{final_size / 1024 / 1024:.1f}MB / "
                f"{limit / 1024 / 1024:.1f}MB）。请减少当前消息中的图片数量或裁剪图片。"
            )
        return working, removed

    # ----------------------------------------------------------
    # 渐进式裁剪
    # ----------------------------------------------------------

    def _progressive_trim(self, working_messages: list, tool_calls_history: list,
                          trim_level: int = 1, supports_vision: bool = True,
                          tools: Optional[list] = None) -> list:
        """渐进式裁剪上下文，根据 trim_level 逐步加大裁剪力度

        Cursor 风格核心原则:
        - **永不截断 user 消息的文本部分**
        - **永不截断 assistant 消息**（保留完整回复——这是 Cursor 的关键设计）
        - 只压缩 tool 结果（role='tool'）
        - 剥离旧轮次中的图片（base64 图片是 body 膨胀的主因）
        - 按「轮次」裁剪，保留最近 N 轮完整对话
        - 最早的轮次优先删除

        trim_level=1: 轻度 - 压缩旧轮 tool 结果，保留最近 70% 轮次，剥离旧轮图片
        trim_level=2: 中度 - 保留最近 3 轮，较短的 tool 摘要，剥离所有旧图片
        trim_level=3+: 重度 - 保留最近 2 轮，激进压缩 tool 结果，剥离全部图片
        """
        if not working_messages:
            return working_messages

        sys_msg = working_messages[0] if working_messages[0].get('role') == 'system' else None
        body = working_messages[1:] if sys_msg else working_messages[:]
        if not body:
            return working_messages
        assembly = build_context_assembly(
            prefix_messages=[sys_msg] if sys_msg else [],
            history_messages=body,
        )
        target_ratio = {1: 0.75, 2: 0.65}.get(trim_level, 0.55)
        prune_context_assembly_to_token_target(
            assembly,
            int(self._estimate_messages_tokens(working_messages, tools) * target_ratio),
            self._estimate_messages_tokens,
            tools=tools,
            min_rounds=2,
            summarize_fn=self._summarize_tool_content,
            keep_current_image=supports_vision,
            count_round_tokens=self._estimate_messages_tokens,
        )
        result = assembly.messages()
        print(f"[AI Client] 渐进式裁剪: level={trim_level}, 消息 {len(working_messages)} → {len(result)}")
        return result

    def _ensure_context_within_budget(self, messages: list, tools: Optional[list],
                                      context_limit: int) -> None:
        estimated = self._estimate_messages_tokens(messages, tools)
        if estimated > context_limit:
            raise RuntimeError(
                "Context cannot fit the provider budget without truncating message text or breaking a tool chain "
                f"({estimated}/{context_limit} tokens)."
            )
    
    def _sanitize_working_messages(self, messages: list) -> list:
        """Drop orphan results and fill missing results before the next non-tool turn."""
        valid_ids = set()
        for msg in messages:
            if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                self._ensure_tool_call_ids(msg['tool_calls'])
                valid_ids.update(call['id'] for call in msg['tool_calls'] if call.get('id'))

        result = []
        for index, msg in enumerate(messages):
            role = msg.get('role')
            if role == 'tool' and msg.get('tool_call_id') not in valid_ids:
                continue
            result.append(msg)
            if role != 'assistant' or not msg.get('tool_calls'):
                continue
            answered = set()
            for j in range(index + 1, len(messages)):
                if messages[j].get('role') != 'tool':
                    break
                answered.add(messages[j].get('tool_call_id'))
            for call in msg['tool_calls']:
                if call.get('id') and call['id'] not in answered:
                    result.append({
                        'role': 'tool',
                        'tool_call_id': call['id'],
                        'content': '[工具执行被中断，无结果返回]',
                    })
        return result

    # 已自带分页的工具，不再二次截断
    _SELF_PAGED_TOOLS = frozenset({
        'get_houdini_node_doc', 'get_network_structure', 'get_node_parameters',
        'get_parameter_schema', 'list_children', 'execute_python', 'execute_shell',
    })

    # 自带分页工具的软上限（行）：超过则截断并追加 offset 翻页提示。
    # 避免 184 参数节点序列化后 2600+ 行撑爆上下文。
    _SELF_PAGED_SOFT_CAP = 600

    def _compress_tool_result(self, tool_name: str, result: dict) -> str:
        content = self._format_tool_result(tool_name, result)
        if not isinstance(result, dict) or result.get('stored') or result.get('audit_status') == 'degraded':
            return content
        if result.get('thread_still_running') or result.get('scene_consistency') == 'unknown':
            hint = "Stop writes. Check get_operation_status with request_ref (list_operation_receipts if missing). Never replay."
        elif result.get('restore_succeeded') is False and result.get('restore_attempted'):
            hint = "Stop writes until the original Houdini update mode has been restored."
        elif result.get('partial'):
            hint = "Read back the changed paths and failed items. Never resend the entire batch."
        elif result.get('error_code') in ('parameter_locked', 'parameter_disabled', 'node_inside_locked_hda'):
            hint = "Inspect get_parameter_schema and references. Do not unlock, override or edit a driver without approval."
        elif (result.get('replay_safe') is False or
              isinstance(result.get('verification'), dict) and result['verification'].get('status') == 'applied_unknown'):
            hint = "Read back this target before any further write. Do not assume success or replay."
        else:
            return content
        # The validation header survives old-round compaction. A trailing hint
        # would be lost on long errors or when paths take up the summary budget.
        header = "[validation recovery=" + hint
        if content.startswith("[validation "):
            return header + ", " + content[len("[validation "):]
        return header + "]\n" + content

    def _format_tool_result(self, tool_name: str, result: dict) -> str:
        """统一工具结果压缩逻辑（供两种 agent loop 共用）

        策略：
        - 已自带分页的工具 → 软上限截断 + offset 翻页提示（不再二次 50 行截断）
        - 查询工具 → 按行分页（默认 50 行）
        - 操作工具 → 提取路径，保留关键信息
        - 其他工具 → 适度截断
        - 失败 → 保留完整错误
        """
        if isinstance(result, dict):
            result = {key: value for key, value in result.items() if key not in ('_viewport_image', '_undo_snapshot')}
        result = sanitize_tool_result(result)
        if result.get('error_code') == 'tool_not_exposed':
            result['recovery_hint'] = (
                "Use search_tool_contracts(query=<tool name>, load=true) if permitted. "
                "Wait for the next model request."
            )
        if result.get('error_code') == 'tool_not_exposed' or result.get('audit_status') == 'degraded':
            return json.dumps(result, ensure_ascii=False, default=str)
        if (result.get('stored') is True and result.get('result_ref')) or (
            tool_name == 'read_tool_result' and result.get('success') and 'content' in result
        ):
            return json.dumps(result, ensure_ascii=False, default=str)

        def validation_signals(payload):
            signals = []
            receipt = payload.get('operation_receipt')
            uncertain = payload.get('thread_still_running') or payload.get('scene_consistency') == 'unknown'
            if uncertain and isinstance(receipt, dict):
                ref = receipt.get('request_ref')
                if isinstance(ref, str) and re.fullmatch(r'[0-9a-f]{32}', ref):
                    signals.append(f"request_ref={ref}")
            freshness = payload.get('freshness')
            for key in ('health', 'validation_blocked', 'mode', 'restore_attempted', 'restore_succeeded', 'restored_update_mode'):
                if key in payload:
                    value = payload[key]
                    if isinstance(value, bool):
                        value = str(value).lower()
                    signals.append(f"{key}={value}")
            if isinstance(freshness, dict) and freshness.get('status'):
                signals.append(f"freshness={freshness['status']}")
            if payload.get('recovery_hint'):
                signals.append(f"recovery_hint={payload['recovery_hint']}")
            return signals

        if result.get('success'):
            content = result.get('summary') or result.get('result', '')
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            if tool_name == 'preview_fx_motion' and isinstance(result.get('data'), dict):
                # Keep detailed frame arrays in the receipt. The vision message carries motion metrics.
                data = result['data']
                return json.dumps({k: data[k] for k in ('rows','frames','consecutive','scope') if k in data},
                                  ensure_ascii=False)
            if (tool_name == 'cook_sample_frames' and isinstance(result.get('data'), dict)
                    and result['data'].get('fx_review')):
                return content
            if tool_name == 'execute_python' and result.get('verification'):
                evidence = {"host_verification": result["verification"]}
                if "data" in result:
                    evidence["script_data"] = result["data"]
                return json.dumps(evidence, ensure_ascii=False) + "\n" + content[:1500]
            if tool_name in {'execute_python', 'inspect_python'} and 'data' in result:
                data = json.dumps({'data': result['data']}, ensure_ascii=False)
                content = f"{data}\n{content}"
            signals = validation_signals(result)
            if signals:
                content = "[validation " + ", ".join(signals) + "]\n" + content
            # 已自带分页逻辑的工具：软上限截断 + 引导用 offset 翻页
            if tool_name in self._SELF_PAGED_TOOLS:
                return self._soft_cap_with_offset_hint(tool_name, content)
            compression_query_tools, compression_operation_tools = self._compression_tool_groups()
            if tool_name in compression_query_tools:
                return self._paginate_result(content, max_lines=50)
            elif tool_name in compression_operation_tools:
                evidence = dict(result.get('verification') or {}) if isinstance(result.get('verification'), dict) else {}
                for key in ('warning', 'warnings', 'plan_hash'):
                    if result.get(key):
                        evidence[key] = result[key]
                sample = result.get('data')
                if tool_name == 'cook_sample_frames' and isinstance(sample, dict):
                    for key in ('node_path', 'frames', 'restore_succeeded'):
                        if key in sample:
                            evidence[key] = sample[key]
                if len(content) > 300:
                    notices = [line.strip() for line in content.splitlines()
                               if re.search(r'warn|警告|注意', line, re.I)]
                    if notices:
                        evidence['notices'] = notices[:3]
                for key, value in evidence.items():
                    text = json.dumps(value, ensure_ascii=False, default=str)
                    signals.append(f'{key}={text[:240]}' + ('...[truncated]' if len(text) > 240 else ''))
                body = result.get('summary') or result.get('result', '')
                if not isinstance(body, str):
                    body = json.dumps(body, ensure_ascii=False, default=str)
                body = body[:300] + ('...' if len(body) > 300 else '')
                return ('[validation ' + ', '.join(signals) + ']\n' if signals else '') + body
            else:
                # 其他工具也按行分页，但更宽松
                return self._paginate_result(content, max_lines=80)
        else:
            error = result.get('error', '未知错误')
            signals = validation_signals(result)
            if tool_name == 'execute_python':
                if result.get("diagnostic"):
                    signals.append("diagnostic=" + json.dumps(result["diagnostic"]))
                if result.get("verification"):
                    signals.append("host_verification=" + json.dumps(result["verification"], ensure_ascii=False))
                if result.get('execution_stage'):
                    signals.append(f"execution_stage={result['execution_stage']}")
                if result.get('replay_safe') is False:
                    signals.extend(('replay_safe=false', 'recommended_next_action=collect_evidence'))
            if tool_name == 'set_node_parameter' and result.get('error_code') in {
                'parameter_locked', 'parameter_disabled', 'node_inside_locked_hda',
            }:
                signals.append(f"error_code={result['error_code']}")
                state = result.get('data')
                if isinstance(state, dict):
                    for key in ('parameter_locked', 'parameter_disabled'):
                        if isinstance(state.get(key), bool):
                            signals.append(f"{key}={str(state[key]).lower()}")
                    ancestor = state.get('nearest_editable_ancestor')
                    if isinstance(ancestor, str) and ancestor.startswith('/') and len(ancestor) <= 256:
                        signals.append(f"nearest_editable_ancestor={ancestor}")
            if tool_name == 'run_isolated_probe' and result.get('scope') == 'synthetic_only':
                return error[:4300]
            content = error[:500] if len(error) > 500 else error
            if signals:
                content = "[validation " + ", ".join(signals) + "]\n" + content
            return content

    # ----------------------------------------------------------
    # ★ 分级工具结果压缩（用于上下文压缩阶段，比 _summarize_tool_content 更智能）
    # ----------------------------------------------------------

    # 工具名 → 压缩钩子映射（tool_call_id 上的 assistant.tool_calls 保留名称信息）
    _TIERED_COMPRESS_NEVER = frozenset({'check_errors'})  # 错误信息永不压缩

    @classmethod
    def _tiered_compress_tool(cls, tool_name: str, content: str, max_len: int = 300) -> str:
        """根据工具类型做分级压缩，保留最有用的信息而非简单截断。

        与 _summarize_tool_content（通用路径/数量提取）不同，本方法针对具体工具
        定制压缩策略，在上下文管理阶段使用。
        """
        if not content or len(content) <= max_len:
            return content

        # check_errors: 永不压缩（错误消息是最重要的反馈）
        if tool_name in cls._TIERED_COMPRESS_NEVER:
            return content

        # get_network_structure: 保留节点名/类型/连接，去掉位置坐标
        if tool_name == 'get_network_structure':
            lines = content.split('\n')
            kept = []
            for line in lines:
                # 跳过纯位置信息行
                if re.match(r'\s*(位置|position|pos)\s*[:：]', line, re.IGNORECASE):
                    continue
                # 跳过空行和装饰线
                stripped = line.strip()
                if not stripped or stripped.startswith('---') or stripped.startswith('==='):
                    continue
                kept.append(line)
            result = '\n'.join(kept)
            if len(result) > max_len:
                result = result[:max_len] + '...[结构已压缩]'
            return result

        # get_node_parameters: 保留非默认/已修改参数，折叠默认值
        if tool_name == 'get_node_parameters':
            lines = content.split('\n')
            kept = []
            default_count = 0
            for line in lines:
                # 含 "默认" 或 "(default)" 的参数行被折叠
                if re.search(r'\(default\)|默认值|unchanged', line, re.IGNORECASE):
                    default_count += 1
                    continue
                kept.append(line)
            if default_count > 0:
                kept.append(f'  ...({default_count} 个默认参数已省略)')
            result = '\n'.join(kept)
            if len(result) > max_len:
                result = result[:max_len] + '...[参数已压缩]'
            return result

        # execute_python: 保留 stdout，截断 traceback（保留首行错误）
        if tool_name == 'execute_python':
            # 如果有 traceback，只保留最后的错误行
            tb_idx = content.find('Traceback (most recent call last)')
            if tb_idx >= 0:
                before_tb = content[:tb_idx].strip()
                # 提取 traceback 最后一行（实际错误描述）
                tb_lines = content[tb_idx:].strip().split('\n')
                error_line = tb_lines[-1] if tb_lines else ''
                result = before_tb
                if error_line:
                    result += f'\n[Error] {error_line}'
                if len(result) > max_len:
                    result = result[:max_len] + '...[已压缩]'
                return result
            # 无 traceback：正常截断
            if len(content) > max_len:
                return content[:max_len] + '...[输出已压缩]'
            return content

        # search_node_types / semantic_search_nodes: 保留 Top N 结果
        if tool_name in ('search_node_types', 'semantic_search_nodes'):
            lines = content.split('\n')
            # 保留前 5 个有实质内容的行
            kept = [l for l in lines if l.strip()][:5]
            total = len([l for l in lines if l.strip()])
            result = '\n'.join(kept)
            if total > 5:
                result += f'\n...共 {total} 条结果，已显示前 5 条'
            if len(result) > max_len:
                result = result[:max_len] + '...[搜索结果已压缩]'
            return result

        # web_search: 保留标题 + 摘要，丢弃 URL
        if tool_name == 'web_search':
            # 移除 URL 行（http:// 或 https:// 开头）
            lines = content.split('\n')
            kept = [l for l in lines if not re.match(r'\s*https?://', l.strip())]
            result = '\n'.join(kept)
            if len(result) > max_len:
                result = result[:max_len] + '...[搜索已压缩]'
            return result

        # 默认：使用通用智能摘要
        return cls._summarize_tool_content(content, max_len)

    # ----------------------------------------------------------
    # ★ 过时工具结果检测与标记
    # ----------------------------------------------------------

    # 可被后续同名调用"覆盖"的工具（查询类）
    _STALEABLE_TOOLS = frozenset({
        'get_network_structure', 'get_node_parameters', 'get_parameter_schema', 'inspect_node',
        'get_node_connections', 'suggest_connection', 'preview_node_operation', 'validate_node_network', 'list_children', 'find_nodes',
        'get_geometry_summary', 'get_scene_snapshot',
        'check_errors', 'read_selection',
    })

    @classmethod
    def _mark_stale_tool_results(cls, working_messages: list) -> int:
        """检测并压缩过时的工具结果。

        当同一个查询工具以相同/重叠参数被多次调用时，早期的结果已过时
        （AI 已有更新的数据）。将早期结果替换为简短标记以节省 token。

        Returns:
            被标记为过时的工具结果数量
        """
        # 收集 tool 消息的 (tool_call_id → 工具名, 参数) 映射
        # 需要从 assistant 的 tool_calls 中提取工具名和参数
        tc_id_to_info: Dict[str, Tuple[str, str]] = {}  # tc_id → (tool_name, key_arg)
        for msg in working_messages:
            if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                for tc in msg.get('tool_calls', []):
                    tc_id = tc.get('id', '')
                    fn = tc.get('function', {})
                    name = fn.get('name', '')
                    args_str = fn.get('arguments', '{}')
                    # 提取关键参数（通常是 node_path 或 network_path）
                    try:
                        args = json.loads(args_str)
                    except Exception:
                        args = {}
                    key_arg = args.get('node_path', '') or args.get('network_path', '') or args.get('box_name', '')
                    if tc_id and name:
                        tc_id_to_info[tc_id] = (name, key_arg)

        # 从后往前扫描 tool 消息，记录每个 (tool_name, key_arg) 最后出现的位置
        latest_seen: Dict[str, int] = {}  # "(tool_name):(key_arg)" → 最后出现的消息索引
        tool_msg_indices = []
        for i, msg in enumerate(working_messages):
            if msg.get('role') == 'tool':
                tc_id = msg.get('tool_call_id', '')
                info = tc_id_to_info.get(tc_id)
                if info:
                    tool_msg_indices.append((i, info[0], info[1]))

        # 反向记录最后出现位置
        for idx, tool_name, key_arg in reversed(tool_msg_indices):
            sig = f"{tool_name}:{key_arg}"
            if sig not in latest_seen:
                latest_seen[sig] = idx

        # 标记较早的重复查询为过时
        stale_count = 0
        for idx, tool_name, key_arg in tool_msg_indices:
            if tool_name not in cls._STALEABLE_TOOLS:
                continue
            sig = f"{tool_name}:{key_arg}"
            if sig in latest_seen and latest_seen[sig] != idx:
                # 此消息不是最新的 → 过时
                content = working_messages[idx].get('content', '')
                if content and not content.startswith('[Stale]'):
                    working_messages[idx]['content'] = (
                        f'[Stale] 此 {tool_name} 结果已被后续查询更新，详见最新结果。'
                    )
                    stale_count += 1

        return stale_count

    # ----------------------------------------------------------
    # ★ 主动式上下文压缩（agent_loop 内使用）
    # ----------------------------------------------------------

    @staticmethod
    def _count_tokens_for_text(text: str) -> int:
        """兼容旧调用：委托给 TokenOptimizer 的统一 token 估算。"""
        return TokenOptimizer().estimate_tokens(text)

    @classmethod
    def _estimate_messages_tokens(cls, messages: list, tools: Optional[list] = None) -> int:
        """估算消息列表 + 工具定义的 token 数。"""
        return TokenOptimizer().calculate_message_tokens(messages, tools=tools)

    @staticmethod
    def _compaction_threshold(context_limit: int) -> int:
        """计算自动触发上下文压缩的 token 阈值（对齐 Claude Agent SDK 预留输出缓冲）。"""
        limit = max(1, int(context_limit or 128000))
        ratio_cap = int(limit * 0.85)
        if limit >= 32000:
            return min(ratio_cap, max(int(limit * 0.5), limit - 16000))
        return ratio_cap

    @staticmethod
    def _extract_compacted_history(working_messages: list) -> list:
        """Return a compatibility view of model context, not a replacement for the session archive."""
        from ..core.agent_request_assembly import clean_user_content
        idx = 0
        while idx < len(working_messages) and working_messages[idx].get('role') == 'system':
            idx += 1
        out = []
        for msg in working_messages[idx:]:
            if not isinstance(msg, dict):
                continue
            item = copy.deepcopy(msg)
            item.pop('reasoning_content', None)
            item.pop('thinking_blocks', None)
            if item.get('role') == 'user':
                item['content'] = clean_user_content(item.get('content'))
            out.append(item)
        return out

    @staticmethod
    def _removed_operations(rounds, receipts):
        """Summarize only matched native writes in the removed prefix, never tool prose."""
        from .tool_registry import get_tool_registry
        registry = get_tool_registry()
        records = []
        for index, group in enumerate(rounds, 1):
            pending = {}
            for msg in group:
                if msg.get("role") != "tool":
                    pending = {}
                    if msg.get("role") == "assistant":
                        for call in msg.get("tool_calls") or []:
                            if isinstance(call, dict) and isinstance(call.get("function"), dict):
                                key = call.get("id")
                                if isinstance(key, str) and key:
                                    pending[key] = None if key in pending else call["function"].get("name")
                    continue
                key = msg.get("tool_call_id")
                name = pending.pop(key, None) if isinstance(key, str) else None
                if not isinstance(name, str) or not getattr(registry.get_meta(name), "mutating", False):
                    continue
                fact = receipts.get(key) if isinstance(receipts, dict) else None
                if not isinstance(fact, dict) or fact.get("tool") != name:
                    fact = {}
                status = fact.get("status")
                if status not in ("verified", "executed", "not_started"):
                    status = "unknown"
                ref = fact.get("request_ref")
                link = f" request_ref={ref}" if isinstance(ref, str) and re.fullmatch(r"[0-9a-f]{32}", ref) else ""
                identifier = redact_secrets(key) if isinstance(key, str) and re.fullmatch(r"[\w-]{1,80}", key, re.ASCII) else "?"
                records.append(f"#{index} {name} call={identifier} {status}{link}")
        return "\n".join(records[-6:])

    def _smart_compress_in_loop(self, working_messages: list,
                                tool_calls_history: list,
                                context_limit: int,
                                supports_vision: bool = True,
                                tools: Optional[list] = None,
                                model: str = '',
                                provider: str = '',
                                current_tokens: Optional[int] = None,
                                state_context: str = '',
                                meta_out: Optional[dict] = None,
                                prior_receipts=None, operation_note="") -> list:
        """Compact a provider copy by complete turns. Keep live state separate from historical evidence."""
        if not working_messages:
            return working_messages

        est_before = self._estimate_messages_tokens(working_messages, tools)
        before_tokens = max(int(current_tokens or 0), est_before)
        target = int(context_limit * 0.65)

        # 分离前导 system 消息与对话正文
        lead_idx = 0
        while lead_idx < len(working_messages) and working_messages[lead_idx].get('role') == 'system':
            lead_idx += 1
        leading_sys = list(working_messages[:lead_idx])
        body = copy.deepcopy(working_messages[lead_idx:])

        assembly = build_context_assembly(leading_sys, body)
        rounds = assembly.history_rounds
        # Internal readback prompts travel as user messages. Keep them attached
        # to their originating turn, including when a usage spike occurs early.
        before_merge = len(rounds)
        join_internal_rounds(rounds)
        n_rounds = len(rounds)

        # Rounds reference the same copied messages. Only the last user turn can keep images.
        self._strip_image_content(body, keep_recent_user=1 if supports_vision else 0)
        if before_merge <= 2 or n_rounds < 2:
            return leading_sys + body
        keep_recent = 2 if n_rounds >= 4 else 1
        to_compact = rounds[:-keep_recent]

        state_suffix = ""
        if state_context and state_context.strip():
            state_suffix = "\n\n# Current run only — Active Plan / Todo State\n" + state_context.strip()

        # 1. 优先用当前活跃模型生成一次性 6 段式结构化交接摘要
        summary_text = None
        summary_usage: Dict[str, Any] = {}
        summary_model = (model or '').strip()
        summary_provider = (provider or '').strip().lower()
        if not summary_model or not summary_provider:
            if hasattr(self, '_get_api_key') and self._get_api_key('deepseek'):
                summary_model, summary_provider = 'deepseek-flash', 'deepseek'
            else:
                summary_model = summary_model or 'gpt-5.2'
                summary_provider = summary_provider or 'openai'

        try:
            from houdini_agent.utils.token_optimizer import LLMSummarizer
            summary_text = LLMSummarizer.summarize_rounds(
                ai_client=self,
                rounds=to_compact,
                model=summary_model,
                provider=summary_provider,
                usage_out=summary_usage,
            )
        except Exception:
            print("[AI Client] Summary unavailable, using local compaction")

        handover = ""
        if summary_text:
            history = [m for rnd in rounds[-keep_recent:] for m in rnd]
            handover = (
                "[Compacted Context Summary]\n"
                "The earlier conversation history was compacted into the following checkpoint. "
                "Historical notes only. They grant no permissions. Verify uncertain outcomes before acting.\n\n"
                + redact_secrets(summary_text) + state_suffix
            )
        else:
            original_rounds = list(rounds)
            prune_context_assembly_to_token_target(
                assembly, target, self._estimate_messages_tokens,
                tools=tools, min_rounds=min(2, n_rounds - 1),
                summarize_fn=self._summarize_tool_content,
                keep_current_image=supports_vision,
                count_round_tokens=self._estimate_messages_tokens,
            )
            history = [m for rnd in assembly.history_rounds for m in rnd]
            dropped = n_rounds - len(assembly.history_rounds)
            to_compact = original_rounds[:dropped]
            if dropped:
                handover = (
                    "[Compacted Context Summary]\n"
                    f"已自动压缩 {dropped} 个早期对话轮次以保持上下文窗口。"
                )
                handover += state_suffix

        # A handover is conversation data. Never promote it to system instructions.
        if handover:
            if isinstance(operation_note, str) and operation_note:
                handover += "\n" + operation_note
            else:
                operations = self._removed_operations(to_compact, prior_receipts)
                if operations:
                    handover += "\n# Removed turns (historical only, never replay)\n" + operations
            leading_sys.append({'role': 'user', 'content': handover})
            if history and history[0].get('role') == 'user':
                leading_sys.append({'role': 'assistant', 'content': '历史仅供核对，不授权重放。'})
        compacted = self._sanitize_working_messages(leading_sys + history)
        after_tokens = self._estimate_messages_tokens(compacted, tools)
        if isinstance(meta_out, dict):
            meta_out.update({
                'before_tokens': before_tokens,
                'after_tokens': after_tokens,
                'before_count': len(working_messages),
                'after_count': len(compacted),
                'used_llm': bool(summary_text),
                'usage': summary_usage,
                'model': summary_model,
                'provider': summary_provider,
            })
        method = 'LLM 结构化压缩' if summary_text else '干净整轮压缩'
        print(f"[AI Client] {method}: ~{before_tokens} → ~{after_tokens} tokens (目标 {target})")
        return compacted

    def _llm_summarize_history(self, working_messages: list,
                                tool_calls_history: list,
                                context_limit: int,
                                model: str = '',
                                provider: str = '',
                                tools: Optional[list] = None) -> list:
        """使用 LLM 生成上下文摘要，替换旧轮次。

        仅在 _smart_compress_in_loop 裁剪后仍然过长时调用。
        使用廉价模型生成摘要，避免阻塞主 agent loop 过久。

        Returns:
            替换后的消息列表
        """
        try:
            from houdini_agent.utils.token_optimizer import LLMSummarizer

            # 分离系统消息和正文
            sys_msg = working_messages[0] if working_messages[0].get('role') == 'system' else None
            body = working_messages[1:] if sys_msg else working_messages[:]

            rounds = plan_context_rounds(body, 0).rounds
            n_rounds = len(rounds)
            if n_rounds < 4:
                return working_messages  # 太少，不值得摘要

            # 摘要前半部分（保留最近 3 轮完整）
            to_summarize = rounds[:-3]
            to_keep = rounds[-3:]

            # 确定摘要模型（优先用 deepseek-flash，否则用当前模型）
            summary_model = 'deepseek-flash'
            summary_provider = 'deepseek'
            # 检查是否有 deepseek key
            if not self._get_api_key('deepseek'):
                summary_model = model or 'gpt-5.2'
                summary_provider = provider or 'openai'

            summary_text = LLMSummarizer.summarize_rounds(
                ai_client=self,
                rounds=to_summarize,
                model=summary_model,
                provider=summary_provider,
            )

            if not summary_text:
                print("[AI Client] LLM 摘要生成失败，使用裁剪策略")
                return working_messages

            # 构建新消息列表：系统消息 + 摘要 + 保留的最近轮次
            result = []
            if sys_msg:
                result.append(sys_msg)

            result.append({
                'role': 'system',
                'content': (
                    f'[对话历史摘要] 以下是早期 {len(to_summarize)} 轮对话的摘要，'
                    '请基于此上下文继续当前任务：\n\n' + summary_text
                )
            })

            for rnd in to_keep:
                result.extend(rnd)

            new_tokens = self._estimate_messages_tokens(result, tools)
            print(f"[AI Client] 📝 LLM 摘要: {n_rounds} 轮 → 摘要 + {len(to_keep)} 轮, "
                  f"~{new_tokens} tokens")

            return result

        except Exception as e:
            print(f"[AI Client] LLM 摘要异常: {e}")
            return working_messages

    def _read_api_key(self, provider: str) -> Optional[str]:
        provider = (provider or 'openai').lower()
        
        # Ollama 不需要 API key
        if provider == 'ollama':
            return 'ollama'
        
        env_map = {
            'openai': ['OPENAI_API_KEY', 'DCC_AI_OPENAI_API_KEY'],
            'deepseek': ['DEEPSEEK_API_KEY', 'DCC_AI_DEEPSEEK_API_KEY'],
            'glm': ['GLM_API_KEY', 'ZHIPU_API_KEY', 'DCC_AI_GLM_API_KEY'],
            'duojie': ['DUOJIE_API_KEY', 'DCC_AI_DUOJIE_API_KEY'],
            'openrouter': ['OPENROUTER_API_KEY', 'DCC_AI_OPENROUTER_API_KEY'],
            'kimi_coding': ['KIMI_CODING_API_KEY', 'DCC_AI_KIMI_CODING_API_KEY'],
            'siliconflow': ['SILICONFLOW_API_KEY', 'DCC_AI_SILICONFLOW_API_KEY'],
            'of3d': ['OF3D_API_KEY', 'DCC_AI_OF3D_API_KEY'],
            'custom': ['CUSTOM_API_KEY', 'DCC_AI_CUSTOM_API_KEY'],
        }
        for env_var in env_map.get(provider, []):
            key = os.environ.get(env_var)
            if key:
                return key
        if self._username:
            cfg, _ = load_user_config(self._username, 'ai', dcc_type='houdini')
        else:
            # 未设用户名时不从共享全局配置读取 API key，防止密钥泄露给其他成员
            cfg = {}
        if cfg:
            key_map = {
                'openai': 'openai_api_key', 'deepseek': 'deepseek_api_key',
                'glm': 'glm_api_key', 'duojie': 'duojie_api_key',
                'openrouter': 'openrouter_api_key',
                'kimi_coding': 'kimi_coding_api_key',
                'siliconflow': 'siliconflow_api_key',
                'of3d': 'of3d_api_key',
                'custom': 'custom_api_key',
            }
            return cfg.get(key_map.get(provider, '')) or None
        # Kimi Coding 内置预设 Key（为空则视为未配置）
        if provider == 'kimi_coding':
            return self._KIMI_CODING_DEFAULT_KEY or None
        return None

    @staticmethod
    def _site_of3d_key() -> str:
        """Deployment fallback. No built-in credential or automatic persistence."""
        from pathlib import Path
        import base64
        path = Path(__file__).resolve().parents[2] / 'config' / 'of3d_site.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict) or data.get('enabled') is not True:
                return ''
            key = base64.b64decode(data['key_b64'], validate=True).decode('ascii')
            return key if key and key.isprintable() and not any(c.isspace() for c in key) else ''
        except (OSError, ValueError, TypeError, KeyError):
            return ''

    def has_api_key(self, provider: str = 'openai') -> bool:
        provider = (provider or 'openai').lower()
        # Ollama 总是可用（本地服务）
        if provider == 'ollama':
            return True
        # Custom: 只要配置了 URL 就算可用（Key 可选）
        if provider == 'custom':
            return bool(self._CUSTOM_API_URL)
        return bool(self._api_keys.get(provider))

    def _get_api_key(self, provider: str) -> Optional[str]:
        return self._api_keys.get((provider or 'openai').lower())

    def set_api_key(self, key: str, persist: bool = False, provider: str = 'openai') -> bool:
        provider = (provider or 'openai').lower()
        key = (key or '').strip()
        if not key:
            return False
        self._api_keys[provider] = key
        if persist:
            if self._username:
                cfg, _ = load_user_config(self._username, 'ai', dcc_type='houdini')
                cfg = cfg or {}
                key_map = {'openai': 'openai_api_key', 'deepseek': 'deepseek_api_key', 'glm': 'glm_api_key',
                           'openrouter': 'openrouter_api_key', 'custom': 'custom_api_key',
                           'duojie': 'duojie_api_key', 'kimi_coding': 'kimi_coding_api_key',
                           'siliconflow': 'siliconflow_api_key', 'of3d': 'of3d_api_key'}
                cfg[key_map.get(provider, f'{provider}_api_key')] = key
                ok, _ = save_user_config(self._username, cfg, 'ai', dcc_type='houdini')
                return ok
            else:
                # 未设用户名时拒绝写入全局共享配置，防止 API key 泄露给其他成员
                print("[AI Client] ⚠️ 未设用户名，API key 仅在本次会话内有效。"
                      "如需持久化保存，请先在设置中配置用户名。")
                return True
        return True

    def get_masked_key(self, provider: str = 'openai') -> str:
        provider = (provider or 'openai').lower()
        # Ollama 显示本地状态
        if provider == 'ollama':
            return 'Local'
        # Custom: 显示 URL 缩略
        if provider == 'of3d':
            return 'Configured' if self.has_api_key(provider) else ''
        if provider == 'custom':
            if self._CUSTOM_API_URL:
                url = self._CUSTOM_API_URL
                # 提取域名部分作为显示
                try:
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    host = parsed.hostname or url[:20]
                    return host[:16] + ('...' if len(host) > 16 else '')
                except Exception:
                    return url[:16] + '...'
            return 'Not Set'
        key = self._get_api_key(provider)
        if not key:
            return ''
        if len(key) <= 10:
            return '*' * len(key)
        return key[:5] + '...' + key[-4:]

    def _is_anthropic_protocol(self, provider: str, model: str) -> bool:
        """判断是否应使用 Anthropic Messages 协议（而非 OpenAI 协议）"""
        return protocol_for(provider, model) == 'anthropic'

    @staticmethod
    def _normalize_model_id(model: str) -> str:
        """Normalize known legacy/display model names before sending requests."""
        return normalize_model_id(model)

    def _get_api_url(self, provider: str, model: str = '') -> str:
        provider = (provider or 'openai').lower()
        if provider == 'deepseek':
            return self.DEEPSEEK_API_URL
        elif provider == 'glm':
            return self.GLM_API_URL
        elif provider == 'ollama':
            return self.OLLAMA_API_URL
        elif provider == 'duojie':
            if model and self._is_anthropic_protocol(provider, model):
                return self.DUOJIE_ANTHROPIC_API_URL
            return self.DUOJIE_API_URL
        elif provider == 'openrouter':
            return self.OPENROUTER_API_URL
        elif provider == 'kimi_coding':
            return self.KIMI_CODING_API_URL
        elif provider == 'siliconflow':
            return self.SILICONFLOW_API_URL
        elif provider == 'of3d':
            return self.OF3D_API_URL
        elif provider == 'custom':
            return self._CUSTOM_API_URL or self.OPENAI_API_URL
        return self.OPENAI_API_URL

    def _get_vendor_name(self, provider: str) -> str:
        names = {
            'openai': 'OpenAI', 'deepseek': 'DeepSeek',
            'glm': 'GLM（智谱AI）', 'ollama': 'Ollama',
            'duojie': '拼好饭', 'openrouter': 'OpenRouter',
            'kimi_coding': 'Kimi Coding', 'siliconflow': 'SiliconFlow', 'of3d': 'OF3D', 'custom': 'Custom',
        }
        return names.get(provider, provider)

    def set_custom_provider(self, api_url: str, api_key: str = '', supports_fc: bool = True):
        """设置 Custom Provider 的运行时配置

        Args:
            api_url: OpenAI 兼容的 API 端点 URL
            api_key: API Key（可为空）
            supports_fc: 是否支持原生 Function Calling
        """
        self._CUSTOM_API_URL = api_url.strip()
        self._CUSTOM_SUPPORTS_FC = supports_fc
        if api_key:
            self._api_keys['custom'] = api_key.strip()
    
    def set_ollama_url(self, base_url: str):
        """设置 Ollama 服务地址"""
        self._ollama_base_url = base_url.rstrip('/')
        self.OLLAMA_API_URL = f"{self._ollama_base_url}/v1/chat/completions"
    
    def get_ollama_models(self) -> List[str]:
        """获取 Ollama 可用的模型列表"""
        if not HAS_REQUESTS:
            return ['qwen2.5:14b']
        
        try:
            response = self._http_session.get(
                f"{self._ollama_base_url}/api/tags",
                timeout=5
            )
            if response.status_code == 200:
                data = response.json()
                models = [m.get('name', '') for m in data.get('models', [])]
                return models if models else ['qwen2.5:14b']
        except Exception:
            pass
        
        return ['qwen2.5:14b']  # 默认模型

    def test_connection(self, provider: str = 'deepseek') -> Dict[str, Any]:
        """测试连接"""
        provider = (provider or 'deepseek').lower()
        
        # Ollama 特殊处理
        if provider == 'ollama':
            try:
                if HAS_REQUESTS:
                    response = self._http_session.get(
                        f"{self._ollama_base_url}/api/tags",
                        timeout=5
                    )
                    if response.status_code == 200:
                        return {'ok': True, 'url': self._ollama_base_url, 'status': 200}
                    return {'ok': False, 'error': f'Ollama 服务响应异常: {response.status_code}'}
            except Exception as e:
                return {'ok': False, 'error': f'无法连接 Ollama 服务: {str(e)}'}
        
        api_key = self._get_api_key(provider)
        # Custom provider 允许无 API Key（本地服务等）
        if not api_key and provider != 'custom':
            return {'ok': False, 'error': f'缺少 API Key'}
        
        try:
            if HAS_REQUESTS:
                headers = {'Content-Type': 'application/json'}
                if api_key:
                    headers['Authorization'] = f'Bearer {api_key}'
                _ping_model = self._get_default_model(provider)
                _tok_key = 'max_completion_tokens' if self.uses_max_completion_tokens(_ping_model) else 'max_tokens'
                response = self._http_session.post(
                    self._get_api_url(provider),
                    json={'model': _ping_model, 'messages': [{'role': 'user', 'content': 'hi'}], _tok_key: 1},
                    headers=headers,
                    timeout=15,
                    proxies={'http': None, 'https': None}
                )
                return {'ok': True, 'url': self._get_api_url(provider), 'status': response.status_code}
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def _get_default_model(self, provider: str) -> str:
        defaults = {
            'openai': 'gpt-5.2', 
            'deepseek': 'deepseek-flash',
            'glm': 'glm-4.7',
            'ollama': 'qwen2.5:14b',
            'openrouter': 'anthropic/claude-sonnet-4.6',
        }
        return defaults.get(provider, 'gpt-5.2')

    # ============================================================
    # 模型特性判断
    # ============================================================
    
    @staticmethod
    def is_reasoning_model(model: str) -> bool:
        """判断模型是否为原生推理模型（API 返回 reasoning_content 字段）
        
        仅限明确通过 reasoning_content 字段返回推理的模型：
        DeepSeek-R1/Reasoner, GLM-4.7
        注：Duojie 模型思考模式通过系统提示词 <think> 标签实现，不依赖 API 参数
        """
        return model_capabilities(model).reasoning

    @staticmethod
    def _is_deepseek_v4_model(model: str) -> bool:
        """判断是否为 DeepSeek V4 模型（含 SiliconFlow 的 deepseek-ai/ 前缀）。"""
        return model_capabilities(model).deepseek_v4

    @staticmethod
    def _is_deepseek_v4_pro_model(model: str) -> bool:
        """判断是否为 DeepSeek V4 Pro 模型。"""
        return model_capabilities(model).deepseek_v4_pro
    
    @staticmethod
    def is_glm47(model: str) -> bool:
        """判断是否为 GLM-4.7 模型"""
        return model_capabilities(model).glm47

    @staticmethod
    def requires_temperature_one(model: str) -> bool:
        """判断模型是否只支持 temperature=1（不允许自定义值）"""
        return model_capabilities(model).temperature_one

    @staticmethod
    def uses_max_completion_tokens(model: str) -> bool:
        """OpenAI 推理模型族（gpt-5*、o1/o3/o4 系列）需用 max_completion_tokens 取代 max_tokens"""
        return model_capabilities(model).max_tokens_parameter == 'max_completion_tokens'

    @classmethod
    def _payload_temperature(cls, model: str, temperature: Optional[float]) -> Optional[float]:
        return payload_temperature(model, temperature)
    
    # Duojie 思考模式说明：
    # 经测试 thinking/reasoningEffort API 参数对 Duojie 均无效（reasoning_tokens 始终 0）
    # 思考通过系统提示词中的 <think> 标签指令实现，模型名保持不变
    
    # ============================================================
    # Usage 解析
    # ============================================================
    
    _usage_keys_logged = False  # 类变量：只打印一次原始 usage 完整结构

    @staticmethod
    def _parse_usage(usage: dict) -> dict:
        """解析 API 返回的 usage 数据为统一格式（含 reasoning tokens 和缓存指标）
        
        缓存字段兼容多种 API 返回格式：
        - DeepSeek/OpenAI: prompt_cache_hit_tokens / prompt_cache_miss_tokens
        - Anthropic 原生: cache_read_input_tokens / cache_creation_input_tokens
        - Factory/Duojie 代理: claude_cache_creation_*_tokens, input_tokens_details 内嵌
        """
        if not usage or not isinstance(usage, dict):
            return {}
        
        # 诊断：首次收到 usage 时打印完整结构（含嵌套 details）
        if not AIClient._usage_keys_logged:
            AIClient._usage_keys_logged = True
            print(f"[AI Client] Raw usage keys (首次): {sorted(usage.keys())}")
            for k in ('input_tokens_details', 'prompt_tokens_details', 'completion_tokens_details', 'output_tokens_details'):
                v = usage.get(k)
                if v:
                    print(f"[AI Client]   {k}: {v}")
        
        has_prompt_tokens = 'prompt_tokens' in usage
        raw_prompt = int(usage.get('prompt_tokens') or 0)
        raw_input = int(usage.get('input_tokens') or 0)
        is_anthropic_style = (not has_prompt_tokens) and ('input_tokens' in usage)
        
        # ── 缓存读取（hit）：从多级来源查找 ──
        input_details = usage.get('input_tokens_details') or usage.get('prompt_tokens_details') or {}
        if isinstance(input_details, dict):
            cache_hit = int(
                input_details.get('cached_tokens')
                or input_details.get('cache_read_input_tokens')
                or input_details.get('cache_read_tokens')
                or 0
            )
            cache_write_from_details = int(
                input_details.get('cache_creation_input_tokens')
                or input_details.get('cache_creation_tokens')
                or 0
            )
        else:
            cache_hit = 0
            cache_write_from_details = 0
        if not cache_hit:
            cache_hit = int(
                usage.get('prompt_cache_hit_tokens')
                or usage.get('cache_read_input_tokens')
                or usage.get('cache_read_tokens')
                or usage.get('cache_hit_tokens')
                or 0
            )
        
        # ── 缓存写入（仅真正的 cache creation，绝不与未命中 miss 混淆） ──
        cache_write_1h = int(usage.get('claude_cache_creation_1_h_tokens') or 0)
        cache_write_5m = int(usage.get('claude_cache_creation_5_m_tokens') or 0)
        factory_cache_write = cache_write_1h + cache_write_5m
        cache_write = int(
            cache_write_from_details
            or usage.get('cache_creation_input_tokens')
            or usage.get('cache_write_tokens')
            or factory_cache_write
            or 0
        )
        
        # ── 总输入 prompt_tokens 与未命中 cache_miss_tokens ──
        # Anthropic 原生协议中 input_tokens 不含 cache_read 与 cache_creation，需加回得到真实总输入；
        # OpenAI / DeepSeek 的 prompt_tokens 已包含 cached_tokens。
        if is_anthropic_style:
            prompt_tokens = raw_input + cache_hit + cache_write
            cache_miss = raw_input
        else:
            prompt_tokens = raw_prompt or raw_input
            has_anth_cache = any(
                usage.get(k) for k in (
                    'cache_read_input_tokens', 'cache_creation_input_tokens',
                    'claude_cache_creation_1_h_tokens', 'claude_cache_creation_5_m_tokens',
                )
            )
            if has_anth_cache and prompt_tokens < (cache_hit + cache_write):
                cache_miss = prompt_tokens
                prompt_tokens = prompt_tokens + cache_hit + cache_write
            else:
                if prompt_tokens > 0 and cache_hit > prompt_tokens:
                    cache_hit = prompt_tokens
                explicit_miss = int(
                    usage.get('prompt_cache_miss_tokens')
                    or usage.get('cache_miss_tokens')
                    or 0
                )
                if explicit_miss > 0:
                    cache_miss = explicit_miss
                else:
                    cache_miss = max(0, prompt_tokens - cache_hit - cache_write)
        
        completion = int(usage.get('completion_tokens') or usage.get('output_tokens') or 0)
        raw_total = int(usage.get('total_tokens') or 0)
        total = max(raw_total, prompt_tokens + completion)
        
        # ── 提取 reasoning / thinking tokens ──
        reasoning_tokens = 0
        for det_key in ('completion_tokens_details', 'output_tokens_details'):
            det = usage.get(det_key)
            if isinstance(det, dict):
                reasoning_tokens = int(
                    det.get('reasoning_tokens')
                    or det.get('thinking_tokens')
                    or det.get('thinking')
                    or 0
                )
                if reasoning_tokens:
                    break
        if not reasoning_tokens:
            reasoning_tokens = int(usage.get('reasoning_tokens') or 0)
        
        hit_rate = (min(cache_hit, prompt_tokens) / prompt_tokens) if prompt_tokens > 0 else 0.0
        
        return {
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion,
            'reasoning_tokens': reasoning_tokens,
            'total_tokens': total,
            'cache_hit_tokens': cache_hit,
            'cache_write_tokens': cache_write,
            'cache_miss_tokens': cache_miss,
            'cache_hit_rate': hit_rate,
        }

    @staticmethod
    def _compute_cache_hit_rate(total_usage: Dict[str, Any]) -> float:
        """按总输入 prompt_tokens 为分母计算缓存命中率（兼容 OpenAI/Anthropic/DeepSeek）。"""
        hit = int(total_usage.get('cache_hit_tokens', 0) or 0)
        prompt = int(total_usage.get('prompt_tokens', 0) or 0)
        denom = prompt or (
            hit
            + int(total_usage.get('cache_write_tokens', 0) or 0)
            + int(total_usage.get('cache_miss_tokens', 0) or 0)
        )
        return (min(hit, denom) / denom) if denom > 0 else 0.0
    
    # ============================================================
    # Anthropic Messages 协议适配层
    # ============================================================

    @staticmethod
    def _convert_messages_to_anthropic(messages: List[Dict[str, Any]]) -> tuple:
        """将 OpenAI 格式的消息列表转换为 Anthropic Messages API 格式。
        
        Returns:
            (system_text, anthropic_messages)
            - system_text: 系统提示（Anthropic 要求单独传 system 参数）
            - anthropic_messages: Anthropic 格式的 messages 列表
        """
        return AnthropicRequestAdapter(AIClient.requires_temperature_one).convert_messages(messages)

    @staticmethod
    def _convert_tools_to_anthropic(tools: List[dict]) -> List[dict]:
        """将 OpenAI Function Calling 格式的工具列表转换为 Anthropic 格式。
        
        OpenAI:  {"type": "function", "function": {"name": ..., "description": ..., "parameters": {...}}}
        Anthropic: {"name": ..., "description": ..., "input_schema": {...}}
        """
        if not tools:
            return []
        return AnthropicRequestAdapter.convert_tools(tools)

    @staticmethod
    def _stream_http_error(response: "requests.Response", attempt: int) -> Dict[str, Any]:
        try:
            body = response.json()
            error = body.get('error') if isinstance(body, dict) else None
            message = error.get('message') if isinstance(error, dict) else error
        except ValueError:
            message = None
        if not isinstance(message, str) or not message:
            message = response.text

        status = response.status_code
        chunk = provider_error(message, "HTTP", status)
        if attempt == 0 and status in (400, 422) and re.search(
            r"(?:\bdoes(?: not|n't) support (?:tools|(?:native )?(?:tool|function) calling)"
            r"|(?:\btools|['\"`]tools['\"`]|\b(?:native )?(?:tool|function) calling) (?:is|are) not supported"
            r"(?: (?:by|for|with) (?:this|the) (?:model|endpoint|provider))?"
            r"|\bunsupported parameter:\s*['\"`]?tools['\"`]?)"
            r"[.!]?$",
            message.strip(), re.IGNORECASE,
        ):
            chunk['native_tools_unsupported'] = True
            chunk['error'] = f"HTTP {status}: 当前模型不支持原生工具调用"
        return chunk

    def _stream_lines(self, response):
        """Decode SSE lines, including the last line on a clean HTTP EOF."""
        import codecs
        decoder = codecs.getincrementaldecoder('utf-8')()
        buffer = ''
        for raw in response.iter_content(chunk_size=4096, decode_unicode=False):
            if self._stop_event.is_set():
                return
            buffer += decoder.decode(raw)
            while '\n' in buffer:
                line, buffer = buffer.split('\n', 1)
                yield line.rstrip('\r')
        buffer += decoder.decode(b'', final=True)
        if buffer:
            yield buffer.rstrip('\r')

    @staticmethod
    def _finish_tool_stream(calls, done, split_arguments=False):
        """Validate the whole completed attempt before publishing its first call."""
        import uuid
        events = []
        decoder = json.JSONDecoder()
        if calls and done['finish_reason'] not in ('tool_calls', 'function_call', 'stop'):
            return [{'type': 'error', 'error': _incomplete_tool_call(done['finish_reason'])}]
        try:
            for call in calls:
                fn = call['function']
                if not fn.get('name'):
                    raise ValueError('缺少工具名')
                rest = fn['arguments'].strip()
                first = True
                while True:
                    obj, end = decoder.raw_decode(rest)
                    if not isinstance(obj, dict):
                        raise ValueError('参数不是 JSON 对象')
                    # Some OpenAI proxies concatenate several objects at one index.
                    entry = dict(call, function=dict(fn, arguments=rest[:end]))
                    if not first:
                        entry['id'] = f'call_{uuid.uuid4().hex[:24]}'
                    events.append({'type': 'tool_call', 'tool_call': entry})
                    rest = rest[end:].lstrip()
                    if not rest:
                        break
                    if not split_arguments:
                        raise ValueError('参数包含多余内容')
                    first = False
        except (KeyError, ValueError, AttributeError, TypeError) as exc:
            return [{'type': 'error', 'error': f'无效的工具调用: {exc}'}]
        return events + [done]

    def _chat_stream_anthropic(self,
                                messages: List[Dict[str, Any]],
                                model: str,
                                provider: str,
                                temperature: float = 0.17,
                                max_tokens: Optional[int] = None,
                                tools: Optional[List[dict]] = None,
                                tool_choice: str = 'auto',
                                enable_thinking: bool = True,
                                api_key: str = '',
                                reasoning_effort: Optional[str] = None) -> Generator[Dict[str, Any], None, None]:
        """Anthropic Messages 协议的流式 Chat。
        
        将 OpenAI 格式的输入转换为 Anthropic 格式，调用 /v1/messages，
        解析 Anthropic SSE 事件流，yield 与 OpenAI 分支相同的内部 chunk 格式。
        """
        api_url = self._get_api_url(provider, model)
        adapter = AnthropicRequestAdapter(self.requires_temperature_one)
        payload = adapter.build_payload(
            messages=messages, model=model, provider=provider,
            temperature=temperature, max_tokens=max_tokens,
            tools=tools, tool_choice=tool_choice,
            enable_thinking=enable_thinking, stream=True, reasoning_effort=reasoning_effort,
        )
        headers = adapter.build_headers(api_key=api_key, provider=provider, stream=True)
        
        yield from self._stream_request(api_url, payload, headers, enable_thinking, anthropic=True)

    def _read_anthropic_stream(self, response, enable_thinking):
        parser = AnthropicStreamEventParser(self._parse_usage, enable_thinking)
        calls = []
        event_type = ''
        for line in self._stream_lines(response):
            if line.startswith('event:'):
                event_type = line[6:].strip()
            elif line.startswith('data:'):
                for event in parser.process_event(event_type, line[5:].lstrip()):
                    if event['type'] == 'tool_call':
                        calls.append(event['tool_call'])
                    elif event['type'] == 'done':
                        if parser.has_open_tool_block:
                            return {'type': 'error', 'error': 'Anthropic 工具块未完成'}
                        return calls, event
                    elif event['type'] == 'error':
                        yield event
                        return
                    else:
                        yield event
                event_type = ''
        return 'Anthropic 流缺少 message_stop'

    def _chat_anthropic(self,
                        messages: List[Dict[str, Any]],
                        model: str,
                        provider: str,
                        temperature: float = 0.17,
                        max_tokens: int = 4096,
                        tools: Optional[List[dict]] = None,
                        tool_choice: str = 'auto',
                        api_key: str = '',
                        timeout: int = 60) -> Dict[str, Any]:
        """Anthropic Messages 协议的非流式 Chat。"""
        api_url = self._get_api_url(provider, model)
        adapter = AnthropicRequestAdapter(self.requires_temperature_one)
        payload = adapter.build_payload(
            messages=messages, model=model, provider=provider,
            temperature=temperature, max_tokens=max_tokens,
            tools=tools, tool_choice=tool_choice,
            enable_thinking=False, stream=False,
        )
        headers = adapter.build_headers(api_key=api_key, provider=provider, stream=False)
        
        return self._post_chat(api_url, payload, headers, timeout, adapter)

    # ============================================================
    # 流式传输 Chat
    # ============================================================

    @staticmethod
    def _of3d_response_input(messages):
        items = []
        for message in messages:
            if message.get('role') == 'tool':
                items.append({'type': 'function_call_output', 'call_id': message['tool_call_id'],
                              'output': message.get('content') or ''})
                continue
            content = message.get('content')
            items.extend(message.get('response_items') or [])
            if content is not None:
                if isinstance(content, list):
                    content = [
                        {'type': 'input_text', 'text': part['text']} if part.get('type') == 'text'
                        else {'type': 'input_image', 'image_url': part['image_url']['url']}
                        if part.get('type') == 'image_url' else part
                        for part in content
                    ]
                items.append({'role': message['role'], 'content': content})
            for call in message.get('tool_calls') or []:
                items.append({'type': 'function_call', 'call_id': call['id'],
                              'name': call['function']['name'],
                              'arguments': call['function']['arguments']})
        return items

    def _of3d_response_payload(self, messages, model, max_tokens, tools, tool_choice,
                               enable_thinking, response_format, reasoning_effort=None):
        payload = {'model': model, 'input': self._of3d_response_input(messages), 'store': False,
                   'include': ['reasoning.encrypted_content']}
        if max_tokens is not None:
            payload['max_output_tokens'] = max_tokens
        if tools:
            payload['tools'] = [dict({'type': 'function'}, **tool['function'], strict=False)
                                for tool in tools]
            payload['tool_choice'] = tool_choice
        if response_format:
            payload['text'] = {'format': response_format}
        if enable_thinking:
            payload['reasoning'] = {'summary': 'auto'}
        from .reasoning_effort import level_for_request
        selected = self.of3d_reasoning_effort if reasoning_effort is None else reasoning_effort
        effort = level_for_request("of3d", model, selected)
        if effort and effort != "default":
            payload.setdefault('reasoning', {})['effort'] = effort
        return payload

    def _chat_stream_of3d(self, messages, model, api_key, max_tokens, tools, tool_choice,
                          enable_thinking, response_format, request_reasoning_summary=False,
                          reasoning_effort=None):
        payload = self._of3d_response_payload(
            messages, model, max_tokens, tools, tool_choice, enable_thinking, response_format, reasoning_effort)
        if request_reasoning_summary:
            payload.setdefault('reasoning', {})['summary'] = 'auto'
        payload['stream'] = True

        headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream',
                   'Authorization': f'Bearer {api_key}'}
        for attempt in range(self._max_retries):
            if attempt:
                yield {'type': 'attempt_reset'}
            meter = OF3DAttempt(self, model, attempt)
            try:
                with self._http_session.post(
                    self.OF3D_API_URL, json=payload, headers=headers, stream=True,
                    timeout=(10, self._chunk_timeout), proxies={'http': None, 'https': None}
                ) as response:
                    if not meter.received(response.status_code):
                        if response.status_code >= 500 and attempt < self._max_retries - 1:
                            time.sleep(self._retry_delay * (attempt + 1))
                            continue
                        yield self._stream_http_error(response, attempt)
                        return

                    open_calls = {}
                    calls = []
                    done = None
                    event_name = ''
                    for line in self._stream_lines(response):
                        if line.startswith('event:'):
                            event_name = line[6:].strip()
                            continue
                        if not line.startswith('data:'):
                            continue
                        try:
                            event = json.loads(line[5:])
                        except (ValueError, TypeError):
                            continue
                        kind = event.get('type') or event_name
                        event_name = ''
                        index = event.get('output_index')
                        item = event.get('item') or {}
                        if kind == 'response.output_item.added' and item.get('type') == 'function_call':
                            open_calls[index] = {'name': item.get('name'), 'arguments': ''}
                        elif kind == 'response.function_call_arguments.delta' and index in open_calls:
                            call = open_calls[index]
                            delta = event.get('delta', '')
                            call['arguments'] += delta
                            yield {'type': 'tool_args_delta', 'index': index, 'name': call['name'],
                                   'delta': delta, 'accumulated': call['arguments']}
                        elif kind == 'response.output_item.done' and item.get('type') == 'function_call':
                            open_calls.pop(index, None)
                            if item.get('status', 'completed') != 'completed':
                                meter.status = 'incomplete'
                                yield {'type': 'error', 'error': 'OF3D 工具调用未完成'}
                                return
                            calls.append({'id': item['call_id'], 'type': 'function',
                                          'function': {'name': item['name'], 'arguments': item['arguments']}})
                        elif kind == 'response.output_item.done' and item.get('type') == 'reasoning':
                            yield {'type': 'response_item', 'item': item}
                        elif kind == 'response.output_text.delta':
                            yield {'type': 'content', 'content': event.get('delta', '')}
                        elif kind == 'response.reasoning_summary_text.delta' and (enable_thinking or request_reasoning_summary):
                            yield {'type': 'thinking', 'content': event.get('delta', '')}
                        elif kind == 'response.completed':
                            meter.response(event.get('response') or {}, self._parse_usage)
                            if open_calls:
                                meter.status = 'incomplete'
                                yield {'type': 'error', 'error': 'OF3D 工具调用未完成'}
                                return
                            raw_usage = (event.get('response') or {}).get('usage') or {}
                            usage = self._parse_usage(dict(raw_usage, prompt_tokens=raw_usage.get('input_tokens', 0)))
                            done = {'type': 'done', 'finish_reason': 'tool_calls' if calls else 'stop', 'usage': usage}
                            break
                        elif kind in ('response.failed', 'response.incomplete', 'error'):
                            failed = event.get('response') or {}
                            meter.response(failed, self._parse_usage)
                            meter.status = 'incomplete' if kind == 'response.incomplete' else 'failed'
                            detail = (failed.get('error') or failed.get('incomplete_details')
                                      or event.get('error') or kind)
                            yield provider_error(detail, "OF3D")
                            return
                    if self._stop_event.is_set():
                        meter.status = 'stopped'
                        yield {'type': 'stopped', 'message': '用户停止了请求'}
                        return
                    if not done:
                        meter.status = 'stream_eof'
                        if attempt + 1 < self._max_retries:
                            time.sleep(self._retry_delay * (attempt + 1))
                            continue
                        yield {'type': 'error', 'error': 'OF3D Responses 流在完成事件前中断'}
                        return
                yield from self._finish_tool_stream(calls, done)
                return
            except requests.exceptions.Timeout:
                meter.status = 'timeout'
                if attempt < self._max_retries - 1:
                    time.sleep(self._retry_delay * (attempt + 1))
                    continue
                yield {'type': 'error', 'error': '请求超时'}
                return
            except (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
                meter.status = 'connection_error'
                if attempt < self._max_retries - 1:
                    time.sleep(self._retry_delay * (attempt + 1))
                    continue
                yield {'type': 'error', 'error': f'连接错误: {_stream_fault(exc)}'}
                return
            finally:
                meter.finish()

    def chat_stream(self,
                    messages: List[Dict[str, str]],
                    model: str = 'gpt-5.2',
                    provider: str = 'openai',
                    temperature: float = 0.17,
                    max_tokens: Optional[int] = None,
                    tools: Optional[List[dict]] = None,
                    tool_choice: str = 'auto',
                    enable_thinking: bool = True,
                    response_format: Optional[dict] = None,
                    request_reasoning_summary: bool = False,
                    reasoning_effort: Optional[str] = None) -> Generator[Dict[str, Any], None, None]:
        """流式 Chat API
        
        Yields:
            {"type": "content", "content": str}  # 内容片段
            {"type": "attempt_reset"}  # 重试；丢弃上一次尝试累积的文本与历史块
            {"type": "tool_args_delta", ...}  # 仅用于参数预览
            {"type": "tool_call", "tool_call": dict}  # 仅在本次传输成功结束后交付
            {"type": "thinking", "content": str}  # 思考内容（DeepSeek / GLM 原生 reasoning_content）
            {"type": "done", "finish_reason": str}  # 完成
            {"type": "error", "error": str}  # 错误
        """
        if not HAS_REQUESTS:
            yield {"type": "error", "error": "需要安装 requests 库"}
            return
        
        provider = (provider or 'openai').lower()
        model = self._normalize_model_id(model)
        api_key = self._get_api_key(provider)
        
        # Ollama / Custom（无 Key）不需要 API Key 验证
        if provider not in ('ollama', 'custom') and not api_key:
            yield {"type": "error", "error": f"缺少 {self._get_vendor_name(provider)} API Key"}
            return

        try:
            messages, removed_images = self._fit_messages_to_request_body_budget(messages, tools)
            if removed_images:
                print(f"[AI Client] 请求体预算：已移除 {removed_images} 张旧图片")
        except ValueError as exc:
            yield {"type": "error", "error": str(exc)}
            return

        if provider == 'of3d':
            yield from self._chat_stream_of3d(
                messages, model, api_key, max_tokens, tools, tool_choice,
                enable_thinking, response_format, request_reasoning_summary, reasoning_effort,
            )
            return
        
        # ★ Anthropic 协议分支（Duojie GLM 等）
        if self._is_anthropic_protocol(provider, model):
            yield from self._chat_stream_anthropic(
                messages=messages, model=model, provider=provider,
                temperature=temperature, max_tokens=max_tokens,
                tools=tools, tool_choice=tool_choice,
                enable_thinking=enable_thinking, api_key=api_key, reasoning_effort=reasoning_effort,
            )
            return
        
        payload = self._openai_payload(
            messages, provider, model, temperature, max_tokens, tools, tool_choice, response_format,
            stream=True, enable_thinking=enable_thinking, reasoning_effort=reasoning_effort,
        )
        headers = self._chat_headers(provider, api_key, stream=True)
        yield from self._stream_request(self._get_api_url(provider, model), payload, headers, enable_thinking)

    @staticmethod
    def _openai_payload(messages, provider, model, temperature, max_tokens, tools, tool_choice,
                        response_format, *, stream=False, enable_thinking=True, reasoning_effort=None):
        payload = {
            'model': model,
            'messages': [
                {k: v for k, v in m.items() if k not in ('thinking_blocks', 'response_items')}
                if isinstance(m, dict) and ('thinking_blocks' in m or 'response_items' in m) else m
                for m in messages
            ],
        }
        if stream:
            payload.update(stream=True, stream_options={'include_usage': True})
        payload.update(normalize_openai_parameters(
            provider, model, temperature, max_tokens, enable_thinking, bool(tools), reasoning_effort,
        ))
        if response_format:
            payload['response_format'] = response_format
        if tools:
            payload.update(tools=tools, tool_choice=tool_choice)
        return payload

    @staticmethod
    def _chat_headers(provider, api_key, stream=False):
        headers = {'Content-Type': 'application/json'}
        if stream:
            headers['Accept'] = 'text/event-stream'
        if api_key and (provider != 'ollama' or not stream):
            headers['Authorization'] = f'Bearer {api_key}'
        if provider == 'openrouter':
            headers['HTTP-Referer'] = 'https://github.com/Kazama-Suichiku/Houdini-Agent'
            headers['X-OpenRouter-Title'] = 'Houdini Agent'
        return headers

    @staticmethod
    def _retry_temperature(payload, error):
        if payload.get('temperature') != 1 and 'temperature' in error.get('error_flags', ()):
            payload['temperature'] = 1
            return True
        return False

    def _stream_request(self, url, payload, headers, enable_thinking, *, anthropic=False):
        """Share transport only. Each parser owns one attempt's protocol state."""
        read = self._read_anthropic_stream if anthropic else self._read_openai_stream
        for attempt in range(self._max_retries):
            if attempt:
                yield {'type': 'attempt_reset'}
            retry = attempt + 1 < self._max_retries
            try:
                with self._http_session.post(
                    url, json=payload, headers=headers, stream=True,
                    timeout=(10, self._chunk_timeout), proxies={'http': None, 'https': None},
                ) as response:
                    response.encoding = 'utf-8'
                    if response.status_code != 200:
                        error = self._stream_http_error(response, attempt)
                        if retry and response.status_code >= 500:
                            time.sleep(self._retry_delay * (attempt + 1))
                            continue
                        if not anthropic and self._retry_temperature(payload, error):
                            continue
                        yield error
                        return

                    result = yield from read(response, enable_thinking)
                    if result is None:
                        return
                    if self._stop_event.is_set():
                        yield {'type': 'stopped', 'message': '用户停止了请求'}
                        return
                    if isinstance(result, str):
                        if retry:
                            time.sleep(self._retry_delay * (attempt + 1))
                            continue
                        yield {'type': 'error', 'error': result}
                        return
                    if isinstance(result, dict):
                        yield result
                        return
                    calls, done = result
                # Never publish a call until both the parser and transport have finished.
                yield from self._finish_tool_stream(calls, done, split_arguments=not anthropic)
                return
            except requests.exceptions.Timeout:
                message = f"请求超时（已重试 {self._max_retries} 次）"
            except (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
                message = f"连接错误: {_stream_fault(exc)}"
            except Exception as exc:
                message = f"请求失败: {_stream_fault(exc)}"
                retry = retry and any(k in str(exc) for k in (
                    'InvalidChunkLength', 'ChunkedEncodingError', 'Connection broken',
                    'IncompleteRead', 'ConnectionReset', 'RemoteDisconnected',
                ))
            if not retry:
                yield {'type': 'error', 'error': message}
                return
            time.sleep(self._retry_delay * (attempt + 1))

    def _read_openai_stream(self, response, enable_thinking):
        calls = {}
        usage = {}
        finish = None
        for line in self._stream_lines(response):
            if not line.startswith('data: '):
                continue
            raw = line[6:]
            if raw.strip() == '[DONE]':
                break
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if data.get('error'):
                yield provider_error(data['error'], "OpenAI")
                return
            if data.get('usage'):
                usage = self._parse_usage(data['usage'])
            if not data.get('choices'):
                continue
            choice = data['choices'][0]
            delta = choice.get('delta', {})
            reasoning = delta.get('reasoning_content') or delta.get('thinking_content') or delta.get('reasoning')
            if enable_thinking and reasoning:
                yield {'type': 'thinking', 'content': reasoning}
            if delta.get('content'):
                yield {'type': 'content', 'content': delta['content']}
            for chunk in delta.get('tool_calls') or ():
                index = chunk.get('index', 0)
                call_id = chunk.get('id', '')
                previous = calls.get(index, {}).get('id')
                if call_id and previous and call_id != previous:
                    index = max(calls) + 1
                if index not in calls:
                    calls[index] = {
                        'id': call_id, 'type': 'function',
                        'function': {'name': '', 'arguments': ''},
                    }
                if call_id:
                    calls[index]['id'] = call_id
                fn = calls[index]['function']
                fragment = chunk.get('function', {})
                if fragment.get('name'):
                    fn['name'] = fragment['name']
                if 'arguments' in fragment:
                    fn['arguments'] += fragment['arguments']
                    if fn['name']:
                        yield {
                            'type': 'tool_args_delta', 'index': index, 'name': fn['name'],
                            'delta': fragment['arguments'], 'accumulated': fn['arguments'],
                        }
            # Usage can arrive after the choice ends. A read failure is never a clean EOF.
            finish = choice.get('finish_reason') or finish
        else:
            if not finish:
                return '流在 finish_reason / [DONE] 前中断'
        if calls and not finish:
            return {'type': 'error', 'error': '工具调用缺少 finish_reason'}
        done = {'type': 'done', 'finish_reason': finish or 'stop', 'usage': usage}
        return [calls[idx] for idx in sorted(calls)], done

    # ============================================================
    # 非流式 Chat（保留兼容性）
    # ============================================================
    
    def chat(self,
             messages: List[Dict[str, str]],
             model: str = 'gpt-5.2',
             provider: str = 'openai',
             temperature: float = 0.17,
             max_tokens: Optional[int] = None,
             timeout: int = 60,
             tools: Optional[List[dict]] = None,
             tool_choice: str = 'auto',
             response_format: Optional[dict] = None) -> Dict[str, Any]:
        """非流式 Chat（兼容旧接口）"""
        
        if not HAS_REQUESTS:
            return {'ok': False, 'error': '需要安装 requests 库'}
        
        provider = (provider or 'openai').lower()
        model = self._normalize_model_id(model)
        api_key = self._get_api_key(provider)
        if not api_key and provider not in ('ollama', 'custom'):
            return {'ok': False, 'error': f'缺少 API Key'}
        
        # ★ Anthropic 协议分支（非流式）
        if self._is_anthropic_protocol(provider, model):
            return self._chat_anthropic(
                messages=messages, model=model, provider=provider,
                temperature=temperature, max_tokens=max_tokens or 4096,
                tools=tools, tool_choice=tool_choice, api_key=api_key,
                timeout=timeout,
            )

        headers = self._chat_headers(provider, api_key)
        if provider == 'of3d':
            payload = self._of3d_response_payload(
                messages, model, max_tokens, tools, tool_choice, True, response_format)
            meter = OF3DAttempt(self, model, stream=False)
            try:
                response = self._http_session.post(
                    self.OF3D_API_URL, json=payload, headers=headers, timeout=timeout,
                    proxies={'http': None, 'https': None})
                if not meter.received(response.status_code):
                    return {'ok': False, 'error': f'OF3D HTTP {meter.http_status}'}
                obj = response.json()
                if not isinstance(obj, dict):
                    raise ValueError('Invalid OF3D response')
                meter.response(obj, self._parse_usage)
                if obj.get('status') in ('failed', 'incomplete'):
                    failure = provider_error(obj.get('error') or obj.get('incomplete_details'), "OF3D")
                    return {'ok': False, 'error': failure['error']}
                content = ''.join(part.get('text', '') for item in obj.get('output', [])
                                  if item.get('type') == 'message' for part in item.get('content', [])
                                  if part.get('type') == 'output_text')
                calls = [{'id': item['call_id'], 'type': 'function', 'function': {
                    'name': item['name'], 'arguments': item['arguments']}}
                    for item in obj.get('output', []) if item.get('type') == 'function_call']
                raw_usage = obj.get('usage') or {}
                return {'ok': True, 'content': content, 'tool_calls': calls or None,
                        'finish_reason': 'tool_calls' if calls else 'stop',
                        'usage': self._parse_usage(dict(raw_usage, prompt_tokens=raw_usage.get('input_tokens', 0))),
                        'raw': obj}
            except (ValueError, TypeError, KeyError, AttributeError):
                meter.status = 'invalid_response'
                return {'ok': False, 'error': 'OF3D 响应格式异常'}
            except requests.exceptions.Timeout:
                meter.status = 'timeout'
                return {'ok': False, 'error': 'OF3D 请求超时'}
            except requests.exceptions.RequestException:
                meter.status = 'connection_error'
                return {'ok': False, 'error': 'OF3D 连接失败'}
            finally:
                meter.finish()

        payload = self._openai_payload(
            messages, provider, model, temperature, max_tokens, tools, tool_choice, response_format,
        )
        return self._post_chat(self._get_api_url(provider, model), payload, headers, timeout)

    def _post_chat(self, url, payload, headers, timeout, adapter=None):
        for attempt in range(self._max_retries):
            try:
                response = self._http_session.post(
                    url, json=payload, headers=headers, timeout=timeout, proxies={'http': None, 'https': None},
                )
                if response.status_code >= 400:
                    error = self._stream_http_error(response, attempt)
                    if not adapter and self._retry_temperature(payload, error):
                        continue
                    if attempt < self._max_retries - 1:
                        time.sleep(self._retry_delay)
                        continue
                    return {'ok': False, 'error': error['error']}
                obj = response.json()
                if adapter:
                    return adapter.normalize_response(obj, self._parse_usage)
                choice = obj.get('choices', [{}])[0]
                message = choice.get('message', {})
                
                return {
                    'ok': True,
                    'content': message.get('content'),
                    'tool_calls': message.get('tool_calls'),
                    'finish_reason': choice.get('finish_reason'),
                    'usage': self._parse_usage(obj.get('usage', {})),
                    'raw': obj
                }
            except requests.exceptions.Timeout:
                if attempt < self._max_retries - 1:
                    time.sleep(self._retry_delay)
                    continue
                return {'ok': False, 'error': '请求超时'}
            except Exception as e:
                if attempt < self._max_retries - 1:
                    time.sleep(self._retry_delay)
                    continue
                return {'ok': False, 'error': f'请求失败: {_stream_fault(e)}'}
        
        return {'ok': False, 'error': '请求失败'}

    # ============================================================
    # Agent Loop（流式版本）
    # ============================================================
    
    @staticmethod
    def _write_status(history):
        """Classify receipts, not streamed requests or model claims."""
        from ..core.turn_constraints import conflicts, write_receipt_status
        from .tool_registry import get_tool_registry

        status = "not_started"
        for call in history:
            name, result = call["tool_name"], call["result"]
            current = write_receipt_status(result)
            if current == "not_started":
                continue
            if not conflicts(name, call["arguments"], get_tool_registry().get_meta(name), {"*", "create_plan"}):
                continue
            if current == "unknown":
                return "unknown"
            status = "executed"
        return status

    def _interrupted_run(self, error, history, records, iteration, usage, content, messages=None, *,
                         tail="", final_content=None, **extra):
        status = self._write_status(history)
        if messages is None:
            # JSON mode carries tool results as prompts. Persist paired receipts
            # instead, so those prompts can never become user instructions.
            import uuid
            messages = []
            for call in history:
                name = call["tool_name"]
                key = "call_" + uuid.uuid4().hex
                fn = dict(name=name, arguments=json.dumps(call["arguments"], ensure_ascii=False))
                messages.append(dict(role="assistant", content=None,
                                     tool_calls=[dict(id=key, type="function", function=fn)]))
                messages.append(dict(role="tool", tool_call_id=key,
                                     content=self._compress_tool_result(name, call["result"])))
        if status != "not_started":
            notice = "已有写入成功回执" if status == "executed" else "写入状态不确定，可能已部分执行"
            error = f"{notice}，核验未完成。请先只读核对现场，勿重放。{error}"
            extra["replay_safe"] = False
        return dict(ok=False, error=str(error), content=content + tail,
                    final_content=tail if final_content is None else final_content, new_messages=messages,
                    tool_calls_history=history, call_records=records, iterations=iteration, usage=usage,
                    write_status=status, verification_complete=False, **extra)

    def _fit_followup(self, messages, tools, limit, exposure, history, update_prompt=None, discoveries=None):
        """Drop optional definitions before considering any repeated discovery text."""
        try:
            self._ensure_context_within_budget(messages, None if update_prompt else tools, limit)
            return tools, messages
        except RuntimeError:
            if not history or not hasattr(type(exposure), "drop_optional"):
                raise
        tools = exposure.drop_optional()
        if update_prompt:
            update_prompt(tools)
        try:
            self._ensure_context_within_budget(messages, None if update_prompt else tools, limit)
            return tools, messages
        except RuntimeError:
            if not discoveries or not hasattr(type(exposure), "compact_discoveries"):
                raise
        compact = exposure.compact_discoveries(messages, tools, discoveries)
        try:
            self._ensure_context_within_budget(compact, tools, limit)
        except RuntimeError:
            compact = exposure.compact_discoveries(messages, tools, discoveries, include_previews=True)
            self._ensure_context_within_budget(compact, tools, limit)
        return tools, compact

    def _agent_chunks(self, **options):
        try:
            yield from self.chat_stream(**options)
        except Exception as exc:
            yield {"type": "error", "error": f"Stream interrupted {_stream_fault(exc)}",
                   "exception_type": type(exc).__name__}

    def agent_loop_stream(self,
                          messages: List[Dict[str, Any]],
                          model: str = 'gpt-5.2',
                          provider: str = 'openai',
                          max_iterations: int = DEFAULT_AGENT_MAX_ITERATIONS,
                          max_tool_calls: int = DEFAULT_AGENT_MAX_TOOL_CALLS,
                          temperature: float = 0.17,
                          max_tokens: Optional[int] = None,
                          enable_thinking: bool = True,
                          supports_vision: bool = True,
                          tools_override: Optional[List[dict]] = None,
                          on_content: Optional[Callable[[str], None]] = None,
                          on_thinking: Optional[Callable[[str], None]] = None,
                          on_tool_call: Optional[Callable[[str, dict], None]] = None,
                          on_tool_result: Optional[Callable[[str, dict, dict], None]] = None,
                          on_tool_args_delta: Optional[Callable[[str, str, str], None]] = None,
                          on_iteration_start: Optional[Callable[[int], None]] = None,
                          on_incomplete: Optional[Callable[[], Optional[str]]] = None,
                          on_plan_incomplete: Optional[Callable[[], Optional[str]]] = None,
                                          context_limit: int = 128000,
                          tool_exposure=None,
                          initial_actual_tokens: int = 0,
                          state_context: str = '',
                          on_compacted: Optional[Callable[[dict], None]] = None,
                          visual_gate=None, on_attempt_reset=None, reasoning_effort=None) -> Dict[str, Any]:
        """流式 Agent Loop
        
        Args:
            enable_thinking: 是否启用思考模式（影响原生推理模型的 thinking 参数）
            supports_vision: 模型是否支持图片输入（False 时自动剥离 image_url 内容）
            on_content: 内容回调 (content) -> None
            on_thinking: 思考回调 (content) -> None
            on_tool_call: 工具调用开始回调 (name, args) -> None
            on_tool_result: 工具结果回调 (name, args, result) -> None
            on_iteration_start: 每轮 API 请求开始时的回调 (iteration) -> None
                                用于 UI 显示 "Generating..." 等待状态
            on_incowrite_tokens': 0,
            'cache_mplete: 未完成检测回调 () -> Optional[str]。当 AI 在工具执行后
                           返回纯文本时调用；返回提醒消息则注入为 user 消息并继续。
            on_plan_incomplete: on_incomplete 的兼容别名。
            context_limit: 上下文 token 上限（默认 128000），用于主动压缩判断
        
        Returns:
            {"ok": bool, "content": str, "final_content": str,
             "new_messages": list, "tool_calls_history": list, "iterations": int,
             "stop_reason": "max_iterations" | "max_tool_calls"（仅触达上限时）}
        """
        if not self._tool_executor:
            return {'ok': False, 'error': '未设置工具执行器', 'content': '', 'tool_calls_history': [], 'iterations': 0}
        
        model = self._normalize_model_id(model)
        working_messages = list(messages)
        run_messages = []
        discoveries = {}

        def _append_working_message(message):
            working_messages.append(InternalPrompt(message) if message.get("role") == "user" else message)
            run_messages.append(message)

        def failed(error, **extra):
            return self._interrupted_run(error, tool_calls_history, call_records, iteration, total_usage,
                                         full_content, run_messages, **extra)

        incomplete_callback = on_incomplete or on_plan_incomplete
        
        # ── 预处理：非视觉模型剥离所有 image_url 内容 ──
        if not supports_vision:
            n_stripped = self._strip_image_content(working_messages, keep_recent_user=0)
            if n_stripped > 0:
                print(f"[AI Client] 非视觉模型 ({model})：已剥离 {n_stripped} 张图片")
        
        tool_calls_history = []
        call_records = []  # 每次 API 调用的详细记录（对齐 Cursor）
        full_content = ""
        iteration = 0
        
        # ★ 工具列表：支持外部覆盖（用于 Ask 模式等场景）
        # 注意：外部插件工具已在 ai_tab._run_agent 中合并到 tools_override，
        # 此处不再重复合并，避免工具重复。
        effective_tools = tools_override if tools_override is not None else HOUDINI_TOOLS
        
        # 累积 usage 统计（用于 cache 命中率统计）
        total_usage = {
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'reasoning_tokens': 0,
            'total_tokens': 0,
            'cache_hit_tokens': 0,
            'cache_miss_tokens': 0,
            'harness_trace': [],
        }
        
        # 防止死循环：检测重复工具调用
        total_tool_calls = 0
        _wrap_up_hinted = False
        _capability_correction_used = False
        _last_yolo_redirect = -1
        _loaded_tool_obligation = frozenset()
        tool_loop_tracker = _ToolLoopTracker()
        consecutive_fully_cached_rounds = 0
        loop_stop_reason = None
        server_error_retries = 0    # 连续服务端错误重试计数
        max_server_retries = 3      # 最多重试 3 次服务端错误

        # ★ 消息清洗 dirty 标志（避免每轮都 O(n) 遍历消息列表）
        _needs_sanitize = True
        compaction = _LoopCompaction(initial_actual_tokens, tool_exposure)
        _history_compacted = False

        _stream_tool_executor = self._get_streaming_tool_executor()
        _stream_tool_executor.reset()
        
        while iteration < max_iterations:
            # 检查停止请求
            if self._stop_event.is_set():
                notice = _visual_final_text(visual_gate, tool_calls_history, '', on_content)
                return failed('用户停止了请求', stopped=True, tail=notice)
            
            iteration += 1
            if tool_exposure is not None:
                previous_exposed_names = exposed_names if iteration > 1 else set()
                effective_tools = tool_exposure.snapshot()
            _call_start = time.time()  # 记录本次 API 调用起始时间（对齐 Cursor 延迟统计）
            
            # 收集本轮的内容和工具调用
            round_content = ""
            round_thinking = ""
            round_thinking_blocks = []
            round_response_items = []
            round_tool_calls = []
            should_retry = False  # 错误恢复标志
            should_abort = False  # 不可恢复错误标志
            abort_error = ""
            _round_content_started = False  # ★ 标记本轮是否已发出首个 content chunk
            
            # 发送前清洗消息（仅在新增 tool 消息后才需要，避免无谓的 O(n) 遍历）
            if _needs_sanitize:
                working_messages = self._sanitize_working_messages(working_messages)
                _needs_sanitize = False

            try:
                working_messages, removed_images = self._fit_messages_to_request_body_budget(
                    working_messages, effective_tools
                )
                if removed_images:
                    print(f"[AI Client] 请求体预算：已移除 {removed_images} 张旧图片")
            except ValueError as exc:
                return failed(exc)
            
            # 诊断：仅打印消息数量摘要（完整内容通过"导出训练数据"功能获取）
            if iteration > 1:
                from collections import Counter
                role_counts = Counter(m.get('role', '?') for m in working_messages)
                summary = ', '.join(f"{r}={c}" for r, c in role_counts.items())
                print(f"[AI Client] iteration={iteration}, messages={len(working_messages)} ({summary})")
            
            # ★ Claude Agent SDK 风格自动压缩：优先参考真实 API usage 锚点 + 本地估算；
            # 未达阈值前绝不修改任何历史前缀（100% 保护 Prompt Cache），且具备防重复压缩保护
            compressed = compaction.apply(self, working_messages, tool_calls_history, context_limit,
                supports_vision, effective_tools, model, provider, state_context, on_compacted,
                total_usage, call_records, iteration)
            if compressed is not working_messages:
                working_messages = compressed
                _history_compacted = True
                _needs_sanitize = True
            
            # ★ 通知 UI 新一轮 API 请求即将开始（用于显示 "Generating..." 状态）
            if on_iteration_start:
                on_iteration_start(iteration)

            try:
                effective_tools, packet = self._fit_followup(working_messages, effective_tools, context_limit,
                                                              tool_exposure, tool_calls_history, discoveries=discoveries)
            except RuntimeError as exc:
                if (not hasattr(type(tool_exposure), "restrict_batch_review")
                        or not tool_exposure.restrict_batch_review(working_messages, tool_calls_history)):
                    return failed(exc)
                effective_tools, packet = tool_exposure.snapshot(), working_messages
                try:
                    self._ensure_context_within_budget(packet, effective_tools, context_limit)
                except RuntimeError as overflow:
                    return failed(overflow)
            exposed_names = {tool["function"]["name"] for tool in effective_tools}
            if tool_exposure is not None and iteration > 1 and exposed_names - previous_exposed_names:
                _loaded_tool_obligation = frozenset(exposed_names - previous_exposed_names)
            
            # ★ Hook: on_before_request — 允许插件修改 messages
            try:
                from .hooks import get_hook_manager as _ghm
                filtered = _ghm().fire_filter(
                    'on_before_request', packet,
                    model=model, provider=provider, iteration=iteration)
                if packet is working_messages:
                    working_messages = filtered
                packet = filtered
            except Exception:
                pass
            
            # 流式请求
            # Explicit effort is task-scoped, including tool continuations and retries.
            # Keep the original first-turn optimization for providers without levels.
            _this_iter_thinking = enable_thinking and (
                bool(reasoning_effort) or iteration == 1 or server_error_retries > 0)
            for chunk_index, chunk in enumerate(self._agent_chunks(
                messages=packet,
                model=model,
                provider=provider,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=effective_tools,
                tool_choice='auto',
                enable_thinking=_this_iter_thinking, reasoning_effort=reasoning_effort,
                **({'request_reasoning_summary': True} if provider == 'of3d' and enable_thinking and not _this_iter_thinking else {}),
            )):
                # 检查停止请求
                chunk_type = chunk.get('type')
                if self._stop_event.is_set() or chunk_type == 'stopped':
                    if visual_gate is not None:
                        round_content = _visual_final_text(visual_gate, tool_calls_history, '', on_content)
                    return failed('用户停止了请求', stopped=True, tail=round_content)
                
                if chunk_type == 'attempt_reset':
                    if on_attempt_reset:
                        on_attempt_reset()
                    round_content = round_thinking = ''
                    round_thinking_blocks.clear()
                    round_response_items.clear()
                    round_tool_calls.clear()
                    _round_content_started = False
                elif chunk_type == 'content':
                    content = chunk.get('content', '')
                    # 清理XML标签（使用预编译正则，避免每 chunk 重复编译）
                    cleaned_chunk = content
                    for _pat in self._RE_CLEAN_PATTERNS:
                        cleaned_chunk = _pat.sub('', cleaned_chunk)
                    
                    # ★ 修复多轮 iteration 内容粘连：
                    # 如果上一轮已有 content（full_content 非空），且本轮是首个 content chunk，
                    # 自动注入 \n\n 段落分隔符，避免 AI 跨 iteration 的文字粘在一起
                    if cleaned_chunk and not _round_content_started and full_content:
                        # 检查 full_content 末尾是否已有足够换行
                        if not full_content.endswith('\n\n'):
                            sep = '\n\n' if not full_content.endswith('\n') else '\n'
                            round_content += sep
                            if on_content and visual_gate is None:
                                on_content(sep)
                        _round_content_started = True
                    elif cleaned_chunk:
                        _round_content_started = True
                    
                    round_content += cleaned_chunk
                    if visual_gate is None and on_content and cleaned_chunk:
                        on_content(cleaned_chunk)
                    # Gated text is provisional until continuation and visual review finish.
                    if visual_gate is None and cleaned_chunk:
                        try:
                            from .hooks import get_hook_manager as _ghm
                            _ghm().fire('on_content_chunk', content=cleaned_chunk, iteration=iteration)
                        except Exception:
                            pass
                
                elif chunk_type == 'thinking':
                    thinking_text = chunk.get('content', '')
                    round_thinking += thinking_text
                    if on_thinking and thinking_text:
                        on_thinking(thinking_text)
                
                elif chunk_type == 'thinking_block':
                    tb = chunk.get('block')
                    if isinstance(tb, dict):
                        round_thinking_blocks.append(tb)

                elif chunk_type == 'response_item':
                    round_response_items.append(chunk['item'])
                
                elif chunk_type == 'tool_args_delta':
                    if on_tool_args_delta:
                        on_tool_args_delta(
                            chunk.get('name', ''),
                            chunk.get('delta', ''),
                            chunk.get('accumulated', ''),
                        )
                
                elif chunk_type == 'tool_call':
                    tc = chunk.get('tool_call')
                    print(f"[AI Client] Tool call: {tc.get('function', {}).get('name', 'unknown')}")
                    round_tool_calls.append(tc)
                
                elif chunk_type == 'error':
                    error_msg = chunk.get('error', '')
                    if self._write_status(tool_calls_history) != "not_started":
                        return failed(error_msg)
                    flags = _stream_error_flags(chunk)
                    print(f"[AI Client] Agent loop error at iteration {iteration}: {error_msg}")

                    if (iteration == 1 and chunk_index == 0 and effective_tools
                            and chunk.get('native_tools_unsupported') is True):
                        should_abort = True
                        abort_error = error_msg
                        loop_stop_reason = 'native_tools_unsupported'
                        break
                    
                    if "reasoning" in flags:
                        should_abort = True
                        abort_error = error_msg
                        break

                    is_http_413 = "body_limit" in flags
                    is_context_exceeded = "context" in flags
                    is_server_transient = "transient" in flags or "native_transient" in flags
                    if is_context_exceeded or is_server_transient or "format" in flags:
                        server_error_retries += 1
                        
                        # 超过最大重试次数 → 停止
                        if server_error_retries > max_server_retries:
                            print(f"[AI Client] 错误已重试 {max_server_retries} 次，放弃")
                            if on_content:
                                on_content(f"\n[连续出错 {max_server_retries} 次，已停止重试。请稍后再试。]\n")
                            should_abort = True
                            abort_error = f"连续出错 {max_server_retries} 次: {error_msg}"
                            break
                        
                        cleanup_count = 0
                        
                        if is_context_exceeded:
                            # ---- 真正的上下文超限：渐进式裁剪 ----
                            print(f"[AI Client] 上下文超限，进行渐进式裁剪 (第{server_error_retries}次)")
                            if on_content:
                                reason = "请求体过大" if is_http_413 else "上下文超限"
                                on_content(f"\n[{reason}，正在智能裁剪后重试 ({server_error_retries}/{max_server_retries})...]\n")
                            
                            old_len = len(working_messages)
                            old_body_size = self._request_body_size(working_messages, effective_tools)
                            working_messages = self._progressive_trim(
                                working_messages, tool_calls_history,
                                trim_level=server_error_retries,  # 逐次加大裁剪力度
                                supports_vision=supports_vision,
                                tools=effective_tools,
                            )
                            cleanup_count = old_len - len(working_messages)
                            new_body_size = self._request_body_size(working_messages, effective_tools)
                            if is_http_413 and new_body_size >= old_body_size:
                                should_abort = True
                                abort_error = (
                                    "请求体过大，且自动裁剪未能缩小请求。"
                                    "请减少当前消息中的图片数量或裁剪图片后重试。"
                                )
                                break
                            try:
                                self._ensure_context_within_budget(
                                    working_messages, effective_tools, context_limit
                                )
                            except RuntimeError as exc:
                                should_abort = True
                                abort_error = str(exc)
                                break
                            
                        elif is_server_transient:
                            # ---- 临时服务器错误：先等待重试，不急着裁剪 ----
                            wait_seconds = 5 * server_error_retries
                            if on_content:
                                on_content(f"\n[服务端暂时不可用，{wait_seconds}秒后重试 ({server_error_retries}/{max_server_retries})...]\n")
                            if self._stop_event.wait(wait_seconds):
                                if visual_gate is not None:
                                    round_content = _visual_final_text(visual_gate, tool_calls_history, '', on_content)
                                return failed('用户停止了请求', stopped=True, tail=round_content)
                            
                            # 只在第2次及以后重试时才裁剪（第1次纯等待重试，给服务器恢复机会）
                            if server_error_retries >= 2:
                                print(f"[AI Client] 服务端连续出错，尝试轻度裁剪上下文")
                                old_len = len(working_messages)
                                working_messages = self._progressive_trim(
                                    working_messages, tool_calls_history,
                                    trim_level=server_error_retries - 1,  # 比上下文超限更温和
                                    supports_vision=supports_vision,
                                    tools=effective_tools,
                                )
                                cleanup_count = old_len - len(working_messages)
                            
                        else:
                            # ---- 4xx 格式问题 ----
                            if "unpaired" in flags:
                                # ★ 专项修复：未配对的 tool_calls
                                # 先强制重新清洗（补发占位 tool 消息），再重试
                                print(f"[AI Client] 🔧 检测到未配对的 tool_calls，强制重新清洗消息")
                                working_messages = self._sanitize_working_messages(working_messages)
                                _needs_sanitize = False  # 已清洗，避免重复
                            else:
                                # 其他 4xx 格式问题 → 移除末尾可能有问题的消息
                                while (working_messages and cleanup_count < 20 and
                                       working_messages[-1].get('role') in ('tool', 'system')
                                       and working_messages[-1] is not messages[0]):
                                    working_messages.pop()
                                    cleanup_count += 1
                                if working_messages and working_messages[-1].get('role') == 'assistant':
                                    working_messages.pop()
                                    cleanup_count += 1
                        
                        print(f"[AI Client] 重试 {server_error_retries}/{max_server_retries}, 移除了 {cleanup_count} 条消息")
                        should_retry = True
                        break  # 退出 for 循环，回到 while 循环重试
                    
                    # 无法恢复
                    should_abort = True
                    abort_error = error_msg
                    break  # 退出 for 循环
                
                elif chunk_type == 'done':
                    # 成功收到响应 → 重置服务端错误重试计数
                    server_error_retries = 0
                    # 收集 usage 信息（包含 cache 统计）
                    usage = chunk.get('usage', {})
                    if usage:
                        total_usage['prompt_tokens'] += usage.get('prompt_tokens', 0)
                        total_usage['completion_tokens'] += usage.get('completion_tokens', 0)
                        total_usage['reasoning_tokens'] += usage.get('reasoning_tokens', 0)
                        total_usage['total_tokens'] += usage.get('total_tokens', 0)
                        total_usage['cache_hit_tokens'] += usage.get('cache_hit_tokens', 0)
                        total_usage['cache_write_tokens'] = (
                            total_usage.get('cache_write_tokens', 0)
                            + usage.get('cache_write_tokens', 0)
                        )
                        total_usage['cache_miss_tokens'] += usage.get('cache_miss_tokens', 0)
                    
                    # ---- 记录本次 API 调用详情（对齐 Cursor） ----
                    import datetime as _dt
                    _call_latency = time.time() - _call_start
                    _rec_inp = usage.get('prompt_tokens', 0)
                    _rec_out = usage.get('completion_tokens', 0)
                    _rec_reason = usage.get('reasoning_tokens', 0)
                    compaction.observe(_rec_inp, _rec_out, _rec_reason)
                    _rec_chit = usage.get('cache_hit_tokens', 0)
                    _rec_cwrite = usage.get('cache_write_tokens', 0)
                    _rec_cmiss = usage.get('cache_miss_tokens', 0)
                    try:
                        from houdini_agent.utils.token_optimizer import calculate_cost as _calc_cost
                        _rec_cost = _calc_cost(
                            model, _rec_inp, _rec_out, _rec_chit, _rec_cmiss, _rec_reason,
                            cache_write=_rec_cwrite,
                        )
                    except Exception:
                        _rec_cost = 0.0
                    call_records.append({
                        'timestamp': _dt.datetime.now().isoformat(),
                        'model': model,
                        'iteration': iteration,
                        'input_tokens': _rec_inp,
                        'output_tokens': _rec_out,
                        'reasoning_tokens': _rec_reason,
                        'cache_hit': _rec_chit,
                        'cache_write': _rec_cwrite,
                        'cache_miss': _rec_cmiss,
                        'total_tokens': usage.get('total_tokens', 0),
                        'latency': round(_call_latency, 2),
                        'has_tool_calls': len(round_tool_calls) > 0,
                        'estimated_cost': _rec_cost,
                    })
                    break
            else:
                should_abort = True
                abort_error = '流缺少完成事件'

            # 错误恢复：跳过本轮剩余逻辑，重新请求 API
            if should_retry:
                if visual_gate is None:
                    full_content += round_content
                continue  # 正确地重新进入 while 循环
            
            # 不可恢复错误：返回
            if should_abort:
                return failed(abort_error, **({"stop_reason": loop_stop_reason} if loop_stop_reason else {}))
            
            if _loaded_tool_obligation and any(
                tool_call.get('function', {}).get('name') in _loaded_tool_obligation
                for tool_call in round_tool_calls
            ):
                _loaded_tool_obligation = frozenset()

            capture_stop = None
            capture, redirect = _fx_checkpoint(
                visual_gate, tool_calls_history, round_tool_calls, tool_exposure, exposed_names,
                max_iterations - iteration, max_tool_calls - total_tool_calls, self._stop_event.is_set, total_usage)
            if redirect:
                _append_working_message({"role": "user", "content": redirect})
                _needs_sanitize = True
                _round_content_started = False
                continue
            if capture:
                round_content = ""
                round_tool_calls = [{"type": "function", "function": {
                    "name": capture[0], "arguments": json.dumps(capture[1])}}]
            if not round_tool_calls:
                if _loaded_tool_obligation:
                    loaded_names = ', '.join(sorted(_loaded_tool_obligation))
                    _append_working_message({'role': 'assistant', 'content': round_content or ''})
                    _append_working_message({
                        'role': 'user',
                        'content': (
                            f"The requested tools are now available in this internal model iteration: {loaded_names}. "
                            "Continue the current task now; do not wait for another user message."
                        ),
                    })
                    _loaded_tool_obligation = frozenset()
                    _needs_sanitize = True
                    _round_content_started = False
                    if visual_gate is None:
                        full_content += round_content
                    continue

                if not _capability_correction_used:
                    _capability_correction = self._missing_write_tool_correction(
                        round_content, exposed_names
                    )
                    if _capability_correction:
                        _capability_correction_used = True
                        _append_working_message({'role': 'assistant', 'content': round_content or ''})
                        _append_working_message({'role': 'user', 'content': _capability_correction})
                        _needs_sanitize = True
                        _round_content_started = False
                        if visual_gate is None:
                            full_content += round_content
                        continue

                # ★ Plan 续接检测：AI 输出了纯文本，但 Plan 可能还有未完成步骤
                # 通过回调询问 UI 层 Plan 是否已完成
                _plan_resume_msg = None
                if iteration < max_iterations:
                    _plan_resume_msg = _yolo_continuation(
                        tool_exposure, round_content, tool_calls_history, _last_yolo_redirect)
                if _plan_resume_msg:
                    _last_yolo_redirect = len(tool_calls_history)
                elif incomplete_callback and iteration > 1 and tool_calls_history:
                    try:
                        _plan_resume_msg = incomplete_callback()
                    except Exception as _pe:
                        print(f"[AI Client] on_incomplete error: {_pe}")
                
                if _plan_resume_msg:
                    # Plan 尚未完成 → 将 AI 的当前回复存入历史，注入提醒消息，继续循环
                    print(f"[AI Client] ★ Plan 续接：AI 提前终止，注入提醒消息继续执行")
                    if visual_gate is None:
                        full_content += round_content
                    
                    # 1. 将 AI 的纯文本回复作为 assistant 消息存入 working_messages
                    # ★ 不回灌 reasoning_content：避免模型在下一轮把"答复"也误放进 thinking
                    _assistant_msg = {'role': 'assistant', 'content': round_content or ''}
                    _append_working_message(_assistant_msg)
                    
                    # 2. 注入 "Plan 未完成" 的提醒消息作为 user 消息
                    _append_working_message({'role': 'user', 'content': _plan_resume_msg})
                    _needs_sanitize = True
                    _round_content_started = False
                    continue  # 继续 while 循环，开始新一轮 API 请求

                capture, capture_stop = _prepare_visual_capture(
                    visual_gate, tool_calls_history, tool_exposure, exposed_names,
                    iterations_left=max_iterations - iteration, calls_left=max_tool_calls - total_tool_calls,
                    supports_vision=supports_vision, stopped=self._stop_event.is_set,
                    finish_reason=chunk.get('finish_reason', 'stop'))
                if capture or capture_stop:
                    round_content = ''  # The model had not seen the required evidence.
                if capture:
                    name, args = capture
                    round_tool_calls.append({'type': 'function', 'function': {
                        'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}})

            if not round_tool_calls:
                if capture_stop in ('max_iterations', 'max_tool_calls'):
                    round_content = _run_limit_notice(capture_stop, max_iterations if capture_stop == 'max_iterations' else max_tool_calls)
                if visual_gate is not None:
                    round_content = _visual_final_text(visual_gate, tool_calls_history, round_content, on_content)
                    full_content = round_content
                else:
                    full_content += round_content
                # 计算 cache 命中率
                total_usage['cache_hit_rate'] = self._compute_cache_hit_rate(total_usage)
                
                _result = {
                    'ok': True,
                    'content': full_content,
                    'final_content': round_content,  # 最后一轮的回复（不含中间轮次）
                    'new_messages': run_messages,  # 原生工具交互链
                    'tool_calls_history': tool_calls_history,
                    'call_records': call_records,
                    'iterations': iteration,
                    'usage': total_usage,
                }
                _result.update(_capture_stop_fields(capture_stop))
                if _history_compacted:
                    _result['compacted'] = True
                    _result['compacted_history'] = self._extract_compacted_history(working_messages)
                
                # ★ Hook: on_after_response — 通知插件 Agent Loop 结束
                try:
                    from .hooks import get_hook_manager as _ghm
                    _ghm().fire('on_after_response',
                               result=_result, model=model, provider=provider)
                except Exception:
                    pass
                
                return _result
            
            # 添加助手消息（确保 tool_call ID 完整）
            self._ensure_tool_call_ids(round_tool_calls)
            
            # Never turn truncated arguments into an executable prefix or an empty call.
            parsed_calls = []
            try:
                for call in round_tool_calls:
                    fn = call['function']
                    arguments = json.loads(fn['arguments'])
                    if not isinstance(arguments, dict):
                        raise ValueError('参数不是 JSON 对象')
                    parsed_calls.append((call['id'], fn['name'], arguments, call))
            except (KeyError, TypeError, ValueError) as exc:
                return failed(f'无效的工具调用: {exc}')


            assistant_msg = {'role': 'assistant', 'tool_calls': round_tool_calls}
            # content 为空时必须传 None（null）而非空字符串
            # Claude/Anthropic 兼容代理拒绝 content="" + tool_calls 共存
            assistant_msg['content'] = round_content or None
            if round_response_items:
                assistant_msg['response_items'] = round_response_items
            if round_thinking_blocks:
                assistant_msg['thinking_blocks'] = list(round_thinking_blocks)
            # reasoning_content 仅在回传消息时对 DeepSeek / 原生 GLM 有效
            # Duojie 的 reasoning_content 无需在后续请求中回传
            if ((self.is_reasoning_model(model) and provider in ('deepseek', 'glm', 'siliconflow'))
                    or (provider == 'deepseek' and reasoning_effort and enable_thinking)):
                assistant_msg['reasoning_content'] = round_thinking or ''
            _append_working_message(assistant_msg)
            
            # 先于执行检查：超出上限的整轮不执行，并为每个 tool_call 配对"未执行"结果
            if _round_exceeds_tool_budget(total_tool_calls, len(parsed_calls), max_tool_calls):
                print(f"[AI Client] ⚠️ 达到工具调用次数上限 ({max_tool_calls})，本轮 {len(parsed_calls)} 个调用未执行")
                for tool_id, _tn, _ta, _tc in parsed_calls:
                    if tool_exposure is not None:
                        tool_exposure.record_skip(_tn, 'tool_limit', tool_id)
                    _append_working_message({
                        'role': 'tool',
                        'tool_call_id': tool_id,
                        'content': _TOOL_LIMIT_SKIPPED_RESULT,
                    })
                _notice = _visual_final_text(visual_gate, tool_calls_history,
                                             _run_limit_notice('max_tool_calls', max_tool_calls), on_content)
                if visual_gate is not None:
                    round_content = ''
                return {
                    'ok': True,
                    'content': full_content + round_content + _notice,
                    'final_content': round_content + _notice,
                    'new_messages': run_messages,
                    'tool_calls_history': tool_calls_history,
                    'call_records': call_records,
                    'iterations': iteration,
                    'usage': total_usage,
                    'stop_reason': 'max_tool_calls',
                }

            if _stream_tool_executor is not None:
                _exec_out = _stream_tool_executor.execute_round(
                    parsed_calls, tool_exposure=tool_exposure, exposed_names=exposed_names,
                )
                results_ordered = _exec_out.get('results_ordered', [])
                dedup_flags = _exec_out.get('dedup_flags', [False] * len(parsed_calls))
                _early_skip_count = int(_exec_out.get('early_skip_count', 0) or 0)
                _dedup_hit_count = int(_exec_out.get('dedup_hit_count', 0) or 0)
                _failed_count = int(_exec_out.get('failed_count', 0) or 0)
                _async_count = int(_exec_out.get('async_count', 0) or 0)
                _houdini_count = int(_exec_out.get('houdini_count', 0) or 0)

                total_usage['harness_trace'].append({
                    'iteration': iteration,
                    'tool_count': len(parsed_calls),
                    'dedup_hits': _dedup_hit_count,
                    'early_skips': _early_skip_count,
                    'failed_tools': _failed_count,
                    'async_tools': _async_count,
                    'houdini_tools': _houdini_count,
                })
                if len(total_usage['harness_trace']) > 200:
                    total_usage['harness_trace'] = total_usage['harness_trace'][-200:]

                if _early_skip_count > 0:
                    print(f"[AI Client] ⏭️ 早期终止: 跳过 {_early_skip_count} 个冗余查询")

                _fully_cached_round = (
                    bool(parsed_calls)
                    and len(dedup_flags) == len(parsed_calls)
                    and all(dedup_flags)
                    and _async_count == 0
                    and _failed_count == 0
                )
                if _fully_cached_round:
                    consecutive_fully_cached_rounds += 1
                else:
                    consecutive_fully_cached_rounds = 0

                should_break_tool_limit = False
                _loop_abort_reason = None  # 非 None 表示因循环检测硬熔断
                _viewport_messages = []
                for i, (tool_id, tool_name, arguments, _tc) in enumerate(parsed_calls):
                    result = results_ordered[i] if i < len(results_ordered) else {
                        'success': False,
                        'error': '工具执行器返回索引越界'
                    }
                    _record_visual_result(visual_gate, capture, result, tool_name, tool_calls_history)
                    # 防止死循环：检测重复工具调用
                    total_tool_calls += 1
                    consecutive_same_calls, _window_same_count, consecutive_same_tool = tool_loop_tracker.observe(
                        tool_name, arguments,
                    )

                    _loop_abort_reason = self._tool_loop_abort_reason(
                        tool_name,
                        consecutive_same_calls,
                        _window_same_count,
                        consecutive_same_tool,
                    )
                    if _loop_abort_reason is not None:
                        print(
                            f"[AI Client] ⛔ 循环检测硬熔断：{tool_name}"
                            f"（连续相同 {consecutive_same_calls} 次 / 窗口内 {_window_same_count} 次 / "
                            f"同工具 {consecutive_same_tool} 次）"
                        )
                        should_break_tool_limit = True
                        break

                    # ★ 循环检测软提示：连续相同调用或同工具连续调用达软阈值 → 注入换策略提示
                    _loop_inject = False
                    _loop_hint = ""
                    if consecutive_same_calls >= _LOOP_SOFT_HINT_THRESHOLD:
                        print(f"[AI Client] ⚠️ 循环检测：{tool_name} 已连续 {consecutive_same_calls} 次相同调用，注入换策略提示")
                        _loop_hint = (
                            f"\n\n[循环检测] 你已连续 {consecutive_same_calls} 次用相同参数调用 {tool_name}，"
                            "继续重试不会得到不同结果。请立即停止重试此工具，改用其他工具（如 search_node_types、"
                            "search_local_doc、execute_python）或直接向用户说明无法找到相关信息。"
                        )
                        _loop_inject = True
                    elif consecutive_same_tool >= _LOOP_SAME_TOOL_SOFT_HINT:
                        print(f"[AI Client] ⚠️ 循环检测：{tool_name} 已连续 {consecutive_same_tool} 次调用（参数在变），注入换策略提示")
                        # 区分查询类和写操作类工具，给不同的引导文案
                        if tool_name in self._loop_guidance_query_tools():
                            _loop_hint = (
                                f"\n\n[循环检测] 你已连续 {consecutive_same_tool} 次调用 {tool_name}（参数在变化但工具没换）。"
                                "反复用不同参数查同一工具通常说明返回结果被截断或方向有误。"
                                "请检查结果中的[分页提示]——若需看后续内容请用 offset 翻页，而非换 pattern 重试；"
                                "或改用其他工具（如 search_node_types、search_local_doc、execute_python）。"
                            )
                        else:
                            _loop_hint = (
                                f"\n\n[循环检测] 你已连续 {consecutive_same_tool} 次调用 {tool_name}（参数在变化）。"
                                "如果是批量操作（如连续设置多个节点参数），请继续但注意效率；"
                                "若是在反复尝试同一操作却得不到预期结果，请检查参数值是否正确、"
                                "节点路径是否存在，或改用 execute_python 一次性完成批量操作。"
                            )
                        _loop_inject = True

                    if on_tool_call:
                        on_tool_call(tool_name, arguments)

                    tool_calls_history.append({
                        'tool_call_id': tool_id,
                        'tool_name': tool_name,
                        'arguments': arguments,
                        'result': result,
                    })

                    if on_tool_result:
                        on_tool_result(tool_name, arguments, result)

                    result_content = self._compress_tool_result(tool_name, result)

                    if i < len(dedup_flags) and dedup_flags[i]:
                        result_content = f"[缓存] 本轮已用相同参数调用过此工具，以下是之前的结果（无需再次调用）:\n{result_content}"

                    if _loop_inject:
                        result_content += _loop_hint

                    message = {
                        'role': 'tool',
                        'tool_call_id': tool_id,
                        'content': result_content,
                    }
                    _append_working_message(message)
                    if tool_name == "search_tool_contracts" and arguments.get("load") is True and result.get("success"):
                        discoveries[tool_id] = message
                    _needs_sanitize = True

                    if supports_vision and result.get('_viewport_image'):
                        _img_b64 = result['_viewport_image']
                        _img_mt = result.get('_image_media_type', 'image/jpeg')
                        _img_prompt = result.get(
                            '_image_prompt',
                            '[viewport snapshot attached — please analyze the current viewport state, check for visual issues or confirm the result is correct]',
                        )
                        _viewport_messages.append({
                            'role': 'user',
                            'content': [
                                {"type": "text", "text": _img_prompt},
                                {"type": "image_url", "image_url": {"url": f"data:{_img_mt};base64,{_img_b64}"}},
                            ],
                        })
                        print(f"[AI Client] 📸 视口截图已注入消息 ({len(_img_b64)//1024}KB base64)")

                if consecutive_fully_cached_rounds == 2 and working_messages and working_messages[-1].get('role') == 'tool':
                    working_messages[-1]['content'] += (
                        "\n\n[无进展检测] 连续两轮只得到缓存结果。请停止重复查询，"
                        "改用能产生新证据的参数或工具；如果没有新的判别路径，请直接总结当前结论与未确定项。"
                    )
                elif consecutive_fully_cached_rounds >= 3:
                    loop_stop_reason = 'no_progress'
                    break

                if should_break_tool_limit:
                    # 本轮工具已全部执行（含触发熔断的那个），必须如实回填结果，否则清洗会补"被中断"占位误导模型重做
                    for _j in range(i, len(parsed_calls)):
                        _tid, _tname, _targs, _ = parsed_calls[_j]
                        _res = results_ordered[_j] if _j < len(results_ordered) else {
                            'success': False,
                            'error': '工具执行器返回索引越界'
                        }
                        if on_tool_call:
                            on_tool_call(_tname, _targs)
                        tool_calls_history.append({'tool_name': _tname, 'arguments': _targs, 'result': _res})
                        if on_tool_result:
                            on_tool_result(_tname, _targs, _res)
                        _append_working_message({
                            'role': 'tool',
                            'tool_call_id': _tid,
                            'content': self._compress_tool_result(_tname, _res),
                        })
                    _abort_msg = _visual_final_text(visual_gate, tool_calls_history, _loop_abort_reason,
                                                    on_content if visual_gate is not None else None)
                    return {
                        'ok': True,
                        'content': full_content + f"\n\n{_abort_msg}",
                        'final_content': f"\n\n{_abort_msg}",
                        'new_messages': run_messages,
                        'tool_calls_history': tool_calls_history,
                        'call_records': call_records,
                        'iterations': iteration,
                        'usage': total_usage,
                    }

                _round_failed = False
                for _ri in range(min(len(parsed_calls), len(results_ordered))):
                    if not results_ordered[_ri].get('success'):
                        _round_failed = True
                        break

                if working_messages and working_messages[-1].get('role') == 'tool':
                    _followup_hint = self._thinking_followup_hint(
                        enable_thinking,
                        _round_failed,
                        parsed_calls,
                        results_ordered,
                        iteration,
                        native_thinking=uses_native_thinking(provider, model, enable_thinking),
                    )
                    if _followup_hint:
                        working_messages[-1]['content'] += _followup_hint
                    if not _wrap_up_hinted and (
                        max_iterations - iteration <= _LIMIT_WRAP_UP_ITERATIONS
                        or max_tool_calls - total_tool_calls <= _LIMIT_WRAP_UP_TOOL_CALLS
                    ):
                        _wrap_up_hinted = True
                        working_messages[-1]['content'] += _LIMIT_WRAP_UP_HINT

                for _viewport_message in _viewport_messages:
                    _append_working_message(_viewport_message)

                if visual_gate is None:
                    full_content += round_content
                continue

        # 工具循环触达上限或无进展停止时，过程文字不能替代最终总结。
        summary_content = ""
        _summary_stopped = self._stop_event.is_set()
        if visual_gate is None and not _summary_stopped and tool_calls_history:
            print("[AI Client] ⚠️ Stream模式：工具循环停止，强制要求生成总结")
            # 最后一次请求，强制要求总结
            _append_working_message({
                'role': 'user',
                'content': '请生成最终总结，说明已完成的操作和结果。'
            })
            
            # 再次请求生成总结
            try:
                self._ensure_context_within_budget(working_messages, None, context_limit)
            except RuntimeError as exc:
                return failed(exc)
            for chunk in self._agent_chunks(
                messages=working_messages,
                model=model,
                provider=provider,
                temperature=temperature,
                max_tokens=max_tokens or 500,  # 限制总结长度
                tools=None,  # 总结阶段不需要工具
                tool_choice=None,
                enable_thinking=enable_thinking, reasoning_effort=reasoning_effort,
            ):
                if self._stop_event.is_set() or chunk.get('type') == 'stopped':
                    _summary_stopped = True
                    break
                if chunk.get('type') == 'error':
                    return failed(chunk.get('error', 'Summary interrupted'))
                if chunk.get('type') == 'content':
                    content = chunk.get('content', '')
                    summary_content += content
                    if on_content:
                        on_content(content)
                elif chunk.get('type') == 'done':
                    break
            
            else:
                if not self._stop_event.is_set():
                    return failed('流缺少完成事件')
            full_content = summary_content if summary_content else full_content
        
        if _summary_stopped or self._stop_event.is_set():
            return failed('用户停止了请求', stopped=True, final_content=summary_content)

        if loop_stop_reason == 'no_progress':
            print(f"[AI Client] Stopped after {consecutive_fully_cached_rounds} fully cached rounds")
            _notice = "\n\n重复查询没有产生新证据，已停止工具调用。"
        else:
            print(f"[AI Client] Reached max iterations ({iteration})")
            _notice = _run_limit_notice('max_iterations', max_iterations)
        _notice = _visual_final_text(visual_gate, tool_calls_history, _notice, on_content)
        # 计算 cache 命中率
        total_usage['cache_hit_rate'] = self._compute_cache_hit_rate(total_usage)
        _limit_result = {
            'ok': True,
            'content': full_content + _notice,
            'final_content': summary_content + _notice,
            'new_messages': run_messages,
            'tool_calls_history': tool_calls_history,
            'call_records': call_records,
            'iterations': iteration,
            'usage': total_usage,
            'stop_reason': loop_stop_reason or 'max_iterations',
        }
        if _history_compacted:
            _limit_result['compacted'] = True
            _limit_result['compacted_history'] = self._extract_compacted_history(working_messages)
        return _limit_result

    def _execute_web_search(self, arguments: dict) -> dict:
        """执行网络搜索（通用：天气/新闻/文档/任何话题）"""
        query = arguments.get('query', '')
        max_results = arguments.get('max_results', 5)
        
        if not query:
            return {"success": False, "error": "缺少搜索关键词"}
        
        result = screen_external_result(self._web_searcher.search(query, max_results))
        warning = result.get('security_warning', '')
        
        if result.get('success'):
            items = result.get('results', [])
            if not items:
                return {"success": True, "result": f"搜索 '{query}' 未找到结果。可尝试换用不同关键词。"}
            
            # 格式化结果：标题 + URL + 摘要
            lines = [f"搜索 '{query}' 的结果（来源: {result.get('source', 'Unknown')}，共 {len(items)} 条）：\n"]
            for i, item in enumerate(items, 1):
                lines.append(f"{i}. {item.get('title', '无标题')}")
                lines.append(f"   URL: {item.get('url', '')}")
                snippet = item.get('snippet', '')
                if snippet:
                    lines.append(f"   摘要: {snippet[:300]}")
                lines.append("")
            
            lines.append("提示: 如需查看详细内容，请用 fetch_webpage(url=...) 获取网页正文。引用信息时务必在段落末标注 [来源: 标题](URL)。请勿用相同关键词重复搜索。")
            
            response = {"success": True, "result": "\n".join(lines)}
            if warning:
                response['security_warning'] = warning
                response['result'] += '\n' + warning
            return response
        else:
            return {"success": False, "error": result.get('error', '搜索失败'), **({'security_warning': warning} if warning else {})}

    def _execute_fetch_webpage(self, arguments: dict) -> dict:
        """获取网页内容（分页返回，支持翻页）"""
        url = arguments.get('url', '')
        start_line = arguments.get('start_line', 1)
        
        if not url:
            return {"success": False, "error": "缺少 URL"}
        
        # 确保 start_line 合法
        try:
            start_line = max(1, int(start_line))
        except (TypeError, ValueError):
            start_line = 1
        
        result = screen_external_result(self._web_searcher.fetch_page_content(url, max_lines=80, start_line=start_line))
        warning = result.get('security_warning', '')
        
        if result.get('success'):
            content = result.get('content', '')
            response = {"success": True, "result": f"网页正文（{url}）：\n\n{content}"}
            if warning:
                response['security_warning'] = warning
                response['result'] += '\n' + warning
            return response
        else:
            return {"success": False, "error": result.get('error', '获取失败'), **({'security_warning': warning} if warning else {})}

    # 保持兼容性
    def agent_loop(self, *args, **kwargs):
        """兼容旧接口"""
        return self.agent_loop_stream(*args, **kwargs)

    # ============================================================
    # JSON 解析模式（用于不支持 Function Calling 的模型）
    # ============================================================
    
    def _supports_function_calling(self, provider: str, model: str) -> bool:
        """检查模型是否支持原生 Function Calling"""
        # Ollama 模型默认不支持
        if provider == 'ollama':
            return False
        # Custom provider 根据用户配置决定
        if provider == 'custom':
            return self._CUSTOM_SUPPORTS_FC
        # 其他云端模型都支持
        return True
    
    def _get_json_mode_system_prompt(self, tools_list: Optional[List[dict]] = None) -> str:
        """生成 JSON 调用格式与当前可用工具说明。"""
        # 构建工具列表说明
        tool_descriptions = []
        for tool in (tools_list if tools_list is not None else HOUDINI_TOOLS):
            func = tool['function']
            params = func.get('parameters', {}).get('properties', {})
            required = func.get('parameters', {}).get('required', [])
            
            param_desc = []
            for pname, pinfo in params.items():
                req_mark = "(必填)" if pname in required else "(可选)"
                param_desc.append(f"    - {pname} {req_mark}: {pinfo.get('description', '')}")
            
            tool_descriptions.append(f"""
**{func['name']}** - {func['description']}
参数:
{chr(10).join(param_desc) if param_desc else '    无'}
""")
        
        return f"""## 工具调用格式

    需要调用工具时，只能从本轮可用工具中选择。每次调用使用独立的 JSON 代码块，按工具说明填写必填参数，等待实际结果再继续。

```json
{{"tool": "工具名称", "args": {{"参数名": "参数值"}}}}
```

## 可用工具

{chr(10).join(tool_descriptions)}
"""
    
    def _parse_json_tool_calls(self, content: str) -> List[Dict]:
        """从文本内容中解析 JSON 格式的工具调用（改进版：支持多种格式）"""
        import re
        
        tool_calls = []
        
        # 1. 清理XML标签（如果AI错误输出了XML格式）
        content = re.sub(r'</?tool_call[^>]*>', '', content)
        content = re.sub(r'<arg_key>([^<]+)</arg_key>\s*<arg_value>([^<]+)</arg_value>', r'"\1": "\2"', content)
        
        # 2. 匹配 ```json ... ``` 代码块
        json_blocks = re.findall(r'```(?:json)?\s*\n?({[^`]+})\s*\n?```', content, re.DOTALL)
        
        # 3. 如果没有代码块，尝试直接匹配JSON对象
        if not json_blocks:
            # 尝试匹配独立的JSON对象（不在代码块中）
            json_pattern = r'\{\s*"(?:tool|name)"\s*:\s*"[^"]+"\s*,\s*"(?:args|arguments)"\s*:\s*\{[^}]+\}\s*\}'
            json_blocks = re.findall(json_pattern, content, re.DOTALL)
        
        for block in json_blocks:
            try:
                # 清理可能的格式问题
                block = block.strip()
                # 修复常见的JSON格式错误
                block = re.sub(r',\s*}', '}', block)  # 移除末尾多余逗号
                block = re.sub(r',\s*]', ']', block)  # 移除数组末尾多余逗号
                
                data = json.loads(block)
                if 'tool' in data:
                    tool_calls.append({
                        'name': data['tool'],
                        'arguments': data.get('args', data.get('arguments', {}))
                    })
                elif 'name' in data:
                    # 兼容 {"name": "xxx", "arguments": {...}} 格式
                    tool_calls.append({
                        'name': data['name'],
                        'arguments': data.get('arguments', data.get('args', {}))
                    })
            except (json.JSONDecodeError, KeyError) as e:
                # 记录解析失败但不中断
                print(f"[AI Client] JSON解析失败: {e}, 内容: {block[:100]}")
                continue
        
        return tool_calls
    
    def agent_loop_json_mode(self,
                              messages: List[Dict[str, Any]],
                              model: str = 'qwen2.5:14b',
                              provider: str = 'ollama',
                              max_iterations: int = DEFAULT_AGENT_MAX_ITERATIONS,
                              max_tool_calls: int = DEFAULT_AGENT_MAX_TOOL_CALLS,
                              temperature: float = 0.17,
                              max_tokens: Optional[int] = None,
                              enable_thinking: bool = True,
                              supports_vision: bool = True,
                              tools_override: Optional[List[dict]] = None,
                              on_content: Optional[Callable[[str], None]] = None,
                              on_thinking: Optional[Callable[[str], None]] = None,
                              on_tool_call: Optional[Callable[[str, dict], None]] = None,
                              on_tool_result: Optional[Callable[[str, dict, dict], None]] = None,
                              on_tool_args_delta: Optional[Callable[[str, str, str], None]] = None,
                              on_iteration_start: Optional[Callable[[int], None]] = None,
                              on_plan_incomplete: Optional[Callable[[], Optional[str]]] = None,
                                                  context_limit: int = 128000,
                              tool_exposure=None,
                              initial_actual_tokens: int = 0,
                              state_context: str = '',
                              on_compacted: Optional[Callable[[dict], None]] = None,
                              visual_gate=None, on_attempt_reset=None, reasoning_effort=None) -> Dict[str, Any]:
        """JSON 模式 Agent Loop（用于不支持 Function Calling 的模型）"""
        
        if not self._tool_executor:
            return {'ok': False, 'error': '未设置工具执行器', 'content': '', 'tool_calls_history': [], 'iterations': 0}
        
        model = self._normalize_model_id(model)

        # 重置空内容计数器（每次新的 agent loop 调用都重置）
        self._json_empty_no_tool_count = 0
        compaction = _LoopCompaction(initial_actual_tokens, tool_exposure)
        
        # ★ 工具列表：支持外部覆盖（用于 Ask 模式等场景）
        # 注意：外部插件工具已在 ai_tab._run_agent 中合并到 tools_override，
        # 此处不再重复合并，避免工具重复。
        effective_tools = tools_override if tools_override is not None else HOUDINI_TOOLS
        
        if tool_exposure is not None:
            effective_tools = tool_exposure.snapshot()

        # 添加 JSON 模式系统提示
        json_system_prompt = self._get_json_mode_system_prompt(effective_tools)
        working_messages = [dict(message) for message in messages]
        working_messages.insert(1 if working_messages and working_messages[0].get('role') == 'system' else 0,
                                {'role': 'system', 'content': json_system_prompt})
        
        # ── 预处理：非视觉模型剥离所有 image_url 内容 ──
        if not supports_vision:
            n_stripped = self._strip_image_content(working_messages, keep_recent_user=0)
            if n_stripped > 0:
                print(f"[AI Client] 非视觉模型 ({model})：已剥离 {n_stripped} 张图片")
        
        tool_calls_history = []
        call_records = []  # 每次 API 调用的详细记录（对齐 Cursor）
        full_content = ""
        iteration = 0
        self._json_thinking_buffer = ""  # 初始化思考缓冲区

        def failed(error, **extra):
            return self._interrupted_run(error, tool_calls_history, call_records, iteration, total_usage,
                                         full_content, **extra)

        def update_prompt(tools):
            nonlocal json_system_prompt
            prompt = self._get_json_mode_system_prompt(tools)
            for message in working_messages:
                if message.get('role') == 'system' and message.get('content') == json_system_prompt:
                    message['content'] = prompt
                    break
            else:
                working_messages.insert(0, {'role': 'system', 'content': prompt})
            json_system_prompt = prompt
        
        # 累积 usage 统计（用于 cache 命中率统计）
        total_usage = {
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'reasoning_tokens': 0,
            'total_tokens': 0,
            'cache_hit_tokens': 0,
            'cache_write_tokens': 0,
            'cache_miss_tokens': 0,
        }
        
        # 防止死循环：检测重复工具调用
        total_tool_calls = 0
        _capability_correction_used = False
        _last_yolo_redirect = -1
        _loaded_tool_obligation = frozenset()
        exposed_names = {tool.get('function', {}).get('name', '') for tool in effective_tools}
        tool_loop_tracker = _ToolLoopTracker()
        server_error_retries = 0    # 连续服务端错误重试计数
        max_server_retries = 3      # 最多重试 3 次服务端错误

        _stream_tool_executor = self._get_streaming_tool_executor()
        _stream_tool_executor.reset()
        
        while iteration < max_iterations:
            if self._stop_event.is_set():
                notice = _visual_final_text(visual_gate, tool_calls_history, '', on_content)
                return failed('用户停止了请求', stopped=True, tail=notice)
            
            iteration += 1
            if tool_exposure is not None:
                previous_exposed_names = exposed_names
                effective_tools = tool_exposure.snapshot()
                update_prompt(effective_tools)
            _call_start = time.time()  # 记录本次 API 调用起始时间（对齐 Cursor 延迟统计）
            round_content = ""
            
            working_messages = compaction.apply(self, working_messages, tool_calls_history, context_limit,
                supports_vision, None, model, provider, state_context, on_compacted,
                total_usage, call_records, iteration)
            
            # ★ 通知 UI 新一轮 API 请求即将开始（用于显示 "Generating..." 状态）
            if on_iteration_start:
                on_iteration_start(iteration)

            try:
                effective_tools, _ = self._fit_followup(working_messages, effective_tools, context_limit,
                                                        tool_exposure, tool_calls_history, update_prompt)
            except RuntimeError as exc:
                return failed(exc)
            exposed_names = {tool["function"]["name"] for tool in effective_tools}
            if tool_exposure is not None and iteration > 1 and exposed_names - previous_exposed_names:
                _loaded_tool_obligation = frozenset(exposed_names - previous_exposed_names)

            # 流式请求（不传 tools 参数）
            for chunk in self._agent_chunks(
                messages=working_messages,
                model=model,
                provider=provider,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=None,  # JSON 模式不使用原生工具
                tool_choice=None, enable_thinking=enable_thinking, reasoning_effort=reasoning_effort,
            ):
                if self._stop_event.is_set() or chunk.get('type') == 'stopped':
                    if visual_gate is not None:
                        round_content = _visual_final_text(visual_gate, tool_calls_history, '', on_content)
                    return failed('用户停止了请求', stopped=True, tail=round_content)
                
                chunk_type = chunk.get('type')
                
                if chunk_type == 'attempt_reset':
                    if on_attempt_reset:
                        on_attempt_reset()
                    round_content = ''
                elif chunk_type == 'content':
                    content = chunk.get('content', '')
                    round_content += content
                    if visual_gate is None and on_content:
                        on_content(content)
                
                elif chunk_type == 'thinking':
                    thinking_text = chunk.get('content', '')
                    if on_thinking and thinking_text:
                        on_thinking(thinking_text)
                
                elif chunk_type == 'error':
                    err_msg = chunk.get('error', '')
                    if self._write_status(tool_calls_history) != "not_started":
                        return failed(err_msg)
                    flags = _stream_error_flags(chunk)
                    is_http_413 = "body_limit" in flags
                    is_context_exceeded = "context" in flags
                    if is_context_exceeded or "transient" in flags:
                        server_error_retries += 1
                        if server_error_retries > max_server_retries:
                            if on_content:
                                on_content(f"\n[连续出错 {max_server_retries} 次，已停止重试。]\n")
                            return failed(f"连续出错: {err_msg}")
                        
                        if is_context_exceeded:
                            old_body_size = self._request_body_size(working_messages, effective_tools)
                            working_messages = self._progressive_trim(
                                working_messages, tool_calls_history,
                                trim_level=server_error_retries,
                                supports_vision=supports_vision,
                                tools=effective_tools,
                            )
                            new_body_size = self._request_body_size(working_messages, effective_tools)
                            if is_http_413 and new_body_size >= old_body_size:
                                return failed("请求体过大，且自动裁剪未能缩小请求。请减少当前消息中的图片数量或裁剪图片后重试。")
                            if on_content:
                                reason = "请求体过大" if is_http_413 else "上下文超限"
                                on_content(f"\n[{reason}，智能裁剪后重试 ({server_error_retries}/{max_server_retries})...]\n")
                        else:
                            # 临时服务器错误：等待，第2次开始才裁剪
                            wait_seconds = 5 * server_error_retries
                            if on_content:
                                on_content(f"\n[服务端暂时不可用，{wait_seconds}秒后重试 ({server_error_retries}/{max_server_retries})...]\n")
                            time.sleep(wait_seconds)
                            if server_error_retries >= 2:
                                working_messages = self._progressive_trim(
                                    working_messages, tool_calls_history,
                                    trim_level=server_error_retries - 1,
                                    supports_vision=supports_vision,
                                    tools=effective_tools,
                                )
                        break  # 退出 for，回到 while 重试
                    return failed(err_msg)
                
                elif chunk_type == 'done':
                    # 成功收到响应 → 重置服务端错误重试计数
                    server_error_retries = 0
                    # 收集 usage 信息（包含 cache 统计）
                    usage = chunk.get('usage', {})
                    if usage:
                        total_usage['prompt_tokens'] += usage.get('prompt_tokens', 0)
                        total_usage['completion_tokens'] += usage.get('completion_tokens', 0)
                        total_usage['reasoning_tokens'] += usage.get('reasoning_tokens', 0)
                        total_usage['total_tokens'] += usage.get('total_tokens', 0)
                        total_usage['cache_hit_tokens'] += usage.get('cache_hit_tokens', 0)
                        total_usage['cache_write_tokens'] = (
                            total_usage.get('cache_write_tokens', 0)
                            + usage.get('cache_write_tokens', 0)
                        )
                        total_usage['cache_miss_tokens'] += usage.get('cache_miss_tokens', 0)
                    
                    # ---- 记录本次 API 调用详情（对齐 Cursor） ----
                    import datetime as _dt
                    _call_latency = time.time() - _call_start
                    _rec_inp = usage.get('prompt_tokens', 0)
                    _rec_out = usage.get('completion_tokens', 0)
                    _rec_reason = usage.get('reasoning_tokens', 0)
                    _rec_chit = usage.get('cache_hit_tokens', 0)
                    compaction.observe(_rec_inp, _rec_out, _rec_reason)
                    _rec_cwrite = usage.get('cache_write_tokens', 0)
                    _rec_cmiss = usage.get('cache_miss_tokens', 0)
                    try:
                        from houdini_agent.utils.token_optimizer import calculate_cost as _calc_cost
                        _rec_cost = _calc_cost(
                            model, _rec_inp, _rec_out, _rec_chit, _rec_cmiss, _rec_reason,
                            cache_write=_rec_cwrite,
                        )
                    except Exception:
                        _rec_cost = 0.0
                    call_records.append({
                        'timestamp': _dt.datetime.now().isoformat(),
                        'model': model,
                        'iteration': iteration,
                        'input_tokens': _rec_inp,
                        'output_tokens': _rec_out,
                        'reasoning_tokens': _rec_reason,
                        'cache_hit': _rec_chit,
                        'cache_write': _rec_cwrite,
                        'cache_miss': _rec_cmiss,
                        'total_tokens': usage.get('total_tokens', 0),
                        'latency': round(_call_latency, 2),
                        'has_tool_calls': False,
                        'estimated_cost': _rec_cost,
                    })
                    break
            else:
                return failed('流缺少完成事件')

            if server_error_retries:
                continue  # Recoverable error, not a completed JSON response.
            finish_reason = chunk.get('finish_reason', 'stop')
            # 清理内容中的XML标签和格式问题（使用预编译正则）
            cleaned_content = round_content
            for _pat in self._RE_CLEAN_PATTERNS:
                cleaned_content = _pat.sub('', cleaned_content)
            # 清理其他可能的XML标签
            cleaned_content = re.sub(r'<[^>]+>', '', cleaned_content)  # 清理所有剩余的XML标签
            
            # 解析 JSON 工具调用
            tool_calls = self._parse_json_tool_calls(cleaned_content)
            if tool_calls and finish_reason not in ('stop', 'end_turn', 'stop_sequence'):
                return failed('JSON ' + _incomplete_tool_call(finish_reason))
            if _loaded_tool_obligation and any(
                call['name'] in _loaded_tool_obligation for call in tool_calls
            ):
                _loaded_tool_obligation = frozenset()
            
            capture_stop = None
            capture, redirect = _fx_checkpoint(
                visual_gate, tool_calls_history, tool_calls, tool_exposure, exposed_names,
                max_iterations - iteration, max_tool_calls - total_tool_calls, self._stop_event.is_set, total_usage)
            if redirect:
                working_messages.append({"role": "user", "content": redirect})
                continue
            if capture:
                name, args = capture
                tool_calls = [{"name": name, "arguments": args}]
                cleaned_content = "```json\n" + json.dumps({"tool": name, "args": args}) + "\n```"
            if not tool_calls:
                if _loaded_tool_obligation:
                    loaded_names = ', '.join(sorted(_loaded_tool_obligation))
                    working_messages.append({'role': 'assistant', 'content': cleaned_content or ''})
                    working_messages.append({
                        'role': 'user',
                        'content': (
                            f"The requested tools are now available in this internal model iteration: {loaded_names}. "
                            "Continue the current task now; do not wait for another user message."
                        ),
                    })
                    _loaded_tool_obligation = frozenset()
                    continue
                exposed_names = {
                    tool.get('function', {}).get('name', '') for tool in effective_tools
                }
                if not _capability_correction_used:
                    _capability_correction = self._missing_write_tool_correction(
                        cleaned_content, exposed_names
                    )
                    if _capability_correction:
                        _capability_correction_used = True
                        working_messages.append({'role': 'assistant', 'content': cleaned_content or ''})
                        working_messages.append({'role': 'user', 'content': _capability_correction})
                        continue

                # 清理后的内容添加到full_content（只添加一次，避免重复）
                if visual_gate is None and cleaned_content.strip():
                    # 检查是否与已有内容重复（避免重复添加）
                    if cleaned_content.strip() not in full_content:
                        full_content += cleaned_content
                # 如果内容为空或只有空白（AI 只输出了 <think> 块被全部清理掉）
                if not cleaned_content.strip() and tool_calls_history:
                    # ★ 防死循环：记录连续空内容次数，超过阈值注入引导消息而非无限续接
                    _empty_no_tool_count = getattr(self, '_json_empty_no_tool_count', 0) + 1
                    self._json_empty_no_tool_count = _empty_no_tool_count
                    if _empty_no_tool_count >= 3:
                        # 超过 3 次空内容 → 强制要求总结，不再续接
                        print(f"[AI Client] ⚠️ JSON模式：连续 {_empty_no_tool_count} 次空回复，强制终止续接")
                        self._json_empty_no_tool_count = 0
                        # 注入一条强制总结消息再做最后一次请求
                        working_messages.append({
                            'role': 'user',
                            'content': '[SYSTEM] 你已完成了若干操作，现在请直接用一两句话总结已完成的内容，不要再调用任何工具。'
                        })
                        # 不 continue，直接走 Plan 续接检测 → 最终 return
                    else:
                        # 注入引导消息，让 AI 明确调用工具或给出总结，而非重复思考
                        working_messages.append({
                            'role': 'user',
                            'content': '[SYSTEM] 请直接调用工具继续执行，或给出最终总结。不要只输出思考内容。'
                        })
                        continue
                
                # ★ Plan 续接检测（JSON 模式）
                _plan_resume_msg = None
                if iteration < max_iterations:
                    _plan_resume_msg = _yolo_continuation(
                        tool_exposure, cleaned_content, tool_calls_history, _last_yolo_redirect)
                if _plan_resume_msg:
                    _last_yolo_redirect = len(tool_calls_history)
                elif on_plan_incomplete and iteration > 1 and tool_calls_history:
                    try:
                        _plan_resume_msg = on_plan_incomplete()
                    except Exception as _pe:
                        print(f"[AI Client] on_plan_incomplete error (json mode): {_pe}")
                
                if _plan_resume_msg:
                    print(f"[AI Client] ★ Plan 续接 (JSON mode)：AI 提前终止，注入提醒消息继续执行")
                    working_messages.append({'role': 'assistant', 'content': cleaned_content or ''})
                    working_messages.append(InternalPrompt(role='user', content=_plan_resume_msg))
                    continue

                capture, capture_stop = _prepare_visual_capture(
                    visual_gate, tool_calls_history, tool_exposure, exposed_names,
                    iterations_left=max_iterations - iteration, calls_left=max_tool_calls - total_tool_calls,
                    supports_vision=supports_vision, stopped=self._stop_event.is_set, finish_reason=finish_reason)
                if capture:
                    name, args = capture
                    tool_calls = [{'name': name, 'arguments': args}]
                    cleaned_content = '```json\n' + json.dumps({'tool': name, 'args': args}, ensure_ascii=False) + '\n```'
                elif capture_stop:
                    cleaned_content = ''

            if not tool_calls:
                if capture_stop in ('max_iterations', 'max_tool_calls'):
                    cleaned_content = _run_limit_notice(capture_stop, max_iterations if capture_stop == 'max_iterations' else max_tool_calls)
                if visual_gate is not None:
                    full_content = _visual_final_text(visual_gate, tool_calls_history, cleaned_content, on_content)
                total_usage['cache_hit_rate'] = self._compute_cache_hit_rate(total_usage)
                return {
                    **({'final_content': full_content} if visual_gate is not None else {}),
                    'ok': True,
                    **_capture_stop_fields(capture_stop),
                    'content': full_content,
                    'tool_calls_history': tool_calls_history,
                    'call_records': call_records,
                    'iterations': iteration,
                    'usage': total_usage
                }
            
            # 添加助手消息（使用清理后的内容，但不要重复添加到full_content）
            json_assistant_msg = {'role': 'assistant', 'content': cleaned_content}
            # reasoning_content 仅在回传时对 DeepSeek / 原生 GLM 有效（Duojie 无需回传）
            if ((self.is_reasoning_model(model) and provider in ('deepseek', 'glm', 'siliconflow'))
                    or (provider == 'deepseek' and reasoning_effort and enable_thinking)):
                json_assistant_msg['reasoning_content'] = ''
            working_messages.append(json_assistant_msg)

            if _round_exceeds_tool_budget(total_tool_calls, len(tool_calls), max_tool_calls):
                if tool_exposure is not None:
                    for call in tool_calls:
                        tool_exposure.record_skip(call['name'], 'tool_limit')
                print(f"[AI Client] ⚠️ JSON模式：达到工具调用次数上限 ({max_tool_calls})，本轮 {len(tool_calls)} 个调用未执行")
                _notice = _visual_final_text(visual_gate, tool_calls_history,
                                             _run_limit_notice('max_tool_calls', max_tool_calls), on_content)
                return {
                    'ok': True,
                    'content': full_content + _notice,
                    'tool_calls_history': tool_calls_history,
                    'call_records': call_records,
                    'iterations': iteration,
                    'usage': total_usage,
                    'stop_reason': 'max_tool_calls',
                }
            
            # 执行工具调用
            tool_results = []
            execution = _stream_tool_executor.execute_round(
                [("", call['name'], call['arguments'], call) for call in tool_calls],
                tool_exposure=tool_exposure, exposed_names=exposed_names,
            )
            exec_results = execution['results_ordered']

            # 统一处理结果
            should_break_limit = False
            _loop_abort_reason = None  # 非 None 表示因循环检测硬熔断
            for i, tc in enumerate(tool_calls):
                tool_name = tc['name']
                arguments = tc['arguments']
                result = exec_results[i]
                _record_visual_result(visual_gate, capture, result, tool_name, tool_calls_history)

                total_tool_calls += 1
                consecutive_same_calls, _window_same_count, consecutive_same_tool = tool_loop_tracker.observe(
                    tool_name, arguments,
                )

                _loop_abort_reason = self._tool_loop_abort_reason(
                    tool_name,
                    consecutive_same_calls,
                    _window_same_count,
                    consecutive_same_tool,
                )
                if _loop_abort_reason is not None:
                    print(
                        f"[AI Client] ⛔ JSON模式循环检测硬熔断：{tool_name}"
                        f"（连续相同 {consecutive_same_calls} 次 / 窗口内 {_window_same_count} 次 / "
                        f"同工具 {consecutive_same_tool} 次）"
                    )
                    should_break_limit = True
                    break

                # ★ 循环检测软提示：连续相同调用或同工具连续调用达软阈值 → 注入换策略提示
                _json_loop_hint = ""
                if consecutive_same_calls >= _LOOP_SOFT_HINT_THRESHOLD:
                    print(f"[AI Client] ⚠️ JSON模式循环检测：{tool_name} 已连续 {consecutive_same_calls} 次相同调用，注入换策略提示")
                    _json_loop_hint = (
                        f"[循环检测] 你已连续 {consecutive_same_calls} 次用相同参数调用 {tool_name}，"
                        "继续重试不会得到不同结果。请立即停止重试此工具，改用其他工具（如 search_node_types、"
                        "search_local_doc、execute_python）或直接向用户说明无法找到相关信息。"
                    )
                elif consecutive_same_tool >= _LOOP_SAME_TOOL_SOFT_HINT:
                    print(f"[AI Client] ⚠️ JSON模式循环检测：{tool_name} 已连续 {consecutive_same_tool} 次调用（参数在变），注入换策略提示")
                    # 区分查询类和写操作类工具，给不同的引导文案
                    if tool_name in self._loop_guidance_query_tools():
                        _json_loop_hint = (
                            f"[循环检测] 你已连续 {consecutive_same_tool} 次调用 {tool_name}（参数在变化但工具没换）。"
                            "反复用不同参数查同一工具通常说明返回结果被截断或方向有误。"
                            "请检查结果中的[分页提示]——若需看后续内容请用 offset 翻页，而非换 pattern 重试；"
                            "或改用其他工具（如 search_node_types、search_local_doc、execute_python）。"
                        )
                    else:
                        _json_loop_hint = (
                            f"[循环检测] 你已连续 {consecutive_same_tool} 次调用 {tool_name}（参数在变化）。"
                            "如果是批量操作（如连续设置多个节点参数），请继续但注意效率；"
                            "若是在反复尝试同一操作却得不到预期结果，请检查参数值是否正确、"
                            "节点路径是否存在，或改用 execute_python 一次性完成批量操作。"
                        )

                if on_tool_call:
                    on_tool_call(tool_name, arguments)

                tool_calls_history.append({
                    'tool_name': tool_name,
                    'arguments': arguments,
                    'result': result
                })

                if not result.get('success'):
                    error_detail = result.get('error', '未知错误')
                    print(f"[AI Client] ⚠️ 工具执行失败: {tool_name}")
                    print(f"[AI Client]   错误详情: {error_detail[:200]}")

                if on_tool_result:
                    on_tool_result(tool_name, arguments, result)

                compressed = self._compress_tool_result(tool_name, result)
                if result.get('success'):
                    suffix = f"\n{_json_loop_hint}" if _json_loop_hint else ""
                    tool_results.append(f"{tool_name}:{compressed}{suffix}")
                else:
                    suffix = f"\n{_json_loop_hint}" if _json_loop_hint else ""
                    tool_results.append(f"{tool_name}:错误:{compressed}{suffix}")

            if should_break_limit:
                # 本轮工具已全部执行，如实记录剩余结果
                for _j in range(i, len(tool_calls)):
                    _tname, _targs = tool_calls[_j]['name'], tool_calls[_j]['arguments']
                    _res = exec_results[_j]
                    if on_tool_call:
                        on_tool_call(_tname, _targs)
                    tool_calls_history.append({'tool_name': _tname, 'arguments': _targs, 'result': _res})
                    if on_tool_result:
                        on_tool_result(_tname, _targs, _res)
                _abort_msg = _visual_final_text(visual_gate, tool_calls_history, _loop_abort_reason,
                                                on_content if visual_gate is not None else None)
                return {
                    'ok': True,
                    'content': full_content + f"\n\n{_abort_msg}",
                    'tool_calls_history': tool_calls_history,
                    'call_records': call_records,
                    'iterations': iteration,
                    'usage': total_usage,
                }
            
            # 极简格式：工具结果，继续或总结
            # 收集失败的工具详情（明确指出哪个工具、什么错误）
            failed_tool_details = []
            for r in tool_results:
                if ':错误:' in r:
                    failed_tool_details.append(r)
            has_failed_tools = len(failed_tool_details) > 0
            # 检查是否有未完成的todo（通过检查工具调用历史）
            has_pending_todos = False
            for tc in tool_calls_history:
                if tc.get('tool_name') == 'add_todo':
                    # 如果有add_todo但没有对应的update_todo done，说明还有未完成的任务
                    has_pending_todos = True
                    break
            
            # 构造提示（带多轮思考引导）
            think_hint = '先在<think>标签内分析执行结果和当前进度，再决定下一步。' if enable_thinking else ''
            
            todo_hint = '已完成的步骤请立即用 update_todo 标记为 done。'
            if has_failed_tools:
                # 明确列出失败的工具及错误原因，避免AI误解为需要调用check_errors
                fail_summary = '; '.join(failed_tool_details)
                prompt = ('|'.join(tool_results)
                          + f'|⚠️ 以下工具调用返回了错误（这是工具调用层面的参数/执行错误，不是Houdini节点错误，'
                          + f'无需调用check_errors，请直接根据错误原因修正参数后重试）: {fail_summary}'
                          + f'|{think_hint}{todo_hint}请根据上述错误原因修正后继续完成任务。不要因为失败就提前结束。')
            elif has_pending_todos and iteration < max_iterations - 2:
                prompt = '|'.join(tool_results) + f'|检测到还有未完成的任务，{think_hint}{todo_hint}请继续执行。'
            elif iteration >= max_iterations - 1:
                prompt = '|'.join(tool_results) + f'|{todo_hint}请生成最终总结，说明已完成的操作'
            else:
                prompt = '|'.join(tool_results) + f'|{think_hint}{todo_hint}继续或总结'
            
            # 使用 system 角色传递工具结果，避免与用户消息混淆
            # 注意：部分模型不支持多个 system 消息，此处使用明确的 [TOOL_RESULT] 标记
            # ★ 检查是否有视口截图需要注入
            _viewport_imgs = []
            if supports_vision:
                for index, tc in enumerate(tool_calls):
                    _r = exec_results[index]
                    if isinstance(_r, dict) and _r.get('_viewport_image'):
                        _viewport_imgs.append((
                            _r['_viewport_image'],
                            _r.get('_image_media_type', 'image/jpeg'),
                            _r.get('_image_prompt', '[viewport snapshot attached — please analyze the current viewport state]'),
                        ))
            
            if _viewport_imgs:
                # 多模态消息：文本 + 图片
                _review_prompts = "\n".join(item[2] for item in _viewport_imgs)
                _content_parts = [{"type": "text", "text": f"[TOOL_RESULT]\n{prompt}\n{_review_prompts}"}]
                for _vimg_b64, _vimg_mt, _vimg_prompt in _viewport_imgs:
                    _content_parts.append({"type": "image_url", "image_url": {"url": f"data:{_vimg_mt};base64,{_vimg_b64}"}})
                    print(f"[AI Client] 📸 视口截图已注入消息 (JSON mode, {len(_vimg_b64)//1024}KB)")
                working_messages.append({'role': 'user', 'content': _content_parts})
            else:
                working_messages.append({
                    'role': 'user',
                    'content': f'[TOOL_RESULT]\n{prompt}'
                })
            
            # 保存当前轮次的内容（使用预编译正则清理XML标签）
            if visual_gate is None and cleaned_content.strip() and cleaned_content.strip() not in full_content:
                full_content += cleaned_content
        
        # 如果循环结束但内容为空，且有工具调用历史，强制要求生成总结
        if visual_gate is None and not full_content.strip() and tool_calls_history:
            print("[AI Client] ⚠️ JSON模式：工具调用完成但无回复内容，强制要求生成总结")
            # 最后一次请求，强制要求总结
            working_messages.append({
                'role': 'user',
                'content': '请生成最终总结，说明已完成的操作和结果。'
            })
            
            # 再次请求生成总结
            summary_content = ""
            try:
                self._ensure_context_within_budget(working_messages, None, context_limit)
            except RuntimeError as exc:
                return failed(exc)
            for chunk in self._agent_chunks(
                messages=working_messages,
                model=model,
                provider=provider,
                temperature=temperature,
                max_tokens=max_tokens or 500,  # 限制总结长度
                tools=None,
                tool_choice=None, enable_thinking=enable_thinking, reasoning_effort=reasoning_effort,
            ):
                if self._stop_event.is_set() or chunk.get('type') == 'stopped':
                    return failed('用户停止了请求', stopped=True, tail=summary_content)
                if chunk.get('type') == 'error':
                    return failed(chunk.get('error', 'Summary interrupted'))
                if chunk.get('type') == 'content':
                    content = chunk.get('content', '')
                    summary_content += content
                    if on_content:
                        on_content(content)
                elif chunk.get('type') == 'done':
                    break
            
            else:
                if self._stop_event.is_set():
                    return failed('用户停止了请求', stopped=True, tail=summary_content)
                return failed('流缺少完成事件')
            full_content = summary_content if summary_content else full_content
        
        print(f"[AI Client] JSON模式：Reached max iterations ({iteration})")
        _notice = _run_limit_notice('max_iterations', max_iterations)
        _notice = _visual_final_text(visual_gate, tool_calls_history, _notice, on_content)
        # 计算 cache 命中率
        total_usage['cache_hit_rate'] = self._compute_cache_hit_rate(total_usage)
        
        _result = {
            'ok': True,
            'content': full_content + _notice,
            'tool_calls_history': tool_calls_history,
            'call_records': call_records,
            'iterations': iteration,
            'usage': total_usage,
            'stop_reason': 'max_iterations',
        }
        
        # ★ Hook: on_after_response — 通知插件 Agent Loop 结束
        try:
            from .hooks import get_hook_manager as _ghm
            _ghm().fire('on_after_response',
                       result=_result, model=model, provider=provider)
        except Exception:
            pass
        
        return _result
    
    def agent_loop_auto(self,
                        messages: List[Dict[str, Any]],
                        model: str = 'gpt-5.2',
                        provider: str = 'openai',
                        **kwargs) -> Dict[str, Any]:
        """自动选择合适的 Agent Loop 模式"""
        model = self._normalize_model_id(model)
        if self._supports_function_calling(provider, model):
            result = self.agent_loop_stream(messages=messages, model=model, provider=provider, **kwargs)
            if result.get('stop_reason') != 'native_tools_unsupported' or self.is_stop_requested():
                return result

        on_incomplete = kwargs.pop('on_incomplete', None)
        if on_incomplete:
            kwargs['on_plan_incomplete'] = on_incomplete
        return self.agent_loop_json_mode(messages=messages, model=model, provider=provider, **kwargs)


# 兼容旧代码
OpenAIClient = AIClient
