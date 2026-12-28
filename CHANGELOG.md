# Changelog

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
