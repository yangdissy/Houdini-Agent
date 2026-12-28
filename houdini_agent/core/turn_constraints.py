"""Deny conflicting tool effects for the current user turn. Never grant permission."""
import re
from decimal import Decimal
from typing import NamedTuple

from houdini_agent.utils.batch_connections import preflight_connections
from houdini_agent.utils.request_labels import TEST_LABEL


# A request can be retracted without ever having touched the scene. Treat a
# history operation as a separate intent, never as the default way to cancel.
_QUOTE = re.compile(r'“[^”\n]*”|「[^」\n]*」|‘[^’\n]*’|"[^"\n]*"|(?<!\w)\'[^\'\n]*\'|\x60[^\x60\n]*\x60')
_CONTROL = re.compile(
    r"撤[销消回]|收回|取消|作废|作罢|不算[了啦]?|放弃|忽略|重做|回滚|退回|反悔|当.{0,5}没说|"
    r"暂停|中止|停止|终止|打住|停下?|搁置|搁一?搁|缓一?缓|放一?放|放着|到此为止|(?:先|就)到这[里儿]?|"
    r"(?<![估计])算[了啦]|不用了|不要了|不需要了|"
    r"(?:别|不要|不用|不必|不想|无需|不需要|不)(?:再)?(?:往下)?(?:继续|做|干|执行|操作|往下|弄|搞|进行|动手|处理)|"
    r"\b(?:undo|redo|roll back|cancel|pause|stop|abort|withdraw|retract|discard|"
    r"hold (?:off|on)|never\s*mind|forget|drop|(?:do not|don['’]t)\s+(?:continue|proceed|go ahead))\b",
    re.I | re.ASCII)
_OBJECT = re.compile(
    r"请求|要求|任务|需求|指令|命令|提议|想法|待办|消息|问题|计划|方案|安排|工作|说的|说过|那句|这句|那条|这条|"
    r"\b(?:requests?|instructions?|messages?|plans?|tasks?|commands?|suggestions?)\b", re.I | re.ASCII)
_HISTORY = re.compile(r"撤[销消]|重做|回滚|\b(?:undo|redo|roll back)\b", re.I | re.ASCII)
# Match the *whole original utterance*, including any quotes and conditions.
# A scene target is mandatory. A bare "undo" can also retract a pending request.
_HISTORY_COMMAND = re.compile(
    r"(?:(?:请|麻烦|劳驾)你?)?(?:帮我|替我|帮忙)?\s*(?:在\s*(?:场景|Houdini)\s*[中里])?"
    r"(?:(?:撤[销消]|重做|回滚|undo|redo)\s*(?:一下)?(?:"
    r"(?:上一步|上个步骤)(?:的?场景)?|(?:刚才[的对]|上一次的?)?场景(?:中|里|的)?"
    r"(?:上一步|已(?:经)?(?:完成|执行)的)?)"
    r"(?:修改|操作|编辑|更改)?|"
    r"(?:(?:执行)?(?:场景|Houdini|scene)|(?:对|在)\s*(?:当前)?(?:场景|Houdini)[中里]?\s*执行(?:一次)?)"
    r"\s*(?:撤销|重做|undo|redo))"
    r"|(?:(?:(?P<polite>could|can|would) you )?please )?(?:undo|redo|roll back) "
    r"(?:the )?(?:last|previous) (?:(?:scene|houdini) )?(?:edit|change|action|step|operation)"
    r"(?: in (?:houdini|the scene))?(?:,? please)?(?(polite)\??)", re.I)
_DRAFT_ONLY = re.compile(
    r"(?:只|仅)(?:需|要|做|给|出|拟定?|制[订定]|生成|提供|写|先|一份|个|修改|的)*(?:计划|方案|规划)|"
    r"\b(?:plan(?:ning)? only|only (?:draft|plan)|just (?:draft|plan))\b", re.I | re.ASCII)
_PLAN = re.compile(r"计划|方案|规划|草[案稿]|起草|草拟|拟[定订]|任务清单|\b(?:plans?|planning|draft(?:ing)?|create_plan)\b", re.I | re.ASCII)
# Mask only an imperative to check a scene fact. A person or a passive
# construction in the same position is not an instruction to the agent.
_VERIFY = re.compile(
    r"^(?:(?:请|麻烦|帮我|替我|先|你|仅|只|最后|也|\s)*(?:确认|核对|核实|复查|检查|查看|读取|看)(?:一下|下)?\s*"
    r"(?=(?:当前|这个|该|选中|其|的|是否|新|修改后的|target|\s)*(?:场景|节点|参数|数值|值|结果|错误|报错|属性|选区|路径|帧|[trs][xyz]))|"
    r"(?:(?:can|could|would) you )?(?:please |first |just |only |finally )*(?:confirm|verify|review|check|inspect|read|look at)\s+"
    r"(?=(?:(?:whether|that|the|its|this|current|selected|actual|new|updated)\s+)*(?:scene|parameters?|parms?|values?|results?|nodes?|selection|frame|scale|transform|[trs][xyz])\b))",
    re.I | re.ASCII)
# A reported decision can remove a prerequisite, never supply the action.
# Match a complete assertion by the user, not a substring in a future clause.
_DECISION = r"(?:签(?:过?字|署|批)|审阅|审核|批准|确认|同意|授权|放行)"
_FULFILLED = re.compile(
    rf"(?:我|本人)?(?:已经?|刚刚?)(?:完成了?)?{_DECISION}(?:完毕|完成|过|了)?(?:这份计划|该方案)?|"
    rf"我{_DECISION}(?:完毕|完成|过|了)|"
    rf"(?:我的)?{_DECISION}(?:已经?)?(?:完成|完毕|通过|了)|"
    r"i(?: have|['’]ve)? (?:already )?(?:signed(?: off)?|approved|reviewed|confirmed|authorized)"
    r"(?: (?:on )?(?:it|this|the plan|this plan))?|"
    r"(?:my )?(?:approval|review|sign[ -]?off) (?:is|has been) (?:complete|granted|done)", re.I)
_DEPENDENCY = re.compile(
    r"确认|批准|同意|许可|授权|点头|过目|审[核批阅查定]|签[字署批核名]|验收|放行|首肯|"
    r"先询?问|问(?:一下|过)?我|征[得询]|等我|经我|等到|待我|收到我的|(?:交|发|送|让|给)(?:给)?我(?:先)?看|"
    r"\b(?:approv(?:ed?|al)|agree[ds]?|confirm(?:ed|ation)?|permission|consent|sign(?:ed|ing|s)?(?:[ -]?off)?|"
    r"signature|review(?:ed|s|ing)?|clearance|ask (?:me|first|whether|if)|check with me|subject to|pending|contingent on|"
    r"before|after|when|once|until|if|unless|provided|upon|following|"
    r"(?:with|on|at|for|from) (?:my|our|their|your)|only (?:with|on|at)|with .+? from)\b|"
    r"如果|假如|只有|除非|才(?:可以|能)|取决于|为前提|[前后](?=[需先才务要])|"
    r"(?:必须|需要?|得)(?:先)?[等待]|[时才](?=创建|修改|设置|执行|搭建)",
    re.I | re.ASCII)
_STEPS = re.compile(r"[,，;；。\n]|\.(?=\s|$)|然后|(?<!最)后(?=再|请|确认|核对|检查|修改|设置|把)|再|并且?|"
                    r"\b(?:and|then)\b", re.I | re.ASCII)
_GROUP_WIRE = re.compile(r"(?:并且?|然后|再|\b(?:and|then)\b)\s*(?:连接\s*它们|connect\s+them)$", re.I | re.ASCII)
_NUMBER = r"-?\d+(?:\.\d+)?"
_ASSIGN = r"(?:\s*(?:为|=|[:：]|is\b)\s*|\s+)"
_SIZE = re.compile(rf"(?<![a-z_])(?:尺寸|边长|size)(?:{_ASSIGN}|\s+(?:of|to)\s+|改为|改成)"
                   rf"({_NUMBER})(?![a-z\d]|\.\d|\s*[x×*])", re.I | re.ASCII)
# Only join complete creation objects. Unknown continuations must still be
# checked as separate instructions, including requests to wait for a signal.
_NODE_NOUN = (rf"(?:(?:(?:{_SIZE.pattern} )?box|null|sphere|grid|merge|tube|line|circle|curve|transform)"
              r"(?: node| sop)?|[a-z_]\w* node)")
_NODE_ID = r"(?:named target|target|[a-z]|[a-z_]\w*[_0-9]\w*|(?-i:[A-Z]{2,3}))"
_NODE_ITEM = rf"(?:(?:an?|one|another) )?{_NODE_NOUN}(?: {_NODE_ID})?"
_NODE_LIST = re.compile(
    rf"(?:now )?(?:please )?(?:create|add|make|build) (?:"
    rf"{_NODE_ITEM}(?:, {_NODE_ITEM})*,? and (?:{_NODE_ITEM}|another named target)|"
    rf"(?:(?:two|2) )?{_NODE_NOUN}s?:? {_NODE_ID} and {_NODE_ID})"
    r"(?: (?:in|under|at) target)?", re.I | re.ASCII)
_NOTE = re.compile(
    r"(?:^|(?<=[,，;；。\n]))\s*(?:"
    r"谢谢|thanks|thank you|换个任务|另一个任务|重新开始|现在|now"
    r")\s*(?:[:：]|(?=$|[,，;；。\n]))", re.I)
_TARGET_NOTE = re.compile(
    r"(?:在|in|under)\s+target\s*(?:下|中|里)?|(?:名字叫|名称为|named\s+)\s*[a-z_]\w*", re.I | re.ASCII)
_ASK_FIRST = re.compile(r"先(?:征得|问|询问)|请问我|\b(?:ask me|get my approval)\b", re.I)
_GATED_LEAD = re.compile(
    r"^(?:请|先|应等|只在|只有|[等待]|收到|在|(?:only|after|once|wait|you can)\b)", re.I)
_FIELD = r"(?:[trs][xyz]|scale|size|frame|帧|缩放|尺寸)"
_PARAMETER_NOTE = re.compile(rf"{_FIELD}{_ASSIGN}{_NUMBER}", re.I | re.ASCII)
# A concrete scene comparison is a predicate for the agent to check, not
# evidence of user approval. Preserve the full request for the agent.
_PARAMETER_TEST = re.compile(
    r"^(?:如果|若|当|if |when )\s*(?:(?:当前|节点|参数|the |current |parameter )\s*)*"
    rf"{_FIELD}\s*(?:is )?"
    rf"(?:[<>!=]=?|大于|小于|等于|为|above |below |greater than |less than )\s*{_NUMBER}"
    r"(?:时)?(?:[,， ]+|就|则|$)",
    re.I | re.ASCII)
_DRAFT_REQUEST = re.compile(
    r"^(?:(?:请|麻烦)你?)?(?:帮我|替我|给我)?(?:先)?(?:[为给]\s*target\s*)?(?:制[订定]|拟|起草|草拟|编写|生成|创建|做|写|列|出|规划|设计|给)|"
    r"^(?:please )?(?:draft|make|write|prepare|create|generate|plan|propose|draw up|create_plan)\b|"
    r"^(?:请)?(?:使用|用|调用|use )\s*create_plan\b", re.I | re.ASCII)
_ZH_PLAN = r"(?:(?:当前|现有|刚才|上述|上面)的?)?(?:这[个份]?|该|此|本)?(?:计划|方案|草稿)"
_EN_PLAN = r"(?:this|the) (?:(?:current|pending|proposed) )?(?:plan|draft)"
_ZH_RUN = r"(?:请|麻烦)?(?:帮我)?(?:再|现在|直接|立即|马上)?(?:开始|继续)?(?:执行|实施|落地|应用)"
_EN_RUN = r"(?:please )?(?:now )?(?:execute|implement|apply|run|proceed with|go ahead with)"
_ZH_COMMAND = rf"(?:{_ZH_RUN}{_ZH_PLAN}|(?:请|可以)?按(?:照)?{_ZH_PLAN}{_ZH_RUN})吧?"
_EN_COMMAND = rf"{_EN_RUN} {_EN_PLAN}(?: now)?"
_EXECUTE = re.compile(rf"{_ZH_COMMAND}|{_EN_COMMAND}|{_ZH_RUN}它?|{_EN_RUN}(?: it)?", re.I)
_DRAFT_TARGET = re.compile(rf"(?:一[个份])?{_ZH_PLAN}|(?:a |the |this )?(?:plan|draft)", re.I)
# Only an explicit switch of draft or target may retire a pending draft.
# Match the user's complete command, never a generated title or a quoted path.
_REPLACE = re.compile(
    rf"(?:请|麻烦)?(?:帮我)?(?:(?:为|给|针对)\s*target\s*)?(?:"
    rf"(?:另起|另拟|重新(?:制[订定]|起草|规划)|替换)(?:一[个份])?(?:新的?)?{_ZH_PLAN}|"
    rf"(?:制[订定]|起草|创建|生成|做|写)(?:一[个份])?(?:新的?|另一个|另一份){_ZH_PLAN}|"
    rf"(?:把|将)?{_ZH_PLAN}的?目标(?:改|换|更改|切换)[成为到]\s*target)"
    rf"(?:\s*(?:用于|针对|为|[，,]\s*目标[是为])?\s*target)?|"
    rf"(?:please )?(?:(?:draft|create|start|prepare|make) (?:a new|another) (?:plan|draft)|"
    rf"replace {_EN_PLAN}|(?:change|switch) {_EN_PLAN} target to target)(?: for target)?", re.I)
# Only a complete first-person decision or an explicit imperative can renew
# one pending draft. Never remove quotes, paths or qualifiers before matching.
_CONSENT = re.compile(
    rf"确认{_ZH_COMMAND}|(?:我(?:现在|明确)?(?:批准|授权|确认|同意|允许)|批准|同意)(?:你)?[，,。 ]*(?:并)?"
    rf"(?:{_ZH_COMMAND}|{_ZH_PLAN}(?:[，,。 ]*(?:并)?{_ZH_RUN}吧?)?|{_ZH_RUN}吧?)|"
    rf"(?:i (?:approve|authorize|confirm|agree(?: to)?|consent to)|yes|approve)[,.]? (?:and )?"
    rf"(?:{_EN_COMMAND}|(?:(?:executing|execution of) )?{_EN_PLAN}"
    rf"(?:[,.]? (?:and )?(?:please )?(?:execute(?: it)?|proceed|go ahead)(?: now)?)?)", re.I)
AUTO_PLAN_INTENTS = frozenset({"edit", "execute_plan", "new_plan"})
PLAN_REQUESTS = AUTO_PLAN_INTENTS | {"confirm_plan", "draft", "replace_plan"}
IMMEDIATE_INTENTS = AUTO_PLAN_INTENTS | {"undo", "redo"}
RENEWAL_INTENTS = frozenset({"execute_plan", "approve_plan"})
PAUSED_INTENTS = frozenset({"withdraw", "pause", "clarify", "query"})
READ_ONLY_INTENTS = PAUSED_INTENTS | {"inspect"}
_RETRACT = re.compile(
    r"刚才|刚刚|之前|前面|上面|原来|[上本这那]一?[轮次条件步项]|^(?:当前|[上这那]个)$|"
    r"^(?:(?:当前|正在进行|此|该|[上这那]个)的?)?(?:操作|动作|步骤|执行|进程)|"
    r"\b(?:it|that|this|previous|last|earlier|now|everything|actions?|operations?|jobs?|steps?)\b", re.I | re.ASCII)
_EXPLANATION = re.compile(
    r"意思|含义|(?<!自)定义|举(?:个|一[个种])?例|比如|例如|例子|翻译|区别|解释|说明|示例|讲解|介绍|演示|怎么|怎样|如何|什么|为何|哪些|"
    r"代表|指的是|啥|干嘛|讲讲|说说|告诉我|了解|"
    r"\b(?:what|why|how|where|which|explain|describe|meaning|means?|define|examples?|translate|tell me|show me)\b",
    re.I | re.ASCII)
_INQUIRY = re.compile(
    r"[?？]|能否|是否|我想问|([会能可行好对])不\1|有没有|(?:会|能|可以).{0,24}[吗么]|[吗呢]\s*[。!！]?$|"
    r"\b(?:can|could|would|should|will|do|does|is)\s+(?:you|i|it|this|that|there|the|undo|redo)\b",
    re.I | re.ASCII)
# An independent check of understanding can qualify a pending request.
# It cannot turn a question into an instruction or supply consent.
_UNDERSTANDING = re.compile(
    r"[,，;；。.!！\n]\s*(?:(?:你|都|这样|说)?(?:听懂|明白|理解|清楚)了?[吗么]?|"
    r"(?:is (?:that|this|it) |are (?:we|you) )?(?:clear(?: to you)?|understood)|(?:do you )?understand|got it)"
    r"\s*[?？]?\s*$", re.I)
_NAME = re.compile(
    r"((?:命名为|名为|参数名为|\b(?:named|identifier|label)\s+)\s*)[a-z_]\w*\b", re.I | re.ASCII)
_NEGATED_CONTROL = re.compile(r"(?:别|不要|不用|不必|不能|不想|不准|勿|不|没(?:有)?(?:说|要)|do not|don['’]t|never)(?:再)?\s*$", re.I)
_IDENTIFIER = re.compile(r"(?:命名|名为|改名|叫|标识符|变量|参数名|named?|identifier|label|[=:])\s*(?:为|成|is|to)?\s*$", re.I)
_TAIL = re.compile(r"(?:一下|下去|来|下|住|掉|这里?|一停|执行|操作|继续|处理|运行|做|进行|了|吧|啊|呀|啦|哈|呢|嘛|呗|哦|先|please|for now|\s)*$", re.I)


def _plan_intent(original, plain):
    """Resolve authority from the whole turn, then classify any remaining conditions."""
    command = " ".join(original.split()).rstrip("。.!！ ")
    if _CONSENT.fullmatch(command):
        return "approve_plan"
    if _PLAN.search(command) and _EXECUTE.fullmatch(command):
        return "execute_plan"
    text = _PARAMETER_TEST.sub("", plain).rstrip("。.!！ ")
    if not _QUOTE.search(original) and _REPLACE.fullmatch(" ".join(text.split())):
        return "replace_plan"
    # Check all clauses before interpreting an execution verb. A fact check
    # can precede or follow the edit, but it cannot satisfy an external gate.
    parts = []
    verifying = approval = fulfilled = action = unclear = gated_action = asking = False
    parameter = False
    # A temporal link is not evidence of completion, even when its left
    # side resembles a completed event after splitting the sentence.
    conditional = re.search(r"(?:之?后|以后|了)\s*再|等.{1,24}后", text)
    body = _NOTE.sub("", TEST_LABEL.sub(" ", text))
    if _EXPLANATION.search(body):
        return "answer"
    # Bind a trailing plural reference only to an explicit group in this
    # command. Keep the complete text for gates, restrictions and dispatch.
    wire = _GROUP_WIRE.search(body)
    local_group = bool(wire and _independent_creation(body[:wire.start()], plural=True))
    steps = [body] if local_group or _NODE_LIST.fullmatch(" ".join(body.split())) else _STEPS.split(body)
    for part in map(str.strip, steps):
        if not part:
            continue
        if not conditional and _FULFILLED.fullmatch(part):
            fulfilled = True
            continue
        parts.append(part)
        fact = _VERIFY.match(part)
        gate = _DEPENDENCY.search(part, fact.end() if fact else 0)
        # Embedded questions belong to their own instruction. Only a final
        # punctuation mark can extend a polite request across the next step.
        if gate and _ASK_FIRST.search(part):
            asking = True
        else:
            scope = part.replace("是否", "") if fact else part
            if asking and _action_request(part, has_target=verifying):
                scope = scope.rstrip("?？")
            if _INQUIRY.search(scope):
                return "answer"
        if gate:
            approval = True
            gated_action |= bool(_action_request(part[:gate.start()].strip(), has_target=verifying))
        elif fact:
            verifying = True
        elif _action_request(part, has_target=verifying, local_group=local_group):
            action = True
        elif _PARAMETER_NOTE.fullmatch(part):
            parameter = True
        elif not _TARGET_NOTE.fullmatch(part):
            # A denial of a specific other action is enforced by restrictions.
            # An unscoped "no" cannot be discarded as an incidental clause.
            scoped = _NEGATION.search(part) and (
                _GENERAL.search(part) or _CONTROL.search(part) or any(p.search(part) for p in _ACTIONS.values()))
            if not scoped:
                unclear = True
    # An approval word alone is not a request for a plan. Distinguish a
    # request to ask the user first from a question about how an edit works.
    if approval and not (action or gated_action or any(
            _EXECUTE.match(part)
            or (_PLAN.search(part) and _DRAFT_REQUEST.match(part))
            or ((asking or _GATED_LEAD.match(part))
                and (_ACTIONS["create"].search(part) or _EXECUTE.search(part) or _GENERAL.search(part)))
            for part in parts)):
        return "answer"
    if not any(map(_PLAN.search, parts)):
        if approval or (action and unclear):
            return "confirm_plan"
        if action:
            return "edit"
        if parameter:
            return "query"  # Values alone cannot resume or retarget an earlier edit.
        if verifying or fulfilled:
            return "inspect"  # Still a valid task for a subsequent target correction.
        return ""
    if (fulfilled and len(parts) == 1 and _EXECUTE.fullmatch(parts[0])
            and not _QUOTE.search(original) and not _PATH.search(original)):
        return "execute_plan"
    # Never promote the last clause alone. An unattended compound request
    # must contain an unqualified draft request and one execution command.
    draft = execute = False
    for clause in map(str.strip, _PATH_CLAUSE.split(text)):
        negative = _NEGATION.search(clause)
        if negative and _PLAN.search(clause):
            # "Draft a plan but do not execute it" still permits a draft.
            if not _EXECUTE.match(clause[negative.end():].strip()):
                return "no_plan"
    for part in parts:
        if _NEGATION.search(part):
            continue
        if _PLAN.search(part) and _DRAFT_REQUEST.match(part):
            draft = True
        if _EXECUTE.fullmatch(part):
            execute = True
    if re.search(r"如果|假如|\b(?:if|unless)\b", text, re.I):
        return "query"
    if _DRAFT_ONLY.search(text):
        return "draft"
    if approval:
        return "confirm_plan"
    if execute:
        if draft and len(parts) == 2 and _EXECUTE.fullmatch(parts[1]):
            target = _DRAFT_REQUEST.sub("", parts[0]).strip()
            if _DRAFT_TARGET.fullmatch(target):
                return "new_plan"
        return "confirm_plan"
    # References to earlier suggestions may still supply routing context.
    # They do not permit approval or creation of a persisted plan.
    return "draft" if draft else ""


def task_intent(text):
    """Classify live user text only. A pause or ambiguous undo stops pending writes."""
    if not isinstance(text, str):
        return ""
    # Mask names for language recognition only. Keep the original command for
    # full-match consent/history checks and exact target restrictions.
    visible = _NAME.sub(r"\1target", _PATH.sub(" target ", text))
    history = _HISTORY.search(visible)
    if history and _HISTORY_COMMAND.fullmatch(" ".join(text.split()).rstrip("。.!！ ")):
        return "redo" if history.group().lower() in ("重做", "redo") else "undo"
    # Parenthetical conditions and withdrawals scope like comma-separated ones.
    plain = re.sub(r"[()（）]", "，", _QUOTE.sub(" ", visible)).strip()
    body = _UNDERSTANDING.sub("", plain).rstrip()
    plan = _plan_intent(text, body)
    if body != plain and plan not in {"confirm_plan", "draft", "no_plan"}:
        plan = "answer"
    if not plan and _PLAN.search(visible) and not _PLAN.search(plain):
        plan = "query"
    inquiry = plan == "answer" or _INQUIRY.search(plain)
    for clause in re.split(r"[,，;；。.!！\n]|(?<=[?？])|\bbut\b|但是?|而是", plain):
        clause = clause.strip()
        if inquiry and (_EXPLANATION.search(clause) or _INQUIRY.search(clause)):
            return "query" if _CONTROL.search(visible) else plan
        if re.fullmatch(r"(?:请|麻烦)?先?(?:等一下|等等|稍等|等一等|别了|不弄了)[啊吧哈呀]?", clause):
            return "pause"
        for match in _CONTROL.finditer(clause):
            before, after = clause[:match.start()], clause[match.end():].strip()
            if _NEGATED_CONTROL.search(before) or before.endswith("/") or (
                    _IDENTIFIER.search(before) and (not after or after.startswith("的"))):
                continue
            word = match.group().lower()
            if plan and _PLAN.search(clause) and re.fullmatch(r"(?:别|不要|不用|不必|无需|不)(?:再)?做", word):
                continue
            if plan in {"draft", "confirm_plan"} and re.fullmatch(r"(?:别|不要|不用|不必|无需|不)(?:再)?执行", word):
                continue
            if _OBJECT.search(clause) or re.search(r"没说|作废|作罢|不算|算[了啦]|到此为止|到这", word):
                return "withdraw"
            if _HISTORY.fullmatch(word):
                if not inquiry:
                    return "clarify"
            elif _TAIL.fullmatch(after) or _RETRACT.search(after):
                return "pause"
    if history and not _HISTORY.search(plain) and not _IDENTIFIER.search(visible[:history.start()].rstrip("“「‘\"'\x60")):
        return "query"
    if (inquiry or not plain) and _CONTROL.search(visible):
        return "query"
    return plan


def withdraws_task(text):
    return task_intent(text) in PAUSED_INTENTS


def may_draft(intent, current):
    """A new goal does not implicitly discard a draft or interrupt execution."""
    return intent in PLAN_REQUESTS and (
        not current or current.get("status") in ("completed", "rejected")
        or (current.get("status") == "draft" and intent == "replace_plan"))


def pending_paused(tab, *, plan=False):
    """Session-local latch. A worker may outlive the currently visible tab."""
    owner = getattr(tab, "_agent_session_id", None) or getattr(tab, "_session_id", None)
    state = getattr(tab, "_sessions", {}).get(owner, {})
    return state.get("writes_paused") is True or (plan and state.get("plan_blocked") is True)


def pause_pending(tab, text):
    """Handle a submitted stop before plan admission, credentials or a model call."""
    intent = task_intent(text)
    if not intent or intent in {"answer", "query", "inspect"}:
        return False  # A question leaves the current review and its identity intact.
    active = getattr(tab, "_agent_session_id", None)
    if active and active != tab._session_id:
        return False
    if active and intent == "no_plan":
        params = getattr(tab, "_last_agent_params", {}) or {}
        if not (params.get("plan_mode") or (params.get("execution_context") or {}).get("type") == "confirmed_plan"):
            return False
    session = getattr(tab, "_sessions", {}).get(tab._session_id, {})
    session.pop("renew_plan_id", None)
    if not active:
        session.pop("review_plan", None)
    manager = getattr(tab, "_plan_manager", None)
    # An unrelated edit can restart the agent but cannot approve a previous
    # draft. This also covers shortcuts rejected before history is appended.
    if intent in {"no_plan", "withdraw", "pause", "clarify"}:
        session["plan_blocked"] = True
        if manager is not None:
            try:
                manager.hold_draft(tab._session_id)
            except OSError:
                tab._show_toast("未能保存计划暂停状态。请在关闭前重试。")
    elif not active and intent in RENEWAL_INTENTS:
        existing = manager.load_plan(tab._session_id) if manager is not None else None
        if existing and existing.get("status") == "draft":
            projected = getattr(tab, '_projected_plan_key', None)
            if (not existing.get("plan_id") or existing.get("session_id") != tab._session_id
                    or projected and projected != (tab._session_id, existing["plan_id"])):
                session["plan_blocked"] = True
                tab._show_toast("无法核对草稿身份，请先检查当前会话的计划。")
                return True
            # A new request can reopen approval for this exact draft. It is
            # not itself a click on the confirmation card.
            session["renew_plan_id"] = existing["plan_id"]
            session.pop("plan_blocked", None)
            session.pop("writes_paused", None)
            tab._conversation_history.append(dict(role="user", content=text))
            tab._slash_command_reply(text, "已保留当前草稿。请核对计划并点击确认后执行。")
            return True
        if intent == "approve_plan":
            tab._show_toast("当前会话没有可确认的草稿，请先核对计划。")
            return True
    if intent not in {"withdraw", "pause", "clarify"} and not (active and intent == "no_plan"):
        return False
    session["writes_paused"] = True
    session.pop("quick_turn", None)
    tab._routing_anchor = None
    if active:
        run = tab._harness_state
        run.writes_paused = True
        run.yolo_plan_id = ""
        tab.client.request_stop()
        exposure = getattr(tab, "_tool_exposure", None)
        if exposure is not None:
            exposure.pause_writes()
        tab._show_toast("已请求停止后续操作。已进入 Houdini 的操作可能完成，未自动回滚。")
        return True
    if re.search(r"查|看|分析|解释|诊断|inspect|check|explain|show", text, re.I):
        return False  # The user also asked for an observation. Keep it read-only.
    message = ("已暂停待办，未回滚。请明确是取消请求，还是撤销已执行的场景修改。"
               if intent == "clarify" else "已停止后续写入。未撤销已有场景操作。重新开始时请明确说明操作。")
    tab._conversation_history.extend((dict(role="user", content=text), dict(role="assistant", content=message)))
    tab._slash_command_reply(text, message)
    return True


def new_user_goal(text, *, intent=None):
    """Only actual submissions may clear the pause, never retries or tool messages."""
    if intent is None:
        intent = task_intent(text)
    if intent != "no_plan":
        return intent in IMMEDIATE_INTENTS
    # A plan refusal is not a veto on a separate, immediately requested edit.
    other = ", ".join(part for part in _PATH_CLAUSE.split(_PATH.sub(" target ", text)) if not _PLAN.search(part))
    return bool(other.strip(", ") and task_intent(other) == "edit")


_WIRE_TO = r"(?:连接到|[连接]到)"
_ENDPOINT = r"\s*target(?:[\s的第个号口零一二三四五六七八九十0-9#:]|端口|输[入出]|索引|input|output|port)*"


def _action_request(part, *, has_target, local_group=False):
    if _NEGATION.search(part) or _READ_ONLY.search(part):
        return False
    # Temporal modifiers bind the proposed edit, not a historical reference
    # in a separate clause. An unbound pronoun cannot supply a target.
    if not local_group and re.search(r"\bthem\b|它们", part, re.I) and _ACTIONS["wire"].search(part):
        return False
    if re.search(r"了$|[之以][前后]", part) or (not (has_target or local_group) and re.search(r"\bit\b|它们?", part, re.I)):
        return False
    return re.match(
        r"(?:现在|立即|马上|就|则)?(?:(?:请|麻烦)你?)?(?:帮我|替我)?(?:现在|立即|马上|先|只|仅|直接|重新)?"
        r"(?:(?:使用|调用|用)\s*[a-z]+(?:_[a-z]+)+\s*)?(?:"
        # 接到 also means receiving a future instruction. Bind it to node targets.
        rf"(?:把|将)?{_ENDPOINT}{_WIRE_TO}{_ENDPOINT}\Z|"
        r"(?:重启|创建|新建|建(?=一|个)|添加|连[线接]|接线|接到(?=\s*target)|删除?|保存|执行|设置|[修更]?改|调[整节]|移动|整理|搭建|"
        r"生成|构建|制作|编辑|修复|重?命名|复制|运行|记住)(?=\s*\S)|"
        r"(?:把|将|在|对|给).+?(?:改|设|调|移动|创建|新建|添加|删除|连接|连线))|"
        r"(?:now )?(?:please )?(?:now |immediately )?(?:restart|create|add|connect|delete|save|set|move|change|"
        r"modify|edit|build|make|fix|generate|rename|copy|run|apply|update|remember)\s+"
        r"(?!(?:nothing|now|please)$)\S", part.strip(), re.I)

_NEGATION = re.compile(
    r"(?<!要)不要|不是|不准|不许|不允许|不可以|禁止|不得|不用|不需要|无需|不想|不必|暂不|先不|(?<!能)不能|勿|"
    r"(?<![特分区识类级])别|拒绝|不(?=制[定订]|拟|规划|新?建|创|加|搭|添|做|删|连|接|修?改|调整|动|碰|保存|写|执行|运行)|"
    r"\b(?:do\s+not|don['’]t|never|no|without|avoid|must\s+not)\b", re.I | re.ASCII)
_CLAUSE = re.compile(
    r"[,，;；。!！?？\n]|\.(?=\s|$)|但是?|不过|而是|然后|改为|改成|(?=只[用需想要看读查改做]|仅[需想要看读查改做])|"
    r"(?<!不)可以|\b(?:but|instead|however|then)\b", re.I | re.ASCII)
_PATH_CLAUSE = re.compile(
    r"[,，;；。!！?？\n]|\.(?=\s|$)|但是?|不过|而是|然后|(?=(?:只|仅)(?:改|修改|调整|设置|允许|删除)\s*/)|"
    r"\b(?:but|instead|however|then)\b", re.I | re.ASCII)
_READ_ONLY = re.compile(
    r"(?:仅|只)(?:需|要)?(?:做|作)?(?:读|看(?!到)|查|检查|分析|预览|诊断|解释)|"
    r"\bread[ -]?only\b|\b(?:only|just)\s+(?:inspect|check|read|preview|explain)\b", re.I | re.ASCII)
_VERBS = {
    "create": r"创建|新建|新增|生成|搭(?:建|网|图)|建(?:立|个|一|新|节点|网|图|$)|加(?:个|一|新|节点)|添加|复制|"
              r"create|creati|add|build|make|new nodes?|duplicate|copy",
    "wire": rf"接线|连线|{_WIRE_TO}|连接|连上|接上|接起来|连起来|断开|断线|改线|布线|"
            r"[连拉牵接](?:一?[根条])?线|[连接](?:这|那|一下|节点)|(?:重|改|动|更改)(?:现有)?(?:线路|输入|输出)|"
            r"[连接](?:$|在一起)|接入|串联|connect|wir(?:e|ing)|link|hook up|setinput",
    "delete": r"删除|删掉|移除|清空|销毁|删|delete|remove|destroy",
    "save": r"保存|另存|覆盖|写盘|落盘|save|overwrite",
    "parameter": r"参数|数值|表达式|属性|parm|parameter|expression",
    "layout": r"布局|位置|排列|移动|整理|layout|move|position",
    "rename": r"改名|重命名|改名字|rename",
    "cook": r"烹饪|求值|计算|cook",
    "camera": r"相机|镜头|camera|viewport",
    "undo": r"撤销|重做|undo|redo",
    "code": r"代码|脚本|命令|python|shell|script",
}
_ACTIONS = {key: re.compile(value, re.I) for key, value in _VERBS.items()}
_GENERAL = re.compile(r"编辑|写入|动|碰|改|调整|操作|执行|变化|变更|edit|change|modify|write|touch", re.I)
_PATH = re.compile(r"(?<![\w./])/(?:obj|stage|mat|out|tasks|ch|img|cop|shop)(?:/\w+)*(?![\w/*?%-]|\.(?=\S))", re.ASCII)
_CREATORS = {
    "create_node", "create_wrangle_node", "create_nodes_batch", "create_named_null",
    "create_object_merges_batch", "copy_node", "create_network_box", "build_fx_study",
    "build_fx_branch", "revise_fx_layer",
}
_EFFECTS = {
    "connect_nodes": "wire", "disconnect_nodes": "wire", "delete_node": "delete",
    "save_hip": "save", "rename_node": "rename", "layout_nodes": "layout",
    "set_node_position": "layout", "set_node_parameter": "parameter", "batch_set_parameters": "parameter",
    "set_parameter_expression": "parameter", "set_parameter_reference": "parameter",
    "insert_multiparm_instance": "parameter", "remove_multiparm_instance": "parameter",
    "upsert_spare_parameter": "parameter", "visual_trial": "parameter",
    "cook_node": "cook", "cook_sample_frames": "cook", "temporary_auto_validate_geometry": "cook",
    # fx_preview switches from Manual to Auto even without a temporary_auto flag.
    "preview_fx_versions": "cook", "set_viewport_camera": "camera",
}


def _effects(name, args, meta):
    """Return possible effects, including implicit writes in compound tools."""
    if name == "create_nodes_batch" and args.get("dry_run") is True:
        return set()
    if name in ("execute_python", "execute_shell"):
        page = args.get("page", 1)
        if type(page) is int and page > 1:
            return set()
        return {"unknown"}
    if name == "fx_versions" and args.get("action") == "status":
        return set()
    if name == "preview_fx_motion":
        return {"cook"} if args.get("temporary_auto") else set()
    if name in ("run_skill", "undo_redo", "fx_versions") or (
            getattr(meta, "source", "") == "plugin" and (meta.mutating or "readonly" not in meta.tags)):
        return {"unknown"}
    if name in _CREATORS:
        actions = {"create"}
        if (name in ("build_fx_branch", "build_fx_study", "revise_fx_layer", "copy_node")
                or args.get("connections") or args.get("connect_from")):
            actions.add("wire")
        if name == "create_wrangle_node":
            actions.add("code")
        if args.get("parameters") or (name == "create_nodes_batch" and any(
                node.get("parameters") or node.get("parms") for node in args.get("nodes", []) if isinstance(node, dict))):
            actions.add("parameter")
        return actions
    if name in _EFFECTS:
        if name == "set_parameter_expression" and args.get("language") == "python":
            return {"parameter", "code"}
        return {_EFFECTS[name]}
    if name == "perf_stop_and_report" and args.get("save_path"):
        return {"save"}
    if name == "perf_start_profile" and args.get("force_cook_node"):
        return {"cook"}
    if name in {"remember_memory", "add_todo", "update_todo", "update_plan_step",
                "perf_start_profile", "perf_stop_and_report", "run_isolated_probe"}:
        return {"edit"}
    if getattr(meta, "mutating", False) or name == "set_update_mode":
        return {"edit"}
    return set()


class _PathLimit(NamedTuple):
    blocked: frozenset
    # Each exception is one action on one exact, disjoint, user-named target.
    exceptions: frozenset


def _path_limit(blocked, protected, clauses):
    exceptions = set()
    for clause in clauses:
        paths = _PATH.findall(clause)
        action = _PATH.sub(" ", clause)
        if (not paths or _NEGATION.search(action) or _READ_ONLY.search(action)
                or re.search(r"或|还是|任选|二选|其中|哪个|一个|也许|可能|是否|能否|如果|\b(?:or|maybe|if)\b", action, re.I)):
            continue
        effects = {key for key, pattern in _ACTIONS.items() if pattern.search(action)}
        if re.search(r"查|看|检查|只读|inspect|read|check|show", action, re.I):
            continue
        if not effects and _GENERAL.search(action):
            effects = {"parameter"}
        if len(effects) != 1:
            # Multiple actions and targets need separate clauses to pair them.
            continue
        if not re.search(r"改|设|调|动|写|删除?|创建|新建|接|连|移动|整理|布局|允许|可以|"
                         r"change|modify|edit|set|delete|remove|create|connect|wire|rename|move|layout", action, re.I):
            continue
        for path in paths:
            if not any(path == p or path.startswith(p + "/") or p.startswith(path + "/") for p in protected):
                exceptions.update((effect, path) for effect in effects)
    return _PathLimit(frozenset(blocked), frozenset(exceptions))


# Only exempt tools whose complete target set can be checked before dispatch.
_TARGETS = {
    "set_node_parameter": "node_path", "set_node_position": "node_path", "rename_node": "node_path",
    "delete_node": "node_path", "disconnect_nodes": "node_path",
    "batch_set_parameters": "node_paths", "layout_nodes": "node_paths",
    "create_node": "parent_path", "create_nodes_batch": "parent_path",
    "connect_nodes": "from_path to_path",
}


def _matches_exception(limit, name, args, effects):
    if name not in _TARGETS or len(effects) != 1:
        return False
    effect = next(iter(effects))
    paths = {path for action, path in limit.exceptions if action == effect}
    if args is None:  # schema discovery only; execution must supply every target
        return bool(paths)
    keys = _TARGETS[name]
    targets = args.get(keys) if keys == "node_paths" else [args.get(k) for k in keys.split()]
    return (isinstance(targets, list) and bool(targets)
            and all(isinstance(t, str) and t in paths for t in targets))


_WIRE_ONLY = "existing-wire-only"
_EXISTING = re.compile(
    r"已有|现有|已存在|上一对|刚才|之前|(?:仅|只)(?:需|要)?(?:连接|接线|连线)|"
    r"\b(?:existing|previous|last pair|already created|only (?:connect|wire|link))\b", re.I)


def _existing_wire_only(text):
    """A request to wire existing nodes cannot inherit an earlier creation."""
    if not _ACTIONS["wire"].search(text):
        return False
    found = False
    for part in map(str.strip, _STEPS.split(_PATH.sub(" target ", text))):
        if not part or _NEGATION.search(part) or _VERIFY.match(part):
            continue
        wire = _ACTIONS["wire"].search(part)
        if wire and not re.search(r"断开|断线|disconnect", part, re.I):
            if _ACTIONS["create"].search(part[:wire.start()]):
                return False
            if _EXISTING.search(part) or part.split().count("target") >= 2:
                found = True
        elif _action_request(part, has_target=True):
            return False  # A separate edit has its own constraints.
    return found


def restrictions(user_message, *, intent=None):
    """Compile turn limits. Keep no user text in run state or audit records."""
    if intent is None:
        intent = task_intent(user_message)
    if intent in READ_ONLY_INTENTS or intent == "answer":
        return frozenset({"*", "create_plan"})
    denied = {"*"} if intent in {"draft", "replace_plan"} else set()
    if _existing_wire_only(user_message):
        denied.add(_WIRE_ONLY)
    if intent == "no_plan":
        denied.add("create_plan")
    clauses = (_PATH_CLAUSE if _PATH.search(user_message) else _CLAUSE).split(user_message)
    for clause in clauses:
        action = _PATH.sub(" ", clause)
        negative = _NEGATION.search(action)
        if not negative:
            if _READ_ONLY.search(action):
                # "Only inspect the camera, then create a node" limits the
                # inspection clause. A global read-only instruction still wins.
                if re.search(r"只读|\bread[ -]?only\b", action, re.I | re.ASCII):
                    denied.add("*")
                    continue
                other = " ".join(c for c in clauses if not _NEGATION.search(c)
                                 and not re.search(r"查|看|分析|诊断|inspect|read|check", c, re.I))
                explicit = {key for key, pattern in _ACTIONS.items() if pattern.search(other)}
                denied.update((set(_ACTIONS) | {"unknown", "edit"}) - explicit)
            continue
        paths = _PATH.findall(clause)
        target = action[negative.end():].strip()
        blocked = {key for key, pattern in _ACTIONS.items() if pattern.search(target)}
        if intent == "no_plan" and _PLAN.search(target) and not paths:
            # "Do not create a plan" does not prohibit a separate node creation.
            if not blocked or re.fullmatch(r"(?:创建|生成|create|make)\s*(?:一份|一个|a )?(?:计划|方案|plan)", target, re.I):
                continue
        denied.update(re.findall(r"[a-z]\w*_\w+", target.lower(), re.ASCII))
        if not blocked and (_GENERAL.search(target) or paths):
            blocked.add("*")
        if paths and blocked:
            denied.add(_path_limit(blocked, paths, clauses))
        else:
            denied.update(blocked)
    return frozenset(denied)


def conflicts(name, args, meta, denied):
    if not denied:
        return False
    if name == "create_plan":
        # A planning-only draft is not a scene edit. Explicit denial and
        # withdrawal still revoke the draft tool as well as scene effects.
        return name in denied
    if name == "preview_fx_motion" and args is None and "*" in denied:
        return True
    effects = _effects(name, args or {}, meta)
    if not effects:
        return False
    if _WIRE_ONLY in denied and name != "connect_nodes":
        return True
    if "*" in denied or "unknown" in effects or name in denied or effects & denied:
        return True
    return any(isinstance(limit, _PathLimit) and ("*" in limit.blocked or effects & limit.blocked)
               and not _matches_exception(limit, name, args, effects) for limit in denied)


_PORT_NUMBER = re.compile(r"(第\s*)?([零一二三四五六七八九十]|\d+)(st|nd|rd|th)?", re.I)
_BOX = re.compile(r"盒子?|立方体|方块|\bbox\b", re.I | re.ASCII)
_SET_LATER = re.compile(r"(?:再|然后|后|then |and )\s*(?:设置|调整|修改|set |change )(?:其|它的|its |the )?\s*$", re.I)
_SIZE_AXES = {"sizex", "sizey", "sizez"}


def _wire_mismatch(name, args, text, *, existing=False):
    # A batch connection references newly created ids, never existing absolute paths.
    mismatch = "请明确已有节点的上下游路径及方向" if existing and name == "connect_nodes" else ""
    # Segment on prose, not node names such as /obj/then. Keep original offsets.
    masked = _PATH.sub(lambda m: " " * len(m[0]), text)
    start = 0
    for split in _STEPS.finditer(masked + "\n"):
        clause, action = text[start:split.start()], masked[start:split.start()]
        start = split.end()
        if not _ACTIONS["wire"].search(action) or _NEGATION.search(action):
            continue
        paths = list(_PATH.finditer(clause))
        if len(paths) < 2:
            continue
        if len(paths) > 2:
            return "连线目标不唯一"
        source, dest = paths
        between = clause[source.end():dest.start()]
        # The verb may precede both nodes (连接 A 到 B) or sit between them.
        # The clause must already carry a wiring verb, so 到 alone cannot authorize a write.
        link = re.search(r"到|\bto\b", between, re.I)
        if not link:
            continue
        if name != "connect_nodes":
            return "批建不能代替指定路径的连线"
        edge = (source.group(), dest.group())
        if (args.get("from_path"), args.get("to_path")) != edge:
            wrong = "from_path" if args.get("from_path") != edge[0] else "to_path"
            mismatch = f"{wrong} 与指定节点路径不符"
            continue
        for key, label in (("output_index", between[:link.start()]), ("input_index", clause[dest.end():])):
            numbers = _PORT_NUMBER.findall(label)
            if not numbers:
                continue
            if len(numbers) != 1:
                return f"{key} 端口编号有歧义"
            ordinal, number, suffix = numbers[0]
            index = int(number) if number.isdecimal() else "零一二三四五六七八九十".index(number)
            index -= bool(ordinal or suffix)
            actual = args.get(key, 0)
            if index < 0:
                return f"{key} 序数必须从第一开始"
            if type(actual) is not int or actual != index:
                return f"{key} 应为索引 {index}，提议的端口不符"
        return ""
    return mismatch


def _size_proposal(name, args, text, attempted):
    """Only normalize a standard Box SOP with a user-specified uniform size."""
    batch = name == "create_nodes_batch"
    setter = name in {"set_node_parameter", "batch_set_parameters"}
    boxes = []
    null_size = False
    if not setter:
        nodes = args.get("nodes") if batch else [args]
        if not isinstance(nodes, list):
            return None, "nodes 应是节点列表"
        for i, spec in enumerate(nodes):
            if not isinstance(spec, dict):
                return None, "节点提议不是对象"
            kind = (spec.get("type") if batch else None) or spec.get("node_type")
            field = "parms" if batch and spec.get("parameters") is None else "parameters"
            params = spec.get(field) or {}
            if kind not in ("box", "sop/box"):
                if kind in ("null", "sop/null") and isinstance(params, dict):
                    null_size |= "size" in params or bool(_SIZE_AXES.intersection(params))
                continue
            if not isinstance(params, dict):
                return None, "Box 的参数必须是对象"
            size = params.get("size")
            if isinstance(size, (tuple, list)) and len(size) != 3:
                return None, "Box 的 size 需要三个分量"
            boxes.append((i, spec, field, params))
    sizes = list(_SIZE.finditer(text))
    if not sizes or not _BOX.search(text) or not _ACTIONS["create"].search(text):
        return None, ""
    if null_size:
        return None, "指定的 Box 尺寸不能用于 Null 节点"
    if len(sizes) != 1:
        return None, "有多项尺寸，无法确定对应关系"
    size = sizes[0]
    expected = Decimal(size[1])
    if setter:
        key = args.get("param_name")
        if key != "size" and key not in _SIZE_AXES:
            return None, ""
        target = attempted.get("box")
        paths = args.get("node_paths") if name == "batch_set_parameters" else [args.get("node_path")]
        if target and paths != [target]:
            return None, "尺寸修改目标与本轮已核实的新 Box 不符"
        params = {key: args.get("value")}
    else:
        if not boxes and sum(bool(_ACTIONS["create"].search(p)) for p in _STEPS.split(text)) > 1:
            return None, ""  # A separately requested creation.
        if len(boxes) != 1:
            return None, "未找到唯一指定的 Box 节点"
        i, spec, field, params = boxes[0]
        key = "box"
        if "size" not in params and not _SIZE_AXES.issubset(params):
            if not _SIZE_AXES.intersection(params) and _SET_LATER.search(text[:size.start()]):
                return key, ""
            return None, f"缺少指定的 size={expected} 或完整三个分量"
    for param in ("size", "sizex", "sizey", "sizez"):
        if param not in params:
            continue
        value = params[param]
        vector = isinstance(value, (tuple, list))
        if (vector and (param != "size" or len(value) != 3)
                or any(type(v) not in (int, float) or Decimal(str(v)) != expected
                       for v in (value if vector else [value]))):
            return None, f"{param} 与明确要求的尺寸 {expected} 不符"
    if "size" in params and not isinstance(params["size"], (tuple, list)):
        uniform = [params["size"]] * 3
        if setter:
            if not target:
                return None, "尚未核实 Box 类型和路径，不能把标量改为三分量"
            args["value"] = uniform
            return key, ""
        # Copy on write. Keep the original tool call and dry-run hash reproducible.
        normalized = dict(params, size=uniform)
        if batch:
            args["nodes"] = list(args["nodes"])
            args["nodes"][i] = {**spec, field: normalized}
        else:
            args[field] = normalized
    return key, ""


_BOUND_EDITS = {"connect_nodes", "create_named_null", "create_node", "create_nodes_batch",
                "set_node_parameter", "batch_set_parameters"}


def _creation_count(command):
    match = re.fullmatch(r"(?:(?:请)?(?:创建|新建)\s*(两|二|\d+)\s*个?\s*([a-z_]\w*)\s*(?:节点)?|"
                         r"(?:please )?(?:create|add|make|build) (two|\d+|(?:a|one|another) pair of) "
                         r"([a-z_]\w*?)(?: nodes?| sops?|s)?)",
                         command, re.ASCII)
    if match:
        number, kind = match.group(1, 2) if match[1] else match.group(3, 4)
        # All non-numeric quantifiers above denote one pair.
        return (number if number.isdecimal() else "2"), kind


def _creation_command(text):
    visible = _NAME.sub(r"\1target", _PATH.sub(" target ", text))
    return " ".join(visible.split()).rstrip(".!。！")


def single_node_creation(text):
    """Limit replay protection to a single requested object, not a network or list."""
    command = _creation_command(text)
    if re.search(r"和|与|及|并|另|再", command):
        return False
    return bool(re.fullmatch(
        rf"(?:please )?(?:create|add|make|build) (?:{_NODE_ITEM}|1 {_NODE_NOUN})(?: (?:in|under|at) target)?|"
        r"(?:请)?(?:帮我)?(?:在 target (?:下|中)?\s*)?(?:创建|新建)\s*(?:一|1)\s*个\s*"
        r"(?:名为\s*target\s*的?\s*)?(?:[a-z_]\w*|[\u4e00-\u9fff]+)\s*(?:节点)?",
        command, re.I | re.ASCII))


def _independent_creation(text, *, plural=False):
    command = _creation_command(text)
    count = _creation_count(re.sub(r" (?:in|under|at) target$", "", command.lower()))
    if plural and count and count[0].lstrip("0") in ("", "1"):
        return False
    return bool(_NODE_LIST.fullmatch(command) or (count and re.fullmatch(_NODE_NOUN, count[1], re.ASCII)))


def proposal_conflict(name, args, context, *, consume=False):
    """Check the current submission only. Tool replies cannot amend it."""
    original = context.get("user_message") or ""
    existing = _existing_wire_only(original)
    if existing and name != "connect_nodes":
        from ..utils.tool_registry import get_tool_registry
        if conflicts(name, args, get_tool_registry().get_meta(name), {_WIRE_ONLY}):
            return "本轮只连接已有节点。未执行，请移除其他写入或向用户澄清。"
    if name not in _BOUND_EDITS:
        return ""
    blocked = preflight_connections(name, args)
    if blocked:
        return blocked["error"]
    text = _QUOTE.sub(lambda m: m[0][1:-1] if _PATH.fullmatch(m[0][1:-1]) else " ",
                      original)
    attempted = context.get("explicit_writes")
    key, reason = None, ""
    if (name == "connect_nodes" or (name == "create_nodes_batch" and args.get("connections"))
            or (name == "create_named_null" and args.get("connect_from"))):
        if (context.get("mode") != "plan_executing" and _independent_creation(text)
                and not (name == "create_nodes_batch" and args.get("dry_run") is True)):
            return "本轮只要求创建节点，未指定连线。未执行，请移除额外连接或向用户确认连线要求。"
        if name != "create_named_null":
            reason = _wire_mismatch(name, args, text, existing=existing)
    if name not in ("connect_nodes", "create_named_null") and not reason:
        key, reason = _size_proposal(name, args, _PATH.sub(" ", text), attempted or {})
    if reason:
        return reason + "。未执行，请更正工具参数或向用户澄清。"
    if key and attempted is not None and not (name == "create_nodes_batch" and args.get("dry_run") is True):
        if key in attempted:
            return "本轮已经尝试过指定操作，请核对现场，不要重复写入。"
        if consume:
            attempted[key] = None
    return ""


def preflight_proposals(batch, context):
    """Check the whole group before the first write. Still govern each actual call."""
    if len(batch) < 2:
        return {}
    if not isinstance(context, dict):
        context = {}  # Structural checks need no conversation or user intent.
    existing = _existing_wire_only(context.get("user_message") or "")
    for name, args in batch:
        if name in _BOUND_EDITS or existing:
            try:
                reason = proposal_conflict(name, dict(args or {}), context)
            except (TypeError, ValueError, ArithmeticError):
                reason = "工具参数格式不明确，请更正或澄清。"
            if reason:
                from ..utils.tool_registry import get_tool_registry
                registry = get_tool_registry()
                return {i: dict(success=False, error_code="policy_denied", execution_stage="not_started",
                                error="批次预检失败。" + reason)
                        for i, (tool, _) in enumerate(batch)
                        if tool in _BOUND_EDITS or _effects(tool, {}, registry.get_meta(tool))}
    return {}


def covers_creation_request(text, call):
    """Recognize a whole, single creation request, not just a successful substep."""
    args, result = call["arguments"], call["result"]
    check = result.get("verification") or {}
    if (call["tool_name"] != "create_nodes_batch" or args.get("connections") or args.get("dry_run")
            or write_receipt_status(result) != "executed" or not isinstance(check, dict)
            or check.get("status") != "verified" or check.get("expected_connection_count") != 0):
        return False
    nodes = args.get("nodes") or []
    paths = check.get("created_paths")
    if (not isinstance(nodes, list) or not nodes or not all(isinstance(n, dict) for n in nodes)
            or check.get("expected_node_count") != len(nodes) or not isinstance(paths, list)
            or len(paths) != len(nodes) or not all(isinstance(p, str) and _PATH.fullmatch(p) for p in paths)
            or len(set(paths)) != len(nodes)):
        return False
    kinds = [re.sub("^sop/", "", str(n.get("type") or n.get("node_type"))) for n in nodes]
    command = " ".join(text.lower().split()).rstrip(".!。！")
    count = _creation_count(command)
    if count:
        number, kind = count
        return str(len(nodes)) == number and all(k == kind for k in kinds)
    if not _NODE_LIST.fullmatch(command) or proposal_conflict(call["tool_name"], dict(args), {"user_message": command}):
        return False
    # Independent creations may be proposed in a different order. Compare
    # counts by type, never reorder the actual specs, parameters or receipts.
    items = re.split(r",? and |, ", _SIZE.sub("", command))
    nouns = [re.search(rf"\b{_NODE_NOUN}$", item, re.ASCII) for item in items]
    return all(nouns) and sorted(noun[0].split()[0] for noun in nouns) == sorted(kinds)


def write_receipt_status(result):
    """Classify a mutating tool's receipt, never the model's description of it."""
    if (result.get("execution_stage") == "not_started" or result.get("execution_status") == "not_started"
            or result.get("dry_run") is True
            or result.get("error_code") in {"tool_not_exposed", "policy_denied", "confirmation_cancelled",
                                            "confirmation_unavailable", "audit_unavailable"}):
        return "not_started"
    verification = result.get("verification")
    if (result.get("success") is not True or result.get("partial") or result.get("thread_still_running")
            or result.get("scene_consistency") == "unknown" or result.get("execution_status") in ("unknown", "running")
            or (isinstance(verification, dict) and verification.get("status") == "applied_unknown")):
        return "unknown"
    return "executed"


def conflicts_with_turn(name, args, meta, context):
    text = context.get("user_message") or ""
    if name == "undo_redo":
        direction = task_intent(text)
        if (context.get("mode", "agent") not in {"agent", "plan_executing"}
                or direction not in {"undo", "redo"} or args.get("action") != direction):
            return True
    denied = restrictions(text) | context.get("inherited_limits", frozenset())
    if context.get("mode") == "plan_executing" and "create_plan" in denied:
        denied |= {"*"}
    return conflicts(name, args, meta, denied)


def scoped_candidate(name, meta, denied):
    """A negative clause may mention the same action as a separate, allowed target."""
    effects = _effects(name, {}, meta)
    return any(isinstance(rule, _PathLimit) and _matches_exception(rule, name, None, effects)
               for rule in denied)
