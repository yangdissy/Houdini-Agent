"""Bilingual domain anchors for offline skill discovery. No tool permissions here."""
import re

# Each group is required. Prefer specific combinations over a single term.
_RULES = {
    'find_fragile_references': (r'引用|object ?merge|路径|reference', r'断开|断了|断裂|失效|脆弱|丢失|broken|fragile|dangling'),
    'procedural_modeling_guide': (r'程序化建模|程序建模|procedural model',),
    'find_nodes_by_param': (r'哪些节点|搜索节点|找节点|找出|查出|搜出|查找|哪些算子|find|filter|筛选|列出', r'参数|parm|parameter|[a-z][a-z0-9_]*\s*(?:[=<>]|大于|小于|等于|超过|高于|低于|greater than|less than)'),
    'get_parameter_references': (r'引用|依赖|referenc|驱动', r'参数|parm|通道|ch\('),
    'get_node_positions': (r'坐标|二维|positions?', r'节点|编辑器|node'),
    'get_node_inputs': (r'输入[口插端]|input (?:ports?|sockets?|connections?)|接的是谁|连的是谁|上游输入',),
    'get_node_card': (r'端口|port|参数菜单', r'节点类型|参数|接口|type'),
    'list_network_boxes': (r'网络框|网络盒|节点框|节点盒|network ?box',),
    'find_dead_nodes': (r'闲置|废弃|孤立|无用|没用的|没接|没有下游|dead nodes?|orphan(?:ed)?|disconnected|unused',),
    'trace_node_dependencies': (r'下游|分支|downstream|依赖', r'影响|波及|追踪|trace|depend|affected'),
    'analyze_connectivity': (r'连通|孤岛|不相连|互不相连|connectivity|islands?',),
    'analyze_normals': (r'法线|法向|normals?\b|零长度|翻面',),
    'analyze_groups': (r'点组|面组|组名|空组|primitive group|point group',),
    'get_bounding_info': (r'包围盒|边界框|bbox|aabb|bounding box|bounds\b|中心坐标|轴向尺寸|外框尺寸|长宽高|三维尺寸|空间尺寸|空间范围|extents?\b',),
    'analyze_geometry_attribs': (r'点属性|面属性|属性列表|attributes?|几何属性',),
    'compare_attributes': (r'属性|attrib', r'前后|比较|对比|差异|compare|丢失|差集|difference|diff'),
    'find_attribute_references': (r'wrangle|表达式|属性|attrib', r'在读|改名|在用|谁用|哪些.*用|引用位置'),
    'analyze_cook_performance': (r'耗时|卡顿|拖慢|拖累|帧率|最慢|最卡|掉帧|吃时间|拖后腿|性能|花时间|瓶颈|profiling|performance|slow|bottleneck',),
    'cache_node_report': (r'缓存|file ?cache|bgeo|文件|磁盘|盘上', r'存[在盘]|找得到|缺[失帧]|核对|查|检查|路径|帧|输出|时间|missing|exist|frame|disk|gaps?|sequence|path'),
    'setup_cache_pipeline': (r'缓存|file ?cache|cache pipeline',r'设计|版本|分版|搭建|搭一|规划|方案|节点链|setup'),
    'explain_node_error': (r'警告|黄标|报[红错]|红色|warning|节点错误|报黄',),
    'explain_houdini_error': (r'报错|错误|error|invalid',r'文档|手册|帮助|原文|文本|含义|meaning'),
    'inspect_material_assignments': (r'材质|material|/mat/',r'绑|指派|赋予|分配|路径|assign|引用'),
    'inspect_scene_context': (r'\btake\b|场景信息|当前场景概况|场景上下文|scene context',),
    'inspect_lop_stage': (r'/stage|usd|lop|solaris',r'盘点|列出|inspect|分析|层|layers?|相机'),
    'search_houdini_help': (r'帮助页|离线手册|houdini help|帮助文档',),
    'compare_houdini_nodes': (r'区别|有何不同|对比|compare', r'节点|手册|输入|node'),
    'find_node_for_task': (r'什么节点|哪个节点能|找候选|节点名|which node\b',),
    'explain_node_parameters': (r'参数文档|参数说明|哪个旋钮|参数含义|parameter help',),
    'lookup_vex_reference': (r'vex|xyzdist|vex函数',r'签名|重载|overloads?|函数|用法|文档|signature|reference'),
    'lookup_expression_reference': (r'hscript|表达式语法|expression reference',),
    'lookup_attribute_semantics': (r'属性|orient|pscale|attrib', r'语义|文档|表示|含义|类型|优先|meaning'),
    'check_example_compatibility': (r'教程|示例|代码|example',r'支持|兼容|版本|compatib'),
    'lookup_copernicus_reference': (r'copernicus|\bcop\b',r'出处|文档|说明|手册|参考|声明'),
    'setup_pyro_sim': (r'pyro|烟雾|火焰|爆炸|smoke',r'方案|搭建|模拟|流程|设置|setup|simulate|simulation'),
    'setup_render': (r'karma|mantra|渲染', r'设置|搭建|setup|输出配置'),
    'setup_dynamics_sim': (r'\b(?:rbd|vellum|flip|pop)\b|刚体|布料', r'模拟|搭建|设置|setup|simulate'),
    'setup_kinefx_pipeline': (r'kinefx|重定向|骨架|retarget',),
    'setup_heightfield_terrain': (r'高度场|heightfield|侵蚀',),
    'setup_instance_scatter': (r'点实例|实例化|散布|scatter',r'铺|搭|方案|配方|setup'),
    'setup_copernicus_pipeline': (r'copernicus|\bcop\b|贴图通道',r'蓝图|方案|搭|配方|pipeline'),
    'setup_pdg_batch_pipeline': (r'\btops?\b|pdg|wedge',r'批|并行|参数组合|搭|配方|pipeline|parallel|batch'),
    'setup_export_pipeline': (r'alembic|fbx|导出',r'流程|方案|管线|搭建|pipeline'),
    'setup_material_lookdev': (r'materialx|lookdev|材质',r'配方|设计|搭|创建|setup'),
    'design_houdini_parameter_ui': (r'hda|参数',r'控制面板|参数面板|界面设计|命名和分组|parameter ui'),
    'handoff_houdini_network': (r'网络|节点|network',r'接手|交接|handoff'),
    'compare_before_after_network': (r'快照|snapshot',r'前后|修改前|差异|比较|compare'),
    'find_repeated_subgraphs': (r'节点|网络|子图|subgraph',r'重复|功能相同|相同功能|雷同|一模一样|repeated|duplicate'),
    'generalize_network_memory': (r'记忆|笔记|经验',r'提炼|泛化|通用|抽象'),
    'houdini_hip_qc': (r'\bhip\b|场景',r'质检|体检|质量检查|qc'),
    'extract_network_contract': (r'契约|约定|contract',r'提取|抽取|封装|extract'),
    'validate_network_contract': (r'契约|约定|contract',r'验证|检查|满足|validate'),
    'validate_memory_against_scene': (r'记忆|经验',r'核对|验证|是否适用|匹配'),
    'recall_workflow_for_task': (r'记忆|经验',r'重排|候选|借鉴|召回'),
    'explain_network_pattern': (r'上游链|网络结构|节点链',r'解释|为什么|原理'),
    'compare_network_patterns': (r'上游链|网络结构|节点链',r'比较|不同|相同|对比'),
}
_RULES = {key: tuple(re.compile(p, re.I) for p in parts) for key, parts in _RULES.items()}
_IGNORE = re.compile(r'(?:先|暂时?)不(?:执行|动手|运行)|等我发|改成.{0,12}标题|不要调用|不用检查|别碰|暂不操作|暂停操作|暂时不要|等我确认|just (?:say|reply)|do nothing|回复收到|仅回复|只回复|先暂停|翻译|翻成|改写|转述|邮件标题|排成|缩短到|统计字符串|字母.{0,8}出现|换.{0,8}动词|do not (?:use|call) tools|translate\b', re.I)
_DOMAIN = re.compile(r'/(?:obj|stage|mat|out)/|\b(?:sop|vop|vex|houdini|wrangle|pyro|flip|karma|hda|pdg|hip|usd|dop|lop|shelf|bgeo|cook|attrib|geometry|nodes?|sops|mesh|scatter|vdb)\b|节点图|几何体|节点网络|节点参数|节点类型|渲染器|粒子|场景|模拟|拓扑|烟雾|流体|节点链|点云|解算|算子|节点|运算|连线|布线|几何|接线|法线|材质球|属性表|缓存节点', re.I)


_OTHER_DOMAIN = re.compile(
    r'几何学|公路网|路网规划|电路板|firefox|chrome\b|浏览器|手机|家庭路由|地铁|网络指示灯|电子表格|word 文档|home network|browser|spreadsheet', re.I)
_HOST = re.compile(r'/(?:obj|stage|mat|out)/|\b(?:houdini|sop|vex|hip|lop|dop|cop|wrangle|usd|hda)\b', re.I)


def skip_discovery(query):
    text = query[:4096]
    return bool(_IGNORE.search(text) or (_OTHER_DOMAIN.search(text) and not _HOST.search(text)))


def intent_weights(query, available, custom=None):
    text = query.lower()[:4096]
    if skip_discovery(text):
        return None
    weights = {}
    for name in available:
        if len(name) >= 4 and re.search(r'(?<![a-z0-9_])' + re.escape(name.lower()) + r'(?![a-z0-9_])', text):
            weights[name] = 8
        elif name in _RULES and all(p.search(text) for p in _RULES[name]):
            if name == 'analyze_cook_performance' and not (_DOMAIN.search(text) or re.search(
                    r'播放|帧率|时间线|cook|卡顿|运算|profiling|bottleneck', text)):
                continue
            weights[name] = 1.5 * len(_RULES[name])
    # User-defined skills do not need a built-in rule. Use literal, distinctive
    # phrases from their descriptions without treating the descriptions as regex.
    tokens = set(re.findall(r'[a-z][a-z0-9_]{3,}|(?=[\u4e00-\u9fff]{4})[\u4e00-\u9fff]{4}', text))
    for name, description in (custom or {}).items():
        if any(word in description.lower() for word in tokens):
            weights.setdefault(name, 2.0)
    if 'explain_node_error' in weights and re.search(r'节点|/obj/|/stage/|\bnode\b', text):
        weights['explain_node_error'] += 2.0
    if weights:
        return weights
    # Route generic requests via metadata only when a Houdini subject is present.
    return {} if _DOMAIN.search(text) else None
