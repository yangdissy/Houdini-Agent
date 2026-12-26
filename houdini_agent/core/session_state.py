# -*- coding: utf-8 -*-
"""Pure-Python domain state for a chat session."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional

from .cache_records import DEFAULT_TOKEN_STATS, SessionCacheRecord


@dataclass
class SessionState:
    """Persistent chat state without Qt widgets or agent-run anchors."""

    session_id: str
    created_at: str
    conversation_history: List[Dict[str, Any]] = field(default_factory=list)
    context_summary: str = ''
    token_stats: Dict[str, Any] = field(default_factory=lambda: DEFAULT_TOKEN_STATS.copy())
    todo_data: List[Dict[str, Any]] = field(default_factory=list)
    context_anchor: Optional[Dict[str, Any]] = None
    interruption: Optional[dict] = None
    fx_brief: Optional[dict] = None

    @classmethod
    def from_legacy_dict(cls, session_id: str, data: Mapping[str, Any]) -> "SessionState":
        anchor = data.get('context_anchor')
        return cls(
            session_id=session_id,
            created_at=data.get('created_at') or datetime.now().isoformat(),
            conversation_history=data.get('conversation_history', []),
            context_summary=data.get('context_summary', ''),
            token_stats=data.get('token_stats') or DEFAULT_TOKEN_STATS.copy(),
            todo_data=data.get('todo_data', []),
            fx_brief=data.get('fx_brief'),
            context_anchor=anchor if isinstance(anchor, dict) else None,
        )

    @classmethod
    def from_cache_record(cls, record: SessionCacheRecord) -> "SessionState":
        return cls(
            session_id=record.session_id,
            created_at=record.created_at,
            conversation_history=record.conversation_history,
            context_summary=record.context_summary,
            token_stats=record.token_stats,
            todo_data=record.todo_data,
            context_anchor=record.context_anchor,
            fx_brief=record.fx_brief,
            interruption=record.interruption,
        )

    def update_legacy_dict(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Update domain keys in-place without disturbing Qt/runtime keys."""
        data.update({
            'conversation_history': self.conversation_history,
            'created_at': self.created_at,
            'context_summary': self.context_summary,
            'token_stats': self.token_stats,
        })
        if self.fx_brief:
            data['fx_brief'] = self.fx_brief
        if self.context_anchor is not None:
            data['context_anchor'] = dict(self.context_anchor)
        return data

    def to_cache_record(self) -> SessionCacheRecord:
        """Use SessionCacheRecord as the sole persistence schema."""
        return SessionCacheRecord(
            session_id=self.session_id,
            created_at=self.created_at,
            conversation_history=self.conversation_history,
            context_summary=self.context_summary,
            todo_data=self.todo_data,
            token_stats=self.token_stats,
            context_anchor=self.context_anchor,
            fx_brief=self.fx_brief,
            interruption=self.interruption,
        )