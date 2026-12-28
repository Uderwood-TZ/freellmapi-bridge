"""FreeLLMAPI for Codex. Each request owns its model, effort and HTTP client."""
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import managed
from transport import ApiError, Client, DEFAULT_URL

VERSION = "1.0.0"
OUTPUT_LOCK = threading.Lock()
REQUEST = threading.local()


def check_cancelled():
    event = getattr(REQUEST, "cancelled", None)
    if event and event.is_set():
        raise ApiError("CANCELLED", "Cancelled before sending the prompt.")
EFFORTS = ("none", "low", "medium", "high")
PREFERRED = ("ovh:gpt-oss-120b", "ovh:gpt-oss-20b")
MODELS = "/v1/models?execution_status=ready&provider_qualified=true"


def connect():
    base, key, session = (os.getenv("FREELLMAPI_" + name, "").strip()
                          for name in ("BASE_URL", "API_KEY", "DASHBOARD_TOKEN"))
    if not any((base, key, session)):
        cfg = managed.profile()
        if cfg and cfg.is_file():
            try:
                return managed.connect(cfg)
            except (OSError, ValueError, KeyError):
                raise ApiError("LOCAL_PROFILE", "Check the Windows gateway installation and profile.")
    if not key:
        raise ApiError("KEY_REQUIRED", "Set FREELLMAPI_API_KEY locally or configure a managed gateway.")
    return Client(base or DEFAULT_URL, key, session)


def eligible(c, live, rows):
    result = {}
    for row in rows:
        platform, model = row.get("platform"), row.get("modelId")
        if not isinstance(model, str) or not isinstance(platform, str):
            continue
        name = platform + ":" + model
        meta = live.get(name)
        if not meta or (c.pid and name not in PREFERRED):
            continue
        if (row.get("enabled") is not True or not row.get("keyCount") or row.get("retiredUpstream")
                or row.get("source") == "custom" or row.get("effectiveModelId") not in (None, model)
                or row.get("qualifiedModelId") not in (None, name)
                or not re.fullmatch(r"[a-z0-9_.-]+:[A-Za-z0-9_.:/-]+", name)):
            continue
        params = meta.get("supported_parameters") or []
        capability = row.get("reasoning") or {}
        if not isinstance(capability, dict) or not isinstance(params, list) or "reasoning_effort" not in params:
            continue
        if platform in ("mistral", "cohere", "cloudflare", "radeon"):
            continue
        if platform == "openrouter" and not model.endswith(":free"):
            continue
        declared = capability.get("efforts")
        if not isinstance(declared, list):
            continue
        levels = [e for e in EFFORTS if e in declared]
        if not levels or levels[-1] == "none":
            continue
        item = {"model": name, "efforts": levels, "highest": levels[-1]}
        budget = (capability.get("thinkingBudget") or {}).get("max")
        if type(budget) is int and budget > 0:
            item["thinking_budget_max"] = budget
        elif platform == "google":
            continue
        result[name] = item
    return sorted(result.values(), key=lambda r: (
        -EFFORTS.index(r["highest"]),
        PREFERRED.index(r["model"]) if r["model"] in PREFERRED else len(PREFERRED)))


def catalog(c):
    deadline = time.monotonic() + (25 if c.pid else 0)
    while True:
        check_cancelled()
        models = c.call(MODELS, c.key)[0]["data"]
        live = {m["id"]: m for m in models if m.get("available") is True
                and m.get("execution_status") == "ready" and ":" in m.get("id", "")}
        states = {}
        if c.pid:
            live = {name: m for name, m in live.items() if name in PREFERRED}
            if len(live) != len(PREFERRED):
                all_rows = c.call("/v1/models?provider_qualified=true", c.key)[0]["data"]
                states = {m["id"]: m.get("execution_status") for m in all_rows
                          if m.get("id") in PREFERRED and m["id"] not in live}
        if live or states or time.monotonic() >= deadline:
            break
        time.sleep(1.5)
    rows = c.call("/api/fallback", c.session)[0] if c.session else []
    choices = eligible(c, live, rows)
    return live, choices, states


def status():
    c = connect()
    live, choices, states = catalog(c)
    return {"connected": True, "mode": "managed" if c.pid else "external",
            "ready_routes": len(live), "unavailable": states, "dashboard": bool(c.session),
            "default_effort": "max", "default_route": choices[0] if choices else None,
            "can_ask": bool(choices), "version": VERSION}


def list_models():
    c = connect()
    live, choices, states = catalog(c)
    return {"models": choices, "unavailable": states, "ready_without_verified_effort": sorted(
        set(live) - {r["model"] for r in choices}),
        "dashboard": bool(c.session), "default_effort": "max"}


def ask(prompt, model="auto", effort="max", max_output_tokens=None):
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100000
            or not isinstance(model, str) or effort not in ("max", *EFFORTS)
            or (max_output_tokens is not None and (type(max_output_tokens) is not int
                                                    or not 1 <= max_output_tokens <= 131072))):
        raise ApiError("INVALID_ARGUMENTS", "Check prompt, model, effort and token limit.")
    c = connect()
    if not c.session:
        raise ApiError("NO_METADATA", "Set FREELLMAPI_DASHBOARD_TOKEN locally to check model capabilities.")
    _, choices, states = catalog(c)
    row = next((r for r in choices if (model == "auto" or model == r["model"])
                and (effort == "max" or effort in r["efforts"])), None)
    if row is None:
        if states.get(model) == "exhausted" or (model == "auto" and not choices and "exhausted" in states.values()):
            raise ApiError("RATE_LIMIT", "Provider quota exhausted. Wait for the gateway to report ready. No prompt sent.")
        raise ApiError("NO_ROUTE", "No ready route with the requested reasoning support. Try list_models.")
    selected = row["model"]
    level = row["highest"] if effort == "max" else effort
    payload = {"model": selected, "messages": [{"role": "user", "content": prompt}],
               "stream": False, "reasoning_effort": level}
    if level == row["highest"] and "thinking_budget_max" in row:
        payload["reasoning"] = {"max_tokens": row["thinking_budget_max"]}
    if max_output_tokens is not None:
        if max_output_tokens <= payload.get("reasoning", {}).get("max_tokens", 0):
            raise ApiError("TOKEN_LIMIT", "Output limit must exceed the reasoning budget.")
        payload["max_tokens"] = max_output_tokens
    check_cancelled()
    obj, headers = c.call("/v1/chat/completions", c.key, payload)
    route = headers.get("X-Routed-Via")
    if (route != selected.replace(":", "/", 1)
            or headers.get("X-Fallback-Attempts", "0") not in ("", "0")
            or obj.get("model") not in (selected, selected.split(":", 1)[1])):
        raise ApiError("ROUTE_MISMATCH", "The response did not confirm the selected route. No retry.")
    choices = obj.get("choices") or []
    first = choices[0] if choices else {}
    answer = (first.get("message") or {}).get("content")
    if not isinstance(answer, str) or not answer.strip():
        raise ApiError("EMPTY_ANSWER", "No final text received. No retry.")
    usage = obj.get("usage") or {}
    tokens = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
              if type(usage.get(k)) is int}
    count = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if type(count) is int:
        tokens["reasoning_tokens"] = count
    for secret in (c.key, c.session):
        if secret:
            answer = answer.replace(secret, "[redacted]")
    return {"answer": answer, "model": selected, "route": route, "requested_effort": level,
            "requested_budget": payload.get("reasoning", {}).get("max_tokens"), "usage": tokens,
            "truncated": first.get("finish_reason") == "length"}


HANDLERS = {"status": status, "list_models": list_models, "ask": ask}


def tool(name, description, properties=None, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties or {},
                            "required": list(required), "additionalProperties": False}}


TOOLS = [
    tool("status", "Check FreeLLMAPI and resolve the default route. No inference."),
    tool("list_models", "Live provider-qualified models and verified effort options. No inference."),
    tool("ask", "Send one explicit prompt. Omit effort for the highest supported level.",
         {"prompt": {"type": "string", "minLength": 1, "maxLength": 100000},
          "model": {"type": "string", "default": "auto", "description": "auto or exact list_models ID"},
          "effort": {"type": "string", "enum": ["max", *EFFORTS], "default": "max"},
          "max_output_tokens": {"type": "integer", "minimum": 1, "maximum": 131072}},
         ("prompt",))
]

def reply(message):
    params = message.get("params", {})
    method = message.get("method")
    result = {"jsonrpc": "2.0", "id": message["id"]}
    if not isinstance(params, dict):
        result["error"] = {"code": -32602, "message": "Invalid parameters."}
    elif method == "initialize":
        result["result"] = {"protocolVersion": params.get("protocolVersion", "2025-03-26"),
                            "serverInfo": {"name": "freellmapi", "version": VERSION},
                            "capabilities": {"tools": {}}}
    elif method == "ping":
        result["result"] = {}
    elif method == "tools/list":
        result["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        failed = False
        try:
            value = HANDLERS[params["name"]](**params.get("arguments", {}))
        except ApiError as exc:
            value, failed = {"code": exc.code, "error": str(exc)}, True
        except (ValueError, TypeError, KeyError):
            value, failed = {"code": "INVALID_ARGUMENTS", "error": "Check the tool name and input schema."}, True
        except Exception:
            value, failed = {"code": "INTERNAL_ERROR", "error": "The local FreeLLMAPI bridge encountered an unexpected error."}, True
        result["result"] = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                            "isError": failed}
    else:
        result["error"] = {"code": -32601, "message": "Method unavailable."}
    with OUTPUT_LOCK:
        print(json.dumps(result, ensure_ascii=True), flush=True)


def main():
    workers = ThreadPoolExecutor(max_workers=4)
    events = {}
    event_lock = threading.Lock()

    def process(msg, event):
        REQUEST.cancelled = event
        try:
            if not event.is_set():
                reply(msg)
        finally:
            with event_lock:
                events.pop(msg["id"], None)

    try:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(message, dict):
                continue
            if message.get("method") == "notifications/cancelled":
                params = message.get("params")
                key = params.get("requestId") if isinstance(params, dict) else None
                with event_lock:
                    if isinstance(key, (int, str)) and key in events:
                        events[key].set()
                continue
            request_id = message.get("id")
            if not isinstance(request_id, (int, str)):
                continue
            if message.get("method") == "tools/call":
                with event_lock:
                    if request_id in events:
                        continue
                    event = events[request_id] = threading.Event()
                workers.submit(process, message, event)
            else:
                reply(message)
    finally:
        workers.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    main()
