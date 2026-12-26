"""Per-run measured iterations. No writes, paths in diagnostics or unbounded retries."""
from collections import Counter


class Iterations:
    def __init__(self, record=None):
        self.record = record
        self.seen = set()
        self.stalls = Counter()
        self.blocked = set()
        self.pending = ""
        self.rollback = None
        self.attempted = set()
        self.improvements = 0

    def observe(self, history, name, result, comparisons, is_write):
        if not comparisons or name == "visual_trial":
            return
        latest = next(((i, item) for i, item in reversed(list(enumerate(history)))
                       if (item.get("result") or {}).get("success") and
                       is_write(item.get("tool_name"), item.get("arguments") or {}, item["result"])), None)
        if not latest:
            return
        index, item = latest
        args = item.get("arguments") or {}
        tool = item.get("tool_name")
        target = args.get("node_path")
        param = args.get("param_name") if tool == "set_node_parameter" else None
        rows = (result.get("data") or {}).get("rows", []) if name == "preview_fx_motion" else []
        for j, review in enumerate(comparisons):
            if result.get("fx_ab") and j == 0:
                continue  # Anchor is not an additional edit.
            status = review.get("vs_first_row", review.get("trend"))
            if not status or not review.get("priority"):
                continue
            path = (rows[j].rsplit(" ",1)[0] if j < len(rows)
                    else (result.get("fingerprint") or {}).get("target_path"))
            if not path or (target and target != path and not result.get("fx_ab")):
                continue
            key = (target or path, param or review["priority"])
            if (index, key) in self.seen:
                continue
            self.seen.add((index, key))
            if status == "closer":
                self.stalls[key] = 0
                self.improvements += 1
                self.blocked.discard(key)
                self.pending = ""
            else:
                self.stalls[key] += 1
                if self.stalls[key] >= 3:
                    if param:
                        self.blocked.add(key)
                    self.pending = "同一问题连续三次未改善，停止同参微调。保留较好分支，改变实现方法，再用相同帧复核"
                elif status == "farther":
                    self.pending = "实测差异扩大。保留原分支，回退可逆试验，核对 " + review["priority"]
                    if (not result.get("fx_ab") and name in ("capture_viewport","visual_review")
                            and result.get("fx_freshness") == "target_current"):
                        self._plan_revert(history, index, item, path, review)
            if self.record:
                self.record("iteration", index=index, status=status, stalls=self.stalls[key])
            result["fx_iteration"] = dict(status=status, stalls=self.stalls[key], advice=self.pending)
            result["_image_prompt"] = (result.get("_image_prompt") or "") + "\n" + (
                self.pending or "Check the measured change against artist intent before retaining it.")

    def _plan_revert(self, history, index, item, path, review):
        # Only a just-committed, verified visual choice has a host-owned rollback.
        args = item.get("arguments") or {}
        choice = args.get("visual_choice") or {}
        tid = choice.get("trial_id") if isinstance(choice,dict) else None
        if (not tid or tid in self.attempted or item["tool_name"] != "set_node_parameter"
                or args.get("node_path") != path or (item["result"].get("verification") or {}).get("status") != "verified"):
            return
        for entry in reversed(history[:index]):
            if entry.get("tool_name") != "visual_trial":
                continue
            result = entry["result"]
            trial = result.get("trial") or {}
            if (result.get("restore_succeeded") and trial.get("trial_id") == tid and trial.get("node_path") == path
                    and trial.get("param_name") == args.get("param_name") and args.get("value") in (trial.get("values") or [])):
                self.rollback = (len(history), dict(node_path=path, param_name=args["param_name"], value=trial["baseline"],
                                 visual_choice=dict(trial_id=tid, observation="Reference regression on "+review["priority"])))
            return

    def take_revert(self, history):
        request, self.rollback = self.rollback, None
        if not request or request[0]+1 != len(history):
            return
        args = request[1]
        self.attempted.add(args["visual_choice"]["trial_id"])
        self.pending = ""
        return "set_node_parameter", args

    def exhausted(self, name, args):
        return (name == "set_node_parameter" and not args.get("visual_choice")
                and (args.get("node_path"), args.get("param_name")) in self.blocked)
