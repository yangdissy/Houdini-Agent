# Houdini 聊天面板离线回归

在 Windows 工作树根目录用普通 Python 3.8+ 运行。需要 Git、本机 Houdini、交互式桌面和许可。等前一个进程退出后再测试下一个版本。测试窗口会自行弹出和关闭，期间请勿在窗口中输入、打开文件或切换场景。

```powershell
python -I -B tests/integration/run_gui_chat.py "C:/Program Files/Side Effects Software/Houdini 20.0.688/bin/houdini.exe"
python -I -B tests/integration/run_gui_chat.py "C:/Program Files/Side Effects Software/Houdini 21.0.596/bin/houdini.exe"
```

启动器只复制指定的已跟踪源码、提示词、样式、节点定义和安全策略，使用工作树当前内容。运行前校验副本摘要。独立进程使用新的用户目录、偏好、临时目录和空 HIP。原生 `uiready.py` 核对进程 ID 后注册空闲回调。仅在此进程中执行 `hou.exit`，启动器等待 210 秒，超时不会强制结束进程。

## 覆盖范围

- 通过 `show_tool` 打开真实 MainWindow 和 AITab。使用合成白名单用户、临时 INI、禁用自动截图的偏好。注入 Qt 中文提交事件，点击真实发送和停止按钮。模拟流式传输返回工具调用和中文文本，保留工具发现、权限判断、主线程分发以及真实 HOM 节点创建。
- 每轮在工作线程等待期间检查五次 Houdini 空闲回调。检查响应内容、工具卡片、下一轮收到的工具消息和同一会话的完成回执。场景必须只有一次预期的 box 写入。验证取消、传输异常和恢复。
- 关闭窗口后释放迟到的写入请求，再覆盖关闭后立即重开、旧面板销毁后才释放请求。检查旧历史和新面板、更新模式、错误及新增 Python 线程。异常弹窗转为测试失败，避免阻塞专用实例。

## 证据与限制

命令输出临时目录和 PID。检查 `report.json`、`startup.log` 和命令退出码。全部断言通过且子进程正常退出时返回 0。文件含本机路径，保留在本地。

登录、个人设置、记忆、插件、模型目录刷新、反馈、工作区恢复及保存均隔离或跳过。Python 审计钩子拦截外部文件写入、网络和进程启动，不能替代操作系统沙箱。未验证真实模型、网络传输中断、操作系统输入法、生产镜头、原生线程泄漏或已在运行的 Houdini 会话。
