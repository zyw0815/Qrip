# Qobuz proxy probe CA parity and diagnostics — issue #133

## English

### Cause and implementation

Baseline: develop `0108f9587f08e5cace07d595633ca6acbaedb143`. The affected user reported macOS 27.2.1 ARM64 / Qrip 1.2.2 with a Clash Verge system proxy. Launching with both proxy environment variables and `SSL_CERT_FILE` pointing at the bundled certifi CA restored login. Those variables were not individually tested on that user's machine, so the report does not establish two independent causes there.

The probe previously relied on aiohttp/OpenSSL defaults while the real streamrip login/spoofer sessions explicitly loaded certifi. The probe now reuses the same `get_aiohttp_connector_kwargs(verify_ssl=True)` helper. Certificate-chain and hostname verification remain enabled; no CA installation, global environment rewrite, verification bypass or hardcoded proxy port is introduced. The existing real-session/custom-CA policy is unchanged.

Logs distinguish `tls_configuration`, `tls_certificate`, `tls_handshake`, `timeout`, `dns`, `connection`, `proxy_connection`, `proxy_http`, `http_status`, `request` and `other`. HTTP failures include only the numeric status. Discovery distinguishes `proxy_not_configured` from `proxy_discovery_failed`; explicit bypass is `proxy_bypassed`. Neither raw exceptions nor proxy URLs/user-info are logged, including successful selection.

A standard-library macOS native lookup is used only if ordinary discovery yields no usable HTTP(S) proxy. This fixes environment dictionaries containing only an unrelated `NO_PROXY` item hiding native settings. Explicit environment proxy precedence and `NO_PROXY` matches are respected. Windows does not call the macOS reader. Direct-first selection, failed-probe rechecking, session cleanup, the one network-error login fallback and no credential-error retry remain covered by the existing regressions.

### Original/modified TLS and proxy matrix

Each case uses a new Python process, a real loopback TLS server and an HTTP CONNECT proxy with dynamic ports. A synthetic public fixture certificate models the bundled CA, while the OS-provided proxy is injected at the discovery boundary. No workaround variable means neither proxy variables nor `SSL_CERT_FILE` is supplied. The fixture certificate is not in the process's default trust store.

| Launch overrides | Original selects working proxy | Modified selects working proxy |
| --- | --- | --- |
| None | No | Yes |
| CA variable only | Yes | Yes |
| HTTP(S) proxy variables only | No | Yes |
| Both | Yes | Yes |

This reproduces the probe CA mismatch independently of account login. Negative cases still reject an untrusted certificate and a wrong TLS hostname. Additional tests cover missing CA files, CONNECT 407, safe logs, timeout/DNS/connection distinctions, cancellation, explicit proxy/bypass behavior, missing/failed discovery and cache behavior. The fixture key is intentionally public test data, restricted by the fixtures to loopback, and must never be deployed.

### Actual macOS checks and validation

On the maintainer's macOS 27.2.1 ARM64, a fresh process with only `NO_PROXY=localhost,127.0.0.1` returned no HTTP(S) proxy through the ordinary reader. The native reader found one unique configured proxy, and the new fallback recovered the same value without changing system settings. This is a real native-reader check; it does not establish that the reporting user had this environment variable.

With the installed app's actual certifi CA, unauthenticated GET probes of the public Qobuz endpoint succeeded both directly and explicitly through the current system proxy. No account login, password submission or music download was attempted in this check.

Local validation: **678 backend + 125 frontend + 77 Electron = 880 tests**, zero skipped; frontend build, Electron compilation and Node typecheck passed. These are Mac source/loopback/native-reader checks, not a new installer or native Windows CI result. Sanitized source hashes and results: [JSON evidence](evidence/qobuz-proxy-tls-20261210.json). Original source and verified forward/reverse patch evidence are retained outside the repository. Generated server processes, temporary profiles/dependency links and worktree are cleaned after completion; regression fixtures remain with the tests.

## 中文

### 原因与实现

基线为 develop `0108f9587f08e5cace07d595633ca6acbaedb143`。反馈用户使用 macOS 27.2.1 ARM64／Qrip 1.2.2 和 Clash Verge 系统代理，同时设置代理变量及指向自带 certifi CA 的 `SSL_CERT_FILE` 启动后登录恢复。用户机器上尚未逐个拆分变量，因此不据此认定那里有两个分别验证过的根因。

旧探测依赖 aiohttp／OpenSSL 默认配置，而正式 streamrip 登录／spoofer 请求明确加载 certifi。现在探测复用同一个 `get_aiohttp_connector_kwargs(verify_ssl=True)`。证书链和主机名校验继续开启，不安装 CA、不改全局环境、不绕过校验、不写死代理端口；正式请求及自定义 CA 的既有策略不变。

日志区分 `tls_configuration`、`tls_certificate`、`tls_handshake`、`timeout`、`dns`、`connection`、`proxy_connection`、`proxy_http`、`http_status`、`request`、`other`；HTTP 失败只附数字状态码。发现阶段区分 `proxy_not_configured`、`proxy_discovery_failed`，明确绕过为 `proxy_bypassed`。原始异常、含账号的代理 URL 均不输出，成功选路也不打印原始地址。

普通发现没有可用 HTTP(S) 代理时，才使用标准库的 macOS 原生读取回退，修复仅有无关 `NO_PROXY` 项的环境字典掩盖系统配置的情况。保留明确代理环境变量的优先级和 `NO_PROXY` 命中的绕过规则；Windows 不调用 Mac 读取器。既有直连优先、失败后重新探测、会话清理、网络登录失败仅一次代理回退、不重试凭据错误等行为继续有回归覆盖。

### 原版／修改版 TLS 代理对照

每组使用新 Python 进程、真实本地 TLS 服务和 HTTP CONNECT 代理，端口动态分配。公开合成证书模拟应用自带 CA，系统代理在发现边界注入。“不带变量”表示不设置代理变量或 `SSL_CERT_FILE`；合成证书不在默认信任库中。

| 启动附加变量 | 原版能选中可用代理 | 修改版能选中可用代理 |
| --- | --- | --- |
| 都不设置 | 否 | 是 |
| 只设置证书变量 | 是 | 是 |
| 只设置 HTTP(S) 代理变量 | 否 | 是 |
| 两者都设置 | 是 | 是 |

这独立于账号登录，复现了探测证书配置不一致。负向测试仍拒绝不受信任证书和错误 TLS 主机名。另覆盖 CA 文件缺失、CONNECT 407、日志脱敏、超时／DNS／连接分类、取消、明确代理／绕过规则、未配置／读取失败和缓存行为。测试密钥刻意公开，仅供回环测试，禁止用于生产服务。

### 真实 Mac 检查与验证

在维护者的 macOS 27.2.1 ARM64 上，新进程只设置 `NO_PROXY=localhost,127.0.0.1` 时，普通读取器没有 HTTP(S) 代理；原生读取器找到一个去重后的系统代理，新回退恢复了相同配置，全程不改系统设置。这是实际原生读取验证，不据此声称反馈用户也设置了该变量。

使用已安装应用的实际 certifi CA，对 Qobuz 公开接口作无账号 GET 探测，直连及明确经过当前系统代理均成功。本项不提交密码、不登录账号、不下载歌曲。

本地 **后端 678 + 前端 125 + Electron 77，共 880 项测试**通过，无跳过；前端构建、Electron 编译、Node 类型检查通过。本轮为 Mac 源码、本地 TLS 和原生读取验证，不写成新安装包或 Windows 原生 CI 结果。脱敏源码哈希与结果见 [JSON 证据](evidence/qobuz-proxy-tls-20261210.json)。原始源码和已验证的正反补丁保存在仓库外。完成后清理临时服务进程、配置／依赖及工作区，回归测试所需固定夹具保留在仓库。
