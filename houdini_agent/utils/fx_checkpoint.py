"""Main-thread HIP checkpoint. Keep the working name, original file and $HIP directory."""
from pathlib import Path
import shutil
import uuid


def checkpoint(hou, args):
    if set(args) - {"checkpoint","reviewed_outputs","frames"}:
        raise ValueError("Checkpoint cannot use a destination override")
    original = Path(hou.hipFile.path())
    if (not original.is_absolute() or not original.is_file() or hou.hipFile.isNewFile()
            or original.suffix.lower() not in (".hip",".hiplc",".hipnc")):
        raise ValueError("Save the working scene under a project name before checkpointing")
    outputs = args.get("reviewed_outputs", [])
    frames = args.get("frames", [])
    if (not isinstance(outputs, list) or len(outputs)>3 or not isinstance(frames,list) or len(frames)>12
            or not all(type(f) is int for f in frames)):
        raise ValueError("Invalid review evidence")
    checks = []
    for path in outputs:
        node = hou.node(path)
        item = dict(path=path, exists=bool(node))
        if node is not None and node.type().category().name() == "Sop":
            item["display"] = node.isDisplayFlagSet()
            if node.type().name() == "file" and frames:
                paths = [Path(node.parm("file").evalAtFrame(f)) for f in frames]
                item["missing_frames"] = [f for f,p in zip(frames,paths) if not p.is_absolute() or not p.is_file()]
                item["first_cache"] = str(paths[0])
        checks.append(item)
    # Native backup contains unsaved edits. A sibling copy keeps $HIP-relative caches resolvable
    # and remains valid when Houdini rotates its own backup directory.
    before = original.stat()
    backup = Path(hou.hipFile.saveAsBackup())
    if (Path(hou.hipFile.path()) != original or backup == original or not backup.is_file()
            or backup.stat().st_size == 0 or original.stat().st_mtime_ns != before.st_mtime_ns):
        raise ValueError("Unexpected backup or working file state. Inspect before retrying")
    target = original.with_name(original.stem + ".fx_" + uuid.uuid4().hex[:12] + original.suffix)
    with backup.open("rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024*1024)
    if target.stat().st_size != backup.stat().st_size:
        raise IOError("Incomplete checkpoint")
    return {"path": str(target), "working_hip": str(original), "outputs": checks,
            "size": target.stat().st_size, "mtime": target.stat().st_mtime}
