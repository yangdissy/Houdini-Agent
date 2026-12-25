"""Compatibility entry point for the shared isolated Houdini runner."""
from houdini_agent.utils.isolated_runner import IsolatedProcessRunner, ProcessRunResult

__all__ = ['IsolatedProcessRunner', 'ProcessRunResult']
