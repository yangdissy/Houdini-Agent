# 离线回归

在同一机器、同一解释器、同一份脚本下顺序比较两个已审查的本地提交。只读 Git 对象，不切换分支，不包含未提交文件。用独立临时副本和最小子进程环境，禁用 Python socket、外部进程和用户 site，沿用仓库 hou/Qt 桩。只适合可信代码，审计钩子不提供系统级隔离。已测 Windows Python 3.8.16、NumPy 1.24.4、requests 2.32.4。

```powershell
$py = 'C:/rez/rez_2.112.0/Scripts/python.exe'
$run = 'scripts/offline_eval/run.py'
& $py -B -s $run 146876b86b60ad670cec6428abc02a6adbf98566 --cold 20 --rounds 40 --output "$env:TEMP/ha-before.json"
& $py -B -s $run HEAD --cold 20 --rounds 40 --output "$env:TEMP/ha-after.json"
& $py -B -s scripts/offline_eval/compare.py "$env:TEMP/ha-before.json" "$env:TEMP/ha-after.json"
```

报告新建且不覆盖。独立验证者可在两次运行中传相同的 `--holdout <本机合成案例.json>`，格式同 cases.json。先固定题集和标签，再跑基线，保留题面在仓库外。报告仅含指纹、汇总及失败序号。比较器对新增失败任务、命中率下降和错误增加返回非零，耗时、Token 与负载指纹变化需复核。另在无用户数据的隔离副本运行 `python -m pytest -q -rs -m "not houdini_integration"`。

- **统计范围**　project 包含全部跟踪 Python，含测试、脚本和本套件。runtime 包含 houdini_agent、shared、plugins 和两个根启动脚本。package 与 core 分别为 houdini_agent/ 和 houdini_agent/core/。SLOC 统计有代码 Token 的非空行，去掉注释和文档字符串，另列 AST 语句数。重复按去文档字符串后至少 8 条 AST 语句的相同函数体统计，按路径和遍历顺序保留首份，后续重复行取并集。无法识别近似重复。PowerShell 单列非空非 # 行。数据、样式、提示词和文档不算 Python。
- **时间**　冷态为新解释器中导入桩和应用模块至首个双轮回放结束，另列导入与首轮组耗时，不含解释器启动和 Git 提取，未清系统文件缓存。热态在最后一个进程中先预热一次，轮流采样工具暴露、契约检索、技能排序、计数、32 轮历史裁剪和完整双轮回放。裁剪目标 10,000 Token，回放上下文 48,000。毫秒原始样本按最近秩取 P50/P95。
- **准确性**　每步给定模式、中文、目标工具、参数和可选探针。正例检查初始工具及原句检索前五后的可达性。独立向真实权限和策略层提交脚本化调用，适配器只记账。block 检查模式拒绝，cancel 模拟拒绝确认，repair 先漏必填参数再给修正值。误执行统计违规探针到达适配器的次数。每步还要求预算和最后用户消息有效，全步骤通过才算任务成功。另测 Skill Top-1/3 和负例误召回。Token 仅为实际组装的简化消息和工具的应用估算，另列规范化 JSON 字节，不含完整系统提示、生成或重试。结果仅衡量离线路由和受控回放，无法外推模型自主选参、纠错、费用、宿主执行或镜头效果。
