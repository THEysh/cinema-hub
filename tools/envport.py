"""宿主机端口解析（给 tools/ 下**在宿主机手动跑**的运维脚本用）。

背景（2026-11-07）：所有 Web 服务在 compose 里的宿主机发布端口已随机化，
值写在项目根 `.env`（PROWLARR_PORT / JELLYFIN_PORT / ...）。这些脚本不在
容器里跑，自然拿不到 compose 注入的环境变量，也不该再写死 9696。

取值顺序：环境变量 → 项目根 .env → 传入的默认值（历史端口）。

用法::

    from envport import base
    PROWLARR = base("PROWLARR_PORT", 9696)   # -> http://127.0.0.1:42087

注意：容器**内部**的脚本（server.py / streamer.py / brush.py ...）绝对不要用
本模块 —— 它们要走服务名 + 容器内固定端口（http://prowlarr:9696）。
"""

import os
import sys

_DOTENV = None


def _parse_line(raw):
    """一行 .env → (键, 值)；注释行/空行/坏行 → None。

    ★ 2026-11-25：解析必须和 docker compose 一致，否则「宿主机脚本」和「容器」
      看到的是两份不同的配置。真实 .env 里就有这种行：

          STREAM_HLS_EVICT_IDLE=90    # 到上限时只回收「这么久没人取分片」的会话

      compose 解析出 `90`（已是容器里的实测值），而这里原来原样返回
      `'90    # 到上限时…'` —— 数字参数会一路走到「不是合法端口/数字」的回落，
      字符串参数（密钥、URL）则会把整段中文注释当成值用。

    规则与 compose 对齐：先脱 `export ` 前缀；加引号的值整段算值（允许含 #）；
    不加引号时，**空格后面的** `#` 起注释（`KEY=#abc` 仍然是 `#abc`）。
    """
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    if line.startswith("export ") or line.startswith("export\t"):
        line = line[len("export"):].lstrip()
    k, v = line.split("=", 1)
    k = k.strip()
    v = v.strip()
    if len(v) >= 2 and v[0] in ("\"", "'"):
        q = v[0]
        end = v.rfind(q)
        if end > 0:
            v = v[1:end]
    else:
        for i, ch in enumerate(v):
            if ch == "#" and i and v[i - 1] in (" ", "\t"):
                v = v[:i]
                break
        v = v.strip()
    if not k:
        return None
    return k, v


def _dotenv():
    """惰性解析项目根 .env（不存在就空表，绝不抛异常）。"""
    global _DOTENV
    if _DOTENV is not None:
        return _DOTENV
    d = {}
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(here, "..", ".env"), "r", encoding="utf-8") as fh:
            for line in fh:
                kv = _parse_line(line)
                if kv:
                    d[kv[0]] = kv[1]
    except OSError:
        pass
    _DOTENV = d
    return d


def port(name, default):
    """返回端口整数：环境变量 > .env > default。

    ★ 不要静默回落：本项目宿主机端口已全部随机化，一旦这里真的用上历史默认值
      （9696/8096/8080），脚本只会对着一个不存在的端口一直连接超时，排查成本
      极高。配置有问题时在 stderr 留一行，让「用了默认值」和「解析失败」可区分。
    """
    raw = os.environ.get(name) or _dotenv().get(name)
    if raw is None or raw == "":
        sys.stderr.write(
            "[envport] %s 未在环境变量或 .env 中找到 → 回落历史默认端口 %s\n"
            % (name, default))
        return int(default)
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        sys.stderr.write("[envport] %s 的值 %r 不是合法端口 → 回落 %s\n"
                         % (name, raw, default))
        return int(default)
    if not 0 < n < 65536:
        sys.stderr.write("[envport] %s 的值 %r 超出端口范围 → 回落 %s\n"
                         % (name, raw, default))
        return int(default)
    return n


def base(name, default):
    """返回 http://127.0.0.1:<port>。用 127.0.0.1 而不是 localhost：
    Windows 上 localhost 可能先解析到 ::1，而 Docker 发布端口默认只监听
    IPv4，会白等一次连接超时。"""
    return "http://127.0.0.1:%d" % port(name, default)


def value(name, default=""):
    """返回任意字符串配置：环境变量 > .env > default。

    给密钥这类**不该写死在代码里**的值用。宿主机脚本拿不到 compose 注入的
    环境变量，只能这样从 .env 里取；绝不要再在源码里留一份默认值 ——
    轮换密钥后那份默认值会让脚本「看起来还能用」，实际全是 401。
    """
    raw = os.environ.get(name)
    if raw is None or raw == "":
        raw = _dotenv().get(name)
    return raw if raw not in (None, "") else default
