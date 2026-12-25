"""Model-specific controls and a local, once-per-turn effort decision."""
import re

_KIMI = {"k3.2-flash", "k3.1-pro", "k3.1-pro-highspeed", "k3", "k3-256k", "kimi-for-coding"}
_DEEPSEEK = {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro", "deepseek-v4.1-flash"}
# Only expose XHigh where the OF3D gateway has reported it as an accepted value.
_OF3D_XHIGH = {"gpt-6.1-sol"}


def levels(provider, model):
    if provider == "of3d" and model.startswith("gpt-"):
        return ("auto", "default", "low", "medium", "high") + (("xhigh",) if model in _OF3D_XHIGH else ())
    if provider == "kimi_coding" and model in _KIMI:
        off = () if model.startswith("k3.1-pro") else ("off",)
        return ("auto", "default", "low", "high", "max") + off
    if provider == "deepseek" and model in _DEEPSEEK:
        return ("auto", "default", "low", "high", "max", "off")
    return ()


def preference_key(provider, model):
    # QSettings uses / for groups and Windows registry names are case-insensitive.
    return "reasoning/" + provider + "/" + model.encode("utf-8").hex()


def level_for_request(provider, model, level):
    if level and level != "auto" and level in levels(provider, model):
        return level
    return None


_HARD = re.compile(
    r"诊断|排查|报错|调试|修复|纠偏|优化性能|参考图|参考视频|还原|多层|模拟|解算|碰撞|烟火|流体|破碎|复杂|"
    r"(?<![a-z])(?:debug|diagnos[a-z]*|fix|troubleshoot|simulate|simulation|reference|pyro|flip|rbd|vellum|vex|hom|wrangle)(?![a-z])", re.I)
_SIMPLE = re.compile(
    r"查看|列出|查询|显示|读[取一下]|选中|选定|改名|重命名|改成|改为|设为|调到|设置参数|"
    r"\b(?:list|show|inspect|select|rename|set|get|read)\b", re.I)
_EXTREME = re.compile(r"逐帧|多版本|对比.*纠偏|多层.*(?:还原|模拟|重建)|完整复刻|frame.by.frame|multi.layer", re.I)


def resolve(provider, model, choice, text, *, images=False, plan=False):
    """No extra network call. Keep generated tool output and scene data out of scoring."""
    available = levels(provider, model)
    if not available:
        return None
    if choice != "auto":
        return level_for_request(provider, model, choice)
    text = (text or "").strip()
    peak = "xhigh" if "xhigh" in available else "max" if "max" in available else "high"
    if len(text) >= 800 or _EXTREME.search(text) or (images and _HARD.search(text)):
        return peak
    if images or plan or _HARD.search(text) or len(text) >= 180:
        return "high" if "medium" in available else peak
    if len(text) <= 80 and _SIMPLE.search(text):
        return "low"
    return "medium" if "medium" in available else "high"


def has_user_image(history):
    for message in reversed(history):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.startswith((
                "[Auto-read: ", "[Network structure]\n", "[Selected nodes]\n", "[Plan Confirmed] ")):
            continue
        return isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") in ("image_url", "input_image", "image")
            for part in content)
    return False
