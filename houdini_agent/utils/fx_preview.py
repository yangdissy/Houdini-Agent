"""Side-by-side particle proxy flipbook, fixed local XY projection across all versions."""
import base64
import json
import math

from .fx_design import current_design

SIZE = 320


def _sample(node, frame):
    geo = node.geometryAtFrame(frame)
    if node.errors() or geo is None:
        raise ValueError("Cannot sample %s at %s" % (node.path(), frame))
    count = geo.intrinsicValue("pointcount")
    if count > 2400:
        raise ValueError("Unexpected FX topology")
    if not count:
        return []
    pos = geo.pointFloatAttribValues("P")
    cd = geo.pointFloatAttribValues("Cd")
    radii = geo.pointFloatAttribValues("pscale")
    density = geo.pointFloatAttribValues("density")
    alpha = geo.pointFloatAttribValues("Alpha")
    flame = geo.pointFloatAttribValues("flame")
    return [(pos[3*i], pos[3*i+1], radii[i], cd[3*i:3*i+3],
             min(1., density[i]*.18 + flame[i]*.35) if density[i] or flame[i] else alpha[i])
            for i in range(count)]


def _tile(points, bounds):
    from houdini_agent.qt_compat import QtGui, QtCore
    cx, cy, factor = bounds
    image = QtGui.QImage(SIZE, SIZE, QtGui.QImage.Format_RGB32)
    image.fill(0xff151920)
    painter = QtGui.QPainter(image)
    try:
        painter.setPen(QtCore.Qt.NoPen)
        for x, y, r, color, alpha in points:
            radius = max(1., r*factor)
            center = QtCore.QPointF(SIZE/2+(x-cx)*factor, SIZE/2-(y-cy)*factor)
            tone = QtGui.QColor.fromRgbF(*color, alpha)
            if radius > 3:
                brush = QtGui.QRadialGradient(center, radius)
                brush.setColorAt(0, tone)
                tone.setAlpha(0)
                brush.setColorAt(1, tone)
                painter.setBrush(brush)
            else:
                painter.setBrush(tone)
            painter.drawEllipse(center, radius, radius)
    finally:
        painter.end()
    return image


def _sheet(rows, frames, *, wrap=False):
    from houdini_agent.qt_compat import QtGui, QtCore
    columns = sorted({round(i*(len(frames)-1)/3) for i in range(4)})
    if wrap:
        columns = list(range(min(len(frames), 4)))
        rows = [row[start:start+4] for row in rows for start in range(0, len(row), 4)]
    image = QtGui.QImage((SIZE+2)*len(columns), (SIZE+2)*len(rows), QtGui.QImage.Format_RGB32)
    image.fill(0xff404753)
    painter = QtGui.QPainter(image)
    try:
        for j, row in enumerate(rows):
            for i, col in enumerate(columns):
                if col < len(row):
                    painter.drawImage(i*(SIZE+2), j*(SIZE+2), row[col])
    finally:
        painter.end()
    stream = QtCore.QBuffer()
    stream.open(QtCore.QIODevice.WriteOnly)
    try:
        if not image.save(stream, "JPEG", 90):
            raise ValueError("Cannot encode preview")
        return base64.b64encode(bytes(stream.data())).decode("ascii"), (list(frames) if wrap else [frames[i] for i in columns])
    finally:
        stream.close()


def _play(hou, paths, rows, frames):
    from houdini_agent.qt_compat import QtGui, QtCore, QtWidgets
    window = QtWidgets.QDialog(hou.qt.mainWindow())
    window.setAttribute(QtCore.Qt.WA_DeleteOnClose)
    window.setWindowTitle("FX Study · 运动预览")
    layout = QtWidgets.QVBoxLayout(window)
    grid = QtWidgets.QGridLayout()
    layout.addLayout(grid)
    labels = []
    for i, path in enumerate(paths):
        grid.addWidget(QtWidgets.QLabel(path), 0, i)
        labels.append(QtWidgets.QLabel())
        grid.addWidget(labels[-1], 1, i)
    slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
    slider.setRange(0, len(frames)-1)
    layout.addWidget(slider)
    button = QtWidgets.QPushButton("暂停 / 播放")
    layout.addWidget(button)
    timer = QtCore.QTimer(window)

    def show(index):
        window.setWindowTitle("FX Study · 运动预览 · F%s" % frames[index])
        for label, row in zip(labels, rows):
            label.setPixmap(QtGui.QPixmap.fromImage(row[index]))
        if index + 1 < len(frames):
            timer.setInterval(max(40, int(1000*(frames[index+1]-frames[index])/hou.fps())))

    timer.timeout.connect(lambda: slider.setValue((slider.value()+1) % len(frames)))
    slider.valueChanged.connect(show)
    slider.sliderPressed.connect(timer.stop)
    button.clicked.connect(lambda checked=False: timer.stop() if timer.isActive() else timer.start())
    show(0)
    window.show()
    timer.start()


def preview(hou, args):
    try:
        paths = args.get("node_paths")
        if not isinstance(paths, list) or not 1 <= len(paths) <= 3 or len(set(paths)) != len(paths):
            raise ValueError("Specify one to three unique generated FX object paths")
        studies = [current_design(hou, path) for path in paths]
        start = min(d["controls"]["start"] for d, _ in studies)
        end = max(d["controls"]["start"] + d["controls"]["duration"] for d, _ in studies)
        frames = args.get("frames", sorted({round(start + (end-start)*i/13) for i in range(1, 13)}))
        if (not isinstance(frames, list) or not 1 <= len(frames) <= 12
                or any(type(f) != int or abs(f) > 101000 for f in frames)
                or frames != sorted(set(frames))):
            raise ValueError("Specify 1–12 strictly increasing integer frames")
        before = hou.updateModeSetting()
        try:
            if before != hou.updateMode.AutoUpdate:
                hou.setUpdateMode(hou.updateMode.AutoUpdate)
            samples = [[_sample(node, f) for f in frames] for _, node in studies]
        finally:
            try:
                if hou.updateModeSetting() != before:
                    hou.setUpdateMode(before)
                if hou.updateModeSetting() != before:
                    raise RuntimeError("Check Houdini update mode")
            except Exception as exc:
                return dict(success=False, error=str(exc), restore_succeeded=False,
                            scene_consistency="unknown", replay_safe=False)
        if any(not any(row) for row in samples):
            raise ValueError("Empty version. Check start and duration, then choose active frames.")
        all_points = [p for row in samples for tile in row for p in tile]
        lo = [min(p[i]-p[2] for p in all_points) for i in (0, 1)]
        hi = [max(p[i]+p[2] for p in all_points) for i in (0, 1)]
        span = max(hi[i]-lo[i] for i in (0, 1))
        if not math.isfinite(span) or span <= 0:
            raise ValueError("Invalid bounds")
        bounds = ((lo[0]+hi[0])/2, (lo[1]+hi[1])/2, .94*SIZE/span)
        rows = [[_tile(points, bounds) for points in row] for row in samples]
        data, columns = _sheet(rows, frames)
        if hou.isUIAvailable():
            _play(hou, paths, rows, frames)
        report = {"rows": paths, "columns": columns, "frames": frames, "local_xy": bounds,
                  "point_counts": [[len(tile) for tile in row] for row in samples],
                  "projection": "shared local XY point proxy, no camera, occlusion, shading or final volumes"}
        return {"success": True, "data": report, "result": json.dumps(report), "_viewport_image": data,
                "_image_media_type": "image/jpeg", "_image_prompt": "Inspect shape and timing only. " + json.dumps(report)}
    except Exception as exc:
        return {"success": False, "error": str(exc)}
