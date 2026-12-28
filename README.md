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
- The gateway downloads its model catalog on first start. Managed chat is restricted to the anonymous OVH GPT-OSS 120B and 20B routes when the catalog marks them ready. No provider signup or paid key is bundled. These routes have limited capacity and may both be exhausted.
- Setting any external gateway variable selects external mode. The bridge never combines a managed credential with a different endpoint.

## How a question travels

| Tool | What you get |
| --- | --- |
| `status` | Connection, route availability, default effort and whether a prompt can be sent |
| `list_models` | Ready model IDs and verified effort levels, with unverified routes listed separately |
| `ask` | Final answer, requested effort, selected model, route and available token counts |

The first two calls do not send a model prompt. For each question the bridge matches provider-qualified ready models against `/api/fallback` and checks parameter support. `max` means the highest advertised effort on the selected route, normally [`high` on the gateway's scale](https://github.com/tashfeenahmed/freellmapi/blob/v0.16.88/server/src/lib/sampling-params.ts). A reported maximum thinking budget is sent with the highest level. The response reports what was requested. Only the provider controls the computation.

Automatic selection favors the highest level, then OVH 120B, then 20B, then gateway order. For external gateways, restrict the configured providers and keys to those you intend to use. A gateway may route to paid providers. The name FreeLLMAPI does not guarantee free usage.

**If a route is missing**, check the catalog, the dashboard session and the available quota. An explicit model or effort must match. The bridge rejects unverified routes, mismatched provider headers and empty answers. It does not automatically resubmit failed prompts. An upstream gateway may perform its own retries.

## Privacy and tests

Only the question supplied to `ask` goes to the gateway and its chosen provider. The gateway may log requests and usage. No built-in tool reads your workspace, controls the desktop or changes Codex model settings. The launcher runs a separate upstream application with its own network and storage behavior.

```powershell
python -m unittest discover -s tests -v
```

The tests run a loopback HTTP fixture and real stdio subprocesses with synthetic credentials. They require no live quota.

## 中文

在 Codex 里选 **@FreeLLMAPI**，可以直接问问题，也可以先说“列出当前可用模型和推理档位”。默认用 `max`，按所选模型声明的能力请求最高档，通常是 `high`。指定模型时请使用列表中的完整 ID。每次请求独立选档，下一次仍默认最高档。

已有网关可按[快速安装](#quick-start)配置。没有网关可以使用[本机托管方案](#managed-gateway)，首次调用时在后台启动，只走两条免密 OVH 线路。显示 `exhausted` 表示上游额度暂不可用，恢复后会自动重新列入。插件不会为了拿到回答擅自降低推理档位或重发问题。自建网关的费用取决于你接入的服务商。

---

Independent MIT-licensed integration. [Upstream project](https://github.com/tashfeenahmed/freellmapi) · [Codex Bridges](https://uderwood-tz.github.io/codex-bridges/) · [Report an issue](https://github.com/Uderwood-TZ/freellmapi-bridge/issues)
