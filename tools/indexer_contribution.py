import json, urllib.request, urllib.parse, sys, time

from envport import value as _envval
K = _envval("PROWLARR_API_KEY")
from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
BASE = _envbase("PROWLARR_PORT", 9696)

KEYWORDS = ["凡人修仙传", "葬送的芙莉莲"]
# 关键词的英文/罗马字对照，标题里可能只有英文
ALIASES = {
    "凡人修仙传": ["凡人", "fanren", "fan ren", "mortal", "xiuxian", "修仙"],
    "葬送的芙莉莲": ["芙莉莲", "frieren", "sousou", "葬送"],
}


def search(query, indexer_id, timeout=90):
    qs = urllib.parse.urlencode(
        {"query": query, "indexerIds": indexer_id, "type": "search", "limit": 100}
    )
    req = urllib.request.Request(f"{BASE}/api/v1/search?{qs}", headers={"X-Api-Key": K})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "[]"), None
    except Exception as e:
        return [], f"{type(e).__name__}: {str(e)[:60]}"


targets = json.loads(sys.argv[1])  # [{"id":32,"name":"Catorrent"}, ...]

for t in targets:
    line = [f"{t['name']:18s}"]
    for kw in KEYWORDS:
        res, err = search(kw, t["id"])
        if err:
            line.append(f"{kw}: ERR {err}")
            continue
        aliases = ALIASES.get(kw, [])
        rel = 0
        for item in res:
            title = (item.get("title") or "").lower()
            if any(a.lower() in title for a in aliases):
                rel += 1
        seed = max([item.get("seeders") or 0 for item in res], default=0)
        line.append(f"{kw}: {len(res):3d}条 相关{rel:3d} maxseed={seed}")
        time.sleep(0.3)
    print(" | ".join(line), flush=True)
