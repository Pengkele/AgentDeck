# Windows 后台服务

## 第一次连接

1. 在已经登录 Codex、Claude Code 或 agy 的 Windows 账户里双击已核验的 Windows 安装包。使用普通用户权限即可。若 Windows 防火墙询问，按需允许可信专用网络。要使用 [Git 交付](git-delivery.md)，电脑和手机都需升级至 2.2.0 或更高版本。
2. 在 iPhone 的 AgentX 中添加电脑并扫描二维码。请把二维码当作一次性口令，避免截屏或转发。配对完成后窗口自动关闭，手动关掉窗口也不会停止服务。
3. 之后从 iPhone 选择项目和角色。已配对且远程已开启时，再次双击同一发行版默认显示外网恢复码。更换手机时选择「新手机配对」。每台电脑只接受一台所有者手机，新手机扫码配对成功时，旧手机的令牌随即失效。

后台程序随当前用户登录启动，直接使用这个用户已有的 CLI 环境。它不要求管理员账户，不把 CLI 凭据复制到手机。Windows 可以延后启动登录项。请参见 [Microsoft 关于 Run 的说明](https://learn.microsoft.com/en-us/windows/win32/setupapi/run-and-runonce-registry-keys)。

**可达条件**　Windows 需要保持唤醒、账户已登录，手机能直连电脑或两端能访问同一已启用的中继。锁屏后仍可工作。电脑关机、休眠、注销或断网期间无法通信。服务不自动创建公网端口映射，也不会静默修改电源策略。

## 切换网络

服务监听 TCP 47261，应用只连接 HTTPS。首次扫码会记录本机可用的私网地址。主机每 15 秒复查网卡，iPhone 在前台约每 8 秒同步，发现新地址会更新本机记录。旧地址不可用时，手机还会尝试在局域网用 Bonjour 重新发现同一台电脑。无线网络隔离、组网权限或防火墙可能阻止访问。

备用加密中继可由配对手机在直连时开启。如果电脑已预先为该配对启用，手机可按[外网升级说明](relay.md#已配对手机在外升级)直接用流量接入。Windows 根据本次配对的选择自动恢复到第三方 [ppng.io](https://ppng.io/) 的出站 HTTPS 连接，不要求在电脑上另配接入码。日志里的 stream waiting 表示正在等待请求，online 表示近期返回过加密响应，offline 表示连接遇到错误，disabled 表示未开启。2.1.4 会忽略早期请求迟到的状态更新，避免把较新的成功记录改成离线。请以手机独立验证为准。换手机配对需重新启用。详见[网络条件与隐私](relay.md)。

预置[专用中继](relay.md)且已配对的 Windows 账户在登录后会自动轮询私有站点。重连等待为 1、2、4、8 秒，上限 8 秒，网络请求本身的等待时间另计。%LOCALAPPDATA%\AgentX\watch.log 在中继状态变更时记录 connecting、online、offline 或 disabled。在线表示电脑连到了站点，手机端需要单独测试。已在使用公司 VPN 的手机无需再安装另一款 VPN。若希望使用专用组网，可按 [Tailscale 的快速入门](https://tailscale.com/docs/how-to/quickstart) 将 [Windows](https://tailscale.com/docs/install/windows) 和 [iPhone](https://tailscale.com/docs/install/ios) 加入同一私人网络。AgentX 可以识别 [Tailscale 的 IPv4 地址](https://tailscale.com/docs/concepts/tailscale-ip-addresses)。两台设备都接入组网后，先在局域网同步一次，再切换到蜂窝网络验证。不要把本服务直接暴露给公网。

## 升级和回退

等任务空闲后，在手机「设备」中检查并安装 Windows 2.1.4。可用 2.1.4 IPA 覆盖安装 iPhone 应用。备用中继从双端 2.1.3 起可用，原手机自动导入本地预配置需要 2.1.4 Auto 版。原有专用中继和直连保持兼容。Windows 安装包包含长期自签名和时间戳。自签名不会自动得到系统信任，首次手动安装请先核对[发行文件与签名](updates.md)。

服务与 iOS 分别发布。Windows 安装包名称、文件属性和手机读到的服务版本取自 `agentx.__version__`，协议版本由 `agentx.PROTOCOL` 单独管理。Windows 更新复用现有设备身份、配对和任务数据。旧的 AgentDeck 1.x 不能直接当作 AgentX 数据目录使用。

在线升级依赖发布者提供与当前协议兼容的已签名清单和匹配的 Windows 安装包。服务校验版本、平台、大小、发布签名和包摘要，再启动升级。手动升级时从可信来源取得更高版本，核对发布文件并双击运行。请勿以同一版本号重新发布不同内容。

升级写入候选版本，等待原服务退出后再启动新服务。新服务完成监听并确认就绪后，才切换当前和上一版。从 2.1.2 开始，创建事件循环时本机回环握手超时会在 8 秒后重试一次。候选复制出错、启动异常退出或服务协程在 90 秒内未完成启动时，看护进程会重新选择此前版本。首次安装没有可退回的版本。就绪后遇到服务进程崩溃，看护会按 1、2、4 秒逐步延长重试间隔，上限 60 秒。此机制不能唤醒关机的设备，也无法保证恢复一个仍在运行但永久卡死的进程。

以下维护命令只在确需人工回退或卸载时使用。在包含下载版 EXE 的目录打开 PowerShell，按实际文件名调整。回退只切换服务程序，不还原数据库快照，也不会撤销项目里的代码修改。

```powershell
Start-Process -FilePath .\AgentX-Windows-2.1.4.exe -ArgumentList "--rollback" -WindowStyle Hidden -Wait
```

卸载前请先等正在执行的任务结束。下面的命令撤销登录启动项、请求服务退出并移除已安装的程序副本。若文件仍被占用，待进程结束后可再次执行。卸载会保留数据目录和看护日志。转让设备前，请先取消手机配对并按需清理保留的数据。

```powershell
Start-Process -FilePath .\AgentX-Windows-2.1.4.exe -ArgumentList "--uninstall" -WindowStyle Hidden -Wait
```

## 本机布局

安装根目录为 `%LOCALAPPDATA%\AgentX`。启动项为 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下的 `AgentX`。看护与工作进程各自占用文件锁，进程退出时系统释放锁。重复打开不会启动多份监听服务。

| 位置 | 用途 |
| --- | --- |
| `data\` | 设备身份、配对、项目和任务记录。不要把它放进仓库或分享给他人 |
| `versions\<版本>\AgentX.exe` | 按版本保存的发布文件，供升级与回退使用 |
| `AgentX.exe` | 工作进程的固定监听路径，版本变化时保持路径一致 |
| `release.json` | 当前、上一版和候选版本的编号与 SHA-256 摘要 |
| `watch.log` | 启动、退出、异常类型与时间。不会记录二维码内容或模型输入 |

## 构建与验证

在 Windows x64 使用带 Tcl/Tk 的 Python 3.14。按项目 README 安装依赖后执行以下命令。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_windows.py
.\scripts\Build-Windows.ps1 -Python .\.venv\Scripts\python.exe
```

脚本写入品牌图标和文件版本，输出 `dist\AgentX-Windows-<版本>.exe` 及对应的 `.sha256`。构建末尾运行不开放端口、不写入注册表的 `--self-test`，在临时目录检查冻结包的服务导入、TLS 身份、数据库初始化和二维码生成。摘要可用于文件核对，不能单独证明发布者身份。若额外进行 Authenticode 签名，须对签名后的最终文件重新计算发布摘要。

新版本需保持现有 `release.json` 的读取兼容性。数据库变更优先采用增量迁移，确保上一版仍能打开。破坏兼容性的迁移应单独设计备份和恢复流程，再发布给已配对设备。PyInstaller 多进程启动方式见 [独立进程重启与窗口模式说明](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html)。
