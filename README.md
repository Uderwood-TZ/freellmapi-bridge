<p align="center"><img src="assets/hero.svg" alt="FreeLLMAPI Bridge for Codex" width="100%"></p>

<h1 align="center">FreeLLMAPI Bridge</h1>
<p align="center">
  <a href="https://github.com/Uderwood-TZ/freellmapi-bridge/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/Uderwood-TZ/freellmapi-bridge?style=flat-square&amp;color=3659cb"></a>
  <a href="https://github.com/Uderwood-TZ/freellmapi-bridge/actions/workflows/test.yml"><img alt="Tests" src="https://github.com/Uderwood-TZ/freellmapi-bridge/actions/workflows/test.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-137969?style=flat-square"></a>
</p>
<p align="center"><a href="#quick-start">Quick start</a> · <a href="#managed-gateway">Local gateway</a> · <a href="#中文">中文</a> · <a href="https://uderwood-tz.github.io/codex-bridges/projects/freellmapi/">Website</a> · <a href="CHANGELOG.md">Changelog</a></p>

Ask a model through [FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) without changing the model running Codex. The bridge checks live routes before each question, requests the highest supported reasoning level by default and reports which route answered.

```text
@FreeLLMAPI Which models are ready, and what effort levels do they support?
@FreeLLMAPI What is the difference between a phase velocity and a group velocity?
@FreeLLMAPI Use ovh:gpt-oss-20b at low effort for this one question. What is 8 × 9?
```

## Quick start

Use Windows, Python 3.10+ and a Codex client with local plugin support. The bridge uses Python's standard library. Choose **one** marketplace.

```powershell
codex plugin marketplace add Uderwood-TZ/freellmapi-bridge
codex plugin add freellmapi@freellmapi-bridge
```

<details>
<summary>Already using Codex Bridges?</summary>

Install the same plugin from the [shared marketplace](https://github.com/Uderwood-TZ/codex-bridges).

```powershell
codex plugin marketplace upgrade codex-bridges
codex plugin add freellmapi@codex-bridges
```

</details>

Choose [a dedicated local gateway](#managed-gateway) or use an existing trusted deployment. For an existing gateway, provide these values through the environment that launches Codex. Keep credentials out of messages, source control and shell history.

| Variable | Use |
| --- | --- |
| `FREELLMAPI_BASE_URL` | Defaults to `http://127.0.0.1:3001/v1`. Remote deployments require HTTPS. |
| `FREELLMAPI_API_KEY` | The gateway's unified key for `/v1`. Provider keys stay in the gateway. |
| `FREELLMAPI_DASHBOARD_TOKEN` | A separate, sensitive dashboard session token. Required for model-level capability checks and inference. The unified key alone can list ready routes. |

Restart the client after changing environment variables. In a fresh chat, select **@FreeLLMAPI** and ask which models are ready. A healthy gateway can report zero eligible models.

## Managed gateway

The optional Windows launcher starts a dedicated [FreeLLMAPI v0.16.88](https://github.com/tashfeenahmed/freellmapi/releases/tag/v0.16.88) server on first use. It requires Node.js 24, npm, Git and a private, user-writable folder. The commands below build only the server using the upstream lockfile. Run them from a checkout of this repository, with port 3001 free and no external gateway variables set.

```powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'FreeLLMAPI-Local'
$gateway = Join-Path $homeDir 'gateway'
git clone --depth 1 --branch v0.16.88 https://github.com/tashfeenahmed/freellmapi.git $gateway
Push-Location $gateway
npm.cmd ci --workspace=server --workspace=shared --ignore-scripts --no-audit --no-fund
node node_modules/typescript/bin/tsc -p server/tsconfig.json
Pop-Location
python plugins/freellmapi/managed.py $homeDir
```

- The launcher registers a path in `%LOCALAPPDATA%\FreeLLMAPI-Bridge\gateway.json`. Local credentials use Windows DPAPI. Keep the entire data directory private, including the gateway's own SQLite database.
- The gateway binds to `127.0.0.1:3001`. It can remain running between calls. To stop it, close only the dedicated Node process or sign out of Windows. The next tool call starts it again. To unregister, remove the profile file after stopping the process. The data directory remains yours.
- The gateway downloads its initial catalog on first use. The bridge refreshes public availability and free pricing for managed providers on demand.
- Setting any external gateway variable selects external mode. The bridge never combines a managed credential with a different endpoint.

## How a question travels

| Tool | What you get |
| --- | --- |
| `status` | Connection, route availability, default effort and whether a prompt can be sent |
| `list_models` | Selectable IDs, effort sources and an optional list of excluded catalog entries |
| `sync_models` | Register missing free routes on the dedicated gateway without sending a question |
| `ask` | Answer, selected model, attempt count, rate-limited routes, effort and usage |

### Live free routes and reasoning

The managed bridge checks its own gateway and three public catalogs whenever you ask or inspect models. No model IDs are frozen into the candidate list. A model may appear, enter cooldown or disappear between requests.

| Public catalog | Managed selection policy |
| --- | --- |
| [OVH](https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/models) | Anonymous text generation routes. Skip specialist endpoints and models without output capacity. |
| [Kilo](https://api.kilo.ai/api/gateway/models) | Text output and zero prices across advertised price fields, including explicit zero input and output prices. |
| [AI Horde](https://oai.aihorde.net/v1/models) | At least one active community worker. Select an exact ID to send a prompt to a third-party worker. |

The bridge checks for an enabled anonymous account at each provider and rejects mixed credential pools. It never creates a provider account. A failed public lookup excludes that provider from the current snapshot. Existing external gateways keep their own models and credentials.

**Discover new models.** `list_models` reports `pending` IDs found outside the local gateway. Run `sync_models` to register up to 64 missing entries per batch. Automatic managed questions also check for new entries. A named question can register its target. The bridge only adds built-in provider models, never an arbitrary endpoint. Models that disappear from public catalogs leave the selectable list. Their local records remain intact.

**Check evidence.** Each selectable route shows whether it can be chosen automatically and, when available, the latest outcome recorded by this gateway in the last 24 hours. This query reads status metadata from the local database. It does not read prompts or answer text. Recent authentication failures, unavailable models and timeouts can put routes on a temporary hold. A recent response alone says nothing about its quality.

**Keep maximum effort.** Automatic selection favors the highest available setting. OVH Qwen3.8 uses its declared native `xhigh` default by omitting the wire parameter. Elsewhere the bridge uses model-specific controls or requests the gateway’s highest compatible level. [FreeLLMAPI 0.16.88](https://github.com/tashfeenahmed/freellmapi/blob/v0.16.88/server/src/lib/sampling-params.ts) normalizes explicit `max` and `xhigh` to `high`. The provider may advertise a higher ceiling than the gateway can forward. Compare `provider_max`, `selected_effort`, `requested_effort` and `effort_source`. Providers control the actual computation.

Community workers, free router aliases and models without a controllable reasoning level require an explicit selection. They stay out of automatic routing and failover.

### Rate limits

The default managed route is automatic. A 429 refreshes the catalog and prefers a different provider. The bridge sends at most four requests, each to a different route. It skips exhausted entries, preserves explicit effort choices and reports which models returned 429. A timeout, authentication failure, route mismatch or any other HTTP status stops the sequence.

- Set `allow_fallback=false` to prevent the bridge sending a question on to another model.
- A named model or an external gateway disables switching by default. Set `allow_fallback=true` to opt in. External gateways can have paid providers. Restrict their keys and models before enabling fallback.
- Automatic switching can send the same text to both OVH and Kilo. Upstream gateways may implement their own retry policies.

## Privacy and tests

The public catalog requests carry no gateway credentials or prompts. The text supplied to `ask` goes to the gateway and the selected providers. AI Horde community workers can see questions sent to them. The gateway may log requests and usage. No built-in tool reads your workspace, controls the desktop or changes Codex model settings. The launcher runs a separate upstream application with its own network and storage behavior.

```powershell
python -m unittest discover -s tests -v
```

The tests run a loopback HTTP fixture and real stdio subprocesses with synthetic credentials. They require no live quota.

## 中文

在 Codex 里选 **@FreeLLMAPI**。默认使用最高推理档。Qwen3.8 使用原生 `xhigh`，其他模型按元数据或网关最高档 `high` 发送。服务商实际采用的计算量无法单凭返回结果核实。

已有网关可按[快速安装](#quick-start)配置。没有网关可用[本机托管方案](#managed-gateway)。每次查看或提问都会重查 OVH、Kilo 和 AI Horde 的目录。用 `sync_models` 登记新增线路。社区节点、自由路由别名和不能调档的模型只在点名时使用。自动模式遇到 429 会优先换供应商，同一问题可能发往 OVH 和 Kilo，最多尝试 4 个不同模型。点名模型或使用外部网关时，默认不切换。

---

Independent MIT-licensed integration. [Upstream project](https://github.com/tashfeenahmed/freellmapi) · [Codex Bridges](https://uderwood-tz.github.io/codex-bridges/) · [Report an issue](https://github.com/Uderwood-TZ/freellmapi-bridge/issues)
