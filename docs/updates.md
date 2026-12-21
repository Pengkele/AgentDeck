# Windows 服务更新

在 iPhone 的设备页检查更新。手机只发送你选中的版本号。检查时服务下载一份签名清单，确认安装后再次下载清单并核对所选版本。检查和安装都由你发起，不需要在电脑上维持操作窗口。服务忙碌时请等任务结束再更新。

清单只来自 [Pengkele/AgentDeck 的最新正式发行](https://github.com/Pengkele/AgentDeck/releases/latest)。清单返回 404 时显示当前版本，没有可安装的更新。网络错误、签名错误、版本已变化或协议不兼容都会阻止升级。安装后以手机重连时报告的服务版本为准。启动失败时的恢复方式见 [Windows 服务说明](windows.md)。

## 维护者发布流程

本仓库使用一台 Windows 维护机保管签名身份。CI 中的 Windows 产物用于验证构建，不能直接代替已经签名的发行文件。把通过测试的 iOS 工件解压到 `dist/ios`。完整发行版沿用 Windows 服务版本，IPA 按自身版本命名。

1. 在 `agentx/__init__.py` 提升 `__version__`，例如 `2.0.1`。三段数字各在 0 到 65535 之间，不加前导零。每版只使用一份确定的二进制包。兼容现有手机、保存的数据和回退版本时保持协议号不变。
2. 在已配置构建环境的 Windows x64 电脑，从仓库根目录运行以下命令。若使用 Windows Authenticode，请在生成更新清单前完成程序签名。

   ```powershell
   .venv\Scripts\python.exe -m pytest
   .\scripts\Build-Windows.ps1
   .\scripts\Sign-Windows.ps1
   .venv\Scripts\python.exe -m scripts.release_assets
   ```

3. 检查版本、测试结果和最终文件，创建对应的 GitHub Release，例如 `v2.0.1`。将 `dist/AgentX-Windows-2.0.1.exe` 和 `dist/agentx-windows.json` 作为同一版本的附件上传，确认附件齐全后再标为最新正式版。使用 [GitHub 的最新附件地址](https://docs.github.com/en/repositories/releasing-projects-on-github/linking-to-releases)，仅上传源码、仅推送标签或仅有 CI 产物均不足以提供更新。
4. 先在测试设备从上一版检查并升级，确认重连、已有配对、项目配置与待审核任务。在测试环境验证回退。手机 IPA 仍由 Sideloadly 单独升级。

## 生成本机预配置版

此步骤可选，仅供已有配对且已同意使用 [ppng.io 备用中继](relay.md)的 Windows 账户。通用版不含配对数据。在原电脑上准备完整的已签名发行目录和 [rcodesign 0.29.0](https://github.com/indygreg/apple-platform-rs/releases/tag/apple-codesign/0.29.0) Windows x64 可执行文件。下例假定工具位于下载目录，源码与发行版本相同。

~~~powershell
.venv\Scripts\python.exe -m scripts.prepare_phone dist/release-v2.1.4 --rcodesign "$HOME\Downloads\rcodesign.exe"
~~~

脚本核验发行清单、安装包、工具摘要和当前配对的选择，生成两份带 Auto 的本地副本到下载目录。它不会上传文件，不会覆盖已有副本。仅安装一款，保留原 Apple 签名团队及实际 Bundle ID。小组件副本重新附加临时签名，保留扩展和 App Group 声明，仍需 Sideloadly 完成设备签名。

本地副本只增加供原手机核验的一次授权记录，不包含手机令牌、设备 ID、证书私钥或站点接入码。首次导入须在生成后 30 天内完成。发布清单只适用于未改动的通用版，不能将本机副本放进发行目录或公开分享。详见[已配对手机在外升级](relay.md#已配对手机在外升级)。

## 签名及下载校验

从 v2.0.1 起，Windows 安装程序使用当前维护者账户证书库中的 AgentX Release 专用证书，私钥不可导出。证书有效期至 2056 年 12 月 21 日。脚本通过 Windows SDK 的 SignTool 加入 SHA-256 Authenticode 签名和 DigiCert RFC 3161 时间戳，然后签发更新清单。自签证书没有公共 CA 信任，Windows 可能提示未知发布者。不要为了消除提示而信任新的根证书。时间戳证明签署时间，不代表发布者经 DigiCert 认证。

正式发布请上传 `dist/release-v版本号` 内的全部附件。下载校验文件 `SHA256SUMS` 和 `SHA256SUMS.sig` 后，可在已核实来源的仓库根目录运行以下命令。校验使用源码中固定的发行公钥，可验证同一文件夹内任意一个或多个安装包。命令不安装软件。

```powershell
.venv\Scripts\python.exe -m scripts.release_assets --verify "$HOME\Downloads"
```

校验清单的签名覆盖两个 IPA 的发布文件，但不代替 Apple 设备签名。iPhone 重签后文件摘要会变化，校验应在重签之前完成。

## 签名身份和信任边界

客户端只内置发行公钥。维护者将私钥保存在仓库外的 `%LOCALAPPDATA%\AgentX-Release\signing.dpapi`，用 [Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 与当前用户绑定。不要将这个文件提交到仓库、加入安装包或发给 CI。DPAPI 无法隔离以同一 Windows 身份运行的程序。请用可信的发行环境，并妥善备份可恢复的 Windows 发行身份。单独复制密钥文件到新电脑通常无法恢复。

已有发行身份时，可以用 `.venv\Scripts\python.exe -m scripts.sign_release public-key` 检查公钥。仅为全新独立发行渠道运行一次 `.venv\Scripts\python.exe -m scripts.sign_release init-key`，该命令只显示公钥且拒绝覆盖已有文件。构建首版前将公钥填入 `agentx/updates.py` 的 `PUBLIC_KEY`。丢失原签名身份后，已安装客户端不会信任新公钥，需要重新分发经过核验的安装包。

清单由 `payload` 和十六进制 `signature` 组成。发行工具使用 [cryptography 的 Ed25519 实现](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/) 对字段排序、无多余空格的 JSON 数据签名。服务限制清单为 8 KiB，安装包为 256 MiB，只接受 Windows x64、协议匹配、版本高于当前服务的固定命名文件。下载只走 HTTPS，允许 GitHub 官方附件域名的有限跳转。服务检查完整字节数和 SHA-256 后原子替换暂存文件，失败或取消时清理临时文件。该签名用于 AgentX 内部升级验证，首次手动安装前仍应独立确认发行来源。
