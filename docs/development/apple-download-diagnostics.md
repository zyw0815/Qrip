# Apple Music download request diagnostics (#120)

## English

The failure details and **Copy safe error report** now retain these optional fields on each exception:

- `service`: `wrapper`, `apple_music` or `itunes`. A Wrapper HTTP status belongs to the local audio service, not Apple's upstream response.
- `operation`: a fixed, reviewed API operation such as `wrapper_playback`, `get_webplayback` or `get_lyrics`.
- `bridge_code`: an allowlisted code from the Wrapper error envelope, such as `playback_failed`, `playback_unavailable` or `invalid_playback_response`.
- `bridge_retryable` / `bridge_restart_required`: boolean hints from the same error envelope. A service restart hint is not a request to reboot Windows; these fields do not trigger actions.

Gamdl 4.1.3 otherwise drops the Wrapper error body when translating an unsuccessful HTTP response. Per-client request observers preserve only the fixed fields on the raised exception. Request-local context prevents concurrent requests or earlier retry responses from supplying another request's error. Invalid/unknown bodies and labels are omitted, not exported verbatim. Backend and frontend both enforce the allowlist.

For another failure, expand the failed track's error details and send **Copy safe error report**, with the application version. The report excludes raw bodies, request URLs/parameters, credentials, tokens, proxy addresses and local paths. Installation/login diagnostics are a separate report.

The v1.2.1 diagnostic-only change left source selection, tagging, whole-track retries and temporary-file cleanup as they were. At the maintainer's request, that update used compilation/static checks without automated or download tests. The reopened issue now includes a report identifying `wrapper_playback / playback_failed`; the follow-up implementation and its separate test evidence are recorded in [quality and metadata validation](apple-quality-and-metadata-validation.md).

## 中文

失败曲目的错误详情和**复制脱敏错误报告**会在异常中保留以下可选字段：

- `service`：`wrapper`、`apple_music` 或 `itunes`。Wrapper 的 HTTP 状态属于本机音频服务，不是 Apple 上游的响应状态。
- `operation`：经过审核的固定接口操作名，例如 `wrapper_playback`、`get_webplayback`、`get_lyrics`。
- `bridge_code`：Wrapper 错误响应中的白名单错误码，例如 `playback_failed`、`playback_unavailable`、`invalid_playback_response`。
- `bridge_retryable` / `bridge_restart_required`：同一错误响应中的布尔提示。重启服务不等于重启 Windows，这些字段只用于显示，不会触发操作。

Gamdl 4.1.3 在转换 HTTP 错误时会丢弃 Wrapper 响应体，因此在每个客户端的请求边界提前保存固定字段，并附在抛出的异常上。每次异步请求使用独立上下文，避免串入并发请求或前一次重试的错误。异常响应体和未知标签不原样导出，后端与前端都会重新检查白名单。

再次失败时，请展开失败曲目的错误详情，点击**复制脱敏错误报告**，连同软件版本发给维护者。报告不含原始响应、请求链接／参数、账号凭据、令牌、代理地址或本地路径。安装／登录诊断是另一份报告。

v1.2.1 当时只补诊断，音源选择、标签处理、整曲重试和临时文件清理沿用原逻辑。按维护者当时的要求，该轮只做编译／静态检查，未运行自动测试或下载测试。重新打开 issue 后，用户提供的报告已定位到 `wrapper_playback / playback_failed`；后续修复与本轮独立测试记录见[音质与元数据验证](apple-quality-and-metadata-validation.md)。
