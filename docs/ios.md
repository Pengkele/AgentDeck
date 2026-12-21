# AgentX 2.1.0 · iPhone 使用说明

适用于 iOS 17 及以上。Windows 负责运行智能体和保存项目，iPhone 用于配置团队、审批和验收。建议两端都升到 2.1.0，再开启远程连接和查看成员进度。

## 下载、安装与覆盖升级

从 [GitHub Releases](https://github.com/Pengkele/AgentDeck/releases) 选择 2.1.0，下载一个 IPA，或解压 `AgentX-2.1.0.zip` 后打开 `iPhone` 文件夹。两版使用同一个应用标识，选装其一。正式版可在重签前按[下载校验说明](updates.md)核对文件。

| 文件 | 适用场景 |
| --- | --- |
| `AgentX-2.1.0-Sideloadly.ipa` | 常规侧载。包含应用内看板、语音、连接和通知，无需 App Group。没有主屏或锁屏小组件 |
| `AgentX-2.1.0-Widgets.ipa` | 包含上述功能，另有主屏和锁屏小组件。需要能保留扩展并授权共享 App Group 的签名 |

1. 在 Windows 打开 [Sideloadly](https://sideloadly.io/)，用 USB 连接并选中 iPhone，拖入 IPA，用自己的 Apple 账户重签安装。按 iOS 提示完成开发者信任和开发者模式设置。
2. **升级时保留原应用**，沿用上次的签名团队和 Sideloadly 实际使用的 Bundle ID，直接覆盖。更换标识、团队或先卸载可能丢失本机数据或钥匙串访问权。
3. 从 AgentX 2.0 升级可沿用配对。若从 AgentDeck 1.7 升级，主应用和扩展仍使用 `com.pengkele.agentdeck.native` 与 `com.pengkele.agentdeck.native.Dashboard`，但 2.x 不导入旧版云端任务和凭据，需重新扫码。

[Apple 免费个人团队](https://developer.apple.com/help/account/basics/about-your-developer-account)签名有效期为 7 天，付费开发者签名[最长可达一年](https://sideloadly.io/faq)，以描述文件为准。使用免费账户时，可在 Sideloadly 开启自动刷新，保留后台程序运行，并让电脑定期通过 USB 或已设置的 Wi-Fi 同步发现手机。AgentX 不读取或保存 Apple 账户。

## 连接电脑与审批

1. 首次在可信局域网启动 [Windows 服务](windows.md)。在 iPhone 允许本地网络和相机权限，扫描电脑上的一次性二维码。后续可在「设备 → 连接电脑」继续添加。
2. 在「设备」点选电脑，选择「切换到这台电脑」。每台电脑独立配对，一台 iPhone 可管理多台电脑。新手机成功配对同一台电脑后，旧手机的授权失效。
3. 在「项目」打开工作目录，点「配置项目团队」，选择成员、工具、模型和可用的思考强度，设定每轮运行时限。需要主动提案时，在「前沿调研」设置周期。保存后可从「团队与调研」修改。电脑在线且项目没有未结束任务时，点「发起任务」输入目标，再点「拟定方案」。
4. 在「待办」看负责人提交的方案，选择「修改方案」或「批准执行」。收到结果后选择「验收完成」或「再来一轮」。详见[工作流](workflow.md)。

在「设备 → 对应电脑 → Windows 服务 → 检查更新」单独升级服务。协议主版本不兼容时，手机仅显示设备信息并禁止写入。iPhone 应用仍通过 Sideloadly 单独升级。

## 外出使用 VPN 或蜂窝网络

电脑需保持唤醒、Windows 账户已登录、服务正在运行。电脑可以锁屏。休眠、关机或注销都会中断通信。无需向公网开放电脑端口。

### 直接访问家庭网络或私人组网

同一局域网配对后即可直连。已有能访问电脑私网地址的 VPN（如 Tailscale）时，先让两端加入同一私网，仍在局域网时点「重新同步」，让手机记下电脑的 VPN 地址。再关闭手机 Wi-Fi，保持 VPN 已连接，通过蜂窝网络重新同步，确认「连接状态」为「本地直连」且「上次同步」已更新。

直连使用二维码里的证书指纹验证 HTTPS，绕过系统 HTTP 代理。允许的地址为 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`100.64.0.0/10` 和 `.local` 主机名。局域网 IP 变更后，手机会尝试用 Bonjour 重新发现电脑。仅提供互联网出口的 VPN 可能无法访问电脑私网。

### 启用专用中继

**只有已预置专用中继凭据的 Windows 账户可以直接点按开启。** 公开安装包不附带接入码。其他用户可直接使用上面的私网方式。要使用自己的中继，需要部署仓库的 `relay/` 服务并启用私有访问控制，统一修改 `agentx/relay.py`、`agentx/remote.py` 和 `ios/AgentX/Core/RemoteRelay.swift` 中的站点配置，重新构建两端，再使用自己的接入码。不要把接入码、账户密码或配对二维码提交到仓库。

1. 在手机与电脑仍可直连时，打开「设备 → 对应电脑 → 远程连接」。预置账户点「开启远程连接」，等待「电脑中继」显示「在线」。没有该区域时先检查 Windows 服务版本。
2. 添加另一台由自己管理的电脑时，先独立扫码直连。同一手机已有中继凭据且新电脑未预置时，点「使用已有中继」。每台电脑都要单独确认，配对授权彼此独立。
3. 选「仅中继」，确保 iOS 允许 AgentX 使用蜂窝数据。关闭 Wi-Fi，点「重新同步」，确认「连接状态」为「加密中继」且同步时间更新。使用日常 VPN 时再测一次。两端必须都能访问中继站点，手机遵循系统代理设置。
4. 测试后切回「自动」，优先直连，必要时通过中继连接。「仅本地」限制当前手机的连接方式。要停用电脑端中继，需在可直连时点「关闭远程连接」。

中继传输端到端加密的请求和回复，仍可见路由标识、通信时间和消息大小。若审批时断网，先重新同步确认任务状态。应用不会自动通过另一条线路重复提交审批。

## 语音输入与快捷指令

在「项目 → 对应项目 → 发起任务」选择「语音来源」。**所有语音只追加到可编辑的草稿**，核对文字后由你点「拟定方案」。

- **Apple 听写**默认识别中文。首次点「语音输入」时才申请麦克风和[语音识别权限](https://developer.apple.com/documentation/speech/asking-permission-to-use-speech-recognition)。支持时优先[在设备上识别](https://developer.apple.com/documentation/speech/sfspeechrecognitionrequest/requiresondevicerecognition)，否则可能由 Apple 的在线服务处理。录音时实时显示文字，「结束听写」保留本次文字，「放弃」保留原草稿。离开前台会停止录音。
- **其他语音或 AI App** 需要该 App 提供快捷指令操作。先在 iPhone「快捷指令」中新建无需输入的流程，自行录音并转写，最后一步输出纯文本。先单独运行一次，确认可返回文字，再到 AgentX「语音来源 → 添加快捷指令」填写完全相同的名称，勾选「设为默认语音」并保存。
- 下次点「语音输入」会打开快捷指令，使用 [Apple 的回调机制](https://support.apple.com/zh-cn/guide/shortcuts/apdcd7f20a6f/ios)返回文字。最多等待 3 分钟，取消或超时保留原草稿。返回文字和最终提交的目标各有 8,000 字符上限。AgentX 不向快捷指令传递项目、草稿、剪贴板或配对凭据。语音处理方式取决于所选流程和服务商。
- 在「语音来源」可随时选回「Apple 听写」，点铅笔编辑已有名称，或左滑从 AgentX 移除，手机里的原快捷指令仍会保留。

## 主屏与锁屏小组件

先安装 **Widgets 版**，打开 AgentX 选择电脑并成功同步一次。重签时保留 `AgentXWidget.appex`，主应用和扩展都须获得 [App Group](https://developer.apple.com/documentation/xcode/configuring-app-groups) `group.com.pengkele.agentdeck.native` 的授权。随包的 `AppGroup.entitlements` 只列出权限，临时签名无法直接安装。若重签工具无法保留这些权限，可使用具备对应权限的开发团队在 Xcode 签名。

- **主屏**长按空白处，点「编辑 → 添加小组件」或「＋」，搜索 AgentX，选「AgentX 看板」的小、中、大尺寸。中号和大号可分别点任务区和用量区进入「待办」与「用量」。
- **锁屏**长按锁定屏幕，点「自定义 → 锁定屏幕 → 添加小组件」。建议在时钟下方并排放「任务进度」和「订阅与用量」两个矩形组件。空间有限时可选圆形，或在时钟上方选行内样式。旧版矩形看板保留。参见 [Apple 添加小组件说明](https://support.apple.com/zh-cn/118610)。

**固定一个任务**　在组件版打开任务详情，点右上角图钉。当前电脑的看板将持续显示这个任务，包括它的阶段、当前成员和本任务累计 Token。点主屏任务区可以回到所固定的任务。再次点图钉取消固定。每台电脑各保存一个选择，设备解除配对或任务离开可用快照后，组件恢复自动选择。固定操作只保存在手机上，任务 ID 不写入小组件共享区。

看板跟随当前选中的电脑。未固定时优先展示最近开始工作的成员及其项目、阶段、工具和步骤。例如「监督 2/3」表示三位监督中的第二位。没有活跃成员时优先显示待处理任务。订阅优先显示已用比例最高的有效窗口。存在任务时，Token 显示本任务累计上报值或「未上报」。没有任务时显示带工具名的读数。各来源可能重叠，分别展示，未上报的数值保持未知。完整窗口和可用费用见「用量」。

组件仅共享短名称、进度和用量摘要，不含完整路径、任务正文或连接凭据。内容标为隐私敏感，系统可按锁屏设置遮盖。点击只打开应用，审批仍需在应用内操作。找不到组件时检查是否装了 Widgets 版并保留扩展。一直显示「打开 AgentX 同步」时先在应用内重新同步，再核对双方签名的 App Group。

## 通知和刷新

在「设备」开启「审批与验收提醒」并允许通知。手机检测到待审方案、验收反馈或异常时发出本地通知，点通知可进入对应任务。前台自动同步，退到后台后由 iOS 安排[后台刷新](https://developer.apple.com/documentation/backgroundtasks/choosing-background-strategies-for-your-app)及[组件刷新](https://developer.apple.com/documentation/widgetkit/keeping-a-widget-up-to-date)。锁屏时无法保证即时送达。以组件显示的同步时间为准，需要最新状态时打开应用重新同步。

## 本地构建与验收

在装有 Xcode、iPhone 模拟器、Homebrew、Python 3 和 OpenSSL 的 Mac 上，从仓库根目录运行。将示例构建号改成高于已安装版本的整数。

```sh
brew install xcodegen
bash scripts/ios-test.sh
BUILD_NUMBER=100 bash scripts/ios-package.sh
```

脚本用临时模拟器测试证书指纹、重定向、设备选择、协议兼容、中继加密互操作、语音状态和组件摘要。`build/ios/screenshots` 包含九个页面的深浅色截图。若能取到测试宿主的预览图，还会包含小组件布局图。样例均使用模拟数据。

`dist/ios` 生成两份 IPA、`AppGroup.entitlements` 和 `SHA256SUMS`。版本在 `ios/project.yml` 中维护，主应用与扩展共用版本和构建号。[iOS 构建工作流](https://github.com/Pengkele/AgentDeck/actions/workflows/ios.yml) 使用运行编号加 10 作为构建号，产物名为 `AgentX-iOS` 和 `AgentX-Screenshots`。

真机验收时检查覆盖升级后的配对、两台电脑切换、蜂窝和常用 VPN、断网后的审批结果、语音权限和快捷指令回调、通知跳转，以及两种屏幕上的组件能否随所选设备更新。
