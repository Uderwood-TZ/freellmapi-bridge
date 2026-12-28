"""FreeLLMAPI for Codex. Each request owns its model, effort and HTTP client."""
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import discovery
import managed
from transport import ApiError, Client, DEFAULT_URL

VERSION = "1.2.0"
OUTPUT_LOCK = threading.Lock()
REQUEST = threading.local()


def check_cancelled():
    event = getattr(REQUEST, "cancelled", None)
    if event and event.is_set():
        raise ApiError("CANCELLED", "Cancelled before sending the prompt.")
EFFORTS = ("none", "low", "medium", "high")
MAX_ATTEMPTS = 4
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


def eligible(c, live, rows, feeds, history):
    result = {}
    for row in rows:
        platform, model = row.get("platform"), row.get("modelId")
        if not isinstance(model, str) or not isinstance(platform, str):
            continue
        name = platform + ":" + model
        meta = live.get(name)
        if not meta or not discovery.MODEL_ID.fullmatch(model) or not re.fullmatch(r"[a-z0-9_.-]+", platform):
            continue
        if c.pid and (name not in feeds or row.get("source") not in ("catalog", "user")
                      or row.get("keyId") or row.get("endpointScope")):
            continue
        if (row.get("enabled") is not True or not row.get("keyCount") or row.get("retiredUpstream")
                or row.get("source") == "custom" or row.get("effectiveModelId") not in (None, model)
                or row.get("qualifiedModelId") not in (None, name)):
            continue
        params = meta.get("supported_parameters") or []
        capability = row.get("reasoning") or {}
        if not isinstance(capability, dict) or not isinstance(params, list):
            continue
        if platform in ("mistral", "cohere", "cloudflare", "radeon"):
            continue
        if platform == "openrouter" and not model.endswith(":free"):
            continue
        declared = capability.get("efforts")
        public = feeds.get(name, {}).get("levels", [])
        source = "dashboard"
        outcome = history.get(name, ("untested", False))[0]
        # Provider defaults are deliberately not represented as tunable settings.
        manual = (platform == "aihorde" or outcome == "alias" or
                  (platform == "kilo" and (model.startswith("~") or model.endswith("/free"))))
        if isinstance(declared, list) and "reasoning_effort" in params:
            levels = [e for e in EFFORTS if e in declared]
            if not levels or levels[-1] == "none":
                continue
        elif not c.pid:
            continue
        elif platform == "ovh" and model.casefold().startswith("qwen3.8-"):
            # v0.16.88 normalizes xhigh to high. OVH declares xhigh the native
            # default for this family and rejects an explicit high.
            levels, source = ["xhigh"], "provider_default"
        elif (platform == "aihorde" or "reasoning_effort" not in params or
              (platform == "ovh" and re.search(r"(?i)llama|mistral|qwen.*-vl-|^olala-", model))):
            levels, source, manual = [], "not_adjustable", True
        elif public:
            levels = [e for e in EFFORTS if e in public]
            source = "provider_catalog"
            if not levels or levels[-1] == "none":
                levels, source, manual = [], "not_adjustable", True
        else:
            levels, source = ["high"], "gateway_request"
        item = {"model": name, "efforts": levels, "highest": levels[-1] if levels else None,
                "effort_source": source, "automatic": not manual}
        if c.pid:
            item["last_gateway_outcome"] = outcome
            if public:
                item["provider_max"] = next((e for e in ("max", "xhigh", "high", "medium", "low")
                                             if e in public), None)
        budget = (capability.get("thinkingBudget") or {}).get("max")
        if type(budget) is int and budget > 0:
            item["thinking_budget_max"] = budget
        elif platform == "google":
            continue
        result[name] = item
    return sorted(result.values(), key=lambda r: (
        not r["automatic"], -((None,) + EFFORTS + ("xhigh",)).index(r["highest"]),
        r.get("last_gateway_outcome", "success") != "success",
        r.get("provider_max") in ("xhigh", "max"),
        r["effort_source"] == "gateway_request"))


def catalog(c, *, sync=False, target=None):
    deadline = time.monotonic() + (22 if c.pid else 0)
    while True:
        check_cancelled()
        models = c.call(MODELS, c.key)[0]["data"]
        live = {m["id"]: m for m in models if m.get("available") is True
                and m.get("execution_status") == "ready" and ":" in m.get("id", "")}
        rows = c.call("/api/fallback", c.session)[0] if c.session else []
        if not c.pid or live or time.monotonic() >= deadline:
            break
        time.sleep(1)
    states, feeds, history, failed = {}, {}, {}, []
    pending, added, rejected, excluded = {}, [], [], []
    if c.pid:
        feeds, failed = discovery.discover(c)
        history = discovery.recent(c)
        existing = {r["platform"] + ":" + r["modelId"] for r in rows}
        all_rows = c.call("/v1/models?provider_qualified=true", c.key)[0]["data"]
        known = {m["id"]: m for m in all_rows}
        pending = {k: v for k, v in feeds.items() if k not in existing and k not in known}
        if pending and (sync or target in pending):
            selected = sorted(pending)[:64] if sync else [target]
            for name in selected:
                check_cancelled()
                if time.monotonic() > deadline + 20:
                    break
                try:
                    discovery.register(c, name, pending[name])
                    added.append(name)
                except ApiError as exc:
                    if exc.code != "HTTP_409":
                        rejected.append(name)
            # A concurrent window may have inserted the same route.
            models = c.call(MODELS, c.key)[0]["data"]
            live = {m["id"]: m for m in models if m.get("available") is True
                    and m.get("execution_status") == "ready" and ":" in m.get("id", "")}
            rows = c.call("/api/fallback", c.session)[0]
            for row in rows:
                pending.pop(row["platform"] + ":" + row["modelId"], None)
        for name in feeds:
            if name in pending:
                continue
            if name not in live:
                states[name] = known.get(name, {}).get("execution_status") or "unavailable"
            elif history.get(name, (None, False))[1]:
                states[name] = history[name][0]
        excluded = sorted(k for k in live if k not in feeds and k.split(":", 1)[0] in discovery.URLS)
        live = {k: v for k, v in live.items() if k in feeds and k not in states}
    choices = eligible(c, live, rows, feeds, history)
    return {"models": choices, "unavailable": states, "pending": sorted(pending),
            "added": added, "registration_failed": rejected, "catalog_errors": failed,
            "other_ready_not_selectable": excluded,
            "ready_without_verified_effort": sorted(set(live) - {r["model"] for r in choices}),
            "ready_routes": len(live), "eligible_routes": len(choices),
            "automatic_routes": sum(x["automatic"] for x in choices),
            "other_ready_count": len(excluded), "dashboard": bool(c.session),
            "default_effort": "max"}


def status():
    c = connect()
    info = catalog(c)
    routes = info.pop("models")
    for field in ("other_ready_not_selectable", "ready_without_verified_effort", "added", "registration_failed"):
        info.pop(field)
    default = next((r for r in routes if r["automatic"]), None)
    return {**info, "connected": True, "mode": "managed" if c.pid else "external",
            "auto_failover": bool(c.pid), "default_route": default,
            "can_ask": default is not None, "version": VERSION}


def list_models(include_other=False):
    info = catalog(connect())
    if include_other is not True:
        info["other_ready_not_selectable"] = []
    return info


def sync_models():
    c = connect()
    if not c.pid:
        raise ApiError("EXTERNAL_GATEWAY", "Only dedicated managed gateways support adding routes.")
    info = catalog(c, sync=True)
    return {k: info[k] for k in ("added", "registration_failed", "pending", "catalog_errors",
                                  "eligible_routes", "automatic_routes")}


def ask(prompt, model="auto", effort="max", max_output_tokens=None, allow_fallback=None):
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100000
            or not isinstance(model, str) or effort not in ("max", "xhigh", *EFFORTS)
            or (max_output_tokens is not None and (type(max_output_tokens) is not int
                                                    or not 1 <= max_output_tokens <= 131072))):
        raise ApiError("INVALID_ARGUMENTS", "Check prompt, model, effort and token limit.")
    c = connect()
    if not c.session:
        raise ApiError("NO_METADATA", "Set FREELLMAPI_DASHBOARD_TOKEN locally to check model capabilities.")
    if allow_fallback is not None and type(allow_fallback) is not bool:
        raise ApiError("INVALID_ARGUMENTS", "allow_fallback must be a boolean.")
    switch = (model == "auto" and bool(c.pid)) if allow_fallback is None else allow_fallback
    limited = []
    deadline = time.monotonic() + 145
    while True:
        snapshot = catalog(c, sync=bool(c.pid and not limited and model == "auto"), target=model)
        choices, states = snapshot["models"], snapshot["unavailable"]
        available = [r for r in choices if r["model"] not in limited
                     and (r["automatic"] or r["model"] == model)
                     and (effort == "max" or effort in r["efforts"])]
        row = next((r for r in available if r["model"] == model), None)
        if row is None and (model == "auto" or (switch and (limited or states.get(model) == "exhausted"))):
            if limited:
                # Prefer another provider after a rejection. The fresh catalog
                # excludes any routes the gateway has put in cooldown.
                previous = limited[-1].split(":", 1)[0]
                available.sort(key=lambda r: r["model"].split(":", 1)[0] == previous)
            row = next(iter(available), None)
        if not row:
            if limited or states.get(model) == "exhausted" or (
                    model == "auto" and not choices and "exhausted" in states.values()):
                raise ApiError("RATE_LIMIT", "No remaining ready route. Check status before sending again.")
            raise ApiError("NO_ROUTE", "No ready route with the requested effort. Try list_models.")
        check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining < 3:
            raise ApiError("DEADLINE", "No time left for another attempt.")
        try:
            result = send(c, row, prompt, effort, max_output_tokens, min(100, remaining))
        except ApiError as error:
            if error.code != "HTTP_429":
                raise
            limited.append(row["model"])
            if not switch or len(limited) >= MAX_ATTEMPTS:
                raise ApiError("RATE_LIMIT", "Rate limited. No further attempts. Check status for availability.")
            continue
        result["rate_limited_routes"] = limited
        result["attempts"] = len(limited) + 1
        return result


def send(c, row, prompt, effort, max_output_tokens, timeout):
    selected = row["model"]
    level = row["highest"] if effort == "max" else effort
    payload = {"model": selected, "messages": [{"role": "user", "content": prompt}],
               "stream": False}
    if level and row["effort_source"] != "provider_default":
        payload["reasoning_effort"] = level
    if level == row["highest"] and "thinking_budget_max" in row:
        payload["reasoning"] = {"max_tokens": row["thinking_budget_max"]}
    if max_output_tokens is not None:
        if max_output_tokens <= payload.get("reasoning", {}).get("max_tokens", 0):
            raise ApiError("TOKEN_LIMIT", "Output limit must exceed the reasoning budget.")
        payload["max_tokens"] = max_output_tokens
    check_cancelled()
    obj, headers = c.call("/v1/chat/completions", c.key, payload, timeout=timeout)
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
    return {"answer": answer, "model": selected, "route": route,
            "requested_effort": payload.get("reasoning_effort"), "selected_effort": level,
            "effort_source": row["effort_source"], "provider_max": row.get("provider_max"),
            "requested_budget": payload.get("reasoning", {}).get("max_tokens"), "usage": tokens,
            "truncated": first.get("finish_reason") == "length"}


HANDLERS = {"status": status, "list_models": list_models, "sync_models": sync_models, "ask": ask}


def tool(name, description, properties=None, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties or {},
                            "required": list(required), "additionalProperties": False}}


TOOLS = [
    tool("status", "Check FreeLLMAPI and resolve the default route. No inference."),
    tool("list_models", "Refresh gateway and public catalogs. Named-only routes have automatic=false. No inference.",
         {"include_other": {"type": "boolean", "default": False,
                            "description": "Also list excluded managed routes for diagnostics only."}}),
    tool("sync_models", "Register newly discovered free routes on the managed gateway only. No prompts."),
    tool("ask", "Ask at max by default. Managed auto requests can switch models after HTTP 429.",
         {"prompt": {"type": "string", "minLength": 1, "maxLength": 100000},
          "model": {"type": "string", "default": "auto", "description": "auto or exact list_models ID"},
          "effort": {"type": "string", "enum": ["max", "xhigh", *EFFORTS], "default": "max"},
          "allow_fallback": {"type": "boolean",
                             "description": "Retry on 429 using other eligible routes. Defaults on only for managed auto. A named model is pinned unless true."},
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
