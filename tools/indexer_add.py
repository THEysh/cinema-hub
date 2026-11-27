import json, urllib.request, urllib.error, sys, time

from envport import value as _envval
K = _envval("PROWLARR_API_KEY")
from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
BASE = _envbase("PROWLARR_PORT", 9696)

def fetch_schema(timeout=120):
    req = urllib.request.Request(
        BASE + "/api/v1/indexer/schema", headers={"X-Api-Key": K}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "[]")


schema = fetch_schema()
by_name = {}
for item in schema:
    by_name.setdefault(item.get("name", ""), item)


def add_indexer(name, priority=25, timeout=90):
    defn = by_name.get(name)
    if not defn:
        return False, "no definition"
    payload = dict(defn)
    payload["appProfileId"] = 1
    payload["priority"] = priority
    payload["enable"] = True
    for key in ("id", "added", "sortName"):
        payload.pop(key, None)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/api/v1/indexer",
        data=body,
        method="POST",
        headers={"X-Api-Key": K, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace") or "{}")
            return True, f"id={data.get('id')}"
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return False, f"HTTP {e.code} {raw[:200]}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


for name in sys.argv[1:]:
    ok, msg = add_indexer(name)
    print(f"{'ADDED' if ok else 'FAIL '}  {name:22s} {msg}", flush=True)
