"""Small JSON client. Never follow redirects or return raw HTTP errors."""
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:3001/v1"
LIMIT = 8 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Client:
    def __init__(self, url, key, session, pid=None, owner=None):
        try:
            u = urllib.parse.urlsplit(url.rstrip("/"))
            if not u.path:
                url = url.rstrip("/") + "/v1"
                u = urllib.parse.urlsplit(url)
            local = u.hostname in {"localhost", "127.0.0.1", "::1"}
            valid = (u.scheme == "https" or (local and u.scheme == "http"))
            if (not valid or not u.hostname or u.username is not None or u.port == 0 or
                    u.query or u.fragment or not u.path.endswith("/v1") or "\\" in url or
                    any(ord(ch) <= 32 for ch in url)):
                raise ValueError
        except ValueError:
            raise ApiError("INVALID_URL", "Use a trusted HTTPS URL or loopback HTTP ending in /v1.")
        self.root = url.rstrip("/")[:-3]
        self.key, self.session = key, session
        self.pid, self.owner = pid, owner
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def call(self, path, token=None, data=None):
        if self.owner and self.owner() != self.pid:
            raise ApiError("PORT_CHANGED", "The local gateway changed. Try again.")
        headers = {"Accept": "application/json", "Cache-Control": "no-store", "X-FreeLLM-Cache": "off"}
        if token:
            if not token.isascii() or not token.isprintable() or " " in token:
                raise ApiError("AUTH_REQUIRED", "Invalid credential format.")
            headers["Authorization"] = "Bearer " + token
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        request = urllib.request.Request(self.root + path, headers=headers, data=body)
        try:
            with self.opener.open(request, timeout=100 if path.endswith("completions") else 12) as resp:
                raw = resp.read(LIMIT + 1)
                if len(raw) > LIMIT:
                    raise ValueError
                return json.loads(raw), resp.headers
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ApiError("AUTH_REQUIRED", "Check the dashboard session." if path.startswith("/api/")
                               else "Check the FreeLLMAPI unified key.")
            raise ApiError("HTTP_" + str(e.code), "Gateway HTTP error. Check provider availability and limits.")
        except (ValueError, RecursionError):
            raise ApiError("INVALID_RESPONSE", "Invalid or oversized gateway response.")
        except (OSError, http.client.HTTPException):
            raise ApiError("CONNECTION", "Gateway unreachable or timed out. No automatic resubmission.")
