"""Per-run production milestones, based on executed work rather than planned actions."""
import json
import re

_DETAIL = re.compile(r"trail|filament|whitewater|secondary|拉丝|次级", re.I)
_FINISH = re.compile(r"/(?:out|mat|img)(?:/|[\"'])|bloom|glow|halo|ropnet|cop2net", re.I)
_MOTION = re.compile(r"solver|popnet|dopnet|particles|force|velocity|advec|source|pyro|flip", re.I)


def stage(name, args):
    if name == "upsert_spare_parameter":
        return "finish"
    text = json.dumps(args, ensure_ascii=False, default=str)[:12000]
    if _FINISH.search(text):
        return "finish"
    if _DETAIL.search(text):
        return "detail"
    if _MOTION.search(text):
        return "motion"
    return None


def capture_targets(name, args, result):
    """Prefer actual rows and restored trial metadata over requested inputs."""
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    frames = data.get("frames")
    if name == "visual_trial":
        trial = result.get("trial") or {}
        if result.get("restore_succeeded") is False:
            return (), ()
        paths, frames = [trial.get("node_path")], trial.get("frames")
    elif name in ("preview_fx_versions", "preview_fx_motion"):
        paths = data.get("rows", args.get("node_paths"))
        if name == "preview_fx_motion" and "rows" in data and isinstance(paths, list):
            paths = [row.rsplit(" ", 1)[0] for row in paths if isinstance(row, str)]
    else:
        paths = [(result.get("fingerprint") or {}).get("target_path") or args.get("target_path")]
    if not isinstance(paths, (list, tuple)):
        return (), ()
    return tuple(p for p in paths if isinstance(p, str) and p), frames


def _multiple(frames):
    return (isinstance(frames, (list, tuple)) and all(type(f) in (int, float) for f in frames)
            and len(set(frames)) >= 2)


class Stages:
    def __init__(self, record):
        self.record = record
        self.index = 0
        self.active = "motion"
        self.edits = {}
        self.targets = {}
        self.samples = {}
        self.pictures = {}
        self.failed = {}
        self.advice = ""
        self.sent = set()
        self.pending = ""

    def _emit(self, action, index):
        if self.record:
            self.record("stage", stage=self.active, status=action, index=index)

    def sync(self, history, is_write):
        if self.index > len(history):
            self.__init__(self.record)
        for i in range(self.index, len(history)):
            item = history[i]
            name, args, result = item.get("tool_name"), item.get("arguments") or {}, item.get("result") or {}
            if not result.get("success") and not result.get("scene_changed"):
                continue
            data = result.get("data") if isinstance(result.get("data"), dict) else {}
            if name == "cook_sample_frames":
                fx = data.get("fx_review") or {}
                path = data.get("node_path") or args.get("node_path")
                frames = [row.get("frame") for row in fx.get("samples", []) if isinstance(row, dict)]
                if path and fx.get("status") == "no_flags_in_samples" and _multiple(frames):
                    self.samples[path] = i
                    self._emit("sampled", i)
                continue
            if name in ("preview_fx_versions", "preview_fx_motion", "visual_trial", "capture_viewport", "visual_review"):
                if not result.get("success") or not result.get("_viewport_image"):
                    continue
                paths, frames = capture_targets(name, args, result)
                info = result.get("fx_quality") or {}
                if info.get("flags") or result.get("fx_freshness") in ("manual_unknown", "stale"):
                    self.failed[self.active] = self.failed.get(self.active, 0) + 1
                    self._emit("concern", i)
                    continue
                for path in paths:
                    self.pictures[path] = i
                    if _multiple(frames) and not data.get("incomplete"):
                        self.samples[path] = i
                self._emit("observed", i)
                continue
            if is_write(name, args, result):
                current = stage(name, args) or self.active
                if current != self.active:
                    self.active = current
                    self._emit("entered", i)
                self.edits[current] = i
                verification = result.get("verification") or {}
                self.targets[current] = (data.get("node_path") or verification.get("node_path")
                                         or args.get("to_path") or args.get("node_path"))

        # Advance even when the last result was ignored, failed or a capture.
        self.index = len(history)

    def _missing(self, finish):
        motion = self.edits.get("motion", -1)
        if motion > self.samples.get(self.targets.get("motion"), -1):
            return "运动仍缺同一输出的多帧证据。先检查缓存运动、跨度和连续性。"
        latest = "detail" if self.edits.get("detail", -1) > motion else "motion"
        if finish and self.edits.get(latest, -1) > self.pictures.get(self.targets.get(latest), -1):
            return "细节修改后还没有可信画面。先隔离主体、轨迹或次级层再复核。"
        return ""

    def transition(self, history, writes, issue):
        targets = [stage(n, a) for n, a in writes]
        target = "finish" if "finish" in targets else "detail" if "detail" in targets else None
        if not target or not self.edits:
            return False
        motion = self.edits.get("motion", -1)
        detail = self.edits.get("detail", -1)
        missing = self._missing(target == "finish")
        if not issue and not missing:
            self.pending = ""
            return False
        self.pending = missing or issue
        key = (target, motion, detail, self.pending)
        if key in self.sent or len(self.sent) >= 3:
            return False
        self.sent.add(key)
        alternate = max(self.failed.values(), default=0) >= 2 or len(self.sent) >= 2
        self.advice = self.pending + (
            "重复未达标。退回最后可信分支，换一种可逆的诊断或制作方案，说明取舍。" if alternate
            else "先诊断最早不成立的环节，再进行一次可逆的小范围修正。")
        self._emit("change_strategy" if alternate else "defer", len(history))
        return True

    def outstanding(self):
        if not self.pending:
            return ""
        return self.pending if self._missing(True) else ""
