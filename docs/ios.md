# AgentX for iPhone

## 安装与覆盖更新

适用于 iOS 17 及以上。下载 [AgentX iOS 构建](https://github.com/Pengkele/AgentDeck/actions/workflows/ios.yml) 中成功运行的 `AgentX-iOS` 附件，解压后选择一个 IPA。两版使用同一标识，同一台 iPhone 上选装其一。

| 文件 | 适用场景 |
| --- | --- |
| `AgentX-2.0.0-Sideloadly.ipa` | 常规侧载。支持全部应用内功能，包括用量、任务看板、配对和本地通知。没有桌面扩展，无需 App Group |
| `AgentX-2.0.0-Widgets.ipa` | 增加小号、中号主屏组件和矩形锁屏组件。签名须保留扩展及双方共用的 App Group |

1. 连接 iPhone，在 Windows 的 [Sideloadly](https://sideloadly.io/) 里选择设备，拖入 IPA，使用自己的 Apple 账户开始重签安装。不要把账户密码发给开发者或写进仓库。
2. 覆盖旧版本时沿用相同签名团队和 Sideloadly 上一次实际使用的 Bundle ID。保留原应用直接覆盖安装。改标识、改团队或卸载后重装可能丢失旧容器或钥匙串访问权。签名有效期和自动续签取决于账户及 Sideloadly 设置。
3. 按 iOS 提示完成开发者信任和开发者模式设置。打开 AgentX，允许访问相机、本地网络和所需通知。首次使用时扫描 [Windows 后台服务](windows.md) 显示的配对码。多台电脑分别扫码。

从 AgentDeck 1.7 覆盖时保留原主应用标识 `com.pengkele.agentdeck.native` 和扩展标识 `com.pengkele.agentdeck.native.Dashboard`。AgentX 2 使用新的本机服务、认证和数据格式，不导入旧版云端任务与凭据。首次升级需要重新配对。后续 2.x 更新使用相同签名身份时沿用 AgentX 的本机凭据。项目配置和任务由 Windows 服务持久保存。

### 尽量延长安装有效期

Windows 服务和 iPhone 安装包独立发版。2.0.1 发行版沿用 iOS 2.0.0 构建 14，已安装该构建的用户仅需更新电脑端。公开下载的 IPA 需要你自己的 Apple 签名。[Apple 免费个人团队的描述文件](https://developer.apple.com/help/account/basics/about-your-developer-account)有效期为 7 天。[Sideloadly 的说明](https://sideloadly.io/faq)指出，使用付费开发者账号签名最长可达一年。实际时长以描述文件为准。

使用免费账号时，在 Sideloadly 安装时勾选自动刷新，保留其后台程序运行。允许电脑通过已设置的 Wi-Fi 同步或 USB 定期发现手机。覆盖更新使用相同 Apple 账号和实际 Bundle ID，并保持自动刷新开启。AgentX 本身不读取或保存 Apple 账号。

## 看板与通知

组件通过 [App Group](https://developer.apple.com/documentation/xcode/configuring-app-groups) 读取当前电脑的名称、同步时间、任务计数及用量摘要。配对令牌、项目路径和任务正文留在应用中。点击计数或用量可打开对应页面。中号组件优先展示每种工具剩余最少的配额窗口，详细窗口和全部费用在应用的“用量”页。

小组件包所带的临时签名只为重签工具保留所需权限，无法直接安装到真机。最终签名必须允许主应用和扩展使用 `group.com.pengkele.agentdeck.native`，并保留扩展。附件中的 `AppGroup.entitlements` 列出配置，文件本身无法授予权限。如果重签工具删掉扩展或共享权限，组件可能消失或停在“打开应用同步看板”。这种情况下可用基础版，或用有对应权限的开发团队在 Xcode 中签署组件版。

前台自动同步。退到后台后，iOS 决定何时授予[后台刷新](https://developer.apple.com/documentation/backgroundtasks/choosing-background-strategies-for-your-app)和[组件刷新](https://developer.apple.com/documentation/widgetkit/keeping-a-widget-up-to-date)机会。应用发现待审方案、验收反馈或异常后发送本地通知。无需配置 APNs，锁屏时无法保证实时送达。使用组件上的同步时间判断数据新旧。打开应用会再次同步。

## 连接与版本

首次在可信局域网内配对。外出前让电脑和 iPhone 都接入同一可互通的私网，打开应用同步一次，让手机记录新增的私网地址。服务变更局域网 IP 后，手机还会尝试 Bonjour 重新发现。设备页可核对电脑名称、服务版本和 iPhone 版本。服务与客户端版本独立，协议主版本不兼容时只显示设备信息并禁止写操作。

应用只连接本地及专用网络的 HTTPS 地址，使用二维码中的证书指纹验证身份，并拒绝 HTTP 重定向。为支持电脑上的自签名证书，应用按 Apple [ATS 例外域配置](https://developer.apple.com/documentation/bundleresources/information-property-list/nsapptransportsecurity/nsexceptiondomains)限定了局域网、私网地址范围。回环测试例外仅用于脚本生成的模拟器 Debug 构建。

## 本地构建与验收

在有 Xcode、已安装 iPhone 模拟器、Homebrew、Python 3 和 OpenSSL 的 Mac 上，从仓库根目录运行以下命令。

```sh
brew install xcodegen
bash scripts/ios-test.sh
BUILD_NUMBER=11 bash scripts/ios-package.sh
```

测试脚本创建临时模拟器，用本地临时 TLS 服务验证正确证书、错误指纹和重定向处理。测试还覆盖多设备钥匙串、地址切换、未知用量、协议升级和组件共享字段。脚本在 `build/ios/screenshots` 留下七个页面的深浅色截图供审核，数据来自模拟器 Debug 构建内的离线样例，退出时删除临时模拟器。

打包脚本生成 `dist/ios` 下的两个 IPA 和 `SHA256SUMS`，检查版本、主程序架构、扩展标识及压缩包完整性。构建产品版本在 `ios/project.yml` 维护，主程序及扩展共用版本号。GitHub Actions 构建号从旧版的 9 之后开始递增，取工作流运行编号加 10。本地覆盖时用高于已安装包的 `BUILD_NUMBER`。

真机验收建议验证首次扫码、已配对冷启动、Wi-Fi 与私网切换、审批后手动断网再恢复、通知点击定位、组件数据和应用一致性，以及相同签名团队覆盖升级后的配对保留。
