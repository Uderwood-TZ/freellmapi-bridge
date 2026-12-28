"""Exercise the stdio bridge against an in-process FreeLLMAPI stand-in.

Run from the project root with python -m unittest discover -s tests -v.
No running router, provider account or third-party test packages are needed.
"""

import json
import os
import secrets
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


SERVER = Path(__file__).resolve().parents[1] / "plugins" / "freellmapi" / "server.py"
LARGE = "ovh:gpt-oss-120b"
SMALL = "ovh:gpt-oss-20b"


class MockRouter(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200, route=None):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if route:
            self.send_header("X-Routed-Via", route)
        self.end_headers()
        self.wfile.write(payload)

    def record(self, body=None):
        url = urlsplit(self.path)
        router = self.server
        dashboard = url.path == "/api/fallback"
        key = router.session if dashboard else router.api_key
        authorized = self.headers.get("Authorization") == "Bearer " + key
        if dashboard:
            authorized |= self.headers.get("X-Dashboard-Token") == key
        with router.lock:
            router.calls.append((self.command, url.path, parse_qs(url.query), body))
        if not authorized:
            self.reply({"error": {"message": "Wrong credential for this endpoint"}}, 401)
            return None
        return url.path

    def do_GET(self):
        path = self.record()
        if path == "/v1/models":
            self.reply({"object": "list", "data": self.server.models})
        elif path == "/api/fallback":
            self.reply(self.server.rows)
        elif path is not None:
            self.reply({"error": {"message": "Unexpected endpoint"}}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.record(body)
        if path is None:
            return
        if path != "/v1/chat/completions":
            self.reply({"error": {"message": "Unexpected endpoint"}}, 404)
            return

        router = self.server
        status = getattr(router, "rejections", {}).get(body["model"])
        if status:
            self.reply({"error": {"message": "rejected"}}, status)
            return
        if router.barrier:
            # A sequential implementation cannot pass by recycling two responses.
            try:
                router.barrier.wait(timeout=8)
            except threading.BrokenBarrierError:
                self.reply({"error": {"message": "Requests did not overlap"}}, 409)
                return
        if router.echo_error:
            self.reply({"error": {"message": router.api_key + " " + router.session}}, 400)
            return

        model = body["model"].split(":", 1)[-1]
        prompt = body["messages"][-1]["content"]
        self.reply(
            {
                "id": "chatcmpl-local",
                "object": "chat.completion",
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "reply " + prompt},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
            route=router.override_route or body["model"].replace(":", "/", 1),
        )


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.router = r = ThreadingHTTPServer(("127.0.0.1", 0), MockRouter)
        self.addCleanup(r.server_close)
        r.api_key = secrets.token_hex(32)
        r.session = secrets.token_hex(32)
        r.calls = []
        r.lock = threading.Lock()
        r.barrier = None
        r.override_route = None
        r.echo_error = False
        r.models, r.rows = [], []
        for rank, name in enumerate((LARGE, SMALL), 1):
            model = name.split(":", 1)[1]
            r.models.append({
                "id": name, "object": "model", "name": model, "owned_by": "ovh",
                "available": True, "execution_status": "ready", "platforms": ["ovh"],
                "supported_parameters": ["max_tokens", "reasoning_effort"],
            })
            r.rows.append({
                "modelDbId": rank, "platform": "ovh", "modelId": model,
                "displayName": model, "qualifiedModelId": None, "source": "catalog",
                "enabled": True, "keyCount": 1, "priority": rank,
                "intelligenceRank": rank,
                "reasoning": {"efforts": ["low", "medium", "high"]},
            })
        worker = threading.Thread(target=r.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(r.shutdown)

    def call(self, name, arguments=None, *, error=False):
        r = self.router
        # Do not inherit real keys, proxy settings, or bridge overrides.
        allowed = {"PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "TEMP", "TMP", "LANG"}
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        env.update(
            PYTHONUTF8="1",
            NO_PROXY="127.0.0.1,localhost",
            FREELLMAPI_BASE_URL="http://127.0.0.1:" + str(r.server_port),
            FREELLMAPI_API_KEY=r.api_key,
            FREELLMAPI_DASHBOARD_TOKEN=r.session,
        )
        frames = [
            {"id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "local-test", "version": "1"},
            }},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}},
        ]
        stdin = "".join(json.dumps({"jsonrpc": "2.0", **f}) + "\n" for f in frames)
        proc = subprocess.run(
            [sys.executable, "-B", "-u", str(SERVER)], input=stdin, env=env,
            capture_output=True, encoding="utf-8", timeout=25,
        )
        for secret in (r.api_key, r.session):
            if secret in proc.stdout or secret in proc.stderr:
                self.fail("A credential was echoed in the child process output")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual([reply.get("id") for reply in replies], [1, 2], replies)
        self.assertIn("result", replies[0])
        self.assertIn("result", replies[1])
        result = replies[1]["result"]
        self.assertIs(result.get("isError"), error, result)
        return json.loads(result["content"][0]["text"])

    def posts(self):
        return [body for verb, _, _, body in self.router.calls if verb == "POST"]

    def managed(self):
        from unittest.mock import patch
        sys.path.insert(0, str(SERVER.parent))
        try:
            import server
        finally:
            sys.path.pop(0)
        c = server.Client("http://127.0.0.1:" + str(self.router.server_port),
                          self.router.api_key, self.router.session, pid=123)
        def feeds(client):
            return ({m["id"]: {} for m in self.router.models
                     if "not-free" not in m["id"]}, [])

        lookup = patch.object(server.discovery, "discover", side_effect=feeds)
        lookup.start()
        self.addCleanup(lookup.stop)
        replacement = patch.object(server, "connect", return_value=c)
        replacement.start()
        self.addCleanup(replacement.stop)
        return server

    def add_route(self, name):
        provider, model = name.split(":", 1)
        self.router.models.append(dict(self.router.models[0], id=name, owned_by=provider))
        row = dict(self.router.rows[0], platform=provider, modelId=model)
        row.pop("reasoning")
        self.router.rows.append(row)

    def test_429_refresh_and_switch_to_free_provider(self):
        bridge = self.managed()
        alt = "kilo:future/model:free"
        self.add_route(alt)
        self.router.rejections = {LARGE: 429}
        reply = bridge.ask("hello")
        self.assertEqual(reply["rate_limited_routes"], [LARGE])
        self.assertEqual(reply["attempts"], 2)
        self.assertEqual(reply["model"], alt)
        self.assertEqual(reply["effort_source"], "gateway_request")
        self.assertEqual([(p["model"], p["reasoning_effort"]) for p in self.posts()],
                         [(LARGE, "high"), (alt, "high")])
        self.assertEqual(sum(path == "/api/fallback" for _, path, _, _ in self.router.calls), 2)

    def test_explicit_route_and_no_fallback(self):
        bridge = self.managed()
        self.router.rejections = {LARGE: 429}
        with self.assertRaises(bridge.ApiError):
            bridge.ask("pinned", model=LARGE)
        with self.assertRaises(bridge.ApiError):
            bridge.ask("stay", allow_fallback=False)
        self.assertEqual(len(self.posts()), 2)
        reply = bridge.ask("switch", model=LARGE, effort="low", allow_fallback=True)
        self.assertEqual(reply["model"], SMALL)
        self.assertEqual(reply["requested_effort"], "low")

    def test_auth_and_ambiguous_errors_are_not_retried(self):
        bridge = self.managed()
        for status in (400, 401, 403, 404, 500, 502, 504):
            self.router.rejections = {LARGE: status}
            with self.assertRaises(bridge.ApiError):
                bridge.ask("no replay")
        self.assertEqual([r["model"] for r in self.posts()], [LARGE] * 7)

    def test_external_gateway_does_not_switch_by_default(self):
        self.router.rejections = {LARGE: 429}
        self.call("ask", {"prompt": "keep route"}, error=True)
        self.assertEqual(len(self.posts()), 1)

    def test_all_limited_stop_at_four_distinct_models(self):
        bridge = self.managed()
        for n in range(6):
            self.add_route("kilo:future/model-" + str(n) + ":free")
        self.router.rejections = {m["id"]: 429 for m in self.router.models}
        with self.assertRaises(bridge.ApiError) as error:
            bridge.ask("limited")
        self.assertEqual(error.exception.code, "RATE_LIMIT")
        self.assertEqual(len(self.posts()), 4)
        self.assertEqual(len({p["model"] for p in self.posts()}), 4)

    def test_native_xhigh_and_diagnostic_only_routes(self):
        bridge = self.managed()
        self.add_route("ovh:Qwen3.8-27B")
        self.add_route("kilo:test/not-free")
        self.add_route("aihorde:community")
        result = bridge.list_models(include_other=True)
        self.assertCountEqual(result["other_ready_not_selectable"],
                              ["kilo:test/not-free"])
        community = next(m for m in result["models"] if m["model"] == "aihorde:community")
        self.assertFalse(community["automatic"])
        self.assertEqual(community["effort_source"], "not_adjustable")
        out = bridge.ask("native", model="ovh:Qwen3.8-27B")
        self.assertIsNone(out["requested_effort"])
        self.assertEqual(out["selected_effort"], "xhigh")
        self.assertNotIn("reasoning_effort", self.posts()[0])
        with self.assertRaises(bridge.ApiError):
            bridge.ask("reject", model="kilo:test/not-free")
        self.assertEqual(len(self.posts()), 1)

    def test_http_failures_close_both_response_streams(self):
        import io
        from urllib.error import HTTPError
        from unittest.mock import patch

        bridge = self.managed()
        for public in (True, False):
            stream = io.BytesIO(b"private error")
            error = HTTPError("https://example.invalid/", 429, "limited", {}, stream)
            if public:
                with patch.object(bridge.discovery.urllib.request, "build_opener") as build:
                    build.return_value.open.side_effect = error
                    with self.assertRaises(HTTPError):
                        bridge.discovery.fetch("kilo")
            else:
                client = bridge.connect()
                with patch.object(client.opener, "open", side_effect=error):
                    with self.assertRaises(bridge.ApiError):
                        client.call("/v1/models", client.key)
            self.assertTrue(stream.closed)

    def test_live_arrival_and_disappearance(self):
        bridge = self.managed()
        name = "kilo:future/newest:free"
        self.assertNotIn(name, str(bridge.list_models()))
        self.add_route(name)
        self.assertIn(name, str(bridge.list_models()))
        self.router.models.pop()
        self.assertNotIn(name, str(bridge.list_models()))
        self.assertEqual(self.posts(), [])

    def test_zero_prices_active_workers_and_specialists(self):
        bridge = self.managed()
        parse = bridge.discovery.parse
        item = {"id": "new/latest:free", "pricing": {"prompt": "0", "completion": 0},
                "architecture": {"output_modalities": ["text"]}}
        self.assertIn("kilo:new/latest:free", parse("kilo", [item]))
        for pricing in ({}, {"prompt": "0"}, {"prompt": "0", "completion": ".01"},
                        {**item["pricing"], "request": "1"}, {**item["pricing"], "prompt": "NaN"}):
            self.assertFalse(parse("kilo", [dict(item, pricing=pricing)]))
        self.assertFalse(parse("kilo", [dict(item, architecture={"output_modalities": ["audio"]})]))
        self.assertFalse(parse("ovh", [{"id": "guard", "max_completion_tokens": 100}]))
        self.assertFalse(parse("ovh", [{"id": "text-to-image", "max_completion_tokens": 0}]))
        self.assertFalse(parse("aihorde", [{"id": "queue", "x_horde": {"workers": 0}}]))
        self.assertIn("aihorde:live", parse("aihorde", [{"id": "live", "x_horde": {"workers": 3}}]))

    def test_mixed_keys_block_managed_routes(self):
        bridge = self.managed()
        anon = {"platform": "ovh", "keyless": True, "enabled": True}
        self.assertEqual(bridge.discovery.anonymous([anon]), {"ovh"})
        self.assertFalse(bridge.discovery.anonymous([anon, dict(anon, keyless=False)]))
        self.assertFalse(bridge.discovery.anonymous([dict(anon, baseUrl="override")]))

    def test_no_automatic_community_fallback(self):
        bridge = self.managed()
        self.add_route("aihorde:community")
        self.router.rejections = {LARGE: 429, SMALL: 429}
        with self.assertRaises(bridge.ApiError):
            bridge.ask("stay private")
        self.assertEqual(len(self.posts()), 2)
        result = bridge.ask("chosen", model="aihorde:community")
        self.assertIsNone(result["requested_effort"])
        self.assertNotIn("reasoning_effort", self.posts()[-1])

    def test_pending_routes_are_registered_only_once(self):
        from unittest.mock import patch
        bridge = self.managed()
        name = "kilo:future-route:free"
        with patch.object(bridge.discovery, "discover", return_value=({name: {}}, [])), \
                patch.object(bridge.discovery, "register",
                             side_effect=lambda c, n, info: self.add_route(n)) as register:
            self.assertEqual(bridge.list_models()["pending"], [name])
            register.assert_not_called()
            result = bridge.ask("automatic")
            self.assertEqual(result["model"], name)
            self.assertEqual(bridge.sync_models()["added"], [])
            register.assert_called_once()

    def test_sync_rejects_external_config(self):
        self.call("sync_models", {}, error=True)
        self.assertEqual(self.posts(), [])

    def test_missing_provider_does_not_mask_other_routes(self):
        from unittest.mock import patch
        bridge = self.managed()
        with patch.object(bridge.discovery, "discover", return_value=({SMALL: {}}, ["kilo"])):
            info = bridge.list_models()
            self.assertEqual(info["catalog_errors"], ["kilo"])
            self.assertEqual([entry["model"] for entry in info["models"]], [SMALL])

    def test_provider_effort_capped_at_wire_limit(self):
        from unittest.mock import patch
        bridge = self.managed()
        name = "kilo:new:free"
        self.add_route(name)
        with patch.object(bridge.discovery, "discover",
                          return_value=({name: {"levels": ["low", "high", "max"]}}, [])):
            result = bridge.ask("auto")
            self.assertEqual(result["requested_effort"], "high")
            self.assertEqual(result["provider_max"], "max")

    def test_status_and_live_model_list_do_not_run_inference(self):
        self.call("status")
        models = self.call("list_models")
        for name in (LARGE, SMALL):
            self.assertIn(name.split(":", 1)[1], json.dumps(models))
        self.assertEqual(self.posts(), [])
        queries = [q for _, path, q, _ in self.router.calls if path == "/v1/models"]
        self.assertTrue(queries)
        self.assertTrue(any(q.get("execution_status") == ["ready"] and
                            q.get("provider_qualified") == ["true"] for q in queries))
        self.assertTrue(any(path == "/api/fallback" for _, path, _, _ in self.router.calls))

    def test_two_processes_keep_prompt_model_and_effort_separate(self):
        self.router.barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            auto = pool.submit(self.call, "ask", {"prompt": "first"})
            low = pool.submit(self.call, "ask", {"prompt": "second", "model": SMALL,
                                                 "effort": "low"})
            for future, prompt, model, effort in (
                (auto, "first", LARGE, "high"), (low, "second", SMALL, "low")
            ):
                reply = future.result()
                self.assertEqual(reply["answer"], "reply " + prompt)
                self.assertIn(reply["model"], (model, model.split(":", 1)[1]))
                self.assertEqual(reply["requested_effort"], effort)
        self.assertCountEqual(
            [(b["messages"][-1]["content"], b["model"], b["reasoning_effort"])
             for b in self.posts()],
            [("first", LARGE, "high"), ("second", SMALL, "low")],
        )

    def test_unknown_or_unsupported_choice_never_posts(self):
        for args in ({"model": "ovh:unknown"}, {"model": SMALL, "effort": "invalid"},
                     {"model": LARGE, "effort": "none"}):
            with self.subTest(args=args):
                self.call("ask", {"prompt": "reject", **args}, error=True)
                self.assertEqual(self.posts(), [])

    def test_exhausted_model_is_never_used_or_silently_replaced(self):
        self.router.models[0]["execution_status"] = "exhausted"
        self.call("ask", {"prompt": "explicit", "model": LARGE}, error=True)
        self.assertEqual(self.posts(), [])
        reply = self.call("ask", {"prompt": "automatic"})
        self.assertEqual(reply["model"], SMALL)
        self.assertEqual(self.posts()[0]["reasoning_effort"], "high")

    def test_auto_prefers_highest_supported_level(self):
        self.router.rows[0]["reasoning"]["efforts"] = ["low", "medium"]
        self.call("ask", {"prompt": "maximum"})
        self.assertEqual(self.posts()[0]["model"], SMALL)
        self.call("ask", {"prompt": "pinned", "model": LARGE})
        self.assertEqual(self.posts()[1]["reasoning_effort"], "medium")

    def test_budget_and_output_limit(self):
        self.router.rows[0]["reasoning"]["thinkingBudget"] = {"min": 1, "max": 8192}
        self.call("ask", {"prompt": "too small", "max_output_tokens": 512}, error=True)
        self.assertEqual(self.posts(), [])
        self.call("ask", {"prompt": "maximum", "max_output_tokens": 9000})
        self.assertEqual(self.posts()[0]["reasoning"]["max_tokens"], 8192)

    def test_redirected_alias_rejected_before_inference(self):
        self.router.rows[0]["effectiveModelId"] = "other-model"
        self.call("ask", {"prompt": "do not send", "model": LARGE}, error=True)
        self.assertEqual(self.posts(), [])

    def test_no_known_efforts_never_posts(self):
        for row in self.router.rows:
            row.pop("reasoning")
        self.call("ask", {"prompt": "reject"}, error=True)
        self.assertEqual(self.posts(), [])

    def test_missing_supported_parameters_never_posts(self):
        self.router.models[0].pop("supported_parameters")
        self.call("ask", {"prompt": "reject", "model": LARGE}, error=True)
        self.assertEqual(self.posts(), [])

    def test_route_mismatch_rejected_even_when_body_model_matches(self):
        self.router.override_route = "other/gpt-oss-120b"
        self.call("ask", {"prompt": "reject", "model": LARGE}, error=True)
        self.assertEqual(len(self.posts()), 1)

    def test_upstream_error_cannot_echo_credentials(self):
        self.router.echo_error = True
        self.call("ask", {"prompt": "reject", "model": LARGE}, error=True)
        self.assertTrue(self.posts())


if __name__ == "__main__":
    unittest.main()
