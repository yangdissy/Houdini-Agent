"""Bounded production checkpoints. Evidence guides corrections, never authorizes a write."""
import base64
import json
import re

from ..utils.fx_direction import direction


def pixel_signals(encoded):
    """Sample interior pixels, excluding most viewport borders. No files or new capture."""
    from houdini_agent.qt_compat import QtGui
    image = QtGui.QImage.fromData(base64.b64decode(encoded, validate=True))
    w, h = image.width(), image.height()
    if image.isNull() or min(w, h) < 32:
        return {}
    samples = []
    for iy in range(24):
        for ix in range(40):
            c = image.pixelColor(int((.075+.85*(ix+.5)/40)*w), int((.08+.84*(iy+.5)/24)*h))
            samples.append([round(value*c.alpha()/255) for value in (c.red(), c.green(), c.blue())])
    channels = [sorted(ch) for ch in zip(*samples)]
    spread = max(ch[-10] - ch[9] for ch in channels)
    peak = [max(rgb) for rgb in samples]
    return {"rgb_range_p01_p99": spread,
            "rgb_range_p10_p90": max(ch[-96] - ch[95] for ch in channels), "median_rgb": [ch[len(ch)//2] for ch in channels],
            "black_fraction": round(sum(v <= 5 for v in peak)/len(peak), 3),
            "clipped_fraction": round(sum(v >= 252 for v in peak)/len(peak), 3)}


def evaluate(signals, freshness, shield):
    flags = []
    if freshness in ("manual_unknown", "stale"):
        flags.append("unverified_update")
    if signals:
        if signals["black_fraction"] >= .99:
            flags.append("nearly_black")
        elif signals["rgb_range_p01_p99"] <= 8:
            flags.append("nearly_uniform")
        elif signals.get("rgb_range_p10_p90", 255) <= 5 and max(signals["median_rgb"]) > 40:
            flags.append("flat_background")
        if signals["clipped_fraction"] >= .65:
            flags.append("widespread_clipping")
        r, g, b = signals["median_rgb"]
        if shield and b > 120 and b > 1.8*max(r, g):
            flags.append("check_blue_coverage")
    return flags


_REMEDY = {
    "unverified_update": "Verify displayed output freshness. Do not force a cook, change mode or resimulate for a screenshot.",
    "nearly_black": "Verify target visibility, camera, active frame and alpha before shading.",
    "nearly_uniform": "Isolate the layer. Check full-frame emission, alpha and background before adding glow.",
    "flat_background": "Large uniform background. Check the halo pass alone, its matte and additive floor.",
    "widespread_clipping": "Inspect unlit and separate passes. Check additive weights, exposure and opacity.",
    "check_blue_coverage": "Blue dominates the frame. Check silhouette, open dark areas and halo separately.",
}
_WRITES = {"build_fx_branch", "create_node", "create_nodes_batch", "create_wrangle_node", "connect_nodes", "set_node_flags",
           "set_node_parameter", "batch_set_parameters", "set_parameter_expression", "set_display_flag",
           "execute_python", "upsert_spare_parameter", "create_named_null", "disconnect_nodes"}
_CAPTURE = {"visual_review", "capture_viewport", "visual_trial", "preview_fx_motion", "preview_fx_versions"}
_POLISH = re.compile(r"(?:^|[\"' ])/(?:out|img|mat)(?:/|[\"' ])|(?:glow|bloom|halo|cop2net|ropnet)", re.I)


def _writes(name, args, result):
    if name not in _WRITES or args.get("dry_run") or result.get("dry_run"):
        return False
    if name == "build_fx_branch" and result.get("scene_changed") is False:
        return False
    if name == "execute_python":
        from .visual_acceptance import _hom_edit
        return _hom_edit(args, result)
    return True


def _parse(call):
    spec = call.get("function", call)
    args = spec.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    return spec.get("name"), args if isinstance(args, dict) else {}


class FXReview:
    """Run-local, no retained pixels. Limit intermediate shots independently from final review."""
    def __init__(self, text, record=None):
        from .fx_stages import Stages
        from .fx_compare import Comparator
        from .fx_iteration import Iterations
        self.iterations = Iterations(record)
        self.comparator = Comparator()
        self.best = None
        self.stages = Stages(record)
        self.reference_issues = {}
        self.route = direction(text)
        self.record = record
        if record and self.route:
            record("direction", **self.route)
        import time
        self.started = time.monotonic()
        self.efficiency_sent = {}
        self.stale_views = 0
        self.checked = set()
        self.redirected = set()
        self.visual_issues = {}
        self.track_issues = {}
        self.review_index = -1

    @property
    def issue(self):
        return "，".join((path + " " if path else "") + issue
                        for group in (self.track_issues, self.visual_issues, self.reference_issues)
                        for (path, _), issue in group.items())

    def observe(self, name, result, index, history=()):
        if not self.route:
            return
        if name == "cook_sample_frames":
            data = result.get("data")
            review = data.get("fx_review") if isinstance(data, dict) else None
            from ..utils.fx_review import MODES
            if review and review.get("mode") in MODES:
                if self.record:
                    self.record("geometry", mode=review["mode"], status=review.get("status"), index=index)
                key = (data.get("node_path") or "", review["mode"])
                if not result.get("success") or review.get("status") != "no_flags_in_samples":
                    self.track_issues[key] = (
                        "粒子 ID 或跨帧位移仍需检查" if review["mode"] == "particle_tracks"
                        else "拉丝连线或轨迹折返仍需检查" if review["mode"] == "trail_topology"
                        else review["mode"] + " 仍需复核 " + str(review.get("findings", [])[:2]))
                    self.review_index = index
                else:
                    self.track_issues.pop(key, None)
            return
        if name not in ("capture_viewport", "visual_review", "preview_fx_motion", "visual_trial") or not result.get("success") or not result.get("_viewport_image"):
            return
        try:
            comparisons = self.comparator.observe(name, result)
        except Exception:
            comparisons = None
        fp = result.get("fingerprint") or {}
        view = (fp.get("target_path") or "", fp.get("viewport") or "")
        self.iterations.observe(history, name, result, comparisons, _writes)
        if comparisons and result.get("fx_ab"):
            self.best = result["fx_ab"]
            if self.record:
                self.record("comparison", index=index, status=comparisons[-1].get("vs_first_row"),
                            distance=self.best["best_distance"])
        if name == "visual_trial":
            return
        if comparisons:
            measured = [r for r in comparisons if "priority" in r]
            rows = (result.get("data") or {}).get("rows", []) if name == "preview_fx_motion" else []
            worse = False
            for row, comparison in enumerate(comparisons):
                key = tuple(rows[row].rsplit(" ", 1)) if row < len(rows) and " " in rows[row] else view
                trend = comparison.get("vs_first_row", comparison.get("trend"))
                if trend == "farther":
                    self.reference_issues[key] = "与参考差异扩大，复核上一版和当前版"
                    self.review_index = index
                    worse = True
                elif trend == "closer":
                    self.reference_issues.pop(key, None)
            if self.record:
                self.record("reference", index=index, measured=bool(measured),
                            flags=[r["priority"] for r in measured], status="farther" if worse else "review")
        if name == "preview_fx_motion":
            return
        try:
            signals = pixel_signals(result["_viewport_image"])
        except Exception:
            # Qt can be unavailable in headless clients. Never treat missing pixels as an approval.
            signals = {}
        flags = evaluate(signals, result.get("fx_freshness"), self.route["shield"])
        self.stale_views = self.stale_views+1 if "unverified_update" in flags else 0
        result["fx_quality"] = {"status": "needs_review" if flags else "pending_visual_review",
                                "signals": signals, "flags": flags}
        if self.record:
            self.record("image", index=index, flags=flags, measured=bool(signals))
        if flags:
            self.visual_issues[view] = "画面更新状态或图层分布需要复核"
            self.review_index = index
        elif signals:
            self.visual_issues.pop(view, None)
        hint = " ".join(_REMEDY[flag] for flag in flags)
        if self.route["particles"]:
            hint += " Check depth and sparse trails. For crossed or jumping lines inspect stable IDs and Trail connections."
        if self.route["shield"]:
            hint += " Check curved front, open tail, separation and negative space against the reference."
        original = result.get("_image_prompt") or "Inspect this viewport."
        result["_image_prompt"] = (original + "\nFX checkpoint. Heuristics only. " + hint +
            " State a specific visible finding before continuing. If the core fails, isolate its first failing layer, "
            "correct one authorized cause and verify again before polish. If evidence is stale or unclear, say so.")

    def efficiency(self, history, calls, usage):
        import time
        if not self.route or not calls or len(history) < 2 or len(self.efficiency_sent) >= 6:
            return
        name, args = _parse(calls[0])
        recent = history[-8:]
        repeated = name in {"inspect_node", "get_node_parameters", "get_parameter_schema", "list_children"} and sum(
            h.get("tool_name") == name and h.get("arguments") == args and (h.get("result") or {}).get("success")
            for h in recent) >= 2 and not any(h.get("tool_name") in _WRITES for h in recent)
        chain = name in {"create_node", "set_node_parameter", "connect_nodes"} and sum(
            h.get("tool_name") in {"create_node", "set_node_parameter", "connect_nodes"} for h in recent) >= 6
        def viewport_script(tool, arguments):
            return tool == "execute_python" and re.search(
                r"viewport|sceneviewer|flipbook|background|displayset", str(arguments.get("code",""))[:12000], re.I)
        failed = sum(bool(viewport_script(h.get("tool_name"), h.get("arguments") or {}))
                     and not (h.get("result") or {}).get("success") for h in recent)
        preview_loop = ((self.stale_views >= 2 or failed >= 2) and
                        (name in ("capture_viewport", "visual_review") or viewport_script(name,args)))
        tokens = (usage or {}).get("total_tokens", 0) or 0
        reason = ("stale_preview" if preview_loop else "repeat" if repeated else "chain" if chain else
                  "budget" if len(history)>=40 or tokens>=100000 else None)
        if not reason:
            return
        previous = self.efficiency_sent.get(reason, [])
        if previous and (len(previous)>=2 or len(history)-previous[-1] < (25 if reason=="budget" else 8)):
            return
        self.efficiency_sent.setdefault(reason, []).append(len(history))
        stats = dict(calls=len(history), elapsed=round(time.monotonic()-self.started, 1), tokens=tokens, status=reason)
        if self.record:
            self.record("efficiency", **stats)
        advice = {"stale_preview": "停止反复调试视口。对隔离缓存用 preview_fx_motion 和 playblast=true，若不可用则报告缺失证据。",
                  "budget": "核对剩余目标和当前最佳版，只处理首要差距。避免重做已验证的步骤。",
                  "repeat": "复用已成功的相同查询，仅在场景改变后刷新。",
                  "chain": "连续 SOP 优先用 build_fx_branch。需要单步验证时保留单步。"}
        return ("[FX] 本轮已调用 {calls} 次，用时 {elapsed} 秒，记录到 {tokens} tokens。"
                "当前提议尚未执行。").format(**stats) + advice[reason]

    def next_step(self, history, calls):
        if not self.route or not calls:
            return None
        proposed = [_parse(c) for c in calls]
        self.stages.sync(history, _writes)
        writes = [(name, args) for name, args in proposed if _writes(name, args, {})]
        if not writes:
            return None
        if self.iterations.pending and not any(
                name == "set_display_flag" or args.get("visual_choice") or
                (name == "fx_versions" and args.get("action") == "restore") for name, args in proposed):
            self.stages.advice, self.iterations.pending = self.iterations.pending, ""
            return "redirect"
        if any(name in _CAPTURE for name, _ in proposed):
            return "redirect" if self.stages.transition(history, writes, self.issue) else None
        polish = any(_POLISH.search(json.dumps(args, ensure_ascii=False)[:6000]) or name == "upsert_spare_parameter"
                     for name, args in writes)
        count = 0
        last = None
        displayed = False
        for i in range(len(history)-1, -1, -1):
            record = history[i]
            name = record.get("tool_name")
            result = record.get("result") or {}
            if name in _CAPTURE:
                break
            if not result.get("success"):
                continue
            if _writes(name, record.get("arguments") or {}, result):
                count += 1
                displayed |= name == "set_display_flag"
                if last is None:
                    last = i
        if self.stale_views < 2 and last is not None and last not in self.checked and len(self.checked) < 3 and (displayed or count >= 8 or polish):
            self.checked.add(last)
            return "capture"
        if (last is None or last not in self.checked) and self.stages.transition(history, writes, self.issue):
            return "redirect"
        if polish and self.issue and self.review_index not in self.redirected and len(self.redirected) < 2:
            self.redirected.add(self.review_index)
            return "redirect"
        return None

    def redirect(self):
        if self.record:
            self.record("redirect", index=self.review_index)
        advice = self.stages.advice or self.issue
        self.stages.advice = ""
        return ("[FX review] " + advice + "。本轮拟议的后期操作尚未执行。先定位问题，"
                "核对有效输出、独立图层或相邻帧。优先进行最小可逆修正，再按原机位复核。"
                "如只是背景或特意设计的画面，请给出依据。不要重复被拒绝的计算或更改已认可的缓存。")
