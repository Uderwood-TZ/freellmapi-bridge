"""Read public provider catalogs without gateway credentials or user content."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import json
import re
import urllib.error
import urllib.request

from transport import NoRedirect, LIMIT

URLS = {
    "ovh": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/models",
    "kilo": "https://api.kilo.ai/api/gateway/models",
    "aihorde": "https://oai.aihorde.net/v1/models",
}
MODEL_ID = re.compile(r"[A-Za-z0-9_~][A-Za-z0-9_.:/~+-]{0,199}")
SPECIALIST = re.compile(
    r"guard|moderation|embedding|rerank|(?:^|[-/])(?:translate|summarise|summarize|toolcall|tts|whisper)(?:$|[-/:])", re.I
)


def free_text(row):
    prices = row.get("pricing")
    if not isinstance(prices, dict) or not {"prompt", "completion"} <= prices.keys():
        return False
    try:
        return (row["architecture"]["output_modalities"] == ["text"]
                and all(Decimal(str(value)).is_zero() for value in prices.values()))
    except (KeyError, TypeError, InvalidOperation, ValueError):
        return False


def parse(platform, rows):
    found = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = row.get("id")
        if (not isinstance(model, str) or not MODEL_ID.fullmatch(model)
                or ".." in model or SPECIALIST.search(model)):
            continue
        info = {}
        if platform == "ovh":
            # OVH lists embeddings, audio and images beside chat models.
            limit = row.get("max_completion_tokens")
            if type(limit) is not int or limit <= 0:
                continue
        elif platform == "kilo":
            if not free_text(row):
                continue
            opencode = row.get("opencode")
            if isinstance(opencode, dict):
                options = opencode.get("reasoning_options")
                for option in options if isinstance(options, list) else []:
                    if isinstance(option, dict) and option.get("type") == "effort":
                        if isinstance(option.get("values"), list):
                            info["levels"] = option["values"]
        elif platform == "aihorde":
            horde = row.get("x_horde")
            if (not isinstance(horde, dict) or type(horde.get("workers")) is not int
                    or horde["workers"] < 1):
                continue
        else:
            continue
        context = row.get("context_length")
        if type(context) is int and 0 < context <= 10000000:
            info["context"] = context
        found[platform + ":" + model] = info
    return found


def fetch(platform):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(URLS[platform], timeout=6) as response:
            raw = response.read(LIMIT + 1)
    except urllib.error.HTTPError as error:
        error.close()
        raise
    if len(raw) > LIMIT:
        raise ValueError("Oversized catalog")
    rows = json.loads(raw)["data"]
    if not isinstance(rows, list):
        raise ValueError("Unexpected catalog")
    return parse(platform, rows)


def anonymous(keys):
    # Never mix anonymous and account-backed credentials on the same route.
    allowed = set()
    for platform in URLS:
        enabled = [k for k in keys if k.get("platform") == platform and k.get("enabled") is True]
        if enabled and all(k.get("keyless") is True and not k.get("baseUrl") for k in enabled):
            allowed.add(platform)
    return allowed


def discover(client):
    keys = client.call("/api/keys", client.session)[0]
    platforms = anonymous(keys)
    found, failed = {}, []
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {name: pool.submit(fetch, name) for name in sorted(platforms)}
        for platform, task in tasks.items():
            try:
                found.update(task.result())
            except Exception:
                # Fail closed for this provider. Never surface a raw response.
                failed.append(platform)
    return found, failed


def register(client, name, info):
    """Use only a built-in adapter. Never accept a URL, key or provider from a prompt."""
    if not client.pid:
        raise ValueError("Managed gateways only")
    platform, model = name.split(":", 1)
    if platform not in URLS or not MODEL_ID.fullmatch(model):
        raise ValueError("Unsupported route")
    body = {"platform": platform, "modelId": model}
    if info.get("context"):
        body["contextWindow"] = info["context"]
    client.call("/api/models", client.session, body)


def recent(client):
    """Read outcome metadata from our own local service. No prompt or message fields."""
    import sqlite3
    import time

    path = getattr(client, "database", None)
    if not path:
        return {}
    records = {}
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.3)
        try:
            cursor = db.execute("""
                SELECT r.platform, r.model_id, r.status, a.outcome,
                       strftime('%s', r.created_at), r.served_model
                FROM requests r LEFT JOIN request_attempts a ON a.request_id = r.id
                WHERE r.created_at >= datetime('now', '-24 hours')
                ORDER BY r.id DESC, a.ordinal DESC LIMIT 2000
            """)
            for platform, model, status, outcome, timestamp, served in cursor:
                if not timestamp or not model or not platform:
                    continue
                name = f"{platform}:{model}"
                if name in records:
                    continue
                age = max(0, time.time() - int(timestamp))
                result = "success" if status == "success" else (outcome or "error")
                if status == "success" and served and served not in (model, name):
                    result = "alias"
                pause = {"auth": 3600, "model_not_found": 1800, "rate_limited": 120,
                         "client_abort": 300, "provider_bad_request": 300}.get(result, 0)
                records[name] = (result, age < pause)
        finally:
            db.close()
    except sqlite3.Error:
        return {}
    return records
