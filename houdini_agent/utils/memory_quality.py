"""Memory policy and append-only, content-free quality measurements."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any


_AUDIT_LOCK = threading.RLock()
_POLICY_PATH = Path(__file__).resolve().parents[2] / "config" / "memory_quality_policy.json"


def load_quality_policy() -> dict[str, Any]:
    policy = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    policy.setdefault("promotion_reward_threshold", 0.6)
    policy.setdefault("negative_citation_decay", 0.9)
    policy.setdefault("fallback_auto_activation_min_score", 0.35)
    policy.setdefault("generic_patterns", [])
    policy.setdefault("personal_trial_recall_enabled", True)
    policy.setdefault("personal_trial_min_score", 0.55)
    if type(policy["personal_trial_recall_enabled"]) is not bool:
        raise ValueError("Invalid memory policy: personal_trial_recall_enabled")
    for key in (
        "trial_confidence_cap", "unused_decay", "negative_citation_decay",
        "confidence_increment", "fallback_auto_activation_min_score", "personal_trial_min_score",
    ):
        value = policy[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= 1:
            raise ValueError(f"Invalid memory policy: {key}")
    value = policy["promotion_reward_threshold"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Invalid memory policy: promotion_reward_threshold")
    for key in ("promotion_citations", "min_rule_chars", "max_rule_chars"):
        if type(policy[key]) is not int or policy[key] < 1:
            raise ValueError(f"Invalid memory policy: {key}")
    if policy["min_rule_chars"] > policy["max_rule_chars"]:
        raise ValueError("Invalid memory rule length limits")
    for key in ("blocked_patterns", "generic_rules", "generic_patterns"):
        if not isinstance(policy[key], list) or not all(isinstance(item, str) for item in policy[key]):
            raise ValueError(f"Invalid memory policy: {key}")
    for pattern in policy["blocked_patterns"] + policy["generic_patterns"]:
        re.compile(pattern)
    return policy


def append_quality_audit(memory_dir: Path, event_type: str, event: dict[str, Any]) -> None:
    if event_type not in {"recall", "write"}:
        raise ValueError("Unsupported memory audit type")
    target = memory_dir / "audit"
    with _AUDIT_LOCK:
        target.mkdir(parents=True, exist_ok=True)
        with (target / f"memory_{event_type}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": time.time(), **event}, ensure_ascii=True, allow_nan=False) + "\n")


def summarize_quality(memory_dir: Path, days: int = 30) -> dict[str, Any]:
    cutoff = time.time() - days * 86400
    groups: dict[str, dict[str, Any]] = {}
    writes: dict[str, int] = {}
    unknown = total = invalid = 0
    for event_type in ("recall", "write"):
        path = memory_dir / "audit" / f"memory_{event_type}.jsonl"
        if not path.exists():
            continue
        with _AUDIT_LOCK, path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                    if event["ts"] < cutoff:
                        continue
                    if event_type == "write":
                        decision = event["decision"]
                        writes[decision] = writes.get(decision, 0) + 1
                        continue
                    status = event["status"]
                    memories = event["memories"]
                    if status not in ("known", "unknown") or not isinstance(memories, list):
                        raise ValueError("Invalid recall event")
                    entries = []
                    for item in memories:
                        if not isinstance(item, dict) or not isinstance(item.get("kind"), str):
                            raise ValueError("Invalid recall memory kind")
                        kind = item["kind"]
                        layer = item.get("layer")
                        cited = item["cited"] if status == "known" else False
                        if not isinstance(cited, bool) or (layer is not None and type(layer) is not int):
                            raise ValueError("Invalid recall memory fields")
                        entries.append((kind, f"L{layer}" if layer is not None else kind + ":unlayered", cited))
                    total += 1
                    unknown += status == "unknown"
                    for kind, layer_group, cited in entries:
                        for group in ("all", kind, layer_group):
                            counts = groups.setdefault(group, {"injected": 0, "known": 0, "cited": 0})
                            counts["injected"] += 1
                            if status == "known":
                                counts["known"] += 1
                                counts["cited"] += cited
                except (ValueError, KeyError, TypeError):
                    invalid += 1
    for counts in groups.values():
        counts["declared_use_rate"] = counts["cited"] / counts["known"] if counts["known"] else None
        counts["uncited_rate"] = 1 - counts["declared_use_rate"] if counts["known"] else None
    return {"groups": groups, "writes": writes, "rounds": total,
            "unknown_rate": unknown / total if total else None, "invalid_events": invalid}