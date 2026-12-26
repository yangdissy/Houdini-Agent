"""Local, bounded video reference sampling for the existing image attachment flow."""
import math
from pathlib import Path
import subprocess

FORMATS = {".mov": "mov", ".mp4": "mov", ".m4v": "mov", ".avi": "avi",
           ".webm": "matroska", ".mkv": "matroska"}
FORMATS[".gif"] = "gif"
WIDTH, HEIGHT, COUNT = 400, 225, 12
COLUMNS, STRIDE = 4, HEIGHT + 25


def gif_frames(source):
    """Decode one cycle with Qt, respecting frame delays and disposal, off the UI thread."""
    import time
    from houdini_agent.qt_compat import QtCore, QtGui
    device = QtCore.QBuffer()
    if isinstance(source, bytes):
        if len(source) > 64*1024**2:
            raise ValueError("GIF exceeds 64 MB")
        device.setData(source)
        device.open(QtCore.QIODevice.ReadOnly)
        reader = QtGui.QImageReader(device, b"gif")
    else:
        if Path(source).stat().st_size > 64*1024**2:
            raise ValueError("GIF exceeds 64 MB")
        reader = QtGui.QImageReader(str(source), b"gif")
    size = reader.size()
    n = reader.imageCount()
    if not 1 <= n <= 600 or not size.isValid() or size.width()*size.height() > 16000000:
        raise ValueError("GIF dimensions or frame count out of range")
    started = time.monotonic()
    frames, ends = [], []
    elapsed = 0
    for _ in range(n):
        image = reader.read()
        if image.isNull() or time.monotonic()-started > 25:
            raise ValueError("Incomplete GIF")
        if n == 1:
            return 0., [image.copy()]
        elapsed += max(10, reader.nextImageDelay())
        if elapsed > 120000:
            raise ValueError("GIF duration exceeds 120 seconds")
        ends.append(elapsed)
        frames.append(image.scaled(WIDTH, HEIGHT, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))
    import bisect
    indices = [bisect.bisect_right(ends, elapsed*i/(COUNT-1)) for i in range(COUNT-1)] + [n-1]
    return elapsed/1000., [frames[i] for i in indices]



def sample(path, bin_dir):
    if isinstance(path, bytes) or Path(path).suffix.lower() == ".gif":
        return gif_frames(path)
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
    if len(frames) == 1:
        return frames[0]
    if len(frames) != COUNT:
        raise ValueError("Incomplete motion sheet")
    sheet = QtGui.QImage(COLUMNS*WIDTH, 3*STRIDE, QtGui.QImage.Format_RGB32)
    sheet.fill(QtGui.QColor("#151920"))
    painter = QtGui.QPainter(sheet)
    try:
        painter.setPen(QtGui.QColor("#e1eef9"))
        painter.setFont(QtGui.QFont("Arial", 12))
        for index, raw in enumerate(frames):
            x, y = index % COLUMNS * WIDTH, index // COLUMNS * STRIDE
            gif = isinstance(raw, QtGui.QImage)
            frame = raw if gif else QtGui.QImage(raw, WIDTH, HEIGHT, WIDTH*3, QtGui.QImage.Format_RGB888)
            painter.drawImage(x+(WIDTH-frame.width())//2, y+(HEIGHT-frame.height())//2, frame)
            stamp = index/(COUNT-1) if gif else (index+.5)/COUNT
            painter.drawText(x+10, y+HEIGHT+18, "FX %02d   ~%.2fs / %.2fs" %
                             (index+1, stamp*duration, duration))
            painter.fillRect(x+WIDTH-20, y+HEIGHT+5, 14, 14, QtGui.QColor("#329ab4"))
    finally:
        painter.end()
    return sheet
