# 离线 hython 宿主基准

在待测工作树的根目录运行。需要 Git、普通 Python 3.8+、本机 Houdini 和许可。可只传一个 hython 路径。

```powershell
$bins = '20.0.688','21.0.596','19.5.493','20.5.684' | ForEach-Object {
    "C:\Program Files\Side Effects Software\Houdini $_\bin\hython.exe"
}
python -B tests/integration/run_host_benchmark.py @bins
```

脚本顺序启动独立进程，每次限制两个 Houdini 线程，沿用项目隔离器创建临时偏好和空场景。不要在已打开的 Houdini 里运行子脚本。按传入顺序查看输出目录下的编号子目录。每次运行保留本地 `report.json`、`synthetic.hip` 和 `comparison.png`，失败时另存隔离器日志。报告含本机路径，请勿提交。

## 复测与判读

- 使用同机、同一 Houdini 构建、相同脚本和干净工作树。记录 HEAD 与加载的模块路径。通过现有集成测试的 `_runtime` 和 `_run` 调用主线程执行器、MCP 工具分发和真实 HOM。UI 回调使用测试替身，未覆盖模型、Qt 事件循环、农场或生产镜头。
- 默认 Manual 下先测新连线的 box → null。若 `cook_node` 报成功但仍脏或点数不为 8，打印警告。加 `--strict` 使此已知问题也触发非零退出。其余断言失败均返回非零。
- 显式 Auto 下逐次改变 box 比例，检查 8 点、6 面、包围盒和连接。前 5 次预热，`edit_ms` 为随后 30 次改参和 cook 两次分发的合计耗时，含工具内部检查，外部几何断言另计。另测无效参数、VEX 编译失败、修复、HIP 回读。
- 同一批 18,432 个点在剪切和行波中运动，实验组增加横向压缩。每组分三次调用 `cook_sample_frames` 和 `particle_tracks`，`review_ms` 为第 1–9 帧三次分发总耗时。额外按 ID 验证所有相邻帧的位移、方向、二阶差分与局部方向一致性，并确认能检出第 5 帧 ID 错配。
- 去除已知大尺度弯曲，将内部区域沿流向分 8 段，各取 40 个横向密度格。各段按均值归一化后，横向平均剖面的变异系数衡量跨段密度带，要求逐帧对照组低于 0.15、实验组高于 0.50。阈值只针对该解析样例。PNG 是等曝光点密度投影，上排对照、下排实验，从左到右为第 1、5、9 帧。两个版本都没有曲线或其他图元。该样例不评估 FLIP 求解或艺术验收。
