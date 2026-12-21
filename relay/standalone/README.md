# 自有 HTTPS 中继

适合已有合规域名、服务器和运维权限的团队。iPhone 使用系统 HTTPS 网络，Windows 只发起出站请求。两端都要能访问同一服务。通用版不会读取这里的配置，不会自动切换到第三个服务。

## 先决定是否需要

原配对已能使用备用线路时，无需部署。若主要在内地使用 4G 或 5G，可先确认运营商、公司网络到候选节点的实际连通性，向服务商核实[备案和接入要求](https://help.aliyun.com/zh/icp-filing/basic-icp-service/user-guide/icp-filing-server-access-information-check)。跨境线路可能有[延时和丢包](https://cloud.tencent.com/document/product/1207/50103/)。以下使用保留的示例域名，只能改成自有的 HTTPS 主机名。一个实例服务一个使用者。

## 一次性配置

1. 在原 Windows 用户下，用已核验的仓库版本执行下列命令，指定自己控制的域名和新的摘要文件路径。每次会创建独立接入码并写入 Windows 凭据管理器。命令不读取现有站点凭据，不修改现有服务或防火墙。

~~~powershell
.venv\Scripts\python.exe -m relay.standalone.provision bridge.example.net "$HOME\agentx-private.sha256"
~~~

2. 将摘要文件复制到独立服务器和受信任的构建机。它仅含 64 位十六进制 SHA-256 摘要。服务器需要该域名的可信 TLS 证书链、对应私钥以及维护中的 Node.js 24.2 或更新的 24.x 版本。用非特权账户运行仓库的 relay 目录，保持证书私钥仅服务账户可读，不启用请求头或正文日志。

~~~sh
export RELAY_KEY_FILE=/run/agentx/tls.key
export RELAY_CERT_FILE=/run/agentx/fullchain.pem
export RELAY_DIGEST_FILE=/run/agentx/agentx-private.sha256
export RELAY_BIND=127.0.0.1
export RELAY_PORT=8443
node relay/standalone/server.mjs
~~~

上例仅监听服务器回环地址。生产环境在独立服务器上把公网 TCP 443 透传到这个 TLS 监听端口，或配置受管网络地址和端口绑定。不要向公网暴露公司电脑端口。使用服务管理器在重启后自动拉起，证书续期后重启中继。匿名访问 https://bridge.example.net/health 应返回 HTTP 401。成功的匿名连通测试只能证明访问到了网关。

3. 维护者在完整 Git 仓库中导出独立源码。下面的版本号仅举例，须高于源码版本和电脑当前版本。输出使用不存在的仓库外路径。命令只读取 Git HEAD 中的客户端文件，未提交的源码改动不会进入构建。

~~~powershell
.venv\Scripts\python.exe -m relay.standalone.export_clients bridge.example.net "$HOME\agentx-private.sha256" 2.1.5 "$HOME\AgentX-private"
~~~

从导出目录按常规方法运行 Windows 的 scripts/Build-Windows.ps1 和 Mac 的 bash scripts/ios-package.sh。设置比先前更高的 BUILD_NUMBER。由维护者对 Windows 文件独立签名，并在原 iPhone 上用相同账号、签名团队、实际 Bundle ID 重签覆盖安装。私有构建只绑定指定的主机名和接入码摘要，停用通用 Windows 更新渠道，后续须以相同域名和摘要导出更高版本再升级。不要把私有构建上传到公共发行渠道。

4. 两端都更新后使用「自动」并直连同步一次，或在原手机上扫描新电脑端生成的加密恢复码。旧站点凭据无法用于新实例。在「网络诊断」检查专用中继并核对设备返回的状态与时间。测试自有线路时，不能把另一条备用线路成功当作自有线路已通过。按需关闭备用线路。

## 隔离与恢复

- 服务检查独立的 Bearer 凭据，仅接收固定的队列请求。旧站点授权头、重复授权头、无效的主机证明与不符合格式的消息会被拒绝。两端仍按原配对端到端加密。服务器可见连接元数据、路由及本服务的接入码，保管好服务器权限。
- 队列采用 [Node.js 内置 SQLite](https://nodejs.org/api/sqlite.html)，在单进程内存中运行。数据库页容量上限 64 MiB，另需预留 TLS、JSON 和运行时内存。最多同时处理 4 个请求，不可用多个不共享状态的实例轮询负载均衡。重启会丢失待处理请求和回执。Windows 保留请求去重记录。收到未确认提示请先查看最新任务状态。
- 轮换时使用新的摘要文件路径，将服务器和两个客户端一起更新。停用时先关闭远程线路、停止服务器，保留原配对。签名和更新策略取决于私有发行渠道。
- 运行 .venv\Scripts\python.exe -m pytest tests/test_standalone_relay.py 可用临时证书和虚拟凭据验证本地端到端流程。CI 中的域名、证书、接入码和任务均为测试数据。真实手机、域名和运营商网络需单独验证。
