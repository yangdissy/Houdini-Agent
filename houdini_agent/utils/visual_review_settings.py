"""Per-user permission for automatic Houdini panel review (not a machine-wide Qt setting)."""

import json
from typing import Optional

from shared.user_paths import UserPaths
from ..core.workspace_persistence import atomic_write_json


_FILENAME = 'visual_review_settings.json'


def is_auto_visual_review_enabled(paths: Optional[UserPaths]) -> bool:
    if paths is None:
        return False
    path = paths.user_root / _FILENAME
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        # Only a confirmed absence in this user's directory means team default,
        # not an unavailable directory or an existing but unreadable link.
        try:
            return path not in path.parent.iterdir()
        except OSError:
            return False
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get('enabled') is True


def set_auto_visual_review_enabled(paths: UserPaths, enabled: bool) -> None:
    if not isinstance(enabled, bool):
        raise ValueError('Expected a boolean visual review preference')
    atomic_write_json(paths.user_root / _FILENAME, {'enabled': enabled})
