"""Artist notes -> review hypotheses. Never convert an image-space goal to a parm value."""
import re

_ELEMENTS = {
    "flame": r"火焰|火苗|火舌|flames?|fire",
    "smoke": r"烟尘|烟雾|浓烟|烟|尘土|扬尘|灰尘|smoke|dust",
    "debris": r"碎片|碎屑|碎块|破碎|debris|shards?|fracture|rbd",
    "sparks": r"火星|火花|sparks?|embers?",
    "foam": r"泡沫|白水|foam|whitewater",
    "spray": r"水花|飞沫|水雾|spray|splash",
    "water": r"水体|水流|液体|流体|water|liquid|flip",
    "particles": r"粒子|particles?",
    "cloth": r"布料|布匹|cloth",
}
# Match complete tokens in node names so e.g. 'fire' does not match 'fireworks'.
def elements(text, node=False):
    if node:
        text = re.sub(r"([a-z])([A-Z])", r"\1_\2", text)
    return [k for k, pattern in _ELEMENTS.items()
            if re.search(r"(?<![a-z])(?:" + pattern + r")(?![a-z])", text, re.I)]


# Concept, language, parameters worth investigating, visible evidence to compare.
_GOALS = (
    ("impact", r"冲击力|爆发力|更猛|更炸|没劲|punchier|more impact|more explosive",
     r"initialvelocity|velscale|velocityscale|speed|expansion|expansionrate|divergence|burstduration",
     "对比起爆到峰值的帧数和前沿速度，分开发射与膨胀"),
    ("weight", r"厚重|沉一点|沉重|重量感|轻飘|太飘|更沉|heavier|weightier|too floaty",
     r"density|densityscale|buoyancy|buoyancylift|buoyancyscale|dissipation|drag|timescale",
     "分别检查遮挡厚度、上升速度与尾部留存"),
    ("density", r"浓度|密度|更浓|浓一点|加厚|更厚(?!重)|烟厚|太薄|厚一点|淡一|太淡|稀薄|thicker|denser|thinner|opacity|density",
     r"density|densityscale|opacity|opacityscale|smokedensity|dissipation",
     "同机位比较透光和遮挡，区分着色与模拟密度"),
    ("extent", r"范围|覆盖|半径|扩散|太散|收拢|收紧|缩小|放大|规模感|大一[点些]|小一[点些]|spread|radius|extent|wider|narrower|smaller|larger",
     r"scale|pscale|radius|rad[xyz]|size[xyz]?|uniformscale|expansion|expansionrate|spread|velscale",
     "检查峰值外轮廓与中心位置，区分源大小、扩张和后处理"),
    ("detail", r"那么碎|太零碎|别太碎|太碎|细碎|碎一点|高频|扰动|细节|噪波|噪点|choppy|fragmented|noisy|fine detail|breakup",
     r"disturbance|disturbancescale|roughness|octaves|elementsize|swirlsize|amplitude|noisescale|frequency",
     "检查小尺度破碎和闪烁，同时对照大轮廓"),
    ("roll", r"翻卷|卷动|涡旋|涡流|湍流|翻滚|curl|billow|swirl|turbulence",
     r"turbulence|turbulencescale|swirlsize|vorticity|confinement|curl|swirlscale",
     "对照相邻帧的卷动方向、尺度与连续性"),
    ("layers", r"层次|层次感|层次分明|太平了|layering|more depth|more contrast",
     r"densityscale|density|contrast|remap|opacity|shadowdensity|roughness",
     "分开检查前中后景的明暗和遮挡关系"),
    ("timing", r"节奏|时机|提前|延后|更快|更慢|慢一|快一|拖沓|速度|timing|faster|slower|earlier|later",
     r"timescale|speed|startframe|offset|timeoffset|velscale|lifespan|life",
     "比较开始、峰值和结束帧，确认与动作同步"),
    ("decay", r"消散|散掉|停留|持久|残留|拖尾|dissipat|linger|fade|lifetime",
     r"dissipation|evaporation|lifespan|life|decay|cooling|dragrate",
     "比较峰值后的衰减与拖尾长度"),
    ("direction", r"往左|往右|向左|向右|左偏|右偏|左移|右移|偏移|挡住|遮挡|drift|move(?:\s+\w+){0,3}\s+(?:left|right)",
     r"drift|offsetx|offsety|tx|ty|windx|windy",
     "核对镜头左右与局部轴方向，检查目标元素的可见性"),
    ("shape", r"大形|大轮廓|轮廓|剪影|silhouette|overall shape",
     r"radius|scale|size[xyz]?|swirlsize|elementsize",
     "同帧叠看整体剪影"),
)
_PRESERVE = re.compile(
    r"还可以|不用改|保持|保留|维持|不变|不动|不改|不影响|照旧|锁定|(?:不要|别|不能|勿|不许|不要再)(?:去)?(?:影响|改|变|动|碰|调整|改变)|"
    r"\b(?:keep|preserve|unchanged|without (?:changing|affecting|touching)|(?:do not|don't) (?:change|touch|affect))\b", re.I)
_SPLIT = re.compile(
    r"[，,。；;！!\n]|\.(?!\d)|但是|但|同时|不过|\b(?:but|while)\b|"
    r"(?:并且|并|以及|and\s+)?(?=保持|保留|维持|(?:不要|别|不能)(?:影响|碰)|\b(?:keep|preserve|without)\b)", re.I)
_WINDOW = re.compile(r"\b(?:first|second) half\b|前半段|后半段|起爆时?|峰值后?|尾段|后段|前段|前\s*\d+\s*帧|(?:第|[fF]|frames?\s*)?\d+\s*(?:[-–~至到]\s*[fF]?\d+\s*帧?|帧)|\b[Ff]\d+\b", re.I)
_CUE = re.compile(r"初版|做三版|三个不同|三种版本|多个版本|三个版本|不同版本|多版本|版本对比|导演反馈|导演意见|主创反馈|右边的烟|往左偏|往右偏|参考图|参考视频|参考片|照着图|还原效果|火星|火花|扬尘|爆炸|烟尘|烟雾|火焰|碎片|飞沫|水花|白水|特效|烟.{0,8}(厚|浓|散|淡)|\b(smoke|pyro|flip|debris|foam|sparks?|explosion|flames?)\b", re.I)


_ART_CUE = re.compile(
    r"冲击力|厚重|轻飘|重量感|爆发力|翻卷|大形|大轮廓|层次感|更有层次|那么碎|太碎|规模感|高频扰动|涡旋|湍流|拖尾|"
    r"消散|更浓|更厚|更沉|太飘|silhouette|punchier|heavier|billow|too floaty|breakup", re.I)


def is_artist_request(text):
    from .fx_direction import direction
    from .request_labels import TEST_LABEL
    return bool(_CUE.search(TEST_LABEL.sub(" ", text)) or _ART_CUE.search(text) or direction(text))


_DIRECTION = {
    "reduce": r"缩小|变小|收拢|收紧|减[小少弱]|降低|弱一|淡一|小一|慢一|更慢|不要那么|别那么|太碎|太散|less|reduce|smaller|narrower|slower",
    "increase": r"放大|增[加大强]|提高|更(?:快|浓|厚|沉|有|强|猛|炸|大)|大一|快一|厚一|太薄|太淡|太飘|轻飘|more|increase|thicker|heavier|denser|punchier|wider|faster",
}


def parse_feedback(text):
    changes, preserve = [], []
    for part in _SPLIT.split(text):
        part = part.strip()
        if not part:
            continue
        note = {"text": part, "elements": elements(part),
                "goals": [key for key, regex, _, _ in _GOALS if re.search(regex, part, re.I)]}
        positions = re.findall(r"右边|左边|右侧|左侧|地面|前景|背景|往左|往右|向左|向右|left|right|ground", part, re.I)
        if positions:
            note["spatial_cues"] = positions
        if _PRESERVE.search(part):
            preserve.append(note)
        else:
            directions = [key for key, pattern in _DIRECTION.items() if re.search(pattern, part, re.I)]
            if len(directions) == 1 and len(note["goals"]) == 1:
                note["visual_direction"] = directions[0]
            amounts = re.findall(r"(?:缩小|减小|减少|降低|放大|增加|提高|增大|到|[+-])?\s*\d+(?:\.\d+)?\s*[%％]", part)
            if amounts:
                note["visual_amounts"] = [a.strip() for a in amounts]
            changes.append(note)
    goals = {g for n in changes for g in n["goals"]}
    return {"changes": changes, "preserve": preserve, "time_cues": [v.strip() for v in _WINDOW.findall(text)],
            "compare": {key: check for key, _, _, check in _GOALS if key in goals}}


def matching_goals(goals, name, label):
    tokens = [re.sub("[^a-z0-9]", "", t.lower()) for t in (name, label)]
    return [key for key, _, pattern, _ in _GOALS if key in goals and
            any(re.fullmatch(pattern, token) for token in tokens)]
