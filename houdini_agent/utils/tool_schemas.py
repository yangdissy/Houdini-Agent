"""Houdini tool definitions shared by runtime registration and offline manifests."""


def _function(name, description, parameters):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


def _tool(name, description, properties, required=()):
    return _function(name, description, {
        "type": "object",
        "properties": properties,
        "required": list(required),
    })


def _string(description):
    return {"type": "string", "description": description}


def _integer(description):
    return {"type": "integer", "description": description}


def _boolean(description):
    return {"type": "boolean", "description": description}


def _fx_controls():
    # The base and each version accept identical controls but own their schemas.
    return {
        "type": "object",
        "description": "可选。start 默认当前帧，duration 4–600 帧，radius 0.1–30，impact 0.2–2，lift 和 roll 0–2，density 0.05–4，detail 0–1，drift -2–2，decay 0.2–3，seed 整数 0–9999。",
        "properties": {
            name: {"type": "number"}
            for name in (
                "start", "duration", "radius", "impact", "lift", "density",
                "roll", "detail", "drift", "decay", "flame_life", "seed",
            )
        },
    }


def core_tool_schemas():
    """Build a fresh catalog, preserving property order and per-tool constraints."""
    return [
        _function(
            "run_isolated_probe",
            description="Run one synthetic hython test in a temporary scene (may use a license). "
                        "vex_points computes i@probe = @ptnum * scale on a box. hda_roundtrip creates and reloads "
                        "a temporary subnet asset. sop_search adjusts gain in [0, gain_max] on a 21x21 XZ grid "
                        "to match target peak absolute Y over all frames (1% tolerance, up to 8 trials). "
                        "Requires expression, gain_max, target and frames. hom_chain builds steps in a clean scene, "
                        "cooks the output, and returns reusable HOM source. With target_points it may adjust "
                        "grid rows once and remeasure. No arbitrary code, existing assets or current HIP. "
                        "Never use as evidence of success in the live scene.",
            parameters={"type": "object", "properties": {
                "fixture": {"type": "string", "enum": ["vex_points", "hda_roundtrip", "sop_search", "hom_chain"]},
                "steps": {
                    "type": "array", "minItems": 1, "maxItems": 8,
                    "description": "Start with grid (integer rows and cols 2..256) or box, then xform or null. "
                                   "Use unique SOP names. xform allows scale 0.01..10 and tx/ty/tz -100..100.",
                    "items": {"type": "object", "required": ["kind", "name"], "additionalProperties": False,
                              "properties": {"kind": {"type": "string", "enum": ["box", "grid", "xform", "null"]},
                                             "name": {"type": "string", "maxLength": 32},
                                             "parms": {"type": "object", "additionalProperties": False,
                                                       "properties": {
                                                           "rows": {"type": "integer", "minimum": 2, "maximum": 256},
                                                           "cols": {"type": "integer", "minimum": 2, "maximum": 256},
                                                           "scale": {"type": "number", "minimum": 0.01, "maximum": 10},
                                                           "tx": {"type": "number", "minimum": -100, "maximum": 100},
                                                           "ty": {"type": "number", "minimum": -100, "maximum": 100},
                                                           "tz": {"type": "number", "minimum": -100, "maximum": 100},
                                                       }}}},
                },
                "target_points": {"type": "integer", "minimum": 1, "maximum": 65536},
                "expression": {"type": "string", "maxLength": 120,
                               "description": "Y formula with gain, x, z, frame, + - * sin cos abs and numbers up to 100. Example gain*sin(x+frame*0.1)"},
                "gain_max": {"type": "number", "minimum": 0.001, "maximum": 100},
                "target": {"type": "number", "minimum": 0.001, "maximum": 100},
                "frames": {"type": "array", "minItems": 1, "maxItems": 3, "uniqueItems": True,
                           "items": {"type": "integer", "minimum": 1, "maximum": 10000}},
                "scale": {"type": "integer", "minimum": 1, "maximum": 100,
                          "description": "Only for vex_points. Default 2."}},
                "required": ["fixture"], "additionalProperties": False},
        ),
        _tool(
            "create_wrangle_node",
            description="【新建节点时优先使用】创建新的 Wrangle 节点并设置 VEX 代码。这是解决几何处理问题的首选方式。⚠️ 仅用于创建全新节点——若目标节点已存在（如选中的 pointwrangle1），必须改用 set_node_parameter 修改其 snippet 参数，而非创建新节点。",
            properties={
                "vex_code": _string("VEX 代码内容。常用语法：@P（位置）, @N（法线）, @Cd（颜色）, @pscale（点大小）, addpoint(), addprim(), addvertex() 等"),
                "wrangle_type": {
                    "type": "string",
                    "enum": ["attribwrangle", "pointwrangle", "primitivewrangle", "volumewrangle", "vertexwrangle", "popwrangle", "gaswrangle", "channelwrangle"],
                    "description": "Wrangle 类型（可选）。留空时工具会根据 parent_path 所在网络自动选择：SOP→attribwrangle，DOP→popwrangle，CHOP→channelwrangle，LOP→attribwrangle。仅在需要覆盖默认时才显式指定（如 SOP 里的 pointwrangle/volumewrangle，DOP 里的 gaswrangle）。"
                },
                "node_name": _string("节点名称（可选）"),
                "run_over": {
                    "type": "string",
                    "enum": ["Points", "Vertices", "Primitives", "Detail", "Numbers"],
                    "description": "运行模式（与 Houdini class 一致）：Points=2（点，默认）, Vertices=3, Primitives=1, Detail=0（全局）, Numbers=4（指定迭代次数）"
                },
                "parent_path": _string("父网络路径（可选，留空使用当前网络）")
            },
            required=["vex_code"],
        ),
        _tool(
            "get_network_structure",
            description="获取节点网络结构。如果网络中存在 NetworkBox 分组，默认返回 box 级别概览（名称+注释+节点数），大幅节省上下文；传入 box_name 可钻入查看该 box 内的详细节点。无 NetworkBox 时返回全部节点。",
            properties={
                "network_path": _string("网络路径如 '/obj/geo1'，留空使用当前网络"),
                "box_name": _string("指定 NetworkBox 名称以查看其内部详细节点和连接。留空则显示概览（box 摘要 + 未分组节点）。"),
                "page": _integer("页码（从1开始），结果较多时翻页查看后续内容")
            },
        ),
        _tool(
            "get_parameter_schema",
            description="结构化获取节点参数 schema：参数名、标签、类型、tuple 尺寸、当前值、默认值、min/max、菜单 token/label，以及节点 editability 和每个参数的 writable 状态。inside_locked_hda 为 true 时先使用 nearest_editable_ancestor 确认公开编辑入口，不要用 execute_python 探测内部节点。设置参数前优先用此工具精确确认可用参数和值域；支持 pattern 过滤和 offset/limit 分页。",
            properties={
                "node_path": _string("节点完整路径，如 '/obj/geo1/box1'"),
                "pattern": _string("可选 glob 过滤，匹配参数名或标签，如 '*scale*'、't'"),
                "offset": _integer("分页偏移，默认 0"),
                "limit": _integer("返回数量，默认 80，最大 200"),
                "include_hidden": _boolean("是否包含隐藏参数，默认 false")
            },
            required=["node_path"],
        ),
        _tool(
            "find_parameter_references",
            description="精确查询直接引用某个标量参数的参数路径。使用 Houdini 的引用关系，不扫描或猜测表达式文本。",
            properties={
                "node_path": _string("目标参数所属节点路径，如 /obj/geo1/box1"),
                "param_name": _string("目标标量参数名，如 sizex；tuple 参数请使用分量名")
            },
            required=["node_path", "param_name"],
        ),
        _tool(
            "list_multiparm_instances",
            description="列出 Multiparm 的实例数量、实例索引及每个实例的实际参数路径。不读取实例值，不修改场景。",
            properties={
                "node_path": _string("Multiparm 所属节点路径"),
                "param_name": _string("Multiparm 计数参数名")
            },
            required=["node_path", "param_name"],
        ),
        _tool(
            "upsert_spare_parameter",
            description="在已有 Houdini 节点上创建或显式替换常用 Spare Parameter。支持 float、int、toggle、string、menu、vector2/3/4、color；写入 ParmTemplateGroup 后会读回参数路径验证。复杂布局、Ramp 和 Multiparm 模板请使用 execute_python。是否确认由当前确认模式和 Harness 策略决定。",
            properties={
                "node_path": _string("目标节点的完整 Houdini 路径"),
                "name": _string("内部参数名，只允许字母、数字和下划线且不能以数字开头"),
                "label": _string("界面显示标签"),
                "parameter_type": {"type": "string", "enum": ["float", "int", "toggle", "string", "menu", "vector2", "vector3", "vector4", "color"], "description": "参数类型"},
                "default": {"description": "默认值；数值/布尔/字符串按类型传入，vector 和 color 使用数字数组"},
                "minimum": {"type": "number", "description": "可选最小值"},
                "maximum": {"type": "number", "description": "可选最大值"},
                "size": {"type": "integer", "enum": [3, 4], "description": "color 分量数量，默认 3"},
                "menu_items": {"type": "array", "items": {"type": "string"}, "description": "menu token 列表"},
                "menu_labels": {"type": "array", "items": {"type": "string"}, "description": "menu 显示标签；省略时使用 token"},
                "replace": _boolean("同名参数存在时是否替换，默认 false")
            },
            required=["node_path", "name", "label", "parameter_type"],
        ),
        _tool(
            "insert_multiparm_instance",
            description="在 Multiparm 的指定零基索引插入一个实例。写入场景并支持 Houdini Undo；是否确认由当前确认模式和 Harness 策略决定。",
            properties={
                "node_path": _string("Multiparm 所属节点路径"),
                "param_name": _string("Multiparm 计数参数名"),
                "index": {"type": "integer", "minimum": 0, "description": "插入位置，零基；可等于当前实例数量以追加"}
            },
            required=["node_path", "param_name", "index"],
        ),
        _tool(
            "remove_multiparm_instance",
            description="删除 Multiparm 指定零基索引处的一个实例。写入场景并支持 Houdini Undo；是否确认由当前确认模式和 Harness 策略决定。",
            properties={
                "node_path": _string("Multiparm 所属节点路径"),
                "param_name": _string("Multiparm 计数参数名"),
                "index": {"type": "integer", "minimum": 0, "description": "要删除的实例索引，零基"}
            },
            required=["node_path", "param_name", "index"],
        ),
        _tool(
            "create_object_merges_batch",
            description="在目标 SOP 网络中为多个来源节点分别创建 Object Merge，并使用相对 objpath1。最多 25 个；所有路径验证通过后才执行。",
            properties={
                "parent_path": _string("创建 Object Merge 的目标 SOP 网络路径"),
                "source_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 25,
                    "description": "要引用的来源节点路径列表"
                }
            },
            required=["parent_path", "source_paths"],
        ),
        _tool(
            "inspect_node",
            description="结构化读取单个节点的当前状态：类型、标签、备注、flags、位置、输入/输出连接、错误/警告、非默认参数摘要，以及 editability（含 inside_locked_hda、writable、nearest_editable_ancestor）。用于快速理解节点及其锁定 HDA 编辑边界，不需要拉取完整参数列表时优先使用。",
            properties={
                "node_path": _string("节点完整路径，如 '/obj/geo1/box1'"),
                "include_params": _boolean("是否包含非默认参数摘要，默认 true"),
                "max_params": _integer("最多返回多少个非默认参数，默认 40，最大 200"),
                "include_errors": _boolean("是否包含 errors/warnings，默认 true"),
                "include_connections": _boolean("是否包含输入输出连接，默认 true"),
                "compact": _boolean("紧凑模式，仅返回基础状态和计数，默认 false")
            },
            required=["node_path"],
        ),
        _tool(
            "check_errors",
            description="结构化检查目标节点或网络的 cook 错误。返回 freshness、error_count、root_cause_count、去重后的 root_causes，以及每条错误的 classification。VEX/DOP/VOP 错误会尽量提供 reported_node、owner_node、repair_parameter、line 和 columns；优先修改 owner_node 的公开 repair_parameter，不要用 execute_python 遍历锁定内部节点。",
            properties={
                "node_path": _string("要检查的节点或网络完整路径")
            },
            required=["node_path"],
        ),
        _tool(
            "set_node_parameter",
            description="设置节点参数值。同一节点有多个已确认且互不依赖的参数值时，用一轮仅含 set_node_parameter 的工具调用按顺序逐项提交，每个参数一次；不要逐项等待模型回复。组内首错即停，下一轮检查各项结果并验证；若参数可用性或值依赖前项结果，分轮执行。修改已有节点（包括向已选中的 wrangle 节点写入 VEX 代码）必须使用此工具：先用 get_parameter_schema 或 get_node_parameters 确认参数名和值域，再用本工具设置。菜单参数可传 token 或 label；参数名错误时会返回 did-you-mean 建议。不可写时会 fail-fast 返回稳定 error_code：node_inside_locked_hda、parameter_locked 或 parameter_disabled；使用 data.nearest_editable_ancestor 寻找公开编辑入口。不要为了写入代码而额外创建新节点。",
            properties={
                "node_path": _string("节点路径"),
                "param_name": _string("参数名（必须是 get_node_parameters 返回的有效参数名）"),
                "visual_choice": {"type": "object", "description": "仅在看过 visual_trial 对比图并获准写入时传入，value 必须是已试值。回退时使用相同 trial_id、复核依据和原值。",
                                  "required": ["trial_id", "observation"], "additionalProperties": False,
                                  "properties": {"trial_id": {"type": "string"}, "observation": {"type": "string", "maxLength": 400}}},
                "value": {
                    "type": ["string", "number", "boolean", "array"],
                    "items": {"type": ["string", "number", "boolean"]},
                    "description": "参数值（单值或数组，如向量 [1, 0, 0]）"
                }
            },
            required=["node_path", "param_name", "value"],
        ),
        _tool(
            "set_parameter_expression",
            description="给参数设置【表达式/通道引用】而非静态值。用于程序化连参场景：如让一个参数跟随另一个节点参数变化 ch(\"../box1/sizex\")、随帧变化 $F、fit01(...) 等。⚠️ 与 set_node_parameter 的区别：set_node_parameter 写死静态值，本工具建立可实时求值的表达式链接。仅对标量参数有效；tuple 参数需按分量名（如 tx/ty/tz）分别调用。",
            properties={
                "node_path": _string("节点完整路径，如 '/obj/geo1/copy1'"),
                "param_name": _string("标量参数名。tuple 参数请用分量名（如 tx 而非 t）"),
                "expression": _string("表达式字符串，如 'ch(\"../box1/sizex\")'、'$F'、'fit01(@P.x, 0, 1)'"),
                "language": {
                    "type": "string",
                    "enum": ["hscript", "python"],
                    "description": "表达式语言，默认 hscript。ch()/$F 等用 hscript；写 Python 表达式时用 python"
                }
            },
            required=["node_path", "param_name", "expression"],
        ),
        _tool(
            "set_parameter_reference",
            description="将目标标量参数设置为对来源标量参数的相对 HScript 通道引用。写入场景并支持撤销；tuple 参数需使用具体分量名。",
            properties={
                "target_node_path": _string("待写入参数所属节点路径"),
                "target_param_name": _string("待写入的标量参数名"),
                "source_node_path": _string("被引用参数所属节点路径"),
                "source_param_name": _string("被引用的标量参数名")
            },
            required=["target_node_path", "target_param_name", "source_node_path", "source_param_name"],
        ),
        _tool(
            "create_node",
            description="创建【单个孤立节点】，仅用于：(1) 向已有网络加 1 个不需要连接的节点（如调试用 null）；(2) 给已有节点旁边补一个独立辅助节点。\n\n⛔ 反模式：任务涉及 2 个或以上节点 + 连接 → 必须用 create_nodes_batch，禁止用 create_node 拼网络。哪怕只是 box + scatter 这种最小双节点链，也应一次 batch 完成。逐个 create_node + connect_nodes 拼接会浪费 token、错误分散难修、布局碎裂。\n\n节点类型格式：'box' 或 'sop/box'（推荐直接写节点名如 'box'）。创建失败请先调用 search_node_types 找正确类型名。",
            properties={
                "node_type": _string("节点类型名称，如 'box', 'scatter', 'noise'。直接写节点名即可，系统会自动识别类别（sop/obj等）。"),
                "node_name": _string("节点名称（可选），如不提供会自动生成"),
                "parameters": {"type": "object", "description": "初始参数字典（可选），如 {'size': 1.0}"},
                "parent_path": _string("父网络路径（可选），如 '/obj/geo1'，留空使用当前网络")
            },
            required=["node_type"],
        ),
        _tool(
            "create_nodes_batch",
            description="批量创建节点、自动连接并整理本批节点布局。只要需要创建 2 个及以上相关节点，尤其是 box->scatter->copytopoints 这类小网络，也应优先使用此工具；不要拆成多个 create_node + connect_nodes。\n\n参数约定：\n- parent_path 强烈建议显式传入（如 '/obj/geo1'），不传则用当前网络编辑器焦点（不可靠）。\n- nodes[i].id 为本批临时标识，connections 用它互连；id 找不到会硬报错。\n- nodes[i].parameters 设置参数（旧字段名 parms 也兼容）；参数名不存在会硬报错并提示用 get_parameter_schema 查询。\n- 任何节点或连接失败都会返回 success=False 并附完整错误清单，便于一次性修正后重试。\n- 使用陌生节点类型时，先用 dry_run=True 跑一次校验（不创建任何节点），通过后再真建。",
            properties={
                "parent_path": _string("父网络路径，如 '/obj/geo1'。强烈建议显式传入；缺省时回退到当前网络编辑器焦点（不可靠）。"),
                "nodes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": _string("本批临时标识，供 connections 引用"),
                            "type": _string("节点类型，如 'box', 'scatter'"),
                            "name": _string("节点名称（可选）"),
                            "parameters": {"type": "object", "description": "初始参数字典；旧字段名 parms 也兼容"}
                        },
                        "required": ["id", "type"]
                    }
                },
                "connections": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "from": _string("上游节点 id（必须出现在 nodes 数组中）"),
                            "to": _string("下游节点 id（必须出现在 nodes 数组中）"),
                            "input": _integer("目标输入端口索引，默认 0")
                        },
                        "required": ["from", "to"]
                    }
                },
                "dry_run": _boolean("只跑预校验（节点类型存在性、id 重复、name 冲突、connections 端点）不创建任何节点。校验失败会返回完整错误清单与 did-you-mean 建议。用陌生节点类型时强烈建议先 dry_run=True。默认 false。"),
                "expected_plan": _string("可选：dry_run 成功后返回的 plan_hash。真实创建时传入可防计划过期——内容与本批不一致会直接拒绝、零写入。")
            },
            required=["nodes"],
        ),
        _tool(
            "connect_nodes",
            description="连接两个已有节点。仅在节点已经存在或需要补连/改线时使用；如果节点还没创建，优先用 create_nodes_batch 同时创建并连接。连接前应先用 run_skill('get_node_inputs', ...) 查询目标节点的输入端口含义。默认会替换目标输入端口已有连接；不想覆盖时设置 replace=false。",
            properties={
                "from_path": _string("上游节点路径（提供数据的节点）"),
                "to_path": _string("下游节点路径（接收数据的节点）"),
                "input_index": _integer("目标节点的输入端口索引。0=主输入，1=第二输入（如copy的目标点），2=第三输入。默认0"),
                "output_index": _integer("上游节点输出端口索引，默认0"),
                "replace": _boolean("目标输入端口已有连接时是否替换，默认 true；设为 false 可防止误覆盖")
            },
            required=["from_path", "to_path"],
        ),
        _tool(
            "delete_node",
            description="删除指定路径的节点。",
            properties={
                "node_path": _string("要删除的节点完整路径，如 '/obj/geo1/box1'")
            },
            required=["node_path"],
        ),
        _tool(
            "rename_node",
            description="重命名节点。将节点的名称改为新名称，节点路径中的名称部分将随之更新。名称中的空格和特殊字符会被自动替换为下划线。",
            properties={
                "node_path": _string("节点完整路径，如 '/obj/geo1/box1'"),
                "new_name": _string("新名称，如 'my_scatter'。建议仅使用字母、数字和下划线")
            },
            required=["node_path", "new_name"],
        ),
        _tool(
            "disconnect_nodes",
            description="断开节点的输入连接。可断开指定端口，或不传 input_index 以断开该节点的全部输入连接。网络重构、替换上游节点时使用。",
            properties={
                "node_path": _string("要断开输入的节点完整路径，如 '/obj/geo1/scatter1'"),
                "input_index": _integer("要断开的输入端口索引（0-based）。省略则断开所有输入")
            },
            required=["node_path"],
        ),
        _tool(
            "get_node_connections",
            description="结构化读取单个节点的输入/输出连接面板：每个 input slot 的 label、当前来源、source output index，以及所有输出连接目标。改线前优先调用，避免猜 input_index。",
            properties={
                "node_path": _string("节点完整路径，如 '/obj/geo1/copytopoints1'")
            },
            required=["node_path"],
        ),
        _tool(
            "suggest_connection",
            description="根据上游节点和下游节点的类型、目标 input labels、当前空端口，推荐 connect_nodes 的 input_index/output_index，并说明是否会替换已有连接。用于接线前选择正确端口。",
            properties={
                "from_path": _string("上游节点路径"),
                "to_path": _string("下游节点路径")
            },
            required=["from_path", "to_path"],
        ),
        _tool(
            "preview_node_operation",
            description="Dry-run 预览节点操作影响范围，不修改场景。支持 connect_nodes、disconnect_nodes、set_node_flags、delete_node、cook_node、create_named_null。用于确认会替换哪些连接、会断开什么输入、会设置哪些 flags。",
            properties={
                "operation": _string("要预览的操作名，如 'connect_nodes'、'disconnect_nodes'、'set_node_flags'"),
                "args": {"type": "object", "description": "该操作原本要传入的参数对象"}
            },
            required=["operation", "args"],
        ),
        _tool(
            "create_named_null",
            description="创建语义化 null 节点，可选连接上游。用于生成 OUT_* / IN_* / CTRL_* / CACHE_* 这类清晰网络锚点；没有这些前缀时会自动加 OUT_。",
            properties={
                "parent_path": _string("父网络路径，如 '/obj/geo1'；留空使用当前网络"),
                "name": _string("null 名称，如 OUT_RESULT、IN_GEO、CTRL_MAIN、CACHE_SIM"),
                "connect_from": _string("可选上游节点路径；提供后会连接到新 null"),
                "input_index": _integer("新 null 的目标输入端口，默认 0"),
                "output_index": _integer("上游输出端口，默认 0"),
                "display": _boolean("是否将新 null 设为 display，默认 false"),
                "render": _boolean("是否将新 null 设为 render，默认 false")
            },
            required=["name"],
        ),
        _tool(
            "validate_node_network",
            description="验证节点网络常见问题：节点 errors/warnings、必需输入缺失、孤立节点、display/render 节点列表。用于建网或改线后的收尾检查；可指定 node_paths 或 root_path。",
            properties={
                "root_path": _string("验证根路径，默认 '/obj'"),
                "node_paths": {"type": "array", "items": {"type": "string"}, "description": "可选，只验证指定节点列表"},
                "expected_connections": {"type": "array", "minItems": 1, "maxItems": 50,
                    "description": "Read back these final wires without cooking. Use actual absolute node paths; omitted ports default to 0.",
                    "items": {"type": "object", "properties": {
                        "from": {"type": "string"}, "to": {"type": "string"},
                        "input": {"type": "integer", "minimum": 0}, "output": {"type": "integer", "minimum": 0}
                    }, "required": ["from", "to"]}},
                "max_nodes": _integer("未指定 node_paths 时最多检查节点数，默认 200")
            },
        ),
        _tool(
            "set_node_flags",
            description="统一设置节点标志：display/render/bypass/template/lock/select/current。display/render 用于视口/渲染输出节点，bypass 用于调试透传，template 用于参考显示，lock 用于锁定，select/current 用于选中或设为当前节点。至少指定一个标志。",
            properties={
                "node_path": _string("节点完整路径，如 '/obj/geo1/box1'"),
                "display": _boolean("true=设为显示节点，false=关闭显示标志"),
                "render": _boolean("true=设为渲染节点，false=关闭渲染标志"),
                "bypass": _boolean("true=启用 bypass（节点变灰，数据透传），false=关闭 bypass"),
                "template": _boolean("true=设为模板节点（橙色），false=取消模板"),
                "lock": _boolean("true=锁定节点（防止修改），false=解锁"),
                "select": _boolean("true=选中该节点并清除其他选择，false=取消选择该节点"),
                "current": _boolean("true=设为当前节点并选中；false 无操作")
            },
            required=["node_path"],
        ),
        _tool(
            "inspect_frame_range_risk",
            description="只读静态检查目标节点及上游网络的采样 cook 风险。不改变当前帧、不 cook、不求值几何。frames 必须显式给出 1 到 3 帧。low 只表示未发现已知静态风险，不保证实际 cook 安全。",
            properties={
                "node_path": _string("目标节点完整路径"),
                "frames": {"type": "array", "items": {"type": "number"}, "minItems": 1, "maxItems": 3, "description": "要评估的 1 到 3 个显式帧"}
            },
            required=["node_path", "frames"],
        ),
        _tool(
            "cook_sample_frames",
            description="先执行静态风险预检，再按给定顺序连续 cook 1 到 3 个显式帧。免逐步确认时直接采样，逐步确认时一次覆盖全部帧。执行期间 Houdini 可能长时间卡顿或暂时无响应，请耐心等待；单个 C++ cook 无法由 Python 安全中断。高风险、未知或扫描不完整时拒绝执行。",
            properties={
                "node_path": _string("目标节点完整路径"),
                "fx_review": {"type": "string", "enum": ["flip_particles", "pyro_density", "particle_tracks", "trail_topology", "particle_health", "constraint_health", "field_health"],
                              "description": "跨帧复核选 2–3 个不同帧。优先用独立 File SOP，仅读其磁盘 bgeo 或 bgeo.sc 缓存（单帧上限 128 MiB），跳过 cook，不代表场景输出。其他低风险 SOP 按帧 cook。已成丝的开放折线用 trail_topology 抽查混合 ID、长线段、尖锐回折。原粒子用 particle_tracks 检查跨帧 ID、位移、空间跨度和异常跳跃（每帧最多 50 万点）。particle_health 检查粒子寿命、力、间距和碰撞。field_health 检查场、散度和旋度。constraint_health 检查断裂与伸长。禁止绕开预检。仅作异常提示，视觉效果需人工确认。"},
                "frames": {"type": "array", "items": {"type": "number"}, "minItems": 1, "maxItems": 3, "description": "按该顺序连续 cook 的 1 到 3 个显式帧"}
            },
            required=["node_path", "frames"],
        ),
        _tool(
            "cook_node",
            description="在 Houdini 主线程强制计算指定节点。⚠️ 高风险：cook 重节点（模拟/VDB/大 scatter/坏 HDA/循环依赖）会阻塞 Houdini 主线程，可能导致界面卡死。\n\n⚠️ 不要用它来'验证'刚创建或刚改参数的节点。验证请改用只读工具：inspect_node（看节点状态/错误）、check_errors（看错误信息）、verify_network / validate_node_network（检查网络结构）、get_geometry_summary（看几何统计）。这些工具依赖 Houdini 已有的 cook 结果，不会主动触发重算。\n\n普通 cook_node 成功不代表 Manual 更新模式下的空几何已排除；若 get_geometry_summary / verify_network 返回 recommended_next_action=temporary_auto_validate，请遵循该信号，不要继续普通 cook、查参数或替换 Sphere/Box 来验证。\n\n仅在用户明确要求 cook / 刷新 / 强制重算某个节点时才调用本工具。force=true 会额外做 bypass 切换 + 清 cache + 强制重 cook，属于更高风险操作，仅当用户明确要求硬复位/强制刷新缓存时使用，且需要用户确认。",
            properties={
                "node_path": _string("要 cook 的节点完整路径，如 '/obj/geo1/OUT'"),
                "force": _boolean("true 触发硬复位流程（bypass 切换 + 清 cache + 强制 cook）。高风险，需用户明确确认后才使用。默认 false。")
            },
            required=["node_path"],
        ),
        _tool(
            "search_node_types",
            description="按关键词搜索 Houdini 可用节点类型，返回类型名 + 描述。\n\n何时用：你已经有一个关键词（如 'scatter'、'rbd'、'copy'），想列出所有名字含该词的节点。\n何时不用：不知道节点叫什么 → 用 semantic_search_nodes；知道节点名想看详细信息 → run_skill('get_node_card', ...)。",
            properties={
                "keyword": _string("搜索关键词，如 'scatter', 'copy'"),
                "category": {"type": "string", "enum": ["sop", "obj", "dop", "vop", "cop", "all"], "description": "节点类别，默认 'all'"},
                "limit": _integer("最大结果数，默认 10")
            },
            required=["keyword"],
        ),
        _tool(
            "semantic_search_nodes",
            description="用自然语言描述想做的操作，反查对应节点类型。\n\n何时用：你不知道节点叫什么、只能描述意图，如 '在表面分布点'、'复制物体到点上'、'按距离衰减选择'。\n何时不用：已经有关键词 → 用 search_node_types。",
            properties={
                "description": _string("用自然语言描述你想要的功能，如 '在表面分布点'、'复制物体到点上'、'创建噪波变形'"),
                "category": {"type": "string", "enum": ["sop", "obj", "dop", "vop", "all"], "description": "节点类别，默认 'sop'"}
            },
            required=["description"],
        ),
        _tool(
            "read_selection",
            description="读取当前选中节点的详细信息。不需要知道节点路径，直接读取用户选中的内容。",
            properties={
                "include_params": _boolean("是否包含参数详情，默认 true"),
                "include_geometry": _boolean("是否包含几何体信息，默认 false")
            },
        ),
        _tool(
            "find_nodes",
            description="在指定根节点下按名称 glob、节点类型、类别查找节点，返回结构化路径、类型、flags、输入输出数量和错误状态。用于快速定位节点，避免递归 list_children 浪费上下文。",
            properties={
                "root_path": _string("搜索根路径，默认 '/obj'"),
                "name_pattern": _string("节点名称 glob，默认 '*'，如 '*scatter*'"),
                "node_type": _string("可选节点类型过滤，如 'attribwrangle'、'sop/box'、'*vdb*'"),
                "category": _string("可选类别过滤，如 'Sop'、'Object'、'Lop'"),
                "recursive": _boolean("是否递归搜索，默认 true"),
                "max_results": _integer("最大返回数量，默认 100，最大 500"),
                "offset": _integer("分页偏移，默认 0")
            },
        ),
        _tool(
            "get_geometry_summary",
            description="结构化读取 SOP 节点的真实几何摘要：点/面/顶点数量、bbox、属性 schema、groups，以及 health/freshness/update mode 信号。Manual 下完成相关修改批次后，若 recommended_next_action=temporary_auto_validate，调用 temporary_auto_validate_geometry 对目标做临时 Auto 验证并恢复 Manual；不要用持久 set_update_mode 代替验证。",
            properties={
                "node_path": _string("SOP 节点或几何容器路径，如 '/obj/geo1/OUT'"),
                "max_sample_points": _integer("点/primitive 抽样数量，默认 50，最大 500；设为 0 可只取统计信息"),
                "include_attributes": _boolean("是否返回 point/primitive/vertex/detail 属性 schema，默认 true"),
                "include_groups": _boolean("是否返回 point/primitive group 名称，默认 true"),
                "sample_attributes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要抽样读取的属性名，如 ['P', 'Cd', 'N']；留空默认读取 P"
                },
                "sample_primitives": _boolean("是否同时抽样 primitive 类型和属性，默认 false")
            },
            required=["node_path"],
        ),
        _tool(
            "get_geometry_points",
            description="分页读取 SOP 输出中的 point number 和指定属性。结果有硬上限并返回 truncated/next_start；用于精确抽样，概览应使用 get_geometry_summary。",
            properties={
                "node_path": _string("SOP 节点或几何容器路径"),
                "attributes": {"type": "array", "items": {"type": "string"}, "description": "要读取的 point 属性名，如 ['P', 'Cd']"},
                "start": _integer("起始偏移，默认 0"),
                "count": _integer("本页数量，默认 100，最大 500"),
                "group": _string("可选 point group 名"),
                "output_index": _integer("SOP 输出索引，默认 0")
            },
            required=["node_path"],
        ),
        _tool(
            "get_geometry_primitives",
            description="分页读取 SOP 输出中的 primitive number、类型和指定属性。结果有硬上限并返回 truncated/next_start；用于精确抽样，概览应使用 get_geometry_summary。",
            properties={
                "node_path": _string("SOP 节点或几何容器路径"),
                "attributes": {"type": "array", "items": {"type": "string"}, "description": "要读取的 primitive 属性名，如 ['name', 'material']"},
                "start": _integer("起始偏移，默认 0"),
                "count": _integer("本页数量，默认 100，最大 500"),
                "group": _string("可选 primitive group 名"),
                "output_index": _integer("SOP 输出索引，默认 0")
            },
            required=["node_path"],
        ),
        _tool(
            "temporary_auto_validate_geometry",
            description="Manual 批次完成后的专用 scoped validation barrier：临时切 Auto/AlwaysUpdate，只 cook/read 指定 SOP，然后真实恢复原 update mode。检查 health/freshness/restore_succeeded；任一步失败不得声称健康。Confirm Mode 下无需为此临时验证确认。",
            properties={
                "node_path": _string("要验证的 SOP 节点路径，如 '/obj/geo1/OUT'"),
                "max_sample_points": _integer("点/primitive 抽样数量，默认 0，最大 500"),
                "include_attributes": _boolean("是否返回属性 schema，默认 false"),
                "include_groups": _boolean("是否返回 group 名称，默认 false")
            },
            required=["node_path"],
        ),
        _tool(
            "set_update_mode",
            description="agent 工具，不是 Houdini 原生 API：持久设置当前 hip 的 Houdini Update Mode。仅当用户明确要求持续 Auto/Manual 时使用；批次验证必须改用 temporary_auto_validate_geometry 或带 node_path 的 check_errors。Confirm Mode 下此持久状态变更需要确认。",
            properties={
                "mode": {"type": "string", "enum": ["auto", "manual"], "description": "目标更新模式：auto=Auto/AlwaysUpdate，manual=Manual"}
            },
            required=["mode"],
        ),
        _tool(
            "get_scene_snapshot",
            description="获取指定根路径下的结构化只读场景快照：节点树、类型、类别、flags、输入输出数量、错误/警告状态。用于理解场景整体结构、改前改后对比和规划下一步。",
            properties={
                "root_path": _string("快照根路径，默认 '/obj'；可用 '/stage'、'/out'、'/mat' 等 Houdini 根"),
                "include_params": _boolean("是否包含每个节点最多 80 个参数当前值，默认 false；开启会显著增大结果"),
                "max_depth": _integer("最大递归深度，默认 6，最大 12"),
                "max_nodes": _integer("最大节点数，默认 300，最大 1000")
            },
        ),
        _tool(
            "get_usd_prim_info",
            description="只读查询 LOP stage 中一个 composed USD prim：基本状态、属性值、metadata、prim stack/authored opinions 和 resolved material binding。结果有条目与字节硬上限，不修改 stage 或加载 payload。",
            properties={
                "node_path": _string("提供 stage 的 LOP 节点路径，如 '/stage/OUT'"),
                "prim_path": _string("USD prim path，如 '/World/geo'"),
                "attribute_names": {"type": "array", "items": {"type": "string"}, "description": "可选属性过滤；留空读取有界属性列表"},
                "max_attributes": _integer("最大属性数，默认 100，最大 500"),
                "max_metadata": _integer("最大 metadata 数，默认 100，最大 500"),
                "max_prim_stack": _integer("最大 prim stack 项数，默认 100，最大 500"),
                "binding_purpose": _string("material binding purpose，默认 allPurpose")
            },
            required=["node_path", "prim_path"],
        ),
        _tool(
            "get_usd_layer_stack",
            description="只读查询 LOP stage 的 root/session layer、完整有界 layer stack、muted layers 和每层 sublayers。不打开、静音或修改 layer。",
            properties={
                "node_path": _string("提供 stage 的 LOP 节点路径，如 '/stage/OUT'"),
                "max_layers": _integer("最大 layer 数，默认 100，最大 500"),
                "max_sublayers": _integer("每层最大 sublayer 数，默认 100，最大 500")
            },
            required=["node_path"],
        ),
        _tool(
            "get_top_network_status",
            description="只读查询 TOP/PDG graph context、scheduler、PDG node 数量及 work item 状态汇总。不触发 cook、dirty、pause 或 cancel。",
            properties={
                "node_path": _string("TOP 节点路径，如 '/obj/topnet1/ropgeometry1'")
            },
            required=["node_path"],
        ),
        _tool(
            "analyze_top_dependencies",
            description="只读返回 TOP/PDG 节点依赖图。节点和边均有硬上限，不触发 cook、dirty、pause 或 cancel。",
            properties={
                "node_path": _string("TOP 节点路径"),
                "max_nodes": _integer("最大节点数，默认 500，最大 2000"),
                "max_edges": _integer("最大依赖边数，默认 2000，最大 10000")
            },
            required=["node_path"],
        ),
        _tool(
            "list_top_work_items",
            description="分页读取一个 TOP 节点的 work items：index、name、state、关键 attributes 和输出文件元数据。结果有条目与字节硬上限，不读取日志正文或触发 cook。",
            properties={
                "node_path": _string("TOP 节点路径"),
                "start": _integer("起始偏移，默认 0"),
                "count": _integer("本页数量，默认 100，最大 500"),
                "max_attributes": _integer("每项最大属性数，默认 50，最大 100"),
                "max_output_files": _integer("每项最大输出文件数，默认 50，最大 100")
            },
            required=["node_path"],
        ),
        _tool(
            "get_top_errors",
            description="分页汇总失败 TOP work items 的状态、错误摘要、命令和日志路径。不读取无限日志正文，也不触发 cook、dirty、pause 或 cancel。",
            properties={
                "node_path": _string("TOP 节点路径"),
                "start": _integer("失败项起始偏移，默认 0"),
                "count": _integer("本页失败项数量，默认 100，最大 500")
            },
            required=["node_path"],
        ),
        _tool(
            "build_pdg_expression",
            description="生成受白名单约束的 PDG 表达式文本，不读取或修改 PDG graph，不触发 cook。表达式需要在有效 work item 上下文中使用。",
            properties={
                "kind": {"type": "string", "enum": ["attribute"], "description": "表达式种类；首版支持 attribute"},
                "name": _string("PDG 属性名，仅允许标识符字符"),
                "value_type": {"type": "string", "enum": ["int", "float", "string"], "description": "属性值类型，默认 string"},
                "index": _integer("保留的非负文件索引，attribute 类型忽略，默认 0"),
                "syntax": {"type": "string", "enum": ["hscript"], "description": "表达式语法，首版仅支持 hscript"}
            },
            required=["kind", "name"],
        ),
        _tool(
            "copy_node",
            description="复制/克隆节点到新位置。可以复制到同一网络或其他网络。",
            properties={
                "source_path": _string("源节点路径"),
                "dest_network": _string("目标网络路径，留空则复制到同一网络"),
                "new_name": _string("新节点名称（可选）")
            },
            required=["source_path"],
        ),
        _tool(
            "batch_set_parameters",
            description="批量修改多个节点的参数。类似 search_replace，可以在多个节点中同时修改某个参数。",
            properties={
                "node_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "节点路径列表"
                },
                "param_name": _string("参数名"),
                "value": {
                    "type": ["string", "number", "boolean", "array"],
                    "items": {"type": ["string", "number", "boolean"]},
                    "description": "新值（单值或数组，如向量 [1, 0, 0]）"
                }
            },
            required=["node_paths", "param_name", "value"],
        ),
        _tool(
            "save_hip",
            description="保存当前 HIP 文件。checkpoint=true 只为已命名场景创建独立版本，不传 file_path。",
            properties={
                "checkpoint": {"type": "boolean"},
                "reviewed_outputs": {"type":"array", "items":{"type":"string"}, "maxItems":3},
                "frames": {"type":"array", "items":{"type":"integer"}, "maxItems":12},
                "file_path": _string("保存路径（可选，留空则保存到当前文件）")
            },
        ),
        _tool(
            "undo_redo",
            description="执行撤销或重做操作。",
            properties={
                "action": {"type": "string", "enum": ["undo", "redo"], "description": "操作类型"}
            },
            required=["action"],
        ),
        _tool(
            "web_search",
            description="联网搜索任意信息。可搜索天气、新闻、技术文档、Houdini 帮助、编程问题、百科知识等任何内容。只要用户的问题涉及你不确定或需要最新数据的信息，都应主动调用此工具。",
            properties={
                "query": _string("搜索关键词"),
                "max_results": _integer("最大结果数，默认 5")
            },
            required=["query"],
        ),
        _tool(
            "fetch_webpage",
            description="获取指定 URL 的网页正文内容（按行分页）。首次调用返回第 1 行起的内容；如结果末尾有 [分页提示]，可传入 start_line 获取后续行。",
            properties={
                "url": _string("网页 URL"),
                "start_line": _integer("从第几行开始返回（默认 1）。用于翻页：如上次显示到第 80 行，传 81 获取后续内容")
            },
            required=["url"],
        ),
        _tool(
            "search_local_doc",
            description="搜索本地 Houdini 文档索引（节点/VEX函数/HOM类）。常见信息已自动注入上下文，仅在需要更多细节时主动调用。",
            properties={
                "query": _string("关键词，如节点名'attribwrangle'、VEX函数名'addpoint'、HOM类'hou.Node'"),
                "top_k": _integer("返回前k个结果（默认5）")
            },
            required=["query"],
        ),
        _tool(
            "get_houdini_node_doc",
            description="拉取节点的完整长文档（支持分页）。\n\n⚠️ 谨慎使用：此工具可能耗时较久（需加载/解析完整帮助文档、可能触发在线降级请求），仅在确有必要时调用。优先用更快的 run_skill('get_node_card', ...)。\n\n何时用：run_skill('get_node_card', ...) 的参数列表不够、需要看 examples / parameter group / 完整说明文本。\n何时不用：只想知道连接和参数 → run_skill('get_node_card', ...)（一次返回，更快）。\n\n降级路径：本地帮助 → SideFX 在线 → 节点类型摘要 → search_houdini_help 全文兜底。",
            properties={
                "node_type": _string("节点类型名称"),
                "category": {
                    "type": "string",
                    "enum": ["sop", "obj", "dop", "vop", "cop", "rop"],
                    "description": "节点类别，默认 'sop'"
                },
                "page": _integer("页码（从1开始）。首次查询不传或传1，如果返回结果提示有更多页，传入对应页码查看后续内容")
            },
            required=["node_type"],
        ),
        _tool(
            "inspect_python",
            description="在 Houdini 主线程执行只读 Python 观察代码。AST 检查仅放行查询类方法，其余调用及属性/下标赋值会被拒绝；不能用于修改场景。",
            properties={
                "code": _string("只读 Python 代码"),
                "page": _integer("页码（从1开始）")
            },
            required=["code"],
        ),
        _tool(
            "execute_python",
            description="【HOM 编程】复杂、循环、跨节点条件编辑可一次执行完整 HOM 脚本，优先使用 inputs 和 hom_checks。"
                        "简单操作和固定批次优先用专用工具。专用工具不能完整完成任务时必须直接调用 execute_python；"
                        "确认由 Harness 和当前确认模式处理，不要通过文字重复索要授权。工具仍经过参数校验、危险代码拦截、审计和 Harness 决策，不属于绕过治理。"
                        "普通 Spare Parameter 用 upsert_spare_parameter；Ramp、Multiparm 模板或复杂 ParmTemplateGroup 布局才用 Python。"
                        "VEX 写入用 create_wrangle_node 或 set_node_parameter；几何查询用 run_skill 或 get_geometry_summary；"
                        "节点查询用 inspect_node、get_network_structure 或 find_nodes；重命名用 rename_node。"
                        "用户指当前选区时先用 read_selection 确认目标；没有明确目标不写入。写入后从场景读回，用 result 返回路径和验证值。"
                        "如果失败且 execution_stage 为 execution、result 或 verification，场景可能已修改，先只读检查，不要直接重跑。",
            properties={
                "hom_checks": {
                    "type": "array", "minItems": 1, "maxItems": 16,
                    "description": "For HOM writes, declare concrete output paths. Host reads them after execution, without cooking. "
                                   "Use new_node for paths that must not exist before the script. "
                                   "Check exact node_type, input_index with source_path, or parm with numeric expected (static only).",
                    "items": {"type": "object", "additionalProperties": False, "required": ["node_path"],
                              "properties": {"node_path": {"type": "string"}, "new_node": {"type": "boolean"},
                                             "node_type": {"type": "string"}, "input_index": {"type": "integer", "minimum": 0, "maximum": 255},
                                             "source_path": {"type": "string"}, "parm": {"type": "string"}, "expected": {"type": "number"}}},
                },
                "code": _string("要执行的 Python 代码。语句脚本可将简短的 JSON 数据（最多 4096 字符）赋给 result，第一页将通过 data 返回；不要放 hou 对象。"),
                "inputs": {
                    "type": "object",
                    "description": "可选 JSON 对象（最多 4096 字符），脚本通过 inputs 读取，如 inputs['node_path']。用它传入已确认的路径和参数值，而非拼入代码。"
                },
                "timeout": {
                    "type": "integer", "minimum": 1, "maximum": 120, "default": 30,
                    "description": "Python 执行超时秒数，不能中断阻塞的原生 Houdini 调用。"
                },
                "page": _integer("第 1 页执行代码；第 2 页及以后只读缓存，须传入相同的 code、inputs 和 timeout。缓存缺失时不会重新执行。")
            },
            required=["code"],
        ),
        _tool(
            "execute_shell",
            description="在系统 Shell 中执行命令（非 Houdini Python Shell）。可运行 pip、git、dir/ls、ffmpeg、ssh、scp 等系统命令。工作目录默认为项目根目录。命令有超时限制（默认30秒，最大120秒）。危险命令（如 rm -rf、format、del /s）会被拦截。注意：1)必须生成可直接运行的完整命令，不用占位符；2)需交互的命令必须传非交互式参数；3)优先用精确命令减少输出量(如 find -maxdepth 2)；4)路径有空格需引号包裹；5)命令失败时分析stderr后修正重试，不要盲目重复。",
            properties={
                "command": _string("要执行的 Shell 命令"),
                "cwd": _string("工作目录（可选，默认为项目根目录）"),
                "timeout": _integer("超时秒数（可选，默认 30，最大 120）"),
                "page": _integer("页码（从1开始），输出较长时翻页查看后续内容")
            },
            required=["command"],
        ),
        _tool(
            "verify_network",
            description="【建完/改完网络必用】一次性核查一个网络下所有子节点的状态：errors / warnings / display+render+bypass flags / display 节点的几何 evidence（points/prims/vertices）。比逐个调 check_errors 高效得多。\n\n何时用：用 create_nodes_batch 建完一个网络后；改完连接或参数后；用户问 '建好了吗'。tool 返回 success 不等于网络真的工作，请用此工具确认 evidence（健康 + 几何点数非零）再回报用户。\n\n★ Manual 模式：本工具在 Manual 下会对 display 节点强制 cook，但若 display 几何仍为 0，则 display 几何与 child 错误/警告统计均为 stale 缓存（中间节点可能从未 cook，errors() 为空不代表无错误）——此时报告的健康结论会标注为「未知」，请勿采信「0 错误」，也不要对其他节点重复调用本工具或 get_geometry_summary（同一份 stale 缓存）；按 recommended_next_action 对目标节点调用 temporary_auto_validate_geometry 临时 Auto 验证（自动恢复 Manual）。display 几何非零时错误统计可信，健康结论正常。",
            properties={
                "parent_path": _string("要核查的父网络路径，如 '/obj/geo1'"),
                "cook_display": _boolean("是否强制 cook display 节点让上游错误浮现。默认 true。重场景可设 false 只读已有 errors。")
            },
            required=["parent_path"],
        ),
        _tool(
            "add_todo",
            description="添加一个任务到 Todo 列表。在开始复杂任务前，先用这个工具列出计划的步骤。",
            properties={
                "todo_id": _string("任务唯一 ID，如 'step1', 'task_create_box'"),
                "text": _string("任务描述"),
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "done", "error"],
                    "description": "任务状态，默认 pending"
                }
            },
            required=["todo_id", "text"],
        ),
        _tool(
            "update_todo",
            description="更新 Todo 任务状态。每完成一个步骤必须立即调用此工具标记为 done，不要等到最后统一标记。",
            properties={
                "todo_id": _string("要更新的任务 ID"),
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "done", "error"],
                    "description": "新状态"
                }
            },
            required=["todo_id", "status"],
        ),
        _tool(
            "run_skill",
            description="执行专用 Skill 脚本，或读取 instructions-only Skill 的方法说明。分析类需求优先于手写 execute_python。当前上下文已有精确技能名和完整参数契约时直接调用，不必先 list_skills；名称或契约未知时再搜索，不能猜参数。已有且仍适用的方法说明无需重复读取；场景变化后必须重跑相关分析。Plan 规划阶段仅可用明确只读的 Skill；会改场景或写文件的 Skill 留到执行阶段，权限和确认检查不变。",
            properties={
                "skill_name": _string("精确 Skill 名称。名称和完整参数契约已在当前上下文中时可直接调用，否则先用 list_skills 查找。"),
                "params": {
                    "type": "object",
                    "description": "传给 Skill 的参数对象，遵循当前上下文或 list_skills 提供的完整契约，包括必填项、默认值、枚举和取值范围。"
                }
            },
            required=["skill_name", "params"],
        ),
        _tool(
            "list_skills",
            description="按自然语言搜索或分类列出可用 Skill，返回名称、说明、风险、可执行标记和参数契约。仅当当前上下文缺少相关技能名或完整参数契约时发现；已知则直接 run_skill，不因任务复杂或进入下一阶段而重复搜索。复杂或不熟悉的任务用完整请求作为 query，通常 limit=3；只选真正相关的结果。",
            properties={
                "category": _string("可选。只列出该分类下的 Skill（如 geometry/graph/usd/performance/workflow）。留空返回全部并按分类分组。"),
                "query": _string("可选。用自然语言描述任务，返回语义最相关的 Skill，例如‘检查哪些节点拖慢了运算’。"),
                "subgoals": {
                    "type": "array", "maxItems": 2, "items": {"type": "string", "maxLength": 160},
                    "description": "陌生说法或复合任务可保留 query 原话，并用 Houdini 术语改述最多两个子目标。例如‘装得下吗、有没有断开的块’可拆成‘几何包围盒尺寸’和‘连通性分析’。不要添加用户没要求的操作。"
                },
                "limit": _integer("query 非空时的最大结果数，默认 5。")
            },
        ),
        # ============================================================
        # 节点布局工具 — 自动整理节点位置
        # ============================================================
        _tool(
            "layout_nodes",
            description="自动布局节点位置。仅在以下两种情况下调用：1) 用户明确要求整理/排列节点；2) 即将调用 create_network_box 之前（NetworkBox.fitAroundContents() 依赖节点位置）。注意：必须通过 node_paths 指定要布局的节点，不要省略 node_paths——省略会触发 layoutChildren() 重排整个网络中所有节点，破坏用户已有的手动布局。支持布局策略：auto（智能选择）、tidy（推荐，美观拓扑布局：主链垂直、分支左右展开、多输入节点形成清晰汇合）、native（Houdini 原生布局）、columns（tidy 的兼容别名）。",
            properties={
                "network_path": _string("父网络路径（如 /obj/geo1）。留空则使用当前活跃网络。"),
                "node_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要布局的节点完整路径列表。强烈建议传入新建节点的路径，避免影响已有节点的手动布局。仅在用户明确要求整理整个网络时才省略此参数。"
                },
                "method": {
                    "type": "string",
                    "enum": ["auto", "tidy", "native", "columns"],
                    "description": "布局方法。tidy=推荐的美观拓扑布局（自定义 DAG 分层+碰撞检测），native=Houdini 原生 layoutChildren/moveToGoodPosition（对新建节点最自然），auto=智能选择，columns=tidy 的兼容别名。默认 auto。"
                },
                "spacing": {
                    "type": "number",
                    "description": "节点间距倍率，默认 1.0。增大则节点间距更宽松。"
                }
            },
        ),
        _tool(
            "preview_layout_nodes",
            description="Dry-run 预览 layout_nodes 会把节点移到哪里，不实际移动。返回每个节点的旧坐标、新坐标和是否检测到重叠，供 AI 确认后再调用 layout_nodes 执行。",
            properties={
                "network_path": _string("父网络路径（如 /obj/geo1）。留空则使用当前活跃网络。"),
                "node_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要预览布局的节点完整路径列表。"
                },
                "method": {
                    "type": "string",
                    "enum": ["auto", "tidy", "native", "columns"],
                    "description": "要预览的布局方法，与 layout_nodes 参数相同。默认 tidy。"
                },
                "spacing": {
                    "type": "number",
                    "description": "节点间距倍率，默认 1.0。"
                }
            },
        ),
        _tool(
            "create_network_box",
            description="创建 NetworkBox（节点分组框），用于将功能相关的节点组织在一起。支持设置名称、注释、颜色预设，并可在创建时直接包含指定节点。建议在每完成一个逻辑阶段后使用此工具将该阶段的节点打包。",
            properties={
                "parent_path": _string("父网络路径（如 /obj/geo1）。留空则使用当前活跃网络。"),
                "name": _string("NetworkBox 名称（如 input_stage, deform_stage）。留空则自动生成。"),
                "comment": _string("注释文字，显示在 NetworkBox 标题栏上，描述这组节点的功能（如 '数据输入与基础几何', '噪波变形处理'）。"),
                "color_preset": {
                    "type": "string",
                    "enum": ["input", "processing", "deform", "output", "simulation", "utility"],
                    "description": "颜色预设: input(蓝/输入), processing(绿/处理), deform(橙/变形), output(红/输出), simulation(紫/模拟), utility(灰/辅助)。"
                },
                "node_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要加入 box 的节点完整路径列表。创建后会自动调整 box 大小以包围这些节点。"
                }
            },
        ),
        _tool(
            "add_nodes_to_box",
            description="将节点添加到已有的 NetworkBox 中。用于在创建新节点后将其归入对应的分组。",
            properties={
                "parent_path": _string("父网络路径（如 /obj/geo1）。留空则使用当前活跃网络。"),
                "box_name": _string("目标 NetworkBox 的名称。"),
                "node_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要添加的节点完整路径列表。"
                },
                "auto_fit": _boolean("是否自动调整 box 大小以包围所有节点。默认 true。")
            },
            required=["box_name", "node_paths"],
        ),
        _tool(
            "set_network_box_comment",
            description="原地修改已有 NetworkBox 的注释，不重建分组框，也不改变其中的节点、位置、颜色或折叠状态。使用空字符串可清除注释。",
            properties={
                "parent_path": _string("NetworkBox 所在父网络的完整路径（如 /obj/geo1）。"),
                "box_name": _string("目标 NetworkBox 的精确名称，不支持模糊匹配。"),
                "comment": _string("新的注释文字；传入空字符串表示清除现有注释。")
            },
            required=["parent_path", "box_name", "comment"],
        ),
        _tool(
            "perf_start_profile",
            description="启动 Houdini 性能 Profiling（基于 hou.perfMon）。用于详细分析 cook 耗时和内存增长。启动后需执行操作（如强制 cook），然后调用 perf_stop_and_report 获取分析报告。如果只需快速查看各节点 cook 时间排名，优先使用 run_skill(skill_name='analyze_cook_performance')。",
            properties={
                "title": _string("Profile 标题（可选，默认 'AI Performance Analysis'）"),
                "force_cook_node": _string("启动 profile 后立即强制 cook 的节点路径（可选）。传入末端节点路径可触发整条链的 cook。")
            },
        ),
        _tool(
            "perf_stop_and_report",
            description="停止性能 Profiling 并返回分析报告。必须先调用 perf_start_profile 启动。报告包含各节点 cook 时间排名、内存统计等。可选保存 .hperf 文件到磁盘。",
            properties={
                "save_path": _string("保存 .hperf profile 文件的路径（可选）。如 'C:/tmp/profile.hperf'"),
                "page": _integer("页码（从1开始），报告较长时翻页查看")
            },
        ),
        # ★ 长期记忆主动搜索工具
        _tool(
            "search_memory",
            description="搜索长期记忆库。当你需要回忆过去的经验、用户偏好、踩坑记录、调试思路、常用命令时调用此工具。可按用途分类过滤。返回的记忆含置信度，仅供参考。",
            properties={
                "query": _string("搜索关键词或问题描述"),
                "category": {
                    "type": "string",
                    "enum": ["preference", "command", "debug", "pitfall", "workflow", "knowledge", "user_profile", "general"],
                    "description": "按用途分类过滤（可选）"
                },
                "top_k": _integer("返回条数，默认5，最大10")
            },
            required=["query"],
        ),
        _tool(
            "remember_memory",
            description="当用户明确要求长期记住某条偏好、原则、方法，或要求“记住上面这次的回答/对话/思路”时，调用本工具把该内容写入长期记忆。调用前先把要保存的内容总结提炼成 content。普通问答和“你还记得吗”不要调用。工具成功前不得声称已记住。",
            properties={
                "content": _string("要长期保存的精炼内容：若用户说“记住上面这次的回答/对话”，就把那次回答的要点、规则、偏好总结成这段文字。不要包含密码、密钥或访问令牌。")
            },
            required=["content"],
        ),
        # ★ 视口截图工具（视觉验证）
        _function(
            "set_viewport_camera",
            description="切换 Scene Viewer 的镜头：look_through 查看指定 /obj 相机，free 回到自由视图。不移动相机，不写相机参数。切换后用 capture_viewport 截图核对。",
            parameters={"type": "object", "properties": {
                "action": {"type": "string", "enum": ["look_through", "free"]},
                "camera_path": _string("look_through 时必须是 OBJ cam 的绝对路径，如 /obj/cam1；free 时省略。")
            }, "required": ["action"], "additionalProperties": False},
        ),
        _function(
            "set_node_position",
            description="按绝对路径移动节点在 Network Editor 中的位置。x、y 是父网络的二维布局坐标，不是像素或物体的三维变换；可先用 inspect_node 核对原位置。",
            parameters={"type": "object", "properties": {
                "node_path": {"type": "string"}, "x": {"type": "number"}, "y": {"type": "number"}
            }, "required": ["node_path", "x", "y"], "additionalProperties": False},
        ),
        _function(
            "build_fx_study",
            description="创建独立可编辑的动画 SOP 初版。爆炸、烟、扬尘生成体积，水花和火星生成粒子。无动态解算，保留原网络。",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "reference_timing": {
                        "type": "object",
                        "description": "从有时间标注的参考视频读出的有效片段时长和可选火焰持续秒数，按当前 HIP FPS 自动换算。不可从单张静帧推断。",
                        "properties": {"duration_seconds": {"type": "number"}, "flame_seconds": {"type": "number"}},
                        "required": ["duration_seconds"],
                    },
                    "effect": {"type": "string", "enum": ["explosion", "smoke", "dust", "spray", "sparks"]},
                    "controls": _fx_controls(),
                    "base_path": _string("用已生成的 /obj 对象当前静态控制制作新版本，保留原版，新版本隐藏。与 effect 二选一。"),
                    "versions": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 3,
                        "description": "按顺序生成 1–3 个不同版本，可分别传 controls 覆盖风格默认值。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "style": {"type": "string", "enum": ["base", "impact", "heavy", "rolling"]},
                                "controls": _fx_controls(),
                            },
                        },
                    },
                },
                "required": [],
            },
        ),
        _function(
            "preview_fx_versions",
            description="比较 build_fx_study 生成的 1–3 个对象。最多 12 个帧，固定局部 XY 投影，弹出可播放的点代理预览，向模型发送最多四帧的对比图。不能验证遮挡或渲染质量。",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "node_paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3},
                    "frames": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 12},
                },
                "required": ["node_paths"],
            },
        ),
        _function(
            "revise_fx_layer",
            description="导演反馈局部试改。生成的 FX 对象创建隐藏新版本。其他已计算纯点 SOP 仅支持指定点组的位置独立分支。保留原输出。局部 X 左右、Y 地面，boundary 分界，softness 羽化。offset_x/y 位移，spread 原点水平缩放，gain 层强度，blend_frames 两端缓入缓出。",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "node_path": {"type": "string"},
                    "feedback": _string("完整原始意见和保留项"),
                    "point_group": _string("已有纯点 SOP 必填，先核实组和元素对应关系"),
                    "edits": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "properties": {
                                "layer": {"type": "string", "enum": ["smoke", "flame", "sparks", "spray"]},
                                "region": {"type": "string", "enum": ["all", "right", "left", "ground"]},
                                "from_frame": {"type": "number"},
                                "to_frame": {"type": "number"},
                                "blend_frames": {"type": "number"},
                                "offset_x": {"type": "number"},
                                "offset_y": {"type": "number"},
                                "spread": {"type": "number"},
                                "gain": {"type": "number"},
                                "boundary": {"type": "number"},
                                "softness": {"type": "number"},
                            },
                            "required": ["layer", "from_frame", "to_frame"],
                        },
                    },
                },
                "required": ["node_path", "feedback", "edits"],
            },
        ),
        _function(
            "preview_fx_motion",
            description="Compare 2-3 keyframes or set playblast=true for 2-12 frames (4 per line, short ranges consecutive, play=true opens a flipbook) from preflight-safe SOPs or isolated bgeo File SOPs. Up to three rows total. No solver recook. Supply the active range or explicit frames. temporary_auto requires explicit consent and may trigger other pending cooks. Prefer isolated File SOPs.",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "node_paths": {"type": "array", "items": {"type": "string"}},
                    "frames": {"type": "array", "items": {"type": "integer"}},
                    "frame_range": {"type": "array", "items": {"type": "integer"}},
                    "views": {"type": "array", "items": {"type": "string", "enum": ["front", "side", "perspective"]}},
                    "play": {"type": "boolean"},
                    "playblast": {"type": "boolean"},
                    "temporary_auto": {"type": "boolean"},
                },
                "required": ["node_paths"],
            },
        ),
        _function(
            "fx_versions",
            description="Manage artist-approved SOP output and wired inputs. Approve or release only on explicit artist instructions. Fork adds a downstream Null. Restore switches display only. Use original node_path even for release after renaming.",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "action": {"type": "string", "enum": ["status", "approve", "fork", "restore", "release"]},
                    "node_path": {"type": "string"},
                },
                "required": ["action"],
            },
        ),
        _function(
            "build_fx_branch",
            description="Build 1–32 SOP steps in one HOM pass downstream of node_path. Retry with verified prefix unchanged. Numeric scalar parms and simple $F/$T arithmetic only. Does not cook or switch display.",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "node_path": {"type": "string"},
                    "steps": {
                        "type": "array",
                        "maxItems": 32,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "type": {
                                    "type": "string",
                                    "enum": ["null", "xform", "trail", "resample", "smooth", "fuse", "polywire", "attribblur", "attribpromote", "normal", "subdivide", "convert", "color", "sort", "facet", "reverse"],
                                },
                                "parms": {"type": "object", "additionalProperties": {"type": "number"}},
                                "expressions": {"type": "object", "additionalProperties": {"type": "string"}},
                            },
                            "required": ["name", "type"],
                        },
                    },
                },
                "required": ["node_path", "steps"],
            },
        ),
        _function(
            "inspect_fx_controls",
            description="只读分析已有特效。传入完整美术反馈，拆分目标与保留项，从 SOP 或几何对象输出追踪分支、缓存和候选控制。不求值动态表达式，不模拟，不改场景。节点名与参数匹配只是线索，不能证明画面效果。",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "feedback": _string("用户原话，含幅度、时间和不能改变的内容"),
                    "node_path": _string("实际输出 SOP 或 OBJ 几何对象绝对路径。省略时使用唯一选中节点"),
                    "output_kind": {"type": "string", "enum": ["display", "render"], "description": "几何对象使用的输出，默认 display"},
                },
                "required": ["feedback"],
            },
        ),
        _function(
            "visual_trial",
            description="同机位视觉试验。指定当前显示的低风险 SOP 和 1–3 个递增帧。可仅观察跨帧画面，或用 param_name 和 values 试 1–2 个静态数值。"
                        "临时自动更新并取图后恢复参数、帧和模式。遵循当前确认设置和图像权限，单轮任务最多两组。仅限视口可见目标，不能验证解算器。"
                        "支持 xform 的 tx/ty/tz/rx/ry/rz/scale，box 的 scale/sizex/sizey/sizez，sphere 的 scale/radx/rady/radz。"
                        "看完图片后仅在目标明确改善且允许写入时，下一轮用 set_node_parameter 携带 visual_choice 选取一个已试值，否则保留原值。",
            parameters={"type": "object", "additionalProperties": False,
                           "required": ["node_path", "frames", "goal"],
                           "properties": {
                               "node_path": {"type": "string"},
                               "goal": {"type": "string", "maxLength": 240, "description": "用户希望观察的具体视觉目标"},
                               "frames": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "number"}},
                               "param_name": {"type": "string"},
                               "values": {"type": "array", "minItems": 1, "maxItems": 2, "items": {"type": "number"}}
                           }},
        ),
        _tool(
            "capture_viewport",
            description="截取当前 Houdini 3D 视口的快照图片。用于查验节点的运行结果、检查几何体是否正确、验证材质/灯光效果等。截取的图片会自动传给你进行视觉分析。建议在完成关键操作后调用此工具来验证效果。",
            properties={
                "width": _integer("截图宽度(像素)，默认960，范围160-1920"),
                "height": _integer("截图高度(像素)，默认540，范围120-1080"),
                "expected_viewport": _string("可选：只接受来自指定子视口（如 persp1）的画面，不主动切换。"),
                "expected_camera_path": _string("可选：只接受来自此镜头的画面。切换到指定相机后请传入该路径，若视口被切走则拒绝返回错误画面。"),
                "output_path": _string("可选：保存截图到指定文件路径（如 $HIP/snapshot.jpg）。未指定时截图仅传给模型做视觉分析。")
            },
        ),
        _tool(
            "visual_review",
            description="截取当前 Houdini 视口并按明确的视觉目标进行审查。仅用于建模、材质、灯光、相机、构图或 USD lookdev 等视觉任务；它不替代 verify_network、几何 freshness 或材质绑定等技术验证。target/all framing 会临时调整自由视口并在截图后恢复；不会修改场景或相机节点。",
            properties={
                "review_type": {
                    "type": "string",
                    "enum": ["general", "geometry", "composition", "material", "lighting", "usd"],
                    "description": "审查类型"
                },
                "target_path": _string("可选：当前视觉审查对应的 Houdini 节点或网络路径"),
                "visual_goal": _string("可选：用户明确的风格、构图、材质或灯光目标。缺省时只能检查通用可读性和明显技术视觉问题。"),
                "width": _integer("截图宽度(像素)，默认960，范围160-1920"),
                "height": _integer("截图高度(像素)，默认540，范围120-1080"),
                "framing": {
                    "type": "string",
                    "enum": ["current", "target", "all"],
                    "description": "视口取景策略。current 保持当前构图；target 按 target_path 的几何包围盒临时居中；all 临时框选全部可见内容。geometry 审查且提供 target_path 时默认 target，其余默认 current。"
                }
            },
            required=["review_type"],
        ),
        _tool(
            "capture_network",
            description="截取 Houdini 网络编辑器的画面并传给你查看，用于检查节点排布：节点或名称是否重叠、连线是否交叉或穿过节点、新节点是否贴近它所连接的旧节点。适合在 layout_nodes 之后验收，或用户要求查看节点网络时调用。截图时会临时切到目标网络并框选节点，截完恢复用户原来的视图；不修改场景。网络编辑器必须在 Houdini 主窗口内可见且未被其他窗口遮挡。",
            properties={
                "network_path": _string("要截取的网络路径（如 /obj/geo1）。留空则使用网络编辑器当前所在的网络。"),
                "framing": {
                    "type": "string", "enum": ["current", "fit"],
                    "description": "current 直接观察可见网络编辑器，不改变视图，不可与目标路径一起使用。fit 为默认，临时框选目标后恢复。"
                },
                "node_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要框选的节点完整路径列表，必须在同一个网络内。节点多时名称会看不清，建议只传关心的节点；省略则框选整个网络。"
                },
                "output_path": _string("可选：把截图（PNG）另存到该文件路径（如 $HIP/network.png）。")
            },
        ),
        _tool(
            "get_operation_status",
            description="按 request_ref 查询原请求的最新状态，用于超时或响应丢失后的安全恢复。只读取原 receipt，绝不重新执行请求。",
            properties={
                "request_ref": _string("原请求返回的 request_ref")
            },
            required=["request_ref"],
        ),
        _tool(
            "list_operation_receipts",
            description="列出当前进程或当前会话诊断日志中的最新 operation receipts。不会修改 Houdini 场景。",
            properties={
                "limit": _integer("最多返回数量，默认20，范围1-100")
            },
        ),
        _tool(
            "inspect_tool_contract",
            description="读取一个已注册工具的当前真实 schema、模式、runtime、风险和执行语义。不会执行该工具。",
            properties={
                "name": _string("精确工具名")
            },
            required=["name"],
        ),
        _tool(
            "search_tool_contracts",
            description="搜索真实工具契约。load=true 将匹配工具加载到本次运行的下一轮请求；不能在同一响应调用新加载工具。不会执行目标工具。",
            properties={
                "query": _string("名称、描述或标签关键词"),
                "load": _boolean("加载匹配工具供下一轮调用，默认false仅查询合同"),
                "mode": _string("可选模式过滤"),
                "tags": {"type": "array", "items": {"type": "string"}, "description": "必须全部满足的标签"},
                "limit": _integer("最多返回数量，默认20，范围1-100")
            },
        ),
        _tool(
            "read_tool_result",
            description="读取当前用户和会话中归档的大型工具结果，支持 RFC 6901 JSON Pointer 与字符分页。不会执行 Houdini 操作。",
            properties={
                "result_ref": _string("工具返回的 result_ref"),
                "pointer": _string("相对原始工具回执的可选 RFC 6901 JSON Pointer；业务数据通常位于 /result 下，如 /result/parameters；留空读取完整回执"),
                "offset": _integer("字符偏移，默认0"),
                "limit": _integer("本页字符数，默认6000，范围1-16000")
            },
            required=["result_ref"],
        ),
    ]
