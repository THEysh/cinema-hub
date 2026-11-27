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
by_def = {}
for item in schema:
    by_def.setdefault(item.get("definitionName", ""), item)


def test_indexer(defn, timeout=55):
    payload = dict(defn)
    payload["appProfileId"] = 1
    payload["priority"] = 25
    payload["enable"] = True
    payload.pop("id", None)
    payload.pop("added", None)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/api/v1/indexer/test?forceTest=true",
        data=body,
        method="POST",
        headers={"X-Api-Key": K, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return True, f"HTTP {r.status} {raw[:120]}"
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return False, f"HTTP {e.code} {raw[:180]}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


targets = sys.argv[1:]
results = []
for name in targets:
    defn = by_name.get(name) or by_def.get(name)
    if not defn:
        print(f"SKIP  {name}  (no definition)", flush=True)
        continue
    t0 = time.time()
    ok, msg = test_indexer(defn)
    dt = time.time() - t0
    results.append((name, defn.get("definitionName"), ok, msg, dt))
    print(f"{'PASS' if ok else 'FAIL'}  {name:22s} {dt:5.1f}s  {msg}", flush=True)

print("\n=== summary ===")
print("PASS:", ", ".join(r[0] for r in results if r[2]) or "(none)")
print("FAIL:", ", ".join(r[0] for r in results if not r[2]) or "(none)")
