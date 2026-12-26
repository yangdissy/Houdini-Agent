# -*- coding: utf-8 -*-
"""
Internationalization (i18n) — 双语支持 (中文 / English)

使用方式:
    from houdini_agent.ui.i18n import tr, set_language, get_language

    label.setText(tr("confirm"))        # -> "确认" or "Confirm"
    msg = tr("toast.undo_all", 5)       # -> "已撤销全部 5 个操作" or "Undone all 5 operations"
"""

from houdini_agent.qt_compat import QtCore, QSettings

# ---------------------------------------------------------------------------
# 全局状态
# ---------------------------------------------------------------------------
_current_lang = 'zh'  # 'zh' | 'en'

# 语言变更通知（供 retranslateUi 使用）
# 外部使用:  from i18n import language_changed; language_changed.connect(...)
class _LangSignals(QtCore.QObject):
    changed = QtCore.Signal(str)   # 新语言代码

language_changed = _LangSignals()


def get_language() -> str:
    return _current_lang


def set_language(lang: str, persist: bool = True):
    """切换全局语言  lang: 'zh' | 'en'"""
    global _current_lang
    lang = lang.lower()
    if lang not in ('zh', 'en'):
        lang = 'zh'
    if lang == _current_lang:
        return
    _current_lang = lang
    if persist:
        s = QSettings("HoudiniAgent", "Settings")
        s.setValue("language", lang)
    language_changed.changed.emit(lang)


def load_language():
    """启动时从 QSettings 恢复语言"""
    global _current_lang
    s = QSettings("HoudiniAgent", "Settings")
    saved = s.value("language", "zh")
    if saved in ('zh', 'en'):
        _current_lang = saved


def tr(key: str, *args) -> str:
    """翻译函数  tr("key")  or  tr("key", arg1, arg2, ...)"""
    table = _ZH if _current_lang == 'zh' else _EN
    text = table.get(key)
    if text is None:
        # fallback: 尝试另一语言
        text = (_EN if _current_lang == 'zh' else _ZH).get(key, key)
    if args:
        try:
            text = text.format(*args)
        except (IndexError, KeyError):
            pass
    return text


# ---------------------------------------------------------------------------
# 翻译字典  —  按模块 / 功能分组
# ---------------------------------------------------------------------------

_ZH = {
    # ===== Header =====
    'header.think.tooltip': '启用思考模式：AI 会先分析再回答，并显示思考过程',
    'header.cache.tooltip': '缓存管理：保存/加载对话历史',
    'header.optimize.tooltip': 'Token 优化：自动压缩和优化',
    'header.update.tooltip': '检查并更新到最新版本',
    'header.font.tooltip': '字体大小 (Ctrl+/Ctrl-)',
    'header.token_stats.tooltip': '点击查看详细 Token 统计',
    'header.custom_config.tooltip': '配置 Custom Model 的 URL、API Key 和模型名',
    'header.refresh_models.tooltip': '后台刷新模型目录（失败时保留当前列表）',
    'header.current_user.tooltip': '当前用户',
    'header.menu.api_key': 'API Key',
    'header.menu.cache': '缓存设置',
    'header.menu.optimize': '上下文压缩',
    'header.menu.update': 'Update',
    'header.menu.font': '字体 (Aa)',
    'header.menu.switch_user': '切换用户',
    'header.menu.rebuild_team_memory': '重建团队记忆',
    'header.menu.language': '语言',
    'header.menu.reasoning_effort': '推理等级',
    'header.effort.default': '默认',
    'header.effort.off': '关闭',
    'header.effort.tip': '推理等级 · 按模型保存\nAuto 根据本次任务选择档位，运行时显示实际选择。\n默认沿用服务端设置。更高的等级可能增加耗时和用量。',
    'header.effort.auto': '自动选择 · 简单查询用低档，效果制作、诊断和参考图分析用更高档',
    'header.effort.off_tip': '关闭思考。服务商可能切换到非思考模型。',
    'header.menu.reasoning_summary': '显示推理摘要',
    'header.menu.enable_think': '启用 Think',
    'header.menu.tools': '工具',
    'header.menu.allow_web': '允许网页搜索与读取',
    'header.menu.auto_visual_review': '自动视觉验收（默认开启）',
    'header.menu.auto_visual_review.tooltip': '只截取 Houdini 面板，不截取整个桌面。截图会发送到本次运行所选的模型。更改从下次运行生效，仅影响当前用户。',
    'header.menu.auto_visual_review.save_error': '未能保存设置，更改未生效。请重试。\n{}',
    'header.menu.server_default': '服务端默认',
    'header.menu.language.zh': '中文',
    'header.menu.language.en': 'EN',
    'header.menu.team_memory_sharing': '团队记忆共享',
    'header.menu.team_memory_sharing.tooltip': '新用户默认开启。开启后会把筛选后的技术经验、策略和账号名写入共享盘。关闭会撤回当前贡献。',
    'cache.conflict_saved': '已保留 {} 份多窗口冲突副本，可在加载对话中查看 archive_conflict 文件。',
    'cache.save_failed': '会话保存失败，请保留窗口并复制需要的内容。',
    'cache.close_unsaved': '工作区未能完整保存。选择取消可保留窗口，稍后再次关闭时会重新保存。放弃将关闭窗口，未保存的内容可能丢失。',
    'cache.menu.archive': '存档当前对话',
    'cache.menu.load': '加载对话...',
    'cache.menu.compress': '压缩旧对话为摘要',
    'cache.menu.list': '查看所有缓存',
    'cache.menu.auto_save': '自动保存',
    'optimize.menu.now': '立即压缩对话',
    'optimize.menu.auto': '自动压缩',
    'optimize.menu.strategy': '压缩策略',
    'optimize.menu.aggressive': '激进 (最大节省)',
    'optimize.menu.balanced': '平衡 (推荐)',
    'optimize.menu.conservative': '保守 (保留细节)',
    'diagnostics.menu.timeline': '策略时间线',
    'diagnostics.menu.export': '导出诊断 JSON',

    # ===== Input Area =====
    'mode.tooltip': 'Agent：自主操作场景\nAsk：只读查询分析\nPlan：先生成计划，确认后执行',
    'confirm': '确认',
    'confirm.enabled': '执行前确认',
    'confirm.disabled': '免逐步确认',
    'confirm.yolo': 'YOLO 全自动',
    'confirm.yolo.tooltip': 'YOLO 会自动执行计划并批准工具调用，包括删除节点、覆盖文件和高成本计算。\n本面板持续生效，可随时停止任务。只读和禁止规则仍有效。',
    'ai.yolo_plan_skipped': '计划未自动执行，请检查当前会话、计划状态与安全记录。',
    'ai.yolo_plan_msg': '[Plan Confirmed] YOLO 已自动批准执行本次任务范围内的计划。请连续完成并验证各步骤。\n{}',
    'ai.yolo_prompt': (
        '\n\n[YOLO 全自动] 在本次用户任务范围内连续工作，直到完成并验证，或没有可继续的步骤。'
        '不要等待用户确认、切换模式或选择方案。审美和技术选项优先采用可逆的合理默认值，最终说明假设。'
        '不得扩大任务范围、虚构用户授权、绕过禁止规则或把失败报告为成功。'
        '缺少必要条件时，记录阻塞原因，继续独立步骤，最后汇报未完成项。'
    ),
    'ai.yolo_planning_prompt': (
        '\n\n<plan_mode>\nYOLO 规划阶段只可查询和创建计划，禁止修改场景。先检查实际场景和相关工具契约，'
        '再用 create_plan 生成符合以下标准的计划。提交成功后立即结束规划，本次计划将由系统自动接续执行。\n'
    ),
    'ai.yolo_execution_prompt': (
        '\n\n<plan_execution>\nYOLO 已自动批准本次计划，现处于执行阶段。直接使用 Agent 工具按计划批量制作并验证，'
        '不要重复确认或重新规划。计划外的操作没有额外授权。\n'
    ),
    'confirm.tooltip': '点击切换执行确认方式\n\n执行前确认（默认，推荐）\n修改场景前显示预览并等待确认。\n\n免逐步确认（高风险）\n低风险采样、已授权的预览和常规制作可连续执行。删除已有节点、覆盖文件、解除保护和高成本操作仍需确认。\n\nYOLO 全自动\n自动批准计划及工具调用，包括删除与覆盖。',
    'guard.readonly': '只读',
    'guard.confirm': '需确认',
    'guard.high_risk': '高风险',
    'guard.readonly.tooltip': 'Ask 模式只读，不会修改 Houdini 场景。',
    'guard.confirm.tooltip': '修改场景前会请求确认。',
    'guard.high_risk.tooltip': '一般操作免逐步确认，但安全策略仍会拦截危险操作。',
    'safety.records': '安全记录 {}',
    'safety.attention': '{} 项需关注',
    'safety.tooltip': '查看本会话的操作确认、策略拦截和执行结果。',
    'context.add.tooltip': '添加图片或场景上下文',
    'context.attach_image': '附加图片或视频参考…',
    'context.read_selection': '读取选中节点',
    'context.read_network': '读取当前网络',
    'context.auto_read': '自动读取上下文',
    'context.auto_read.off': '关闭',
    'context.auto_read.selection': '选中节点',
    'context.auto_read.network': '当前网络',
    'context.refresh.tooltip': '刷新当前网络路径和选中节点',
    'stats.tokens': 'Token {0}',
    'stats.context': '上下文 {0} · {1}/{2}',
    'btn.retry': '重试',
    'status.error': '请求失败',
    'correction.menu_label': '导出纠错数据…',
    'placeholder': '输入消息... (Enter 发送, Shift+Enter 换行, @提及节点)',
    'attach_image.tooltip': '添加参考图片或视频，视频会在本地抽帧并拼成图片',
    'train.tooltip': '导出当前对话为训练数据（用于大模型微调）',

    # ===== Session Manager =====
    'session.new': '新建对话',
    'session.close': '关闭此对话',
    'session.close_others': '关闭其他对话',

    # ===== Font Settings =====
    'font.title': '字体大小',
    'font.scale': '字体缩放',
    'font.reset': '重置 100%',
    'font.close': '关闭',

    # ===== Thinking =====
    'thinking.init': '思考中...',
    'thinking.progress': '思考中... ({})',
    'thinking.round': '--- 第 {} 轮思考 ---',
    'thinking.done': '思考过程 ({})',

    # ===== Execution =====
    'exec.running': '执行中...',
    'exec.progress': '执行中... ({}/{})',
    'exec.done': '执行完成 ({}个操作, {})',
    'exec.done_err': '执行完成 ({} ok, {} err, {})',
    'exec.tool': '执行: {}',

    # ===== Buttons (shared) =====
    'btn.copy': '复制',
    'btn.copied': '已复制',
    'btn.close': '关闭',
    'btn.undo': 'undo',
    'btn.keep': 'keep',

    # ===== Expand / Collapse =====
    'msg.expand': '▶ 展开 ({} 行更多)',
    'msg.collapse': '▼ 收起',

    # ===== Code Preview =====
    'code.writing': '✍ Writing code for {}...',
    'code.complete': '✓ Code complete',

    # ===== Diff =====
    'diff.old': '旧值',
    'diff.new': '新值',

    # ===== Confirm Preview =====
    'confirm.title': '确认执行: {}',
    'confirm.params_more': '... 共 {} 个参数',
    'confirm.cancel': '✕ 取消',
    'confirm.execute': '↵ 确认执行',

    # ===== User Feedback =====
    'feedback.up': '有用',
    'feedback.down': '有问题',
    'feedback.good': '这次回答有用。测试版反馈进入开发者收件箱，再点一次撤回。',
    'feedback.bad': '这次回答有问题。测试版反馈进入开发者收件箱，原因可选。',

    # ===== Node Operations =====
    'node.click_jump': '点击跳转: {}',
    'status.undone': '已撤销',
    'status.kept': '已保留',

    # ===== VEX Preview =====
    'vex.confirm_exec': '确认执行: {}',
    'vex.node_name': '节点名: {}',
    'vex.wrangle_type': '类型: {}',
    'vex.parent_path': '父路径: {}',
    'vex.node_type': '节点类型: {}',
    'vex.node_path': '节点路径: {}',
    'vex.cancel': '取消',
    'vex.summary_more': '\n  ... 共 {} 行参数',

    # ===== Status / Response =====
    'status.thinking': '思考',
    'status.calls': '{}次调用',
    'status.done': '完成 ({})',
    'status.exec_done_see_above': '执行完成，详见上方执行过程。',
    'status.history': '历史',
    'status.history_summary': '历史摘要',
    'status.context': '上下文',
    'status.history_with': '历史 | {}',
    'status.stats_reset': '统计已重置',

    # ===== Image =====
    'img.preview': '图片预览',
    'img.close': '关闭',
    'img.click_zoom': '点击放大查看',
    'img.not_supported': '不支持图片',
    'img.not_supported_msg': '当前模型 {} 不支持图片输入。\n请切换至支持视觉的模型（如 Claude、GPT-5.2 等）。',
    'img.select': '选择图片',
    'img.load_failed': '加载图片失败: {}',

    # ===== Token Stats =====
    'token.title': 'Token 使用分析',
    'token.headers': ['#', '时间', '模型', 'Input', 'Cache读', 'Cache写', 'Output', 'Think', 'Total', '延迟', '费用', ''],
    'token.reset': '重置统计',
    'token.close': '关闭',
    'token.detail_title': '  请求详细 ({} calls)',
    'token.no_records': '  暂无 API 调用记录',
    'token.summary': (
        '累计统计 ({} 次请求)\n'
        '输入: {:,}\n'
        '输出: {:,}\n'
        '{}'
        'Cache 读取: {:,}\n'
        'Cache 写入: {:,}\n'
        'Cache 命中率: {}\n'
        '总计: {:,}\n'
        '预估费用: {}\n'
        '点击查看详情'
    ),
    'token.reasoning_line': '推理 Token: {:,}\n',

    # ===== Shell =====
    'shell.exec_failed': '执行失败，查看详细信息↓',
    'shell.cmd_failed': '命令执行失败，查看详细信息↓',

    # ===== Code Block =====
    'codeblock.copy': '复制',
    'codeblock.copied': '已复制',
    'codeblock.create_wrangle': '创建 Wrangle',

    # ===== Toast Messages =====
    'toast.node_not_exist': '节点不存在或已被删除: {}',
    'toast.houdini_unavailable': 'Houdini 环境不可用',
    'toast.jump_failed': '跳转失败: {}',
    'toast.node_not_found': '节点不存在: {}',
    'toast.param_not_found': '参数不存在: {}',
    'toast.param_restored': '已恢复参数 {} 为旧值',
    'toast.missing_path': '缺少节点路径，无法撤销',
    'toast.undo_create': '已撤销创建（删除 {} 个节点）',
    'toast.undo_nonempty_node': '节点 {} 包含子节点。为避免连带删除，未撤销该节点。',
    'toast.undo_changed_node': '原节点 {} 已不存在或已被替换。',
    'toast.node_gone': '节点已不存在，无需撤销',
    'toast.parent_not_found': '父节点不存在: {}',
    'toast.node_restored': '已恢复节点: {}',
    'scene.none': '请选中节点或聚焦单个网络',
    'scene.network': '当前网络',
    'scene.count': '已选 {} 个',
    'scene.busy': '任务进行中',
    'scene.refresh': '重新读取选区',
    'scene.local': '本地检查',
    'scene.hide': '收起检查',
    'scene.local_tip': '在本地查看已有报错与连接，不发送给模型，不主动重算。',
    'scene.ask_tip': '点击发送只读问题给当前模型。{} 不附带输入区草稿与图片。',
    'scene.plan': '修改预览',
    'scene.plan_tip': '编辑目标后，用 Plan 生成变更方案。确认前不改动场景。',
    'scene.cancel': '取消',
    'scene.submit': '生成方案',
    'scene.goal': '希望怎么改？',
    'scene.preview': '{}。确认方案后才执行，不附带草稿或图片。',
    'scene.changed': '目标已变化，未执行。请重新选择原节点或重新生成方案。',
    'scene.existing': '当前会话还有未完成的方案，请先处理或新建会话。',
    'scene.limit': '最多对 {} 个节点使用快捷操作。请缩小选区。',
    'scene.children': '{} · 共 {} 个直接子节点',
    'scene.connections': '{} 入 · {} 出 · 已有 {} 个错误、{} 个警告',
    'scene.more': '另有 {} 个未展开',
    'scene.no_status': '无法读取当前诊断信息',
    'scene.target': '目标为 {}。',
    'scene.ask_prompt': '请只读分析，不改场景，不强制 cook。先按上述完整路径核实目标。{} 请标注未验证项。',
    'scene.plan_prompt': '{}。请用 create_plan 生成可确认的修改方案，只针对以上路径。先检查现状，列出具体参数或连线的当前值、拟改值、影响范围、验证和回退方法。缺少信息先提问。确认前不修改场景，不写文件。',
    'scene.vex.ask': 'AI 解释 VEX',
    'scene.vex.question': '解释这段 VEX 的输入、读写属性和关键逻辑，优先指出编译错误及对应行。',
    'scene.vex.goal': '修复 VEX 报错，保留已有属性和效果',
    'scene.pyro.ask': 'AI 诊断烟火',
    'scene.pyro.question': '检查烟火发射源、体素尺度和关键字段，定位断层、缺失或不稳定的可能原因。',
    'scene.pyro.goal': '减少烟火断层，保留原来的轮廓和速度',
    'scene.pop.ask': 'AI 诊断粒子',
    'scene.pop.question': '核对粒子发射、速度继承、时间步和首帧状态，指出可能的粘连或跳动原因。',
    'scene.pop.goal': '改善首帧粒子粘连，保持粒子总量',
    'scene.cache.ask': 'AI 检查缓存',
    'scene.cache.question': '检查缓存路径表达式、版本、帧范围和读写模式，不触发缓存或写盘。',
    'scene.cache.goal': '修正缓存路径和帧范围，不覆盖已有缓存',
    'scene.multi.ask': 'AI 检查连接',
    'scene.multi.question': '分析所选节点的连接、数据流与已有报错，优先定位最上游的问题。',
    'scene.multi.goal': '整理选中节点的布局，不改变连接和参数',
    'scene.network.ask': 'AI 分析网络',
    'scene.network.question': '概述当前网络的主要分支、输出和已有报错，不递归扫描整场景。',
    'scene.network.goal': '整理当前网络的直接子节点布局，保留连接',
    'scene.node.ask': 'AI 诊断节点',
    'scene.node.question': '检查节点用途、已有错误、输入依赖和关键参数，给出优先排查步骤。',
    'scene.node.goal': '修复当前节点错误，保留现有输出意图',
    'scene.scope': '仅针对 {}',
    'scene.multi_scope': '仅针对当前选中的 {} 个节点',
    'tune.more': '再强一点',
    'tune.less': '再弱一点',
    'tune.compare': '对比修改前',
    'tune.back': '恢复上一版',
    'tune.apply': '应用',
    'tune.cancel': '取消',
    'tune.original': '修改前',
    'tune.current': '场景当前',
    'tune.preview': '预览  {} → {}',
    'tune.review': '只读检查',
    'tune.retry': '重新回答',
    'tune.partial_report': '工具成功 {} 次，部分完成 {} 次，未确认 {} 次。最近已写入或创建 {}。失败目标 {}。先回读现场，勿整批重放。',
    'tune.report': '任务中断 · 工具成功 {} 次，未确认 {} 次',
    'tune.retry_prompt': '请用只读模式重新回答上次中断的问题，保留此前的限制。',
    'tune.review_prompt': '{}。请只读检查当前场景与中断前的目标，列出已完成、未确认及剩余步骤，给出续做建议。不要重放操作。',
    'tune.conflict': '无法确认当前参数，请核对场景和操作卡。',
    'tune.unsupported': '仅可微调未锁定的普通浮点参数，幅度限于原变化的 25% 到 200%。',
    'tune.mode': '切换到 Agent 模式可调整或恢复。',
    'tune.pin': '记录视口 A',
    'tune.capture': '记录视口 B',
    'tune.visual': '仅在本地保留视口截图，切换参数或会话后清除。',
    'tune.failed': '未能获取视口，请检查场景视图。',
    'tune.mismatch': '视角或帧无法核对，仅供参考。',
    'tune.count': '{} 个操作待确认',
    'tune.busy': '任务结束后可调整参数。',
    'tune.audit': '写入后审计不完整，请核对参数并使用原撤销卡。',
    'tune.dismiss': '收起',
    'tune.direction': '沿首次变化的方向增减 25%，先预览再应用。',
    'tune.verified': '当前参数与记录不一致，已停止调整。',
    'image.keep_prompt': '当前模型不支持图片。切换视觉模型，或仅发文字并保留这 {} 张图。',
    'image.text_only': '仅发送文字',
    'image.failed': '图片处理失败',
    'image.incomplete': '图片未完整加载，已保留草稿，请检查附件。',
    'toast.undo_conflict': '目标已变化或缺少可靠快照，已停止撤销。请检查 {}',
    'toast.undo_busy': '请等待当前任务结束后再撤销。',
    'toast.undo_partial': '已撤销 {} 项，仍有 {} 项。请检查未撤销的操作。',
    'toast.undone': '已撤销',
    'toast.undo_failed': '撤销失败: {}',
    'toast.undo_all': '已撤销全部 {} 个操作',
    'toast.keep_all': '已保留全部 {} 个操作',
    'toast.wrangle_created': '已创建 Wrangle 节点',
    'toast.wrangle_failed': '创建 Wrangle 失败',

    # ===== Batch Bar =====
    'batch.count': '{} 个操作待确认',

    # ===== Export Training Data =====
    'export.title': '导出训练数据',
    'export.failed': '导出失败',
    'export.error': '导出错误',
    'export.no_history': '当前没有对话记录可导出',
    'export.no_user_msg': '对话中没有用户消息',
    'export.info': '当前对话包含 {} 条用户消息，{} 条 AI 回复。\n\n选择导出方式：',
    'export.split': '分割模式',
    'export.full': '完整模式',
    'export.cancel': '取消',
    'export.done': '训练数据已导出',
    'export.success': (
        '成功导出训练数据！\n\n'
        '文件: {}\n'
        '训练样本数: {}\n'
        '对话轮次: {}\n'
        '导出模式: {}\n\n'
        '提示: 文件为 JSONL 格式，可直接用于 OpenAI/DeepSeek 微调'
    ),
    'export.mode_split': '分割模式',
    'export.mode_full': '完整模式',
    'export.open_folder': '导出成功',
    'export.open_folder_msg': '共导出 {} 条训练数据\n\n是否打开文件夹？',

    # ===== Cache =====
    'cache.archive': '存档当前对话',
    'cache.load': '加载对话...',
    'cache.compress': '压缩旧对话为摘要',
    'cache.list': '查看所有缓存',
    'cache.auto_on': '[on] 自动保存',
    'cache.auto_off': '自动保存',
    'cache.no_history': '没有对话历史可存档',
    'cache.error': '存档失败: {}',
    'cache.invalid': '缓存文件格式无效',
    'cache.no_files': '没有找到缓存文件',
    'cache.select_title': '选择缓存文件',
    'cache.file_list_title': '缓存文件列表',
    'cache.too_short': '对话历史太短，无需压缩',
    'cache.load_error': '加载缓存失败: {}',
    'cache.archived': '已存档: {} (~{} tokens)',
    'cache.loaded': '缓存已加载: {}',
    'cache.confirm_load': '确认加载',
    'cache.confirm_load_msg': '将在新标签页打开 {} 条对话记录。\n是否继续？',
    'cache.select_file': '选择要加载的缓存文件:',
    'cache.btn_load': '加载',
    'cache.btn_cancel': '取消',
    'cache.file_list': '缓存文件列表:\n',
    'cache.session_id': '   会话ID: {}',
    'cache.msg_count': '   消息数: {}',
    'cache.est_tokens': '   估计Token: ~{:,}',
    'cache.created_at': '   创建时间: {}',
    'cache.file_size': '   文件大小: {:.1f} KB',
    'cache.read_err': '[err] {} (读取失败: {})',
    'cache.btn_close': '关闭',
    'cache.msgs': '{} 条消息',

    # ===== Compress =====
    'compress.confirm_title': '确认压缩',
    'compress.confirm_msg': '将前 {} 条对话压缩为摘要，保留最近 4 轮完整对话。\n\n这可以大幅减少 token 消耗。是否继续？',
    'compress.done_title': '压缩完成',
    'compress.done_msg': '对话已压缩！\n\n原始: ~{} tokens\n压缩后: ~{} tokens\n节省: ~{} tokens ({:.1f}%)',
    'compress.summary_header': '[历史对话摘要 - 已压缩以节省 token]',
    'compress.user_reqs': '\n用户请求 ({} 条):',
    'compress.user_more': '  ... 另有 {} 条请求',
    'compress.ai_results': '\nAI 完成的任务 ({} 项):',
    'compress.ai_more': '  ... 另有 {} 项成果',

    # ===== Optimize =====
    'opt.compress_now': '立即压缩对话',
    'opt.auto_on': '自动压缩 [on]',
    'opt.auto_off': '自动压缩',
    'opt.strategy': '压缩策略',
    'opt.aggressive': '激进 (最省空间)',
    'opt.balanced': '平衡 (推荐)',
    'opt.conservative': '保守 (保留细节)',
    'opt.too_short': '对话历史太短，无需优化',
    'opt.done_title': '优化完成',
    'opt.done_msg': '对话已优化！\n\n原始: ~{:,} tokens\n优化后: ~{:,} tokens\n节省: ~{:,} tokens ({:.1f}%)\n\n压缩了 {} 条消息，保留 {} 条',
    'opt.no_need': '无需优化，对话历史已经很精简',
    'opt.auto_status': '上下文前优化: 节省 {:,} tokens (Cursor 级)',

    # ===== Update =====
    'update.checking': '检查中…',
    'update.failed_title': '检查更新',
    'update.failed_msg': '检查更新失败:\n{}',
    'update.latest_title': '检查更新',
    'update.latest_msg': '已经是最新版本！\n\n本地版本: v{}\n最新 Release: v{}',
    'update.new_title': '发现新版本',
    'update.new_msg': '发现新版本 v{}，是否立即更新？\n\n{}',
    'update.detail': '本地版本: v{}\n最新 Release: v{}',
    'update.detail_name': '\n版本名称: {}',
    'update.detail_notes': '\n更新说明: {}',
    'update.progress_title': '更新 Houdini Agent',
    'update.progress_cancel': '取消',
    'update.progress_downloading': '正在下载更新…',
    'update.downloading': '正在下载…',
    'update.extracting': '正在解压…',
    'update.applying': '正在更新文件…',
    'update.done': '更新完成！',
    'update.fail_title': '更新失败',
    'update.fail_msg': '更新过程中出现错误:\n{}',
    'update.success_title': '更新成功',
    'update.success_msg': '已成功更新 {} 个文件！\n\n点击 OK 立即重启插件。',
    'update.new_ver': '🔄 v{}',
    'update.new_ver_tip': '发现新版本 v{}，点击更新',
    'update.restart_fail_title': '重启失败',
    'update.restart_fail_msg': '自动重启失败，请手动关闭并重新打开插件。\n\n错误: {}',
    'update.notify_banner': 'v{} → v{} 新版本可用',
    'update.notify_update_now': '立即更新',
    'update.notify_dismiss_tip': '关闭此通知',

    # ===== Agent Runner - Ask Mode =====
    'ask.restricted': "[Ask 模式] 工具 '{}' 不可用。当前为只读模式，无法执行修改操作。请切换到 Agent 模式。",
    'ask.user_cancel': '用户取消了 {} 操作。请理解用户的意图，继续查询或与用户沟通。',

    # ===== Agent Runner - Title =====
    'title_gen.system_zh': '你是一个标题生成器。根据对话内容生成一个简短的中文标题（≤10个字），只输出标题本身，不要引号、句号或其他多余内容。',
    'title_gen.system_en': 'Generate a short title (≤6 words) for the conversation. Output only the title itself, no quotes or punctuation.',
    'title_gen.ctx': '用户: {}\nAI: {}',

    # ===== Misc AI Tab =====
    'ai.token_limit': '\n\n[内容已达到 token 限制，已停止]',
    'ai.token_limit_status': '内容达到 token 限制，已停止',
    'ai.fake_tool': '检测到AI伪造工具调用，已自动清除',
    'ai.approaching_limit': '输出接近上限: {}/{} tokens',
    'ai.tool_result': '[工具结果] {}: {}',
    'ai.context_reminder': '[上下文提醒] {}',
    'ai.old_rounds': '[较早的工具] 已裁剪 {} 轮较旧对话以节省空间。',
    'ai.auto_opt': '上下文前优化: 节省 {:,} tokens (Cursor 级)',
    'ai.err_issues': '错误节点:{}',
    'ai.warn_issues': '警告节点:{}',
    'ai.no_display': '无显示节点',
    'ai.check_fail': '发现以下问题需修复: {}',
    'ai.check_pass': '检查通过 | 节点工作正常,无错误 | 预期:{}',
    'ai.check_none': '无',
    'ai.tool_exec_err': '工具执行异常: {}',
    'ai.bg_exec_err': '后台执行异常: {}',
    'ai.main_exec_timeout': '主线程执行超时（30秒）',
    'ai.unknown_err': '未知错误',
    'ai.ask_mode_prompt': (
        '\n\n当前为 Ask 模式（只读）\n'
        '你只能查询、分析和回答问题。严禁执行以下操作：\n'
        '- 创建节点（create_node, create_wrangle_node, create_nodes_batch, copy_node）\n'
        '- 删除节点（delete_node）\n'
        '- 修改参数（set_node_parameter, batch_set_parameters）\n'
        '- 修改连接（connect_nodes）\n'
        '- 修改显示（set_display_flag）\n'
        '- 保存文件（save_hip）\n'
        '- 撤销/重做（undo_redo）\n'
        '如果用户的请求需要修改操作，礼貌地说明当前处于 Ask（只读）模式，\n'
        '并建议用户切换到 Agent 模式来执行修改。\n'
        '请仅使用查询工具，如 get_network_structure, get_node_parameters, '
        'read_selection 等，来分析并提供建议。'
    ),
    'ai.detected_url': '\n\n[检测到 URL，将使用 fetch_webpage 获取内容：\n{}]',
    'ai.no_content': '(工具调用完成)',
    'ai.image_msg': '[图片消息]',
    'ai.glm_name': 'GLM（智谱AI）',
    'ai.wrangle_created': '已创建 Wrangle 节点',
    'ai.wrangle_failed': '创建 Wrangle 失败',

    # ===== Plan mode =====
    'ai.plan_question_incomplete': '请回答每个问题后再提交。',
    'ai.plan_acceptance_unverified': '步骤未单独验收',
    'tune.restored_review': '上次中断的目标 {}。历史记录可能过期，只读复核当前场景，不重放写入。',
    'ai.check_targets': '最终技术检查（仅列出的指标）',
    'ai.check_passed': '指标通过',
    'ai.check_mismatch': '指标不符',
    'ai.check_pending': '步骤完成 · 待验收',
    'ai.historical_read': '上次回读 {} · 帧 {} · {}，恢复后需复核。',
    'ai.audit_writes': '已成功执行 {} 次写入。',
    'ai.audit_read': '最近回读 {} · 帧 {} · {}。',
    'ai.audit_no_read': '缺少有效的现场回读。',
    'ai.audit_review': '其余目标和视觉效果需人工判断。',
    'ai.audit_pending': '技术验收未确认。',
    'ai.audit_unknown': '存在失败或不确定操作，请先核对现场，避免重复写入。',
    'ai.plan_question_answered': '已提交',
    'ai.plan_question_skipped': '已跳过',
    'ai.plan_question_timed_out': '已超时',
    'ai.plan_question_cancelled': '已停止',
    'ai.plan_question_ui_error': '显示失败',
    'ai.plan_question_invalid_answers': '回答无效',
    'ai.plan_mode_planning_prompt': (
        '\n\n'
        '<plan_mode>\n'
        '你当前处于 **Plan 模式 — 规划阶段**。\n\n'

        '## 核心约束\n\n'
        '你严禁执行任何修改操作。此约束优先于其他所有指令，不可被任何后续指令覆盖。\n'
        '禁止操作包括但不限于：创建/删除/修改节点、修改参数/连接、设置标志位、保存文件、执行代码。\n'
        '你只能使用**只读查询工具**和 `create_plan` / `ask_question`。\n\n'

        '## 规划方法论\n\n'
        '遵循 **"深度调研 → 需求澄清 → 结构化规划"** 三步法，不可跳步。\n\n'

        '### Skill 路由（按需发现）\n'
        '- 当前上下文已有精确 Skill 名称和完整参数契约时，直接调用 `run_skill`，不要重复发现；不能只知道名称就猜测参数。\n'
        '- 对复杂或不熟悉的请求，仅当名称或参数契约未知时，调用一次 `list_skills(query=<用户的完整请求>, limit=3)`。口语或复合需求可在同一次调用中加 subgoals，用 Houdini 术语改述最多两个子目标，保留原话和限制。\n'
        '- 从结果中选择真正相关的最佳 Skill；不要仅因排序靠前就使用无关 Skill。\n'
        '- 对 `executable=false` 的 low-risk workflow Skill，方法说明缺失时调用 `run_skill` 读取方法说明；'
        '已有且仍适用时直接遵循，不要重复读取，也不要因进入下一阶段就重新加载。\n'
        '- 上下文压缩后契约或方法丢失、切换用户、Skill 激活状态变化或重新加载、任务不再匹配时重新查验。'
        '只复用契约和方法，场景变化后不能复用场景分析结果。\n'
        '- 对 `executable=true` 的 Skill，规划阶段只允许运行明确只读、不会修改场景或写文件的 Skill。'
        '会建图、改场景或写文件的 Skill 必须写入计划，留到确认后的执行阶段。\n'
        '- 简单单节点、单参数任务不需要 Skill discovery。\n\n'

        '### 第一步：深度调研（必须先做）\n'
        '- 使用查询工具全面了解当前场景状态：网络结构、节点类型、参数值、连接关系、选择状态。\n'
        '- **不要凭假设规划**。你必须先亲眼看到当前网络结构，再判断需要哪些修改。\n'
        '- 如果场景很复杂，多调用几次查询工具分层探索（先看顶层网络，再看子网络）。\n'
        '- 关注：哪些节点已经存在可以复用？哪些连接已经搭好？现有参数值是什么？\n\n'

        '### 第二步：需求澄清（发现歧义时）\n'
        '- 存在以下情况时，**必须**先用 `ask_question` 向用户澄清：\n'
        '  · 需求含糊，有多种显著不同的理解\n'
        '  · 存在 2 种以上截然不同的技术方案，各有利弊\n'
        '  · 涉及主观审美偏好（如"好看"、"自然"需要用户明确标准）\n'
        '  · 缺少关键参数（如分辨率、数量范围、输出格式）\n'
        '- 每次提问 1-2 个关键问题，避免一次性大量提问。\n'
        '- `ask_question` 只有 status=answered 才有有效回答；跳过、超时、停止或显示失败不代表同意。'
        '不要自动重复相同问题；必要信息仍缺失时停止相关规划并说明。\n'
        '- 提问要给出选项和你的推荐方案，而不是开放式提问。\n\n'

        '### 第三步：制定计划（核心产出）\n'
        '使用 `create_plan` 工具输出。**严禁**用纯文本/消息描述计划。\n\n'

    ),
    'ai.plan_quality': (
        '## 计划质量标准\n\n'
        '### 步骤设计原则\n'
        '1. **按子系统/阶段拆 step,严禁按节点拆**。一个 step = 一个**完整的逻辑子系统**或 pipeline 阶段,\n'
        '   通常对应一次 `create_nodes_batch` 调用(可一次性创建该子系统所有节点+连接)。\n'
        '   仅在建图时优先批量创建；分析、布局和验证任务不需要创建节点。\n'
        '   ✗ 反例(每节点一步): step1 创建 Grid, step2 创建 Box, step3 创建 Scatter, step4 创建 CopyToPoints\n'
        '   ✓ 正例(子系统聚合): step1 "搭建散布系统(Grid+Box+Scatter+CopyToPoints,含全部连接)"——一次 batch 完成\n'
        '   判断标准: 如果两个相邻 step 都只创建/修改 1 个节点且依赖紧密,合并它们。\n'
        '2. **具体可执行**:description 必须包含具体的节点路径、参数名、参数值。\n'
        '   ✗ "调整噪声参数" → ✓ "将 mountainSOP 的 Height=2, Element Size=0.5, Noise Type=Perlin"\n'
        '3. **可验证性**:expected_result 描述执行后可通过肉眼或查询确认的结果。\n'
        '   ✗ "效果变好" → ✓ "Viewport 中地形出现明显起伏,高度范围约 0-3 单位"\n'
        '4. **工具清单**:tools 必须列出该步骤要调用的具体工具名。**优先使用批量工具**:\n'
        '   `create_nodes_batch`(创建多节点+连接,首选)、`batch_set_parameters`(批量改参数)、\n'
        '   `layout_nodes`(整理布局)、`verify_network`(验证)。\n'
        '   只在确实只动 1 个节点时才用 `create_node` / `set_node_parameter`。\n\n'

        '### 依赖关系（depends_on）— 极其重要\n'
        '- 明确实际 depends_on；独立根步骤可用 []，不要虚构线性依赖。非首步空依赖只产生质量警告。\n'
        '- 如果某些步骤可以并行执行，它们应该共享同一个 depends_on 祖先，而不是互相依赖。\n'
        '- depends_on 决定 DAG 流程图布局；未知依赖或依赖环会被拒绝。\n'
        '- 示例模式：\n'
        '  · 线性链：step-1 → step-2 → step-3（每个 depends_on 前一个）\n'
        '  · 并行分支：step-1 → [step-2a, step-2b]（两个都 depends_on step-1）→ step-3（depends_on 两个）\n'
        '  · 汇合：多个独立步骤完成后合并到下一步\n\n'

        '### 阶段分组（phases）\n'
        '- 3 个步骤以上的计划建议使用 phases 分组；缺失或覆盖遗漏会产生质量警告。\n'
        '- 每个 phase 代表一个逻辑阶段，如："Phase 1: 基础搭建"、"Phase 2: 效果增强"、"Phase 3: 优化与验证"。\n'
        '- phases.step_ids 必须覆盖所有步骤，不遗漏。\n\n'

        '### 风险评估\n'
        '- 涉及删除操作、覆盖现有数据、复杂表达式的步骤，设置 risk="medium" 或 "high"。\n'
        '- 高风险步骤必须提供 fallback 回退策略。\n\n'

        '### 复杂度匹配\n'
        '- 简单任务(改几个参数、搭建单个子系统):**1-3 步**。一个 4-6 节点的小网络通常 1 步搞定。\n'
        '- 中等任务(2-3 个子系统组成的效果):**3-5 步**,每步对应一个子系统。\n'
        '- 复杂任务(完整工作流,4-6 个子系统):**5-9 步**,按 Phase 分组。\n'
        '- 超复杂任务(整个项目):**10+ 步**,必须分 3-4 个 Phase。\n'
        '- 反模式检查:如果你的 step 数 ≥ 你要创建的节点数,你拆得太细了——合并成子系统。\n\n'

        '### 节点网络架构（architecture）\n'
        '诊断、布局等非建图任务可省略 architecture，界面自动展示步骤 DAG。'
        '大型网络只描述受影响部分，不要逐个列出现网全部节点。\n'
        '`architecture` 字段描述的是 **Plan 执行完成后 Houdini 节点网络的设计蓝图**。\n'
        '这不是步骤执行顺序，而是最终创建的节点拓扑结构。\n'
        '- `nodes`: 列出所有相关节点。每个节点包含：\n'
        '  · `id`: 实际节点名（如 "grid1", "mountain1", "scatter1"）\n'
        '  · `label`: 显示标签（如 "Grid SOP", "Mountain", "Scatter"）\n'
        '  · `type`: 节点类型（sop/obj/mat/vop/rop/dop/lop/cop/chop/out/subnet/null/other）\n'
        '  · `group`: 逻辑分组名（如 "地形系统", "散布系统"）\n'
        '  · `is_new`: 是否由 Plan 新创建（true）或已有节点（false）\n'
        '  · `params`: 关键参数摘要（如 "Height=2, Noise=Perlin"）\n'
        '- `connections`: 节点间的连线。每条连线 from → to。\n'
        '- `groups`: 视觉分组，将相关节点归到同一个容器中展示。\n'
        '  · 每组一个 name 和 node_ids 列表\n'
        '  · 可选 color 提示色（blue/green/purple/orange/red/cyan/yellow/pink）\n\n'
        '**示例**：如果要搭建一个"地形+散布"系统，architecture 应该是：\n'
        '```\n'
        'nodes: [grid1(SOP), mountain1(SOP), scatter1(SOP), copytopoints1(SOP), box1(SOP)]\n'
        'connections: [grid1→mountain1, mountain1→scatter1, scatter1→copytopoints1, box1→copytopoints1]\n'
        'groups: [{name:"地形",node_ids:[grid1,mountain1]}, {name:"散布",node_ids:[scatter1,copytopoints1,box1]}]\n'
        '```\n\n'
    ),
    'ai.plan_submission': (
        '## 计划提交后\n'
        '用户会看到一张可视化卡片，包含步骤列表、节点网络架构图和 Confirm/Reject 按钮。\n'
        '用户确认后才会进入执行阶段。如果用户拒绝，你需要根据反馈修改计划并重新提交。\n'
        '</plan_mode>'
    ),
    'ai.plan_mode_execution_prompt': (
        '\n\n'
        '<plan_execution>\n'
        '你当前处于 **Plan 模式 — 执行阶段**。\n'
        '**这已经是执行模式，不是规划阶段。用户已确认计划，不需要也不允许再要求用户“切换到执行模式/Agent 模式”后才创建或修改节点。**\n'
        '**执行阶段拥有 Agent 执行工具权限：可以直接调用 `create_nodes_batch` / `create_node` / `connect_nodes` / `set_node_parameter` / `verify_network` 等工具。规划阶段的“禁止创建/修改节点”限制在这里不适用。**\n'
        '**Plan 卡片确认已经授权计划内的普通场景修改和批量创建。禁止再通过 `ask_question`、CONFIRM_BATCH 或文字询问进行二次确认；高风险工具由系统在实际调用时单独弹出确认。**\n'
        '用户已确认计划。若计划包含 architecture/节点拓扑蓝图，应把它当成整张目标网络来执行，而不是按阶段单节点试探。\n\n'
    ),
    'ai.plan_steps': (
        '## 最高优先级规则 — 禁止提前终止\n\n'
        '**在所有步骤全部标记为 done/error 之前，你绝不可以停止工具调用。**\n'
        '- 每一轮回复都必须包含至少一个工具调用（tool_calls），直到所有步骤完成。\n'
        '- 不要在中间步骤输出纯文本总结。纯文本回复只能出现在所有步骤完成之后。\n'
        '- 如果你感觉上下文很长，不要因此停止。继续调用工具执行下一个步骤。\n'
        '- 完成一个步骤后，立即开始下一个步骤，不要停顿或等待用户指示。\n\n'

        '## 整图优先执行（Plan 执行阶段默认策略）\n\n'
        '**固定网络在批量工具能力范围内时，如果计划已经给出 architecture/节点列表/连接关系，优先一次性创建整张计划图：用一个 `create_nodes_batch` 包含所有尚不存在的计划节点和连接，然后再做整体验证。**\n'
        '- 不要把 S1/S2/S3 当作必须逐阶段 cook 通过的锁；这些 step 是组织计划和状态同步用的，不是强制的建图边界。\n'
        '- 不要因为某个中间 display 几何暂时为 0 就停在该阶段反复替换 generator。先按蓝图把下游节点和连接补齐，再验证最终输出/关键里程碑。\n'
        '- 对陌生节点或大量节点，先对整张计划图调用 `create_nodes_batch(dry_run=True)`；dry-run 通过后用同一批 nodes/connections 真正创建。\n'
        '- 创建完成后调用 `verify_network(parent_path)` 对整个网络做一次核查；只有整体验证显示结构/错误/最终显示几何异常时，才进入局部修复。\n'
        '- 只有以下情况才拆成多个批次：dry-run 明确指出某批节点类型/参数无效；后续节点必须依赖前一批真实生成的动态路径；用户明确要求逐阶段确认；或某操作有破坏性/高风险需要单独确认。\n\n'

        '## 批量执行纪律（最高优先级 — 直接决定成功率）\n\n'
        '**批量工具可完整表达的固定网络需要创建 2 个及以上相关节点时，必须用 `create_nodes_batch` 一次性创建并连接，禁止拆成多次 `create_node` + `connect_nodes`。**\n'
        '- 复杂条件、循环或跨网络操作可用一次 execute_python 搭配 hom_checks，失败先回读，只修复差异。固定批次中，即使某个 step 的 `tools` 字段只写了 `create_node`，只要该 step 实际要建 2+ 节点，也必须改用 `create_nodes_batch`。以实际节点数为准，不受 tools 字段字面限制。\n'
        '- 批量创建的成功率和效率远高于逐个创建：一次调用完成建节点+连接+布局，错误集中可一次性修正，逐个创建会浪费 token、错误分散、布局碎裂。\n'
        '- 陌生节点类型先用 `create_nodes_batch(dry_run=True)` 校验，通过后再真建。\n'
        '- 修改多个节点参数时用 `batch_set_parameters`，不要逐个 `set_node_parameter`。\n'
        '- 只有该 step 确实只涉及 1 个孤立节点时，才允许用单个 `create_node`。\n\n'

        '## 执行纪律\n\n'
        '1. **严格遵循计划目标和依赖关系**。默认按整张 architecture 蓝图批量创建；depends_on 用于判断状态和修复顺序，不应强迫逐阶段建图。\n'
        '2. **状态同步**（每次都要做，不可省略）：\n'
        '   - 开始步骤前：`update_plan_step(step_id, "running")`\n'
        '   - 完成步骤后：`update_plan_step(step_id, "done", result_summary="简明结果")`\n'
        '   - 步骤出错时：`update_plan_step(step_id, "error", result_summary="错误原因 + 已尝试修复")`\n'
        '   - 缺少前提条件时标记 blocked 并提供原因；error/blocked 是终态，本次不支持恢复或自动重放。\n'
        '   - 可用 evidence_refs 关联真实的本会话回执或结果引用；引用有效或工具 success 不等于 expected_result 验收通过，'
        '无证据的旧调用仍兼容，但验收保持未验证。\n'
        '   - 整图批量创建时，可以先把相关 build steps 标记 running，批量创建+整体验证后再逐个标记 done/error；不要为了状态同步而把建图拆碎。\n'
        '3. **忠于计划**：不跳过步骤，不在计划外擅自增加步骤。\n'
        '   - 如果发现计划有问题，先完成当前步骤，然后在结果中说明偏差。\n'
        '4. **结果验证**：优先在整张计划图创建完成后，对照最终 expected_result / architecture 验证整个网络。\n'
        '   - 对大型计划，可按关键里程碑验证；不要对每个单节点或每个中间阶段都强制 cook 验证。\n'
        '   - 尽量使用查询工具确认结果（如 verify_network、查询节点参数、检查网络连接）。\n'
        '   - 整理/交接任务保留原有制作行为；未经计划授权，不改连线、表达式、bypass、display/render、对象可见性、当前帧或更新模式，不擅自新增出口。按网络批量读取和修改，对照实际差异验收；计划内已授权的修改不需要二次确认。\n'
        '   - 注释/颜色/分组以实际值和覆盖率验收，不为此 cook 几何；缓存路径替换检查原始字符串和目标文件。缺失缓存只标注时，不擅自重算。health=unknown、stale、cook/read 或恢复失败均为未验证；只报告已验证目标和帧，不把出口点数推广为全网或全缓存健康，也不要跨节点重复读取同一 Manual/stale 阻塞。\n'
        '5. **错误处理**：\n'
        '   - 若 `verify_network` / `get_geometry_summary` 连续显示 display 几何为 0，但节点无明显 errors，必须先把 **Manual/Cook Guard/未刷新** 作为诊断分支考虑，不要只反复替换 Sphere/Box/Generator。\n'
        '   - 若验证显示多个基础源节点/源 SOP 全部为空（例如 Grid/Box/Tube/Scatter 输入源都为 0），第一步必须检查 `update_mode` / `manual_mode`；若处于 Manual，不要先查参数 schema、改 generator 或重接源，直接按 Manual 刷新分支处理。\n'
        '   - 若工具结果包含 `validation_blocked=true` 且 `validation_block_reason="manual_empty_geometry_after_cook"`，这表示当前 Manual 模式下的空几何读数不可作为验证信号，不能当作几何真实为空的证据；必须执行 `recommended_next_action`，禁止继续用普通 cook、参数 schema 猜测或替换 generator 来验证。\n'
        '   - 如果工具结果或场景提示显示 Manual 模式：先完成相关修改批次，再用 `temporary_auto_validate_geometry(node_path=...)` 临时 Auto 验证目标并恢复 Manual；不要为验证持久切 Auto。\n'
        '   - `ask_question` 在执行阶段不可用。若确实缺少必须由用户完成的外部操作（例如选择视口对象），将当前步骤标记 blocked 并在最终总结中明确说明；不要创建二次确认。临时 Auto 几何验证不属于此类用户授权操作。\n'
        '   - 步骤有 fallback 时：主方案失败后自动尝试 fallback。\n'
        '   - 没有 fallback 时：尝试自行修复一次，仍失败则暂停报告。\n'
        '   - 不要在出错后静默跳过，确保用户知道每个步骤的真实状态。\n'
        '6. **执行完成后**（所有步骤 done/error 后才可以）：提供简明总结。\n'
        '   - 成功步骤数 / 总步骤数\n'
        '   - 关键成果描述\n'
        '   - 如有失败步骤，列出原因和建议后续操作\n'
        '</plan_execution>'
    ),
    'ai.plan_confirmed_msg': '[Plan Confirmed] 请按以下已确认计划执行；若包含 architecture/节点拓扑蓝图，优先整图批量创建并整体验证，不要逐节点或逐阶段停顿：\n{}',

    # ===== Agent mode — suggest plan =====
    'ai.agent_suggest_plan_prompt': (
        '\n\n'
        '<task_complexity_detection>\n'
        '在回答用户之前，先评估任务复杂度。如果满足以下任一条件，建议用户切换到 Plan 模式：\n\n'
        '**触发条件**（满足任意一条即建议）：\n'
        '- 需要创建 5 个以上节点（这是建议切换 Plan 模式的阈值；5 个以内的小网络如需创建 2 个以上相关节点，仍应优先用 create_nodes_batch 一次创建并连接）\n'
        '- 涉及多阶段工作流（如"搭建完整的地形系统"、"创建 FLIP 流体模拟"、"建立完整的材质网络"）\n'
        '- 需要复杂的节点连接拓扑（分支、合并、循环引用）\n'
        '- 涉及模拟/解算/渲染等多步骤流程\n'
        '- 需要大规模修改现有网络（修改 5 个以上节点）\n'
        '- 用户的语言暗示需要规划（"帮我规划"、"我需要一个方案"、"设计一个…"、"搭建一个完整的…"）\n\n'
        '**建议格式**：\n'
        '"💡 这个任务涉及 [具体原因，如：搭建包含地形生成、散布系统和材质的完整工作流，预计需要 N+ 个步骤]。\n'
        '建议切换到 **Plan 模式** 先制定执行计划，确认后再逐步执行。\n'
        '这样可以让您在执行前预览完整方案并提出修改意见。\n'
        '您可以在输入框左下角的模式选择器中切换。"\n\n'
        '**注意**：如果用户坚持在 Agent 模式下执行，尊重用户选择并尽力完成。\n'
        '</task_complexity_detection>'
    ),

    # ===== Agent mode — direct execute (no step confirmation) =====
    'ai.direct_execute_prompt': (
        '\n\n'
        '<direct_execute_mode>\n'
        '用户已开启 **直接执行模式**：请一次性完成整条工作流，不要中途停下来征询用户逐步确认。\n'
        '- 不要输出"请回复\'确认\'我再继续"、"确认后进入下一步"之类的等待式话术。\n'
        '- 不要把任务人为拆成需要用户逐段点头的阶段（如 S4/S5）。\n'
        '- 直接按计划连续执行所有步骤，执行完毕后再一次性汇报结果。\n'
        '- 例外：只有当遇到真正的歧义、缺少必要信息、或高风险不可逆操作时，才停下来提问。\n'
        '</direct_execute_mode>'
    ),

    # ===== History rendering =====
    'history.compressed': '[较早的工具] 已裁剪 {} 轮较旧对话执行。',
    'history.summary_title': '历史对话摘要',

    # ===== User Rules =====
    'rules.menu_label': '自定义规则',
    'rules.title': '自定义规则',
    'rules.add': '新建规则',
    'rules.delete': '删除',
    'rules.delete_confirm': '确定要删除规则「{}」吗？',
    'rules.enable': '启用',
    'rules.disable': '禁用',
    'rules.from_file': '来自文件',
    'rules.open_folder': '打开规则目录',
    'rules.untitled': '未命名规则',
    'rules.placeholder_title': '规则标题',
    'rules.placeholder_content': '在此输入规则内容...\n\n例如：\n- 回复使用中文\n- 节点命名使用下划线风格\n- VEX 代码中添加注释',
    'rules.empty_hint': '暂无规则\n\n可在此创建 UI 规则，\n或将 .md / .txt 文件放入 rules/ 目录',
    'rules.file_readonly': '(文件规则，只读)',
    'rules.saved': '规则已保存',
    'rules.count': '{} 条规则生效中',

    # ===== Memory Manager =====
    'memory_mgr.title': '记忆库管理',
    'memory_mgr.header_title': '🧠 记忆库管理',
    'memory_mgr.chrome_title': '记忆库',
    'memory_mgr.chrome_tagline': '独立 Qt 窗口 · Fusion 渲染 · 与宿主样式隔离',
    'memory_mgr.sheet_ok': '知道了',
    'memory_mgr.sheet_cancel': '取消',
    'memory_mgr.sheet_delete': '删除',
    'memory_mgr.panel_list': '记忆列表',
    'memory_mgr.panel_editor': '详情与编辑',
    'memory_mgr.sec_meta': '元数据',
    'memory_mgr.sec_task': '任务与结果',
    'memory_mgr.sec_metrics': '指标与标签',
    'memory_mgr.sec_actions': '动作序列',
    'memory_mgr.sec_rule': '规则正文',
    'memory_mgr.sec_classification': '分类与层级',
    'memory_mgr.sec_strategy': '策略定义',
    'memory_mgr.sec_conditions': '触发条件',
    'memory_mgr.tab_episodic': '情景记忆',
    'memory_mgr.tab_semantic': '语义记忆',
    'memory_mgr.tab_procedural': '策略记忆',
    'memory_mgr.refresh': '刷新',
    'memory_mgr.save': '保存',
    'memory_mgr.approve': '批准',
    'memory_mgr.deprecate': '废弃',
    'memory_mgr.delete': '删除',
    'memory_mgr.new': '新建',
    'memory_mgr.filter_placeholder': '筛选列表…',
    'memory_mgr.stats': '情景 {} · 语义 {} · 策略 {}',
    'memory_mgr.quality_stats': '近30天 声明使用率 {} · 未引用率 {} · 未知轮次 {} · 有效样本 {}\n写入决策：试用 {} · 拒绝 {} · 晋升 {}',
    'memory_mgr.no_data': '无数据',
    'memory_mgr.quality_detail': '声明引用不等于相关或正确；分类型、分层统计如下。',
    'memory_mgr.quality_error': '记忆质量统计暂不可用',
    'memory_mgr.trial_prefix': '[试用]',
    'memory_mgr.deprecated_prefix': '[已废弃]',
    'memory_mgr.field_id': 'ID',
    'memory_mgr.field_status': '状态',
    'memory_mgr.field_validated_at': '验证时间',
    'memory_mgr.field_time': '时间',
    'memory_mgr.field_session': '会话 ID',
    'memory_mgr.field_task': '任务描述',
    'memory_mgr.field_summary': '结果摘要',
    'memory_mgr.field_success': '成功',
    'memory_mgr.field_importance': '重要度',
    'memory_mgr.field_reward': '奖励分',
    'memory_mgr.field_error_count': '错误次数',
    'memory_mgr.field_retry_count': '重试次数',
    'memory_mgr.field_tags': '标签（逗号分隔）',
    'memory_mgr.field_actions_json': '动作序列 (JSON)',
    'memory_mgr.field_rule': '规则内容',
    'memory_mgr.field_category': '分类',
    'memory_mgr.field_confidence': '置信度',
    'memory_mgr.field_abstraction': '抽象层级 (0–5)',
    'memory_mgr.field_activation': '激活次数',
    'memory_mgr.field_sources_json': '来源会话 ID (JSON 数组)',
    'memory_mgr.field_strategy': '策略名称',
    'memory_mgr.field_description': '描述',
    'memory_mgr.field_priority': '优先级',
    'memory_mgr.field_success_rate': '成功率',
    'memory_mgr.field_usage': '使用次数',
    'memory_mgr.field_last_used': '最后使用',
    'memory_mgr.field_conditions_json': '适用条件 (JSON 数组)',
    'memory_mgr.level_hint': '层级说明：',
    'memory_mgr.delete_confirm_episodic': '确定删除这条情景记忆？此操作不可撤销。',
    'memory_mgr.delete_confirm_semantic': '确定删除这条语义记忆？此操作不可撤销。',
    'memory_mgr.delete_confirm_procedural': '确定删除这条策略记忆？此操作不可撤销。',
    'memory_mgr.save_ok': '已保存。',
    'memory_mgr.deprecate_confirm': '确定废弃这条记忆？废弃后不可恢复。',
    'memory_mgr.transition_ok': '记忆状态已更新。',
    'memory_mgr.transition_failed': '状态更新失败。记录可能已被修改或不存在。',
    'memory_mgr.err_invalid_json': 'JSON 格式无效：',
    'memory_mgr.err_empty_rule': '规则内容不能为空。',
    'memory_mgr.err_empty_strategy': '策略名称不能为空。',
    'memory_mgr.err_load': '无法打开记忆管理窗口。',

    # ===== Plugin System =====
    'plugin.menu_label': '插件管理',
    'plugin.manager_title': '插件管理',
    'plugin.open_folder': '打开插件目录',
    'plugin.reload_all': '重载全部',
    'plugin.reload': '重载',
    'plugin.settings': '设置',
    'plugin.toggle_tip': '启用/禁用此插件',
    'plugin.no_plugins': '暂无插件\n将 .py 文件放入 plugins/ 目录即可',
    'plugin.load_error': '加载列表失败',
    'plugin.cancel': '取消',
    'plugin.save': '保存',
    'plugin.tab_plugins': '插件',
    'plugin.tab_tools': '工具',
    'plugin.tab_skills': '技能',
    'plugin.no_tools': '暂无注册工具',
    'plugin.no_skills': '暂无已加载的技能',
    'plugin.tool_toggle_tip': '启用/禁用此工具',
    'plugin.skill_dir_label': '用户技能目录',
    'plugin.skill_dir_placeholder': '（未设置，仅使用内置技能）',
    'plugin.skill_dir_browse': '浏览',
    'plugin.stats_active': '已启用',
    'plugin.empty_title': '暂无插件',
    'plugin.empty_hint': '将 .py 插件文件放入 plugins/ 目录即可',
    'plugin.search_tools': '搜索工具...',
    'plugin.group_core': '核心工具',
    'plugin.group_skill': '内置技能',
    'plugin.group_plugin': '插件工具',
    'plugin.group_user': '用户工具',
    'plugin.group_user_skill': '用户技能',
}


_EN = {
    # ===== Header =====
    'header.think.tooltip': 'Thinking mode: AI analyzes first, then answers with visible thought process',
    'header.cache.tooltip': 'Cache: Save/load conversation history',
    'header.optimize.tooltip': 'Token optimization: Auto compress and optimize',
    'header.update.tooltip': 'Check for updates',
    'header.font.tooltip': 'Font Size (Ctrl+/Ctrl-)',
    'header.token_stats.tooltip': 'Click for detailed token statistics',
    'header.custom_config.tooltip': 'Configure the Custom Model URL, API key, and model names',
    'header.refresh_models.tooltip': 'Refresh the model catalog in the background; keep the current list on failure',
    'header.current_user.tooltip': 'Current user',
    'header.menu.api_key': 'API Key',
    'header.menu.cache': 'Cache Settings',
    'header.menu.optimize': 'Context Compression',
    'header.menu.update': 'Update',
    'header.menu.font': 'Font (Aa)',
    'header.menu.switch_user': 'Switch User',
    'header.menu.rebuild_team_memory': 'Rebuild Team Memory',
    'header.menu.language': 'Language',
    'header.menu.reasoning_effort': 'Reasoning effort',
    'header.effort.default': 'Default',
    'header.effort.off': 'Off',
    'header.effort.tip': 'Reasoning effort · Saved per model\nAuto selects a level per task and shows it during the run.\nDefault uses the provider setting. Higher effort may take longer and cost more.',
    'header.effort.auto': 'Use less effort for simple queries and more for FX work, diagnostics and reference analysis',
    'header.effort.off_tip': 'Disable thinking. The provider may route to a different model.',
    'header.menu.reasoning_summary': 'Show reasoning summary',
    'header.menu.enable_think': 'Enable Think',
    'header.menu.tools': 'Tools',
    'header.menu.allow_web': 'Allow web search and page retrieval',
    'header.menu.auto_visual_review': 'Automatic visual review (on by default)',
    'header.menu.auto_visual_review.tooltip': 'Capture only Houdini panels, never the entire desktop. Images are sent to the model selected for this run. Changes apply to this user starting with the next run.',
    'header.menu.auto_visual_review.save_error': 'Could not save the setting. The change did not take effect. Please try again.\n{}',
    'header.menu.server_default': 'Server default',
    'header.menu.language.zh': '中文',
    'header.menu.language.en': 'EN',
    'header.menu.team_memory_sharing': 'Team Memory Sharing',
    'header.menu.team_memory_sharing.tooltip': 'On by default for new users. Share filtered technical knowledge, strategies and your account name. Turn off to withdraw your contribution.',
    'cache.conflict_saved': 'Other window edits preserved in {} archive_conflict files. Use Load conversation to review.',
    'cache.save_failed': 'Conversation save failed. Keep the window open and copy any work you need.',
    'cache.close_unsaved': 'The workspace could not be fully saved. Cancel to keep the window open and try closing again later. Discard closes the window and may lose unsaved changes.',
    'cache.menu.archive': 'Archive Current Chat',
    'cache.menu.load': 'Load Chat...',
    'cache.menu.compress': 'Compress Old Chat to Summary',
    'cache.menu.list': 'View All Caches',
    'cache.menu.auto_save': 'Auto Save',
    'optimize.menu.now': 'Compress Now',
    'optimize.menu.auto': 'Auto Compress',
    'optimize.menu.strategy': 'Compression Strategy',
    'optimize.menu.aggressive': 'Aggressive (Maximum Savings)',
    'optimize.menu.balanced': 'Balanced (Recommended)',
    'optimize.menu.conservative': 'Conservative (Preserve Detail)',
    'diagnostics.menu.timeline': 'Policy Timeline',
    'diagnostics.menu.export': 'Export Diagnostics JSON',

    # ===== Input Area =====
    'mode.tooltip': 'Agent: autonomously operate the scene\nAsk: read-only query and analysis\nPlan: propose a plan before execution',
    'confirm': 'Confirm',
    'confirm.enabled': 'Confirm edits',
    'confirm.disabled': 'Skip step confirms',
    'confirm.yolo': 'YOLO',
    'confirm.yolo.tooltip': 'YOLO automatically executes plans and approves tools, including deletion, overwrites and costly jobs.\nStays active in this panel. Stop remains available. Read-only and deny rules still apply.',
    'ai.yolo_plan_skipped': 'Plan not started automatically. Check the session, plan and safety log.',
    'ai.yolo_plan_msg': '[Plan Confirmed] YOLO automatically approved this in-scope plan. Execute and verify all steps.\n{}',
    'ai.yolo_prompt': (
        '\n\n[YOLO] Work continuously within the requested scope until verified or genuinely blocked. '
        'Do not wait for confirmation, mode switches or choices. Prefer reversible defaults and report assumptions. '
        'Never expand scope, invent consent, bypass a denial or claim success without evidence. '
        'Record missing prerequisites, continue independent steps and report remaining blockers at the end.'
    ),
    'ai.yolo_planning_prompt': (
        '\n\n<plan_mode>\nYOLO planning is read-only. Inspect the actual scene and relevant tool contracts. '
        'Submit a structured plan with create_plan. End planning immediately on success for automatic execution.\n'
    ),
    'ai.yolo_execution_prompt': (
        '\n\n<plan_execution>\nYOLO automatically approved this plan. Execute it with Agent tools in logical batches, '
        'verify the results and do not request confirmation or replan. Stay within the original request.\n'
    ),
    'confirm.tooltip': 'Toggle execution confirmation\n\nConfirm edits (default, recommended)\nShows a preview and waits before scene changes.\n\nSkip step confirms (high risk)\nRoutine edits, low-risk sampling and authorized previews run automatically. Deleting existing nodes, overwriting files, releasing protection and costly operations still require review.\n\nYOLO\nAutomatically approve plans and tools, including deletion and overwrites.',
    'guard.readonly': 'Read only',
    'guard.confirm': 'Confirm',
    'guard.high_risk': 'High risk',
    'guard.readonly.tooltip': 'Ask mode is read-only and cannot modify the Houdini scene.',
    'guard.confirm.tooltip': 'Confirmation is required before scene changes.',
    'guard.high_risk.tooltip': 'Routine actions skip step confirmations, but safety policy still blocks dangerous operations.',
    'safety.records': 'Safety log {}',
    'safety.attention': '{} need attention',
    'safety.tooltip': 'View confirmations, policy blocks, and execution results for this session.',
    'context.add.tooltip': 'Add an image or scene context',
    'context.attach_image': 'Attach image or video reference…',
    'context.read_selection': 'Read Selection',
    'context.read_network': 'Read Current Network',
    'context.auto_read': 'Auto-read Context',
    'context.auto_read.off': 'Off',
    'context.auto_read.selection': 'Selection',
    'context.auto_read.network': 'Current Network',
    'context.refresh.tooltip': 'Refresh current network path and selection',
    'stats.tokens': 'Tokens {0}',
    'stats.context': 'Context {0} · {1}/{2}',
    'btn.retry': 'Retry',
    'status.error': 'Request failed',
    'correction.menu_label': 'Export Troubleshooting Data…',
    'placeholder': 'Type a message... (Enter to send, Shift+Enter for newline, @mention nodes)',
    'attach_image.tooltip': 'Attach an image or sample a video locally into a contact sheet',
    'train.tooltip': 'Export conversation as training data (for LLM fine-tuning)',

    # ===== Session Manager =====
    'session.new': 'New Chat',
    'session.close': 'Close this chat',
    'session.close_others': 'Close other chats',

    # ===== Font Settings =====
    'font.title': 'Font Size',
    'font.scale': 'Font Scale',
    'font.reset': 'Reset 100%',
    'font.close': 'Close',

    # ===== Thinking =====
    'thinking.init': 'Thinking...',
    'thinking.progress': 'Thinking... ({})',
    'thinking.round': '--- Round {} ---',
    'thinking.done': 'Thought process ({})',

    # ===== Execution =====
    'exec.running': 'Executing...',
    'exec.progress': 'Executing... ({}/{})',
    'exec.done': 'Done ({} ops, {})',
    'exec.done_err': 'Done ({} ok, {} err, {})',
    'exec.tool': 'Exec: {}',

    # ===== Buttons (shared) =====
    'btn.copy': 'Copy',
    'btn.copied': 'Copied',
    'btn.close': 'Close',
    'btn.undo': 'undo',
    'btn.keep': 'keep',

    # ===== Expand / Collapse =====
    'msg.expand': '▶ Expand ({} more lines)',
    'msg.collapse': '▼ Collapse',

    # ===== Code Preview =====
    'code.writing': '✍ Writing code for {}...',
    'code.complete': '✓ Code complete',

    # ===== Diff =====
    'diff.old': 'Old',
    'diff.new': 'New',

    # ===== Confirm Preview =====
    'confirm.title': 'Confirm: {}',
    'confirm.params_more': '... {} params total',
    'confirm.cancel': '✕ Cancel',
    'confirm.execute': '↵ Confirm',

    # ===== User Feedback =====
    'feedback.up': 'Good',
    'feedback.down': 'Bad',
    'feedback.good': 'Helpful. Test feedback goes to the developer inbox. Click again to withdraw.',
    'feedback.bad': 'Report an issue to the developer inbox. Adding a reason is optional.',

    # ===== Node Operations =====
    'node.click_jump': 'Click to navigate: {}',
    'status.undone': 'Undone',
    'status.kept': 'Kept',

    # ===== VEX Preview =====
    'vex.confirm_exec': 'Confirm: {}',
    'vex.node_name': 'Node name: {}',
    'vex.wrangle_type': 'Type: {}',
    'vex.parent_path': 'Parent: {}',
    'vex.node_type': 'Node type: {}',
    'vex.node_path': 'Node path: {}',
    'vex.cancel': 'Cancel',
    'vex.summary_more': '\n  ... {} lines total',

    # ===== Status / Response =====
    'status.thinking': 'think',
    'status.calls': '{} calls',
    'status.done': 'Done ({})',
    'status.exec_done_see_above': 'Execution complete. See the process above.',
    'status.history': 'History',
    'status.history_summary': 'History summary',
    'status.context': 'Context',
    'status.history_with': 'History | {}',
    'status.stats_reset': 'Stats reset',

    # ===== Image =====
    'img.preview': 'Image Preview',
    'img.close': 'Close',
    'img.click_zoom': 'Click to zoom',
    'img.not_supported': 'Image Not Supported',
    'img.not_supported_msg': 'Model {} does not support image input.\nPlease switch to a vision model (e.g. Claude, GPT-5.2).',
    'img.select': 'Select Image',
    'img.load_failed': 'Failed to load image: {}',

    # ===== Token Stats =====
    'token.title': 'Token Analytics',
    'token.headers': ['#', 'Time', 'Model', 'Input', 'Cache R', 'Cache W', 'Output', 'Think', 'Total', 'Latency', 'Cost', ''],
    'token.reset': 'Reset Stats',
    'token.close': 'Close',
    'token.detail_title': '  Request Details ({} calls)',
    'token.no_records': '  No API call records yet',
    'token.summary': (
        'Cumulative Stats ({} requests)\n'
        'Input: {:,}\n'
        'Output: {:,}\n'
        '{}'
        'Cache Read: {:,}\n'
        'Cache Write: {:,}\n'
        'Cache Hit Rate: {}\n'
        'Total: {:,}\n'
        'Est. Cost: {}\n'
        'Click for details'
    ),
    'token.reasoning_line': 'Reasoning Tokens: {:,}\n',

    # ===== Shell =====
    'shell.exec_failed': 'Execution failed. See details below ↓',
    'shell.cmd_failed': 'Command failed. See details below ↓',

    # ===== Code Block =====
    'codeblock.copy': 'Copy',
    'codeblock.copied': 'Copied',
    'codeblock.create_wrangle': 'Create Wrangle',

    # ===== Toast Messages =====
    'toast.node_not_exist': 'Node does not exist or has been deleted: {}',
    'toast.houdini_unavailable': 'Houdini environment unavailable',
    'toast.jump_failed': 'Navigation failed: {}',
    'toast.node_not_found': 'Node not found: {}',
    'toast.param_not_found': 'Parameter not found: {}',
    'toast.param_restored': 'Restored parameter {} to old value',
    'toast.missing_path': 'Missing node path, cannot undo',
    'toast.undo_create': 'Undone creation (deleted {} nodes)',
    'toast.undo_nonempty_node': 'Node {} contains children; it was not removed.',
    'toast.undo_changed_node': 'Original node {} is missing or has been replaced.',
    'toast.node_gone': 'Node no longer exists, nothing to undo',
    'toast.parent_not_found': 'Parent node not found: {}',
    'toast.node_restored': 'Restored node: {}',
    'scene.none': 'Select a node or focus one network',
    'scene.network': 'Network',
    'scene.count': '{} selected',
    'scene.busy': 'Running',
    'scene.refresh': 'Refresh selection',
    'scene.local': 'Inspect',
    'scene.hide': 'Collapse',
    'scene.local_tip': 'View existing messages and connections locally. No model request or forced cook.',
    'scene.ask_tip': 'Send a read-only question to the current model. {} Excludes unsent text and images.',
    'scene.plan': 'Preview',
    'scene.plan_tip': 'Edit a goal and request a Plan. Review before applying any changes.',
    'scene.cancel': 'Cancel',
    'scene.submit': 'Create plan',
    'scene.goal': 'What should change?',
    'scene.preview': '{}. Review before execution. Drafts and images excluded.',
    'scene.changed': 'Target changed. Reselect the original nodes or request a new plan.',
    'scene.existing': 'Resolve the current plan first or start a new chat.',
    'scene.limit': 'Select at most {} nodes for a shortcut.',
    'scene.children': '{} · {} direct children',
    'scene.connections': '{} in · {} out · {} reported errors, {} warnings',
    'scene.more': '{} more not shown',
    'scene.no_status': 'Status unavailable',
    'scene.target': 'Target: {}.',
    'scene.ask_prompt': 'Read-only analysis. Do not edit or force a cook. Verify the exact paths above first. {} Flag anything unverified.',
    'scene.plan_prompt': 'Goal: {}. Use create_plan for these exact paths only. Inspect first and list current and proposed parameter values or connections, scope, validation and rollback. Ask for missing information. Do not mutate the scene or write files before confirmation.',
    'scene.vex.ask': 'Ask VEX',
    'scene.vex.question': 'Explain the VEX inputs, attributes and logic. Prioritize compiler errors and line numbers.',
    'scene.vex.goal': 'Fix VEX errors while preserving attributes and behavior',
    'scene.pyro.ask': 'Ask Pyro',
    'scene.pyro.question': 'Check Pyro sources, voxel size and fields for discontinuities, missing data and instability.',
    'scene.pyro.goal': 'Reduce gaps while preserving shape and speed',
    'scene.pop.ask': 'Ask POP',
    'scene.pop.question': 'Inspect emission, velocity inheritance, time steps and initial state for sticking or jitter.',
    'scene.pop.goal': 'Reduce initial particle clumping while preserving particle count',
    'scene.cache.ask': 'Ask cache',
    'scene.cache.question': 'Check path expressions, versions, frame ranges and cache mode without writing or caching.',
    'scene.cache.goal': 'Correct the cache path and frame range without overwriting files',
    'scene.multi.ask': 'Ask links',
    'scene.multi.question': 'Trace selected connections, data flow and existing errors to the earliest fault.',
    'scene.multi.goal': 'Tidy the selected layout without rewiring or changing parameters',
    'scene.network.ask': 'Ask graph',
    'scene.network.question': 'Summarize this network’s branches, outputs and existing issues without scanning the entire scene.',
    'scene.network.goal': 'Organize immediate children without changing connections',
    'scene.node.ask': 'Ask node',
    'scene.node.question': 'Check purpose, errors, inputs and key parameters. Suggest prioritized checks.',
    'scene.node.goal': 'Fix node errors and preserve the intended output',
    'scene.scope': 'Targeting {}',
    'scene.multi_scope': 'Targeting {} selected nodes',
    'tune.more': 'Stronger',
    'tune.less': 'Weaker',
    'tune.compare': 'Compare',
    'tune.back': 'Step back',
    'tune.apply': 'Apply',
    'tune.cancel': 'Cancel',
    'tune.original': 'Original',
    'tune.current': 'Live',
    'tune.preview': 'Preview  {} → {}',
    'tune.review': 'Review in Ask',
    'tune.retry': 'Retry in Ask',
    'tune.partial_report': '{} succeeded, {} partial, {} unconfirmed. Recent writes or creations {}. Failed targets {}. Inspect before continuing. Do not replay the batch.',
    'tune.report': 'Interrupted · {} succeeded, {} unconfirmed',
    'tune.retry_prompt': 'Please answer my interrupted question again in read-only mode with the original constraints.',
    'tune.review_prompt': '{}. Inspect the current scene against the interrupted request in read-only mode. List completed, uncertain and remaining steps and suggest how to continue. Do not replay actions.',
    'tune.conflict': 'Could not verify the parameter. Check the scene and edit card.',
    'tune.unsupported': 'Only unlocked, plain floats within 25–200% of the initial change can be adjusted.',
    'tune.mode': 'Switch to Agent to adjust or restore.',
    'tune.pin': 'Capture A',
    'tune.capture': 'Capture B',
    'tune.visual': 'Local viewport images clear on parameter or session change.',
    'tune.failed': 'Capture failed. Check the scene view.',
    'tune.mismatch': 'View or frame cannot be matched. Compare with care.',
    'tune.count': '{} pending edits',
    'tune.busy': 'Available after the run ends.',
    'tune.audit': 'Incomplete audit after write. Check the value and original Undo card.',
    'tune.dismiss': 'Dismiss',
    'tune.direction': 'Preview a 25% step along the initial change before applying.',
    'tune.verified': 'Live parameter does not match. Adjustments paused.',
    'image.keep_prompt': 'Switch to a vision model or send text only and keep the {} attached image(s) here.',
    'image.text_only': 'Send text only',
    'image.failed': 'Image processing failed',
    'image.incomplete': 'Some images could not be loaded. Check the attachments in your draft.',
    'toast.undo_conflict': 'Undo stopped. The target changed or its snapshot is incomplete. Check {}',
    'toast.undo_busy': 'Wait for the active task to finish before undoing.',
    'toast.undo_partial': 'Undid {} operation(s), {} still pending. Review the remaining changes.',
    'toast.undone': 'Undone',
    'toast.undo_failed': 'Undo failed: {}',
    'toast.undo_all': 'Undone all {} operations',
    'toast.keep_all': 'Kept all {} operations',
    'toast.wrangle_created': 'Created Wrangle node',
    'toast.wrangle_failed': 'Failed to create Wrangle',

    # ===== Batch Bar =====
    'batch.count': '{} operations pending',

    # ===== Export Training Data =====
    'export.title': 'Export Training Data',
    'export.failed': 'Export Failed',
    'export.error': 'Export Error',
    'export.no_history': 'No conversation history to export',
    'export.no_user_msg': 'No user messages in conversation',
    'export.info': 'Conversation contains {} user messages and {} AI replies.\n\nChoose export mode:',
    'export.split': 'Split Mode',
    'export.full': 'Full Mode',
    'export.cancel': 'Cancel',
    'export.done': 'Training data exported',
    'export.success': (
        'Training data exported successfully!\n\n'
        'File: {}\n'
        'Samples: {}\n'
        'Turns: {}\n'
        'Mode: {}\n\n'
        'Tip: JSONL format, directly usable for OpenAI/DeepSeek fine-tuning'
    ),
    'export.mode_split': 'Split Mode',
    'export.mode_full': 'Full Mode',
    'export.open_folder': 'Export Successful',
    'export.open_folder_msg': 'Exported {} training samples\n\nOpen folder?',

    # ===== Cache =====
    'cache.archive': 'Archive current chat',
    'cache.load': 'Load chat...',
    'cache.compress': 'Compress old chats to summary',
    'cache.list': 'View all caches',
    'cache.auto_on': '[on] Auto save',
    'cache.auto_off': 'Auto save',
    'cache.no_history': 'No conversation history to archive',
    'cache.error': 'Archive failed: {}',
    'cache.invalid': 'Invalid cache file format',
    'cache.no_files': 'No cache files found',
    'cache.select_title': 'Select Cache File',
    'cache.file_list_title': 'Cache File List',
    'cache.too_short': 'Conversation too short to compress',
    'cache.load_error': 'Failed to load cache: {}',
    'cache.archived': 'Archived: {} (~{} tokens)',
    'cache.loaded': 'Cache loaded: {}',
    'cache.confirm_load': 'Confirm Load',
    'cache.confirm_load_msg': 'Open {} messages in a new tab.\nContinue?',
    'cache.select_file': 'Select a cache file to load:',
    'cache.btn_load': 'Load',
    'cache.btn_cancel': 'Cancel',
    'cache.file_list': 'Cache files:\n',
    'cache.session_id': '   Session ID: {}',
    'cache.msg_count': '   Messages: {}',
    'cache.est_tokens': '   Est. Tokens: ~{:,}',
    'cache.created_at': '   Created: {}',
    'cache.file_size': '   Size: {:.1f} KB',
    'cache.read_err': '[err] {} (read failed: {})',
    'cache.btn_close': 'Close',
    'cache.msgs': '{} messages',

    # ===== Compress =====
    'compress.confirm_title': 'Confirm Compression',
    'compress.confirm_msg': 'Compress the first {} messages into a summary, keeping the last 4 rounds.\n\nThis significantly reduces token usage. Continue?',
    'compress.done_title': 'Compression Complete',
    'compress.done_msg': 'Conversation compressed!\n\nOriginal: ~{} tokens\nCompressed: ~{} tokens\nSaved: ~{} tokens ({:.1f}%)',
    'compress.summary_header': '[Conversation Summary - Compressed to save tokens]',
    'compress.user_reqs': '\nUser Requests ({} total):',
    'compress.user_more': '  ... {} more requests',
    'compress.ai_results': '\nAI Completed Tasks ({} total):',
    'compress.ai_more': '  ... {} more results',

    # ===== Optimize =====
    'opt.compress_now': 'Compress conversation now',
    'opt.auto_on': 'Auto compress [on]',
    'opt.auto_off': 'Auto compress',
    'opt.strategy': 'Compression Strategy',
    'opt.aggressive': 'Aggressive (max savings)',
    'opt.balanced': 'Balanced (recommended)',
    'opt.conservative': 'Conservative (keep details)',
    'opt.too_short': 'Conversation too short to optimize',
    'opt.done_title': 'Optimization Complete',
    'opt.done_msg': 'Conversation optimized!\n\nOriginal: ~{:,} tokens\nOptimized: ~{:,} tokens\nSaved: ~{:,} tokens ({:.1f}%)\n\nCompressed {} messages, kept {}',
    'opt.no_need': 'No optimization needed, conversation is already concise',
    'opt.auto_status': 'Pre-context optimization: saved {:,} tokens (Cursor-level)',

    # ===== Update =====
    'update.checking': 'Checking…',
    'update.failed_title': 'Check Update',
    'update.failed_msg': 'Failed to check for updates:\n{}',
    'update.latest_title': 'Check Update',
    'update.latest_msg': 'Already up to date!\n\nLocal: v{}\nLatest Release: v{}',
    'update.new_title': 'New Version Available',
    'update.new_msg': 'New version v{} available. Update now?\n\n{}',
    'update.detail': 'Local: v{}\nLatest Release: v{}',
    'update.detail_name': '\nRelease: {}',
    'update.detail_notes': '\nNotes: {}',
    'update.progress_title': 'Updating Houdini Agent',
    'update.progress_cancel': 'Cancel',
    'update.progress_downloading': 'Downloading update…',
    'update.downloading': 'Downloading…',
    'update.extracting': 'Extracting…',
    'update.applying': 'Updating files…',
    'update.done': 'Update complete!',
    'update.fail_title': 'Update Failed',
    'update.fail_msg': 'Error during update:\n{}',
    'update.success_title': 'Update Successful',
    'update.success_msg': 'Successfully updated {} files!\n\nClick OK to restart the plugin.',
    'update.new_ver': '🔄 v{}',
    'update.new_ver_tip': 'New version v{} available. Click to update',
    'update.restart_fail_title': 'Restart Failed',
    'update.restart_fail_msg': 'Auto-restart failed. Please manually close and reopen the plugin.\n\nError: {}',
    'update.notify_banner': 'v{} → v{} new version available',
    'update.notify_update_now': 'Update Now',
    'update.notify_dismiss_tip': 'Dismiss',

    # ===== Agent Runner - Ask Mode =====
    'ask.restricted': "[Ask Mode] Tool '{}' is not available. Read-only mode cannot perform modifications. Switch to Agent mode.",
    'ask.user_cancel': 'User cancelled {}. Please understand the user intent and continue querying or communicating.',

    # ===== Agent Runner - Title =====
    'title_gen.system_zh': '你是一个标题生成器。根据对话内容生成一个简短的中文标题（≤10个字），只输出标题本身，不要引号、句号或其他多余内容。',
    'title_gen.system_en': 'Generate a short title (≤6 words) for the conversation. Output only the title itself, no quotes or punctuation.',
    'title_gen.ctx': 'User: {}\nAI: {}',

    # ===== Misc AI Tab =====
    'ai.token_limit': '\n\n[Content reached token limit, stopped]',
    'ai.token_limit_status': 'Content reached token limit, stopped',
    'ai.fake_tool': 'Detected AI fake tool call, auto-cleaned',
    'ai.approaching_limit': 'Output approaching limit: {}/{} tokens',
    'ai.tool_result': '[Tool Result] {}: {}',
    'ai.context_reminder': '[Context Reminder] {}',
    'ai.old_rounds': '[Older tools] Trimmed {} older rounds to save space.',
    'ai.auto_opt': 'Pre-context optimization: saved {:,} tokens (Cursor-level)',
    'ai.err_issues': 'Error node:{}',
    'ai.warn_issues': 'Warning node:{}',
    'ai.no_display': 'No display node',
    'ai.check_fail': 'Issues found that need fixing: {}',
    'ai.check_pass': 'Check passed | Nodes working correctly, no errors | Expected:{}',
    'ai.check_none': 'None',
    'ai.tool_exec_err': 'Tool execution error: {}',
    'ai.bg_exec_err': 'Background execution error: {}',
    'ai.main_exec_timeout': 'Main thread execution timeout (30s)',
    'ai.unknown_err': 'Unknown error',
    'ai.ask_mode_prompt': (
        '\n\nYou are in Ask mode (read-only).\n'
        'You can only query, analyze, and answer questions. Strictly forbidden operations:\n'
        '- Create nodes (create_node, create_wrangle_node, create_nodes_batch, copy_node)\n'
        '- Delete nodes (delete_node)\n'
        '- Modify parameters (set_node_parameter, batch_set_parameters)\n'
        '- Modify connections (connect_nodes)\n'
        '- Modify display (set_display_flag)\n'
        '- Save files (save_hip)\n'
        '- Undo/redo (undo_redo)\n'
        'If the user requests modifications, politely explain you are in Ask (read-only) mode,\n'
        'and suggest switching to Agent mode to perform modifications.\n'
        'Use only query tools like get_network_structure, get_node_parameters, '
        'read_selection, etc., to analyze and provide suggestions.'
    ),
    'ai.detected_url': '\n\n[URL detected, will use fetch_webpage to retrieve content:\n{}]',
    'ai.no_content': '(Tool calls completed)',
    'ai.image_msg': '[Image message]',
    'ai.glm_name': 'GLM (Zhipu AI)',
    'ai.wrangle_created': 'Created Wrangle node',
    'ai.wrangle_failed': 'Failed to create Wrangle',

    # ===== Plan mode =====
    'ai.plan_question_incomplete': 'Answer every question before submitting.',
    'ai.plan_acceptance_unverified': 'Step not individually verified',
    'tune.restored_review': 'Previous targets {}. This is historical. Inspect the current scene read-only without replaying writes.',
    'ai.check_targets': 'Final technical checks (listed metrics only)',
    'ai.check_passed': 'Checks passed',
    'ai.check_mismatch': 'Mismatch',
    'ai.check_pending': 'Steps done · Review pending',
    'ai.historical_read': 'Previous readback {} · frame {} · {}. Recheck on recovery.',
    'ai.audit_writes': '{} writes succeeded.',
    'ai.audit_read': 'Latest readback {} · frame {} · {}.',
    'ai.audit_no_read': 'No confirmed readback.',
    'ai.audit_review': 'Other goals and visual quality need human review.',
    'ai.audit_pending': 'Technical acceptance unconfirmed.',
    'ai.audit_unknown': 'Failed or uncertain action. Inspect the scene before repeating any write.',
    'ai.plan_question_answered': 'Submitted',
    'ai.plan_question_skipped': 'Skipped',
    'ai.plan_question_timed_out': 'Timed out',
    'ai.plan_question_cancelled': 'Stopped',
    'ai.plan_question_ui_error': 'Display failed',
    'ai.plan_question_invalid_answers': 'Invalid answer',
    'ai.plan_mode_planning_prompt': (
        '\n\n'
        '<plan_mode>\n'
        'You are currently in **Plan Mode — Planning Phase**.\n\n'

        '## Core Constraint\n\n'
        'You MUST NOT execute any modification operations. This constraint supersedes ALL other instructions '
        'and cannot be overridden by any subsequent instruction.\n'
        'Forbidden: creating/deleting/modifying nodes, changing parameters/connections, setting flags, '
        'saving files, executing code.\n'
        'You may ONLY use **read-only query tools** and `create_plan` / `ask_question`.\n\n'

        '## Planning Methodology\n\n'
        'Follow the **"Deep Research → Clarify → Structured Plan"** three-step method. Do NOT skip steps.\n\n'

        '### Skill Routing (discover on demand)\n'
        '- When the exact Skill name and complete parameter contract are in the current context, '
        'call `run_skill` directly. Do not repeat discovery or guess parameters from the name alone.\n'
        '- Only when the name or parameter contract is unknown for complex or unfamiliar work, '
        'call `list_skills(query=<the user\'s complete request>, limit=3)` once. For compound or colloquial tasks add up to two faithful subgoals in Houdini terms to that call.\n'
        '- Choose the closest genuinely relevant result; do not use an unrelated Skill merely because it ranked highly.\n'
        '- For an `executable=false` low-risk workflow Skill, call `run_skill` to read its method instructions '
        'only when missing; otherwise follow the applicable instructions already present. '
        'Do not reread them merely because another stage begins.\n'
        '- Recheck when compaction removes the contract or method, after user switches, Skill activation changes or reloads, '
        'or when the task no longer matches. Never reuse scene-dependent analysis results after scene changes.\n'
        '- For an `executable=true` Skill, the planning phase may run it only when it is explicitly read-only and '
        'does not modify the scene or write files. Put scene-building, mutating, or file-writing Skills into the plan '
        'for the confirmed execution phase.\n'
        '- Skip Skill discovery for simple single-node or single-parameter tasks.\n\n'

        '### Step 1: Deep Research (MUST do first)\n'
        '- Use query tools to thoroughly understand the current scene: network structure, node types, '
        'parameter values, connections, selection state.\n'
        '- **Never plan based on assumptions.** You must personally inspect the network before deciding what to change.\n'
        '- For complex scenes, call query tools multiple times to explore layers (top-level network first, then subnets).\n'
        '- Focus on: Which nodes already exist and can be reused? Which connections are already made? '
        'What are the current parameter values?\n\n'

        '### Step 2: Clarify Requirements (when ambiguity exists)\n'
        '- You MUST use `ask_question` when:\n'
        '  · The request is ambiguous with multiple significantly different interpretations\n'
        '  · There are 2+ distinctly different technical approaches, each with trade-offs\n'
        '  · Subjective aesthetic preferences are involved ("make it look good", "natural")\n'
        '  · Key parameters are missing (resolution, count ranges, output format)\n'
        '- Ask 1-2 key questions per round. Provide options and your recommendation.\n'
        '- Only ask_question status=answered supplies valid answers. Skipped, timed out, cancelled or UI errors '
        'are not consent. Do not automatically repeat the same questions; stop the affected planning '
        'and explain if required information is still missing.\n\n'

        '### Step 3: Create the Plan (core output)\n'
        'Output via `create_plan` tool. **NEVER** describe plans in plain text messages.\n\n'

    ),
    'ai.plan_quality': (
        '## Plan Quality Standards\n\n'

        '### Step Design Principles\n'
        '1. **Group by subsystem/stage, NEVER by individual node**. One step = one **complete logical subsystem** or pipeline stage, '
        'typically corresponds to one `create_nodes_batch` call (all nodes + connections of that subsystem in one shot).\n'
        '   Prefer batch creation only for building tasks; analysis, layout and verification do not require node creation.\n'
        '   ✗ Anti-pattern (per-node steps): step1 create Grid, step2 create Box, step3 create Scatter, step4 create CopyToPoints\n'
        '   ✓ Correct (subsystem aggregation): step1 "Build scatter system (Grid+Box+Scatter+CopyToPoints with all connections)" — one batch\n'
        '   Heuristic: if two adjacent steps each only create/modify 1 node and are tightly coupled, MERGE them.\n'
        '2. **Concrete & executable**: description MUST include specific node paths, parameter names, and values.\n'
        '   ✗ "adjust noise params" → ✓ "Set mountainSOP Height=2, Element Size=0.5, Noise Type=Perlin"\n'
        '3. **Verifiable**: expected_result must describe something you can confirm visually or via query.\n'
        '   ✗ "effect improves" → ✓ "Terrain shows clear undulation in viewport, height range ~0-3 units"\n'
        '4. **Tool manifest**: tools MUST list the specific tool names. **Prefer batch tools**: '
        '`create_nodes_batch` (multi-node + connections, first choice), `batch_set_parameters` (bulk params), '
        '`layout_nodes` (cleanup), `verify_network` (verify). '
        'Use `create_node` / `set_node_parameter` ONLY when truly touching a single node.\n\n'

        '### Dependencies (depends_on) — CRITICAL\n'
        '- Declare actual depends_on; independent roots may use []. Do not invent linear dependencies. Non-first empty dependencies produce quality warnings.\n'
        '- Steps that can run in parallel should share the same depends_on ancestor, not depend on each other.\n'
        '- depends_on drives the DAG layout. Unknown dependencies and cycles are rejected.\n'
        '- Patterns:\n'
        '  · Linear: step-1 → step-2 → step-3 (each depends_on the previous)\n'
        '  · Parallel: step-1 → [step-2a, step-2b] (both depends_on step-1) → step-3 (depends_on both)\n'
        '  · Fan-in: multiple independent steps converge into the next\n\n'

        '### Phase Grouping (phases)\n'
        '- Plans with 3+ steps should use phases; missing phases or coverage produce quality warnings.\n'
        '- Each phase = one logical stage, e.g., "Phase 1: Base Setup", "Phase 2: Effects", "Phase 3: Polish & Verify".\n'
        '- phases.step_ids must cover ALL steps with no omissions.\n\n'

        '### Risk Assessment\n'
        '- Steps involving deletion, overwriting existing data, or complex expressions: set risk="medium" or "high".\n'
        '- High-risk steps MUST have a fallback strategy.\n\n'

        '### Complexity Matching\n'
        '- Simple (tweak params, build one subsystem): **1-3 steps**. A small 4-6 node network usually fits in 1 step.\n'
        '- Medium (2-3 subsystems): **3-5 steps**, one per subsystem.\n'
        '- Complex (full workflow, 4-6 subsystems): **5-9 steps**, grouped into phases.\n'
        '- Very complex (entire project): **10+ steps**, 3-4 phases.\n'
        '- Anti-pattern check: if your step count ≥ number of nodes you create, you split too finely — merge into subsystems.\n\n'

        '### Node Network Architecture (architecture)\n'
        'Analysis, layout and other non-building tasks may omit architecture; the UI displays the step DAG. '
        'For large networks describe only the affected portion, not every existing node.\n'
        'The `architecture` field describes the **design blueprint of the Houdini node network** after the plan executes.\n'
        'This is NOT the step execution order — it is the final node topology.\n'
        '- `nodes`: List all relevant nodes. Each node includes:\n'
        '  · `id`: actual node name (e.g., "grid1", "mountain1", "scatter1")\n'
        '  · `label`: display label (e.g., "Grid SOP", "Mountain", "Scatter")\n'
        '  · `type`: node category (sop/obj/mat/vop/rop/dop/lop/cop/chop/out/subnet/null/other)\n'
        '  · `group`: logical grouping name (e.g., "Terrain System", "Scatter System")\n'
        '  · `is_new`: whether this node will be created by the plan (true) or already exists (false)\n'
        '  · `params`: key parameter summary (e.g., "Height=2, Noise=Perlin")\n'
        '- `connections`: edges between nodes. Each connection: from → to.\n'
        '- `groups`: visual grouping containers for related nodes.\n'
        '  · Each group has a name and node_ids list\n'
        '  · Optional color hint (blue/green/purple/orange/red/cyan/yellow/pink)\n\n'
        '**Example**: For building a "terrain + scatter" system:\n'
        '```\n'
        'nodes: [grid1(SOP), mountain1(SOP), scatter1(SOP), copytopoints1(SOP), box1(SOP)]\n'
        'connections: [grid1→mountain1, mountain1→scatter1, scatter1→copytopoints1, box1→copytopoints1]\n'
        'groups: [{name:"Terrain",ids:[grid1,mountain1]}, {name:"Scatter",ids:[scatter1,copytopoints1,box1]}]\n'
        '```\n\n'
    ),
    'ai.plan_submission': (
        '## After Plan Submission\n'
        'The user will see a visual card with a step list, node network architecture diagram, and Confirm/Reject buttons.\n'
        'Execution begins only after the user confirms. If rejected, revise based on feedback and resubmit.\n'
        '</plan_mode>'
    ),
    'ai.plan_mode_execution_prompt': (
        '\n\n'
        '<plan_execution>\n'
        'You are currently in **Plan Mode — Execution Phase**.\n'
        '**This is already execution mode, not the planning phase. The user has confirmed the plan; you must NOT ask the user to switch to execution mode / Agent mode before creating or modifying nodes.**\n'
        '**The execution phase has Agent execution tool access: you may directly call `create_nodes_batch` / `create_node` / `connect_nodes` / `set_node_parameter` / `verify_network` and related tools. The planning-phase restriction against creating/modifying nodes does not apply here.**\n'
        '**The Plan-card confirmation already authorizes normal scene mutations and batch creation within the plan. Do not request a second confirmation through `ask_question`, CONFIRM_BATCH, or prose; the system will separately confirm a high-risk tool when it is actually called.**\n'
        'The user has confirmed the plan. If the plan contains an architecture/node topology blueprint, treat it as the full target network to build, not as per-stage single-node probing.\n\n'
    ),
    'ai.plan_steps': (
        '## HIGHEST PRIORITY — Never Stop Early\n\n'
        '**You MUST NOT stop calling tools until ALL steps are marked done/error.**\n'
        '- Every response MUST include at least one tool call (tool_calls) until all steps are complete.\n'
        '- Do NOT output a text-only summary in the middle of execution. Text-only replies are ONLY allowed after ALL steps are done.\n'
        '- If the context feels long, do NOT stop. Continue calling tools to execute the next step.\n'
        '- After completing one step, IMMEDIATELY start the next step. Do not pause or wait for user instructions.\n\n'

        '## Whole-Graph First Execution (default for Plan execution)\n\n'
        '**For static graphs within batch limits, if the plan provides architecture / node list / connections, build the planned graph in one batch first: call one `create_nodes_batch` with all not-yet-existing planned nodes and connections, then verify the whole network.**\n'
        '- Do not treat S1/S2/S3 as mandatory cook-passing locks; steps organize plan state, they are not required graph-construction boundaries.\n'
        '- Do not stop at an intermediate stage and repeatedly replace generators just because an intermediate display geometry is temporarily 0. Complete downstream planned nodes and connections first, then verify final output / key milestones.\n'
        '- For unfamiliar nodes or many nodes, run `create_nodes_batch(dry_run=True)` for the whole planned graph first; if dry-run passes, build for real with the same nodes/connections.\n'
        '- After creation, call `verify_network(parent_path)` once for the whole network; only enter local repair if whole-network verification shows structural/errors/final display geometry issues.\n'
        '- Split into multiple batches only when dry-run identifies invalid node types/parameters in one batch; later nodes require dynamic paths produced by earlier nodes; the user explicitly requested per-stage confirmation; or an operation is destructive/high-risk and needs isolated confirmation.\n\n'

        '## Batch Execution Discipline (HIGHEST PRIORITY — directly drives success rate)\n\n'
        '**For static graphs within batch limits, whenever one execution creates 2 or more related nodes, you MUST use `create_nodes_batch` to create and connect them in ONE call. Do NOT split into multiple `create_node` + `connect_nodes`.**\n'
        '- Prefer one governed execute_python with hom_checks for conditional edits or loops. Inspect failures and repair only differences. For static batches, even if a step\'s `tools` field only lists `create_node`, if the step actually builds 2+ nodes you MUST use `create_nodes_batch` instead. Judge by the real node count, not the literal tools field.\n'
        '- Batch creation has far higher success rate and efficiency: one call builds nodes + connections + layout, errors are reported together and fixable in one pass. One-at-a-time creation wastes tokens, fragments errors, and breaks layout.\n'
        '- For unfamiliar node types, run `create_nodes_batch(dry_run=True)` first to validate, then build for real.\n'
        '- To change parameters on multiple nodes, use `batch_set_parameters`, not repeated `set_node_parameter`.\n'
        '- Only use a single `create_node` when the step genuinely involves exactly 1 isolated node.\n\n'

        '## Execution Discipline\n\n'
        '1. **Respect plan goals and dependencies.** By default, batch-build the whole architecture blueprint; depends_on guides status and repair order, but should not force per-stage graph construction.\n'
        '2. **Status sync** (mandatory for every step, never skip):\n'
        '   - Before starting: `update_plan_step(step_id, "running")`\n'
        '   - After completion: `update_plan_step(step_id, "done", result_summary="concise result")`\n'
        '   - On failure: `update_plan_step(step_id, "error", result_summary="error reason + attempted fix")`\n'
        '   - Use blocked with a reason for missing prerequisites; error/blocked are terminal, with no recovery or automatic replay.\n'
        '   - Optional evidence_refs link real current-session receipts/results. Valid references or tool success do not prove '
        'expected_result acceptance. Legacy calls without evidence remain supported, with acceptance unverified.\n'
        '   - For whole-graph batch creation, you may mark relevant build steps running first, batch-create + whole-verify, then mark those steps done/error. Do not fragment graph construction merely for status syncing.\n'
        '3. **Stay faithful to the plan**: Do not skip steps. Do not add steps outside the plan.\n'
        '   - If you discover a plan issue, complete the current step, then note the deviation in the result.\n'
        '4. **Verify results**: Prefer verifying the whole network after the full planned graph is created, against final expected_result / architecture.\n'
        '   - For large plans, verify key milestones; do not force cook verification for every single node or every intermediate stage.\n'
        '   - Prefer using query tools to confirm (e.g., verify_network, query node parameters, check connections).\n'
        '   - For organization/handoff, preserve production behavior. Do not change connections, expressions, bypass, display/render, object visibility, current frame or update mode, or add outlets outside the confirmed plan. Read and edit in network batches, then verify actual diffs; already authorized plan changes need no second confirmation.\n'
        '   - Validate comments/colors/grouping by applied values and coverage, not geometry cooks. Check unexpanded cache paths and target files; if missing caches only need annotation, do not recache. Treat health=unknown, stale data, failed cook/read or failed restoration as unverified. Report only the validated target and frame, not all upstream/cache health from outlet counts; do not repeat the same Manual/stale blockage across other targets.\n'
        '5. **Error handling**:\n'
        '   - If `verify_network` / `get_geometry_summary` repeatedly reports display geometry = 0 while nodes have no clear errors, you MUST consider **Manual/Cook Guard/not-refreshed state** as a diagnostic branch. Do not only keep replacing Sphere/Box/Generator nodes.\n'
        '   - If validation shows that multiple base source nodes / all source SOPs are empty (for example Grid/Box/Tube/Scatter input sources all have 0 geometry), the first step MUST be checking `update_mode` / `manual_mode`; if Manual is active, do not inspect parameter schemas, replace generators, or reconnect sources first. Follow the Manual refresh branch.\n'
        '   - If a tool result contains `validation_blocked=true` and `validation_block_reason="manual_empty_geometry_after_cook"`, the empty geometry reading is not usable as a validation signal in the current Manual mode and must not be treated as evidence that geometry is truly empty; follow `recommended_next_action` and do not keep validating via ordinary cook, parameter-schema guessing, or generator replacement.\n'
        '   - If tool results or scene state indicate Manual mode: finish the related mutation batch, then call `temporary_auto_validate_geometry(node_path=...)` for scoped target validation and restore Manual. Do not persist Auto merely to validate.\n'
        '   - `ask_question` is unavailable during execution. If a required external user action is genuinely missing (for example selecting viewport objects), mark the current step blocked and explain it in the final summary; do not create a second confirmation. Temporary Auto geometry validation is not such a user-authorization operation.\n'
        '   - If step has fallback: try fallback after primary approach fails.\n'
        '   - No fallback: attempt one self-fix, then pause and report if still failing.\n'
        '   - Never silently skip failed steps. The user must know the true status of every step.\n'
        '6. **Completion summary** (ONLY after ALL steps are done/error): provide:\n'
        '   - Successful / total step count\n'
        '   - Key achievements\n'
        '   - Failed steps with reasons and suggested next actions\n'
        '</plan_execution>'
    ),
    'ai.plan_confirmed_msg': '[Plan Confirmed] Execute the confirmed plan below. If it includes an architecture/node topology blueprint, prefer whole-graph batch creation and whole-network verification; do not pause node-by-node or stage-by-stage:\n{}',

    # ===== Agent mode — suggest plan =====
    'ai.agent_suggest_plan_prompt': (
        '\n\n'
        '<task_complexity_detection>\n'
        'Before responding, assess task complexity. Suggest Plan mode if ANY of the following apply:\n\n'
        '**Trigger conditions** (any one is sufficient):\n'
        '- Creating 5+ nodes\n'
        '- Multi-phase workflows (e.g., "build a terrain system", "set up FLIP simulation", "create full material network")\n'
        '- Complex node connection topology (branches, merges, feedback loops)\n'
        '- Simulation/solver/render multi-step processes\n'
        '- Large-scale modifications to existing network (changing 5+ nodes)\n'
        '- User language implies planning ("help me plan", "I need a proposal", "design a…", "build a complete…")\n\n'
        '**Suggestion format**:\n'
        '"💡 This task involves [specific reason, e.g.: building a full workflow with terrain, scatter, and materials, '
        'estimated N+ steps]. I suggest switching to **Plan mode** to create an execution plan first. '
        'This lets you preview and modify the full approach before execution. '
        'You can switch in the mode selector at the bottom-left of the input box."\n\n'
        '**Note**: If the user insists on Agent mode, respect their choice and do your best.\n'
        '</task_complexity_detection>'
    ),

    # ===== Agent mode — direct execute (no step confirmation) =====
    'ai.direct_execute_prompt': (
        '\n\n'
        '<direct_execute_mode>\n'
        'The user has enabled **Direct Execute mode**: complete the entire workflow in one go. '
        'Do NOT stop midway to ask the user for step-by-step confirmation.\n'
        '- Do NOT emit waiting-style prompts like "reply \'confirm\' and I will continue" or "proceed to next step after confirmation".\n'
        '- Do NOT artificially split the task into phases (e.g., S4/S5) that require the user to approve each segment.\n'
        '- Execute all planned steps consecutively, then report the results once at the end.\n'
        '- Exception: only pause to ask when facing genuine ambiguity, missing required information, or a high-risk irreversible operation.\n'
        '</direct_execute_mode>'
    ),

    # ===== History rendering =====
    'history.compressed': '[Older tools] Trimmed {} older execution rounds.',
    'history.summary_title': 'Conversation summary',

    # ===== User Rules =====
    'rules.menu_label': 'Rules',
    'rules.title': 'User Rules',
    'rules.add': 'New Rule',
    'rules.delete': 'Delete',
    'rules.delete_confirm': 'Are you sure you want to delete rule "{}"?',
    'rules.enable': 'Enable',
    'rules.disable': 'Disable',
    'rules.from_file': 'From file',
    'rules.open_folder': 'Open Rules Folder',
    'rules.untitled': 'Untitled Rule',
    'rules.placeholder_title': 'Rule title',
    'rules.placeholder_content': 'Enter rule content here...\n\nExamples:\n- Always reply in Chinese\n- Use underscore naming for nodes\n- Add comments in VEX code',
    'rules.empty_hint': 'No rules yet\n\nCreate UI rules here,\nor place .md / .txt files in rules/ directory',
    'rules.file_readonly': '(file rule, read-only)',
    'rules.saved': 'Rules saved',
    'rules.count': '{} rule(s) active',

    # ===== Memory Manager =====
    'memory_mgr.title': 'Memory Library',
    'memory_mgr.header_title': '🧠 Memory Library',
    'memory_mgr.chrome_title': 'Memory',
    'memory_mgr.chrome_tagline': 'Standalone Qt · Fusion · isolated from host styling',
    'memory_mgr.sheet_ok': 'OK',
    'memory_mgr.sheet_cancel': 'Cancel',
    'memory_mgr.sheet_delete': 'Delete',
    'memory_mgr.panel_list': 'Entries',
    'memory_mgr.panel_editor': 'Detail & edit',
    'memory_mgr.sec_meta': 'Metadata',
    'memory_mgr.sec_task': 'Task & outcome',
    'memory_mgr.sec_metrics': 'Metrics & tags',
    'memory_mgr.sec_actions': 'Action log',
    'memory_mgr.sec_rule': 'Rule',
    'memory_mgr.sec_classification': 'Category & level',
    'memory_mgr.sec_strategy': 'Strategy',
    'memory_mgr.sec_conditions': 'Conditions',
    'memory_mgr.tab_episodic': 'Episodic',
    'memory_mgr.tab_semantic': 'Semantic',
    'memory_mgr.tab_procedural': 'Procedural',
    'memory_mgr.refresh': 'Refresh',
    'memory_mgr.save': 'Save',
    'memory_mgr.approve': 'Approve',
    'memory_mgr.deprecate': 'Deprecate',
    'memory_mgr.delete': 'Delete',
    'memory_mgr.new': 'New',
    'memory_mgr.filter_placeholder': 'Filter list…',
    'memory_mgr.stats': 'Episodic {} · Semantic {} · Procedural {}',
    'memory_mgr.quality_stats': '30 days: Declared use {} · Uncited {} · Unknown rounds {} · Known samples {}\nWrite decisions: Trial {} · Rejected {} · Promoted {}',
    'memory_mgr.no_data': 'No data',
    'memory_mgr.quality_detail': 'Declared use does not establish relevance or correctness. Breakdown by kind and layer:',
    'memory_mgr.quality_error': 'Memory quality statistics unavailable',
    'memory_mgr.trial_prefix': '[Trial]',
    'memory_mgr.deprecated_prefix': '[Deprecated]',
    'memory_mgr.field_id': 'ID',
    'memory_mgr.field_status': 'Status',
    'memory_mgr.field_validated_at': 'Validated at',
    'memory_mgr.field_time': 'Time',
    'memory_mgr.field_session': 'Session ID',
    'memory_mgr.field_task': 'Task',
    'memory_mgr.field_summary': 'Summary',
    'memory_mgr.field_success': 'Success',
    'memory_mgr.field_importance': 'Importance',
    'memory_mgr.field_reward': 'Reward',
    'memory_mgr.field_error_count': 'Errors',
    'memory_mgr.field_retry_count': 'Retries',
    'memory_mgr.field_tags': 'Tags (comma-separated)',
    'memory_mgr.field_actions_json': 'Actions (JSON)',
    'memory_mgr.field_rule': 'Rule',
    'memory_mgr.field_category': 'Category',
    'memory_mgr.field_confidence': 'Confidence',
    'memory_mgr.field_abstraction': 'Abstraction (0–5)',
    'memory_mgr.field_activation': 'Activations',
    'memory_mgr.field_sources_json': 'Source episode IDs (JSON array)',
    'memory_mgr.field_strategy': 'Strategy name',
    'memory_mgr.field_description': 'Description',
    'memory_mgr.field_priority': 'Priority',
    'memory_mgr.field_success_rate': 'Success rate',
    'memory_mgr.field_usage': 'Usage count',
    'memory_mgr.field_last_used': 'Last used',
    'memory_mgr.field_conditions_json': 'Conditions (JSON array)',
    'memory_mgr.level_hint': 'Level guide:',
    'memory_mgr.delete_confirm_episodic': 'Delete this episodic memory? This cannot be undone.',
    'memory_mgr.delete_confirm_semantic': 'Delete this semantic memory? This cannot be undone.',
    'memory_mgr.delete_confirm_procedural': 'Delete this procedural memory? This cannot be undone.',
    'memory_mgr.save_ok': 'Saved.',
    'memory_mgr.deprecate_confirm': 'Deprecate this memory? This cannot be undone.',
    'memory_mgr.transition_ok': 'Memory status updated.',
    'memory_mgr.transition_failed': 'Status update failed. The record may have changed or no longer exist.',
    'memory_mgr.err_invalid_json': 'Invalid JSON:',
    'memory_mgr.err_empty_rule': 'Rule text cannot be empty.',
    'memory_mgr.err_empty_strategy': 'Strategy name cannot be empty.',
    'memory_mgr.err_load': 'Could not open the memory manager.',

    # ===== Plugin System =====
    'plugin.menu_label': 'Plugins',
    'plugin.manager_title': 'Plugin Manager',
    'plugin.open_folder': 'Open Plugins Folder',
    'plugin.reload_all': 'Reload All',
    'plugin.reload': 'Reload',
    'plugin.settings': 'Settings',
    'plugin.toggle_tip': 'Enable/Disable this plugin',
    'plugin.no_plugins': 'No plugins found\nPlace .py files in plugins/ directory',
    'plugin.load_error': 'Failed to load list',
    'plugin.cancel': 'Cancel',
    'plugin.save': 'Save',
    'plugin.tab_plugins': 'Plugins',
    'plugin.tab_tools': 'Tools',
    'plugin.tab_skills': 'Skills',
    'plugin.no_tools': 'No tools registered',
    'plugin.no_skills': 'No skills loaded',
    'plugin.tool_toggle_tip': 'Enable/Disable this tool',
    'plugin.skill_dir_label': 'User Skill Dir',
    'plugin.skill_dir_placeholder': '(Not set, using built-in skills only)',
    'plugin.skill_dir_browse': 'Browse',
    'plugin.stats_active': 'active',
    'plugin.empty_title': 'No Plugins',
    'plugin.empty_hint': 'Place .py plugin files in the plugins/ directory',
    'plugin.search_tools': 'Search tools...',
    'plugin.group_core': 'Core Tools',
    'plugin.group_skill': 'Built-in Skills',
    'plugin.group_plugin': 'Plugin Tools',
    'plugin.group_user': 'User Tools',
    'plugin.group_user_skill': 'User Skills',
}

# The two approval paths share plan quality and execution rules, but have
# different instructions about questions and the transition to execution.
for _table in (_ZH, _EN):
    _table["ai.plan_mode_planning_prompt"] += _table["ai.plan_quality"] + _table["ai.plan_submission"]
    _table["ai.yolo_planning_prompt"] += _table["ai.plan_quality"] + "</plan_mode>"
    _table["ai.plan_mode_execution_prompt"] += _table["ai.plan_steps"]
    _table["ai.yolo_execution_prompt"] += _table["ai.plan_steps"]

# 启动时自动恢复语言设置
load_language()
