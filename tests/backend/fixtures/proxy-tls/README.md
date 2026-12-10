# Synthetic loopback TLS fixture

This publicly committed key is **test data, not a credential**. Never use it for a deployed service. The self-signed certificate is restricted by the test servers to loopback. It is valid from 2020 to 2100 for localhost, 127.0.0.1 and the reserved `qrip-proxy.invalid` name so CI clocks and DNS do not affect the TLS regression. Tests trust it only through a temporary SSL context; it is never installed into system or application trust stores. Network fixtures use dynamically allocated ports and never forward traffic outside loopback.

这是公开的合成测试密钥，不是账号凭据，不得用于生产服务。证书只在测试 SSL 上下文中信任，不安装到系统或应用证书库。测试仅监听并转发回环地址，端口动态分配。
