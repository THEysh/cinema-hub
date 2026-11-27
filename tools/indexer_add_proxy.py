#!/usr/bin/env python3
"""经 FlareSolverr 添加索引器：先试，通过才入库。

为什么需要这一步：Cloudflare 保护的站直接 POST /indexer 会「加得进去但永远 0 条」，
必须先用带 flaresolverr tag 的 /indexer/test 验证能拿到结果，确认通了再 add，
否则又会往库里堆一批沉默站点。

用法：
    python tools/indexer_add_proxy.py 1337x EZTV kickasstorrents.to
    python tools/indexer_add_proxy.py --no-proxy Anidex     # 不打 tag 直连测
"""
import json
import sys
import urllib.error
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval
BASE = _envbase("PROWLARR_PORT", 9696) + "/api/v1"
KEY = _envval("PROWLARR_API_KEY")
FS_TAG = 1


def call(method, path, body=None, timeout=180):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"X-Api-Key": KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}"[:200]


def fetch_schema():
    code, data = call("GET", "/indexer/schema", timeout=120)
    if code != 200:
        raise SystemExit(f"拉取 schema 失败: {code}")
    out = {}
    for item in data:
        out.setdefault(item.get("name", ""), item)
    return out


def main():
    args = [a for a in sys.argv[1:]]
    use_proxy = True
    if args and args[0] == "--no-proxy":
        use_proxy = False
        args = args[1:]
    if not args:
        print(__doc__)
        return

    schema = fetch_schema()
    tags = [FS_TAG] if use_proxy else []

    for name in args:
        defn = schema.get(name)
        if not defn:
            print(f"SKIP   {name:<24} 定义库里没有这个名字")
            continue
        payload = dict(defn)
        payload["appProfileId"] = 1
        payload["enable"] = True
        payload["tags"] = tags
        for k in ("id", "added", "sortName"):
            payload.pop(k, None)

        code, resp = call("POST", "/indexer/test", payload, timeout=300)
        if code not in (200, 202):
            print(f"FAIL   {name:<24} 测试未通过 {code} {str(resp)[:180]}")
            continue

        code, resp = call("POST", "/indexer", payload, timeout=300)
        if code in (200, 201, 202):
            print(f"ADDED  {name:<24} id={(resp or {}).get('id')} tags={tags}")
        else:
            print(f"FAIL   {name:<24} 添加失败 {code} {str(resp)[:180]}")


if __name__ == "__main__":
    main()
