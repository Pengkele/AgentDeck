# 在蜂窝网络、代理或 VPN 下连接

1. 手机与电脑升级到 2.1.0。在能直连的可信网络完成扫码。原有的 2.x 配对仍有效。
2. 在「设备」点电脑名，选「开启远程连接」。已预置的 Windows 账户会把接入信息经固定证书连接交给手机。第二台自有电脑可在完成配对后选「使用已有中继」。仅在你信任的设备间共享。
3. 先选「仅中继」。关掉 Wi-Fi，保留正在使用的 VPN，在蜂窝网络重新同步。「连接状态」显示「加密中继」且同步时间更新，说明手机已收到这台电脑的有效回复。日常用「自动」优先直连。强制中继失败时仍可以切回「自动」或「仅本地」。
4. 回到能直连的网络后可关闭远程连接。切换为「仅本地」只影响手机的路由选择。若要停止电脑轮询，请点「关闭远程连接」。若手机遗失，重新在电脑显示配对码并用新手机完成配对，旧凭据会失效。

系统代理由 iOS 的 [URLSession 默认策略](https://developer.apple.com/documentation/foundation/urlsessionconfiguration/connectionproxydictionary)控制。中继允许[蜂窝数据](https://developer.apple.com/documentation/foundation/urlsessionconfiguration/allowscellularaccess)。若 VPN 禁止局域网，首次设置需在能直连电脑的网络上完成。外出后手机和电脑均须能出站访问该站点的 HTTPS 443，电脑要保持登录、唤醒并联网。公司策略、代理认证、站点配额或断网可能阻断连接，不要开放公网入站端口。

## 系统如何工作

- Windows 将站点接入码与配对专用的密钥材料保存在当前用户的 [Windows 凭据管理器](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw)，iPhone 使用钥匙串。开启后 Windows 主动轮询，失败时逐步延长重试间隔，上限约 60 秒。
- 两端使用系统 CryptoKit 和 Python cryptography。由配对令牌派生独立的中继种子，经 HKDF-SHA256 分离主机证明、请求和响应密钥。AES-256-GCM 认证消息方向、路由和请求 ID。中继能看到访问时间、IP、长度和路由等信息，无法从正常转发内容读取项目、任务、模型回复和配对令牌。
- 请求在队列等待最多 45 秒。主机领取时删除请求密文，最长保留 240 秒回执等待状态。答复可取一次，60 秒后失效。过期项目由后续请求分批清理，站点关闭或没有流量时清理可能延后。时间以两端和中继的时钟为准。
- 主机核验有效期、持久化去重，再经本机固定证书 HTTPS 调用已有业务接口。配对和配置中继都不能经中继发起。只允许已注册的任务操作。切换连接时只有状态读取会尝试其他通道。若执行操作后网络中断，先刷新查看结果，避免重复提交。
- 远程通道不会自动开启 Windows 防火墙、修改 VPN 路由或接管命令行工具的代理设置。远程连接和旧版可互通的虚拟私网直连可以并存。

## 自行部署

GitHub 附件不含私人站点的凭据。已预置的使用者直接按上面的步骤启用。其他用户可以只用直连，或为自己构建专用版本。

仓库中的 `relay/worker/index.js` 是 Worker 入口，`relay/drizzle/0000_relay.sql` 是首次部署的 D1 迁移。保持 ChatGPT Sites **仅所有者可访问**，使用平台原生服务访问验证并绑定数据库 `DB`。运行 `node --test relay/tests/worker.mjs` 可以在 Node.js 24 下验证队列。Worker 依赖平台在进入业务逻辑前校验站点凭据，不能直接当成匿名公共服务发布。

不同站点需要同步替换 `agentx/relay.py`、`agentx/remote.py` 和 `ios/AgentX/Core/RemoteRelay.swift` 中固定的站点域名，然后重新构建双方。只通过配对后的本地配置传递私人站点接入码，勿将其写进代码、日志、命令行参数、二维码截图或发行包。更换站点凭据后需在可信网络重新配置。
