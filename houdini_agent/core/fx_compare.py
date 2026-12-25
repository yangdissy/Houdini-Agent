"""Compare bounded subject statistics. No paths, network I/O or retained images."""
import base64
import json
import math
import statistics

FIX = {
    "coverage": "isolate density and negative space",
    "width": "check silhouette width and cropping",
    "height": "check silhouette height and framing",
    "fill": "check gaps, sparse trails and layer overlap",
    "edge": "inspect isolated trail thickness and spacing",
    "soft": "inspect low-contrast halo separately from the core",
    "bright": "check exposure and additive weights",
    "alpha": "check matte and transparency",
    "travel": "compare trajectory and displacement across the active interval",
    "pulse": "check buildup, peak timing and decay",
    "peak_phase": "align the emission peak and release",
}


def decode(encoded):
    from houdini_agent.qt_compat import QtGui
    if not encoded or len(encoded) > 16000000:
        raise ValueError("Image budget")
    image = QtGui.QImage.fromData(base64.b64decode(encoded, validate=True))
    if image.isNull() or min(image.width(), image.height()) < 32:
        raise ValueError("No usable image")
    return image


def features(image):
    w, h = 80, 48
    colors, border = [], []
    for y in range(h):
        for x in range(w):
            c = image.pixelColor(int((x+.5)*image.width()/w), int((y+.5)*image.height()/h))
            rgba = (c.red()*c.alphaF(), c.green()*c.alphaF(), c.blue()*c.alphaF(), c.alpha())
            colors.append(rgba)
            if x in (0, w-1) or y in (0, h-1):
                border.append(rgba)
    bg = [statistics.median(channel) for channel in zip(*border)]
    distance = [max(abs(a-b) for a, b in zip(pixel, bg)) for pixel in colors]
    active = {i for i, d in enumerate(distance) if d > 34}
    n = len(active)
    if n < 4 or n > .96*w*h:
        return {}
    xs, ys = [i % w for i in active], [i//w for i in active]
    width, height = max(xs)-min(xs)+1, max(ys)-min(ys)+1
    edge = sum(any(i+d not in active for d in (1, -1, w, -w)) for i in active)
    result = dict(coverage=n/(w*h), width=width/w, height=height/h, fill=n/(width*height),
                  x=sum(xs)/n/w, y=sum(ys)/n/h, edge=edge/n,
                  bright=sum(max(colors[i][:3]) >= 245 for i in active)/n,
                  soft=sum(9 < d <= 34 for d in distance)/(w*h))
    if image.hasAlphaChannel():
        result["alpha"] = sum(colors[i][3] for i in active)/n/255
    return result


def sequence(images):
    frames = [features(image) for image in images]
    valid = [f for f in frames if f]
    if not valid:
        return {}
    values = {key: statistics.median(f[key] for f in valid) for key in valid[0] if key in FIX}
    if len(valid) == len(frames) >= 2:
        values["travel"] = sum(math.hypot(a["x"]-b["x"], a["y"]-b["y"]) for a, b in zip(valid, valid[1:]))
        coverage = [f["coverage"] for f in valid]
        values["pulse"] = max(coverage)-min(coverage)
        if len(valid) >= 3 and values["pulse"] > .02:
            values["peak_phase"] = coverage.index(max(coverage))/(len(valid)-1)
    return {k: round(v, 4) for k, v in values.items()}


def reference(messages):
    message = next((m for m in reversed(messages) if m.get("role") == "user"), {})
    parts = message.get("content")
    if not isinstance(parts, list):
        return {}
    for part in parts:
        if part.get("type") != "image_url":
            continue
        url = part.get("image_url", {}).get("url", "")
        if not url.startswith("data:image/") or ";base64," not in url:
            continue
        image = decode(url.split(",", 1)[1])
        if image.width() == 1440 and image.height() == 600:
            # Only split the app's labelled sheet, never an arbitrary image of equal size.
            if all(max(abs(v-b) for v, b in zip(image.pixelColor(460, y).getRgb(), (21,25,32))) < 9
                   for y in (282, 584)):
                return sequence([image.copy(i%3*480, i//3*300, 480, 270) for i in range(6)])
        return sequence([image])
    return {}


def compare(ref, actual, proxy=False):
    keys = [k for k in FIX if k in ref and k in actual and
            not (proxy and k in ("soft", "alpha", "bright"))]
    if not keys:
        return {}
    delta = {k: round(actual[k]-ref[k], 4) for k in keys}
    primary = max(keys, key=lambda k: abs(delta[k]))
    return dict(delta=delta, priority=primary, check=FIX[primary],
                distance=round(statistics.mean(abs(d) for d in delta.values()), 4))


class Comparator:
    def __init__(self):
        self.ref = {}
        self.previous = {}

    def attach(self, messages):
        try:
            self.ref = reference(messages)
        except Exception:
            self.ref = {}

    def observe(self, name, result):
        if not self.ref or result.get("fx_freshness") in ("manual_unknown", "stale"):
            return
        image = decode(result["_viewport_image"])
        proxy = name == "preview_fx_motion"
        if proxy:
            data = result["data"]
            n, m = len(data["frames"]), len(data["rows"])
            w, h = image.width()//n, image.height()//m
            sequences = [[image.copy(i*w, j*h, w-2, h-2) for i in range(n)] for j in range(m)]
            keys = [(tuple(data["frames"]), row, tuple(data["projection"])) for row in data["rows"]]
        else:
            sequences = [[image]]
            fp = result.get("fingerprint") or {}
            fields = ("frame", "viewport", "camera_mode", "resolution", "view_signature", "target_path")
            keys = [json.dumps([fp.get(k) for k in fields+("camera_path",)], default=str)
                    if all(fp.get(k) not in (None, "", []) for k in fields) else None]
        reviews = []
        for key, images in zip(keys, sequences):
            review = compare(self.ref, sequence(images), proxy)
            if not review:
                reviews.append({"status": "inconclusive"})
                continue
            if key is not None:
                identity = key, tuple(review["delta"])
                old = self.previous.get(identity)
                if old is not None:
                    change = review["distance"]-old
                    review["trend"] = "farther" if change > .025 else "closer" if change < -.025 else "similar"
                self.previous[identity] = review["distance"]
            reviews.append(review)
        if (proxy and len(reviews) == 2 and all("distance" in r for r in reviews)
                and data["rows"][0].split()[-1] == data["rows"][1].split()[-1]):
            diff = reviews[1]["distance"]-reviews[0]["distance"]
            reviews[1]["vs_first_row"] = "farther" if diff > .025 else "closer" if diff < -.025 else "similar"
        result["fx_reference"] = reviews
        result["_image_prompt"] = (result.get("_image_prompt") or "") + (
            "\nReference differences by row (sample minus reference, normalized, approximate). "
            "Check framing and intent first. Image statistics cannot establish 3D depth, physical speed or artistic approval. "
            "Verify the main visible discrepancy, correct one cause and compare again. If farther, inspect the "
            "previous branch and restore its display if authorized. " + json.dumps(reviews))
        return reviews
