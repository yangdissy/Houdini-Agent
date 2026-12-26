"""Worker-side FX delivery receipts. All saves go through the regular governed tool."""
import re
from .fx_quality import _writes


class Delivery:
    def __init__(self, text, yolo, save, record):
        forbid = re.search(r"不.{0,4}(存|备份|写|改)|别.{0,4}(存|备份|写|改)|禁止|只读|仅分析|"
                           r"read.only|don.t|do not|no (?:save|writes?|backup)|without sav", text, re.I)
        self.enabled = not forbid and (yolo or bool(re.search(
            r"自动保存|保存版本|存版本|备份|另存|checkpoint|auto.?save|backup", text, re.I)))
        self.save, self.record = save, record
        self.edits = self.saved = self.reviewed = self.count = 0
        self.version = self.error = ""
        self.outputs, self.frames, self.flags = [], [], []
        self.uncertain = False
        self.best = ""
        self.target = None

    def observe(self, name, args, result):
        if not isinstance(result, dict):
            return
        if (result.get("scene_consistency") == "unknown" or result.get("restore_succeeded") is False
                or (not result.get("success") and result.get("scene_changed"))):
            self.uncertain = True
        if not result.get("success"):
            if name == "save_hip":
                self.enabled = False
                self.error = "保存被拒绝或失败，未自动重试"
            return
        if name == "save_hip":
            self.saved = self.edits
            self.version = (result.get("data") or {}).get("path") or result.get("result","")
            return
        if (_writes(name,args,result) or name in ("build_fx_study","revise_fx_layer","delete_node","copy_node")
                or (name == "fx_versions" and args.get("action") in ("fork","restore"))):
            if not args.get("dry_run") and result.get("scene_changed") is not False:
                self.edits += 1
                data = result.get("data") or {}
                self.target = (data.get("node_path") if isinstance(data, dict) else None) or (
                    result.get("verification") or {}).get("node_path") or args.get("to_path") or args.get("node_path")
                if self.edits-self.saved >= 12 and self.count < 3:
                    self.checkpoint()
        elif (name == "preview_fx_motion" and result.get("_viewport_image")
              and result.get("fx_freshness") not in ("manual_unknown","stale")):
            data = result.get("data") or {}
            if data.get("incomplete") or len(data.get("frames", [])) < 2 or not data.get("rows"):
                return
            self.outputs = list(dict.fromkeys(row.rsplit(" ",1)[0] for row in data["rows"]))
            self.frames = data["frames"]
            self.reviewed = self.edits if not self.target or self.target in self.outputs else 0
            self.best = (result.get("fx_ab") or {}).get("best_observed","")
            if self.reviewed and self.count < 3:
                self.checkpoint()

    def checkpoint(self):
        if not self.enabled or self.uncertain or self.saved == self.edits or self.count >= 4:
            return
        self.count += 1
        payload = dict(checkpoint=True)
        if self.reviewed == self.edits:
            payload.update(reviewed_outputs=self.outputs, frames=self.frames)
        try:
            result = self.save("save_hip", payload)
            data = result.get("data") or {}
            if not result.get("success") or not data.get("path"):
                raise ValueError(result.get("error") or "未取得版本路径")
            self.saved = self.edits
            self.version = data["path"]
            self.flags = []
            for item in data.get("outputs", []):
                if not item.get("exists") or item.get("missing_frames"):
                    self.flags.append("输出或缓存缺失 " + item["path"])
            if data.get("outputs") and not any(item.get("display") for item in data["outputs"]):
                self.flags.append("复核输出均未开启显示")
        except Exception as exc:
            self.enabled = False
            self.error = str(exc)[:200]
        if self.record:
            self.record("version", status="failed" if self.error else "saved", index=self.edits)

    def finish(self):
        if not self.edits and not self.uncertain:
            return ""
        self.checkpoint()
        notes = ["FX 交付核对"]
        if self.version:
            notes.append("最近保存 " + self.version)
        if self.error:
            notes.append("版本保存未核实 " + self.error)
        if self.uncertain:
            notes.append("场景状态不确定，已停用自动备份")
        if not self.edits or self.saved != self.edits:
            notes.append("最后修改尚无保存回执")
        if self.edits and self.reviewed == self.edits:
            notes.append("采样预览 " + "、".join(self.outputs) + " 帧 " + str(self.frames))
            if self.best:
                notes.append("指标较优的历史候选 " + self.best + "，请核对实际显示分支")
        else:
            notes.append("最后修改尚缺多帧预览")
        notes.extend(self.flags)
        notes.append("以上未验证重新打开后的效果或最终渲染")
        return "。".join(notes)+"。"
