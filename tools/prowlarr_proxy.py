#!/usr/bin/env python3
"""给 Prowlarr 索引器打 FlareSolverr tag（并可选启用 / 立即测试）。

Prowlarr 的 indexer proxy 靠 tag 关联：proxy.tags 与 indexer.tags 有交集时，
该索引器的所有请求才会经 FlareSolverr 转发。没打 tag 的站直连，最快。

用法：
    python tools/prowlarr_proxy.py tag 27 16      # 打 tag 并启用
    python tools/prowlarr_proxy.py test 27        # 用 Prowlarr 的 test 端点验证
    python tools/prowlarr_proxy.py untag 27       # 摘掉 tag
"""
import json
import sys
import time
import urllib.error
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval
BASE = _envbase("PROWLARR_PORT", 9696) + "/api/v1"
KEY = _envval("PROWLARR_API_KEY")
FS_TAG = 1  # /api/v1/tag 里 flaresolverr 的 id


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
        return e.code, e.read().decode()[:400]
    except Exception as e:
        return -1, str(e)[:200]


def get_indexer(iid):
    code, data = call("GET", f"/indexer/{iid}")
    if code != 200:
        raise SystemExit(f"读索引器 {iid} 失败: {code} {data}")
    return data


def set_tags(iid, tags, enable=True):
    """PUT 之后 Prowlarr 是异步落库的，立刻复读会读到旧值；
    这里 PUT 一次、等一下复读，不一致就再 PUT 一次。"""
    ix = get_indexer(iid)
    ix["tags"] = tags
    if enable:
        ix["enable"] = True
    code, resp = call("PUT", f"/indexer/{iid}", ix)
    time.sleep(1.2)
    after = get_indexer(iid)
    if enable and not after.get("enable"):
        after["tags"] = tags
        after["enable"] = True
        code, resp = call("PUT", f"/indexer/{iid}", after)
        time.sleep(1.2)
        after = get_indexer(iid)
    return code, resp, after


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return
    action, ids = sys.argv[1], [int(x) for x in sys.argv[2:]]

    for iid in ids:
        ix = get_indexer(iid)
        name = ix["name"]
        if action in ("tag", "untag"):
            tags = [FS_TAG] if action == "tag" else []
            if action == "tag":
                ix["enable"] = True
            code, resp, after = set_tags(iid, tags)
            ok = "OK" if code in (200, 202) else f"ERR {code} {resp}"
            print(
                f"{name:<20} tags={after.get('tags')} enable={after.get('enable')} {ok}"
            )
        elif action == "test":
            # Prowlarr 的测试端点是 POST /indexer/test，body 是完整索引器对象；
            # 不存在 /indexer/{id}/test（会返回 405）。
            ix["tags"] = ix.get("tags") or []
            code, resp = call("POST", "/indexer/test", ix)
            ok = code in (200, 202)
            body = "" if ok else str(resp)[:300]
            print(f"{name:<20} test {'通过' if ok else '失败'} {code} {body}")
        else:
            print(f"未知动作 {action}")
            return


if __name__ == "__main__":
    main()
