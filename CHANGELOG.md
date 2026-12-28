# Changelog

## 1.1.0

### More free routes and automatic recovery from rate limits

- **13 managed candidates across OVH and Kilo.** The first release required a dashboard effort slider, which filtered out valid free routes. In addition to GPT-OSS 120B and 20B, the managed pool now includes DeepSeek V4.1 Flash, five Qwen routes, four Nemotron routes and Gemma 4. Eligibility still requires a ready, enabled catalog entry and parameter support. Capacity changes throughout the day.
- **Maximum reasoning remains the default.** Qwen3.8-27B rejects `high` and identifies `xhigh` as its native default. The bridge omits the effort parameter there because FreeLLMAPI 0.16.88 normalizes an explicit `xhigh` to `high`. Other candidates use dashboard metadata or a tested `high` request. Responses distinguish the selected level, the value sent and the source of the setting. A provider can still choose its own computation.
- **Automatic mode handles HTTP 429.** Refresh the catalog before each switch, prefer a different provider, skip exhausted routes and try at most four distinct requests. Each attempt recomputes the maximum for that model. A fixed effort remains fixed. Named models and external gateways keep failover off unless explicitly enabled. Timeout, authentication, malformed responses and other HTTP failures do not trigger a replay.
- **Inspect the result.** `status` shows the number of selectable routes. `list_models(include_other=true)` separates other ready catalog entries from the tested pool. `ask` returns the final model, attempted count and rate-limited routes.
- **Tests.** Added regression checks for provider switching, pinned choices, external gateways, retry limits, native defaults and diagnostic-only entries. Provider availability is independent of the offline test suite.

### 中文更新

- 修复原版本只认可控制台推理滑块、导致大量免费线路被过滤的问题。托管候选池由 2 条增至 13 条，实时显示可用数量。
- 保留最高档默认值。Qwen3.8 使用服务商默认的 `xhigh`，其他线路按模型元数据或经过实测的 `high` 请求处理。返回结果区分选定档位、实际发送参数及其依据。
- 托管自动模式收到 429 后重查目录，优先换服务商，最多尝试 4 个不同模型。同一个问题可能发往 OVH 和 Kilo。指定模型或使用自建网关时默认不切换，除非显式开启。超时、鉴权失败及其他错误不会触发自动重发。
- 新增切换记录、可选模型计数、完整目录诊断和回归测试。旧版的两条 GPT-OSS 线路在额度恢复后仍可用。

## 1.0.0

### FreeLLMAPI in a Codex chat

- Install one Windows plugin with a local skill and three MCP tools. Use `status` to distinguish connectivity from available inference capacity and `list_models` to inspect a fresh provider-qualified catalog.
- Request the highest model-supported effort by default. The bridge resolves `max` against dashboard metadata, passes a numeric thinking budget when available, and reports the requested effort, model, provider route and usage separately.
- Send a single explicit prompt through `ask`. Each call owns its parameters and HTTP client. Parallel Codex windows can choose different models and effort levels without changing a global default.
- Support a dedicated Windows gateway alongside existing HTTPS or loopback deployments. Managed mode verifies the listening process, protects its credentials with DPAPI and coordinates startup across windows.
- Report exhausted managed routes, reject unavailable choices and return errors for mismatched responses. Errors omit raw gateway bodies. The bridge does not silently retry an inference.
- Include offline subprocess tests for concurrent calls, unsupported choices, missing metadata, routing mismatches and credential redaction. Anonymous provider quotas and model availability remain outside the bridge's control.

### 首个公开版本

- 新增 `@FreeLLMAPI`，可以查网关状态、查看实时可用模型和单次提问。能连通网关和能立即提问分别显示。
- 默认按模型能力选择最高推理档，返回实际请求的档位、模型、路由和可用的用量信息。多个窗口可以独立指定模型和档位。
- 支持独立 Windows 后台网关，使用本机回环端口、进程身份核验和当前用户加密凭据。已有网关也可以单独配置。
- 额度耗尽、参数不支持或回包路由不一致时明确报错。加入并发、参数、凭据保护和异常回包测试，不提供或承诺上游额度。
