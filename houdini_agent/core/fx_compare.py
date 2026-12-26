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
    "turnover": "check moving detail and changing negative space",
    "drift": "compare lateral motion relative to the silhouette",
    "acceleration": "compare changes of apparent velocity over normalized time",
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
    result["_mask"] = active
    return result


def sequence(images):
    frames = [features(image) for image in images]
    valid = [f for f in frames if f]
    if not valid:
        return {}
    values = {key: statistics.median(f[key] for f in valid) for key in valid[0] if key in FIX}
    if len(valid) == len(frames) >= 2:
        # Normalized time, not world velocity. Include local change when the centroid barely moves.
        if all("_mask" in f for f in valid):
            values["turnover"] = statistics.mean(
                len(a["_mask"] ^ b["_mask"]) / max(1, len(a["_mask"] | b["_mask"]))
                for a, b in zip(valid, valid[1:]))
        velocities = [(b["x"]-a["x"], b["y"]-a["y"]) for a,b in zip(valid,valid[1:])]
        values["drift"] = sum(abs(dy) for dx,dy in velocities)
        if len(velocities) > 1:
            values["acceleration"] = sum(math.hypot(x-p,y-q) for (x,y),(p,q)
                                        in zip(velocities[1:],velocities))
        values["travel"] = sum(math.hypot(a["x"]-b["x"], a["y"]-b["y"]) for a, b in zip(valid, valid[1:]))
        coverage = [f["coverage"] for f in valid]
        values["pulse"] = max(coverage)-min(coverage)
        if len(valid) >= 3 and values["pulse"] > .02:
            values["peak_phase"] = coverage.index(max(coverage))/(len(valid)-1)
    return {k: round(v, 4) for k, v in values.items()}


def latest_parts(messages):
    message = next((m for m in reversed(messages) if m.get("role") == "user"
                    and not (isinstance(m.get("content"), str) and m["content"].startswith(
                        ("[Auto-read: ", "[Network structure]", "[Selected nodes]", "[Plan Confirmed] ")))), {})
    return message.get("content")


def reference(messages):
    parts = latest_parts(messages)
    if not isinstance(parts, list):
        return {}
    for part in parts:
        if part.get("type") != "image_url":
            continue
        url = part.get("image_url", {}).get("url", "")
        if not url.startswith("data:image/") or ";base64," not in url:
            continue
        image = decode(url.split(",", 1)[1])
        from ..utils.fx_reference import WIDTH, HEIGHT, COUNT, COLUMNS, STRIDE
        scale = image.width() / (WIDTH*COLUMNS)
        if scale >= .4 and abs(image.height()-STRIDE*3*scale) <= 2 and all(
                max(abs(v-b) for v, b in zip(image.pixelColor(
                    round((i % COLUMNS*WIDTH + WIDTH-13)*scale), round((i//COLUMNS*STRIDE + HEIGHT+12)*scale)).getRgb(),
                    (50, 154, 180))) < 36 for i in range(COUNT)):
            return sequence([image.copy(round(i%COLUMNS*WIDTH*scale), round(i//COLUMNS*STRIDE*scale),
                                        round(WIDTH*scale), round(HEIGHT*scale))
                             for i in range(COUNT)])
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
        self.best = {}

    def attach(self, messages):
        try:
            self.previous.clear()
            self.best.clear()
            self.ref = reference(messages)
        except Exception:
            self.ref = {}

    def observe(self, name, result):
        if not self.ref or result.get("fx_freshness") in ("manual_unknown", "stale"):
            return
        image = decode(result["_viewport_image"])
        proxy = name == "preview_fx_motion"
        trial = name == "visual_trial"
        if trial:
            info = result["trial"]
            n, m = len(info["frames"]), 1+len(info["values"])
            if not result.get("restore_succeeded") or image.width() != n*644 or image.height() != m*364:
                return
            sequences = [[image.copy(i*644, j*364, 640, 360) for i in range(n)] for j in range(m)]
            keys = [None]*m
        elif proxy:
            data = result["data"]
            n, m = len(data["frames"]), len(data["rows"])
            cols = data.get("sheet_columns", n)
            lines = math.ceil(n/cols)
            w, h = image.width()//cols, image.height()//(m*lines)
            sequences = [[image.copy(i%cols*w, (j*lines+i//cols)*h, w-2, h-2) for i in range(n)] for j in range(m)]
            keys = [(tuple(data["frames"]), row, tuple(data["projection"]), data.get("playblast", False))
                    for row in data["rows"]]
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
        if trial:
            self.rank(result, reviews, ["baseline"] + [str(v) for v in info["values"]], None)
        elif proxy and len(reviews) == 2:
            paths, views = zip(*(row.rsplit(" ",1) for row in data["rows"]))
            if views[0] == views[1] and paths[0] != paths[1] and not data.get("incomplete"):
                key = (tuple(data["frames"]), views[0], tuple(data["projection"]), data.get("playblast",False))
                self.rank(result, reviews, paths, key)
        result["fx_reference"] = reviews
        if "fx_ab" in result:
            result["_image_prompt"] = (result.get("_image_prompt") or "") + (
                "\nA/B measurement only. Preserve the best branch separately. Do not infer approval. "
                + json.dumps(result["fx_ab"]))
        result["_image_prompt"] = (result.get("_image_prompt") or "") + (
            "\nReference differences by row (sample minus reference, normalized, approximate). "
            "Check framing and intent first. Image statistics cannot establish 3D depth, physical speed or artistic approval. "
            "Verify the main visible discrepancy, correct one cause and compare again. If farther, inspect the "
            "previous branch and restore its display if authorized. " + json.dumps(reviews))
        return reviews

    def rank(self, result, reviews, paths, key):
        """Rank only matching evidence. An absent dynamic cue must never win by omission."""
        if len(reviews) < 2 or any("distance" not in r for r in reviews):
            return
        fields = set(reviews[0]["delta"])
        if not fields or any(set(r["delta"]) != fields for r in reviews):
            return
        motion = {"travel", "pulse", "turnover", "acceleration", "drift"}
        if motion.intersection(self.ref) - fields:
            return
        # Give motion and shape equal weight, regardless of the number of image descriptors.
        def score(r):
            groups = [fields & motion, fields - motion]
            return round(statistics.mean(statistics.mean(abs(r["delta"][k]) for k in group)
                                         for group in groups if group), 5)
        scores = [score(r) for r in reviews]
        for i, r in enumerate(reviews[1:], 1):
            diff = scores[i]-scores[0]
            r["vs_first_row"] = "farther" if diff > .025 else "closer" if diff < -.025 else "similar"
            r["improved"] = sorted(k for k in fields if abs(r["delta"][k])+.025 < abs(reviews[0]["delta"][k]))
            r["regressed"] = sorted(k for k in fields if abs(r["delta"][k]) > abs(reviews[0]["delta"][k])+.025)
        winner = min(range(len(scores)), key=scores.__getitem__)
        if scores[winner] >= scores[0]-.025:
            winner = 0
        best = (paths[winner], scores[winner])
        if key is not None:
            identity = key, tuple(sorted(fields))
            previous = self.best.get(identity)
            if previous and previous[0] not in paths and previous[1] <= best[1]+.025:
                best = previous
            self.best[identity] = best
        result["fx_ab"] = dict(baseline=paths[0], candidate=paths[winner], best_observed=best[0],
                               best_distance=best[1], scores=scores, approved=False,
                               scope="Historical measurement only. Recheck the live branch before reuse.")
