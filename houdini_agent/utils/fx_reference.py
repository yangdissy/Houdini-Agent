"""Local, bounded video reference sampling for the existing image attachment flow."""
import math
from pathlib import Path
import subprocess

FORMATS = {".mov": "mov", ".mp4": "mov", ".m4v": "mov", ".avi": "avi",
           ".webm": "matroska", ".mkv": "matroska"}
WIDTH, HEIGHT, COUNT = 480, 270, 6


def sample(path, bin_dir):
    path = Path(path)
    fmt = FORMATS.get(path.suffix.lower())
    if not fmt or not path.is_file() or path.stat().st_size > 1024**3:
        raise ValueError("选择不超过 1 GB 的本地视频")
    options = ["-v", "error", "-protocol_whitelist", "file,pipe", "-f", fmt]
    def run(name, args):
        exe = Path(bin_dir) / (name + ".exe")
        if not exe.is_file():
            raise ValueError("Houdini bin 缺少 " + name)
        return subprocess.run([str(exe)] + options + args, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                              timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout

    duration = float(run("hffprobe", ["-show_entries", "format=duration", "-of", "csv=p=0", str(path)]))
    if not math.isfinite(duration) or not .1 <= duration <= 120:
        raise ValueError("请截取 0.1 到 120 秒的参考片段")
    # Decode one video track, no audio/subtitles. Scale before tile assembly.
    filters = ("fps=%.9f:start_time=0:round=near,scale=%d:%d:force_original_aspect_ratio=decrease,"
               "pad=%d:%d:(ow-iw)/2:(oh-ih)/2" % (COUNT/duration, WIDTH, HEIGHT, WIDTH, HEIGHT))
    pixels = run("hffmpeg", ["-threads", "2", "-i", str(path), "-map", "0:v:0", "-an", "-sn",
                             "-vf", filters, "-frames:v", str(COUNT), "-pix_fmt", "rgb24",
                             "-f", "rawvideo", "pipe:1"])
    stride = WIDTH * HEIGHT * 3
    count, extra = divmod(len(pixels), stride)
    if extra or not 2 <= count <= COUNT:
        raise ValueError("视频无法抽取连续样本")
    return duration, [pixels[i*stride:(i+1)*stride] for i in range(count)]


def contact_sheet(duration, frames):
    from houdini_agent.qt_compat import QtGui
    step = HEIGHT + 30
    sheet = QtGui.QImage(3*WIDTH, 2*step, QtGui.QImage.Format_RGB32)
    sheet.fill(QtGui.QColor("#151920"))
    painter = QtGui.QPainter(sheet)
    try:
        painter.setPen(QtGui.QColor("#e1eef9"))
        painter.setFont(QtGui.QFont("Arial", 12))
        for index, raw in enumerate(frames):
            x, y = index % 3 * WIDTH, index // 3 * step
            frame = QtGui.QImage(raw, WIDTH, HEIGHT, WIDTH*3, QtGui.QImage.Format_RGB888)
            painter.drawImage(x, y, frame)
            painter.drawText(x+10, y+HEIGHT+21, "VIDEO   %d    ~%.2fs   /   %.2fs" %
                             (index+1, (index+.5)*duration/COUNT, duration))
    finally:
        painter.end()
    return sheet
