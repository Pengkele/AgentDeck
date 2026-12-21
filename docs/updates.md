# Windows 服务更新

在 iPhone 的设备页检查更新。手机只发送你选中的版本号。检查时服务下载一份签名清单，确认安装后再次下载清单并核对所选版本。检查和安装都由你发起，不需要在电脑上维持操作窗口。服务忙碌时请等任务结束再更新。

清单只来自 [Pengkele/AgentDeck 的最新正式发行](https://github.com/Pengkele/AgentDeck/releases/latest)。清单返回 404 时显示当前版本，没有可安装的更新。网络错误、签名错误、版本已变化或协议不兼容都会阻止升级。安装后以手机重连时报告的服务版本为准。启动失败时的恢复方式见 [Windows 服务说明](windows.md)。

## 维护者发布流程

本仓库使用一台 Windows 维护机保管签名身份。CI 中的 Windows 产物用于验证构建，不能直接代替已经签名的发行文件。若需要同时制作本地安装合集，把通过测试的 iOS 工件解压到 `dist/ios`，在下方签名步骤之后运行 `python -m scripts.package_release`，它会复核签名、两个 IPA 的摘要、版本、设备类型和应用标识。

1. 在 `agentx/__init__.py` 提升 `__version__`，例如 `2.0.1`。三段数字各在 0 到 65535 之间，不加前导零。每版只使用一份确定的二进制包。兼容现有手机、保存的数据和回退版本时保持协议号不变。
2. 在已配置构建环境的 Windows x64 电脑，从仓库根目录运行以下命令。若使用 Windows Authenticode，请在生成更新清单前完成程序签名。

   ```powershell
   .venv\Scripts\python.exe -m pytest
   .\scripts\Build-Windows.ps1
   .venv\Scripts\python.exe -m scripts.sign_release sign
   ```

3. 检查版本、测试结果和最终文件，创建对应的 GitHub Release，例如 `v2.0.1`。将 `dist/AgentX-Windows-2.0.1.exe` 和 `dist/agentx-windows.json` 作为同一版本的附件上传，确认附件齐全后再标为最新正式版。使用 [GitHub 的最新附件地址](https://docs.github.com/en/repositories/releasing-projects-on-github/linking-to-releases)，仅上传源码、仅推送标签或仅有 CI 产物均不足以提供更新。
4. 先在测试设备从上一版检查并升级，确认重连、已有配对、项目配置与待审核任务。在测试环境验证回退。手机 IPA 仍由 Sideloadly 单独升级。

## 签名身份和信任边界

客户端只内置发行公钥。维护者将私钥保存在仓库外的 `%LOCALAPPDATA%\AgentX-Release\signing.dpapi`，用 [Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 与当前用户绑定。不要将这个文件提交到仓库、加入安装包或发给 CI。DPAPI 无法隔离以同一 Windows 身份运行的程序。请用可信的发行环境，并妥善备份可恢复的 Windows 发行身份。单独复制密钥文件到新电脑通常无法恢复。

已有发行身份时，可以用 `.venv\Scripts\python.exe -m scripts.sign_release public-key` 检查公钥。仅为全新独立发行渠道运行一次 `.venv\Scripts\python.exe -m scripts.sign_release init-key`，该命令只显示公钥且拒绝覆盖已有文件。构建首版前将公钥填入 `agentx/updates.py` 的 `PUBLIC_KEY`。丢失原签名身份后，已安装客户端不会信任新公钥，需要重新分发经过核验的安装包。

清单由 `payload` 和十六进制 `signature` 组成。发行工具使用 [cryptography 的 Ed25519 实现](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/) 对字段排序、无多余空格的 JSON 数据签名。服务限制清单为 8 KiB，安装包为 256 MiB，只接受 Windows x64、协议匹配、版本高于当前服务的固定命名文件。下载只走 HTTPS，允许 GitHub 官方附件域名的有限跳转。服务检查完整字节数和 SHA-256 后原子替换暂存文件，失败或取消时清理临时文件。该签名用于 AgentX 内部升级验证，首次手动安装前仍应独立确认发行来源。
