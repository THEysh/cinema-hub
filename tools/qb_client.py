# -*- coding: utf-8 -*-
"""qBittorrent Web API 客户端封装（从 server.py 解耦抽离）。

通过 `bind_runtime(server_module)` 动态读取运行时配置（QB_URL / QB_USER / QB_PASS /
OPENER / 路径映射），完全兼容系统设置热重载以及单元测试对 `server.*` 的 monkey-patch。
"""

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_rt = None


def bind_runtime(mod):
    global _rt
    _rt = mod


class QB:
    def __init__(self):

        # qBittorrent 5.x 的会话 Cookie 名为 QBT_SID_<端口>，旧版为 SID，
        # 这里不猜名字，直接把 Set-Cookie 的 name=value 全部存下来回传。
        # 当 Docker qB 开启「对本地/白名单子网跳过身份验证」时，login 返回 200 "Ok." 或 204
        # 且不发 Set-Cookie，用 _authed 标记已认证避免反复重试登录失败。
        self.cookies = None
        self._authed = False
        self.lock = threading.Lock()
        self._login_lock = threading.Lock()

    def _headers(self):
        h = {"User-Agent": _rt.UA, "Referer": _rt.QB_URL, "Origin": _rt.QB_URL}
        if self.cookies:
            h["Cookie"] = self.cookies
        return h

    def login(self):
        data = urllib.parse.urlencode(
            {"username": _rt.QB_USER, "password": _rt.QB_PASS}).encode()
        req = urllib.request.Request(
            _rt.QB_URL + "/api/v2/auth/login", data=data,
            headers={"User-Agent": _rt.UA, "Referer": _rt.QB_URL, "Origin": _rt.QB_URL,
                     "Content-Type": "application/x-www-form-urlencoded"})
        with _rt.OPENER.open(req, timeout=10) as resp:
            status = getattr(resp, "status", 200)
            txt = resp.read().decode("utf-8", "replace").strip()
            cookies = resp.headers.get_all("Set-Cookie") or []
        pairs = []
        for c in cookies:
            pair = c.split(";", 1)[0].strip()
            if "=" in pair:
                pairs.append(pair)
        if pairs:
            with self.lock:
                self.cookies = "; ".join(pairs)
                self._authed = True
            return True
        # qBittorrent 5.x 在本机/Docker 白名单子网免登录时返回 204 空体或 200 "Ok."（不发 Set-Cookie）
        if status == 204 or (status == 200 and txt.lower() == "ok."):
            with self.lock:
                self.cookies = ""
                self._authed = True
            return True
        return False

    def _session_headers(self):
        """取一份可用的会话头；没有会话就先登录。

        ★ 锁只保护 `self.cookies / self._authed`，**不包住 HTTP 请求**。
          以前是 `with self.lock:` 包住整个重试循环（超时 20s × 最多 2 次），
          结果删一个大种子时，所有 qB 相关请求（下载进度每 3 秒、集管理每 2.5 秒）
          全部排队等它 —— 用户点一次删除，整页像卡死。
        """
        with self.lock:
            if self._authed or self.cookies:
                return self._headers()
        with self._login_lock:
            with self.lock:
                if self._authed or self.cookies:
                    return self._headers()
            if not self.login():
                raise RuntimeError("qBittorrent 登录失败")
        with self.lock:
            return self._headers()

    def _drop_session(self):
        with self.lock:
            self.cookies = None
            self._authed = False

    def call(self, path, form=None, retry=True):
        """调一次 qB WebAPI，返回响应文本。

        retry=False 用于**删种子**这类「重发有副作用、或者根本不需要」的请求：
        torrents/delete 带 deleteFiles=true 时 qB 要同步删文件，大种子超过
        20 秒很常见，超时后自动重发会让「第一次其实已经删了」和「重发也超时」
        混在一起，前端只能看到 502，而磁盘正在被删 —— 用户以为失败又点一次。
        这类请求超时就如实报「结果未知」，由下一轮同步兜底。

        ★ 请求本身在锁外发（见 `_session_headers`），并发调用互不阻塞。
        """
        pairs = _rt._qb_path_pairs()
        if pairs and isinstance(form, dict):
            form = dict(form)
            for _pk in _rt._QB_OUT_PATH_KEYS:
                if _pk in form and isinstance(form[_pk], str) and form[_pk]:
                    form[_pk] = _rt._to_qb_path(form[_pk])
            if "json" in form and isinstance(form["json"], str) and path.startswith("/api/v2/app/setPreferences"):
                try:
                    _jd = json.loads(form["json"])
                    if isinstance(_jd, dict):
                        for _pk in ("save_path", "temp_path"):
                            if _pk in _jd and isinstance(_jd[_pk], str) and _jd[_pk]:
                                _jd[_pk] = _rt._to_qb_path(_jd[_pk])
                        form["json"] = json.dumps(_jd, ensure_ascii=False)
                except ValueError:
                    pass
        for attempt in (0, 1) if retry else (0,):
            headers = self._session_headers()
            body = None
            if form is not None:
                body = urllib.parse.urlencode(form).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            req = urllib.request.Request(_rt.QB_URL + path, data=body,
                                         headers=headers)
            try:
                with _rt.OPENER.open(req, timeout=20) as resp:
                    txt = resp.read().decode("utf-8", "ignore")
                    if pairs and txt and any(path.startswith(ep) for ep in _rt._QB_IN_PATH_ENDPOINTS):
                        try:
                            data = json.loads(txt)
                            _rt._rewrite_qb_json_paths(data)
                            return json.dumps(data, ensure_ascii=False)
                        except ValueError:
                            pass
                    return txt
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 0:
                    self._drop_session()
                    continue
                raise
            except Exception:
                # 网络超时/瞬断不丢弃已建立的 session，也不盲目重发（避免最坏 50s 阻塞与登录风暴）
                raise
        return ""

    def ensure_category(self, cat_key, disk_id="d1"):
        """确保 qB 里存在该分类，并把它绑定到 <盘>/downloads/<cat_key>。

        qB 的分类 savePath 只是**默认值**：每个种子 add 时显式传的 savepath 会
        覆盖它。这里按盘绑定只是为了「用户在 qB 网页里手动加种、不填分类」时
        能落到正确的盘；finder 自己加种永远显式传 savepath，不受这里影响。
        """
        path = os.path.join(_rt.organizer.disk_dl_root(disk_id), cat_key)
        try:
            self.call("/api/v2/torrents/createCategory",
                      {"category": cat_key, "savePath": path})
        except urllib.error.HTTPError as exc:
            if exc.code != 409:      # 409 = 已存在，正常
                raise
        except Exception:
            pass                     # 分类创建失败不阻塞下载，savepath 仍然正确

    def _post_raw(self, path, body, content_type, timeout=90):
        """发原始 body（multipart 上传用）。登录/重试逻辑与 call() 一致（锁外发请求）。"""
        for attempt in (0, 1):
            headers = self._session_headers()
            headers["Content-Type"] = content_type
            req = urllib.request.Request(_rt.QB_URL + path, data=body,
                                         headers=headers)
            try:
                with _rt.OPENER.open(req, timeout=timeout) as resp:
                    return resp.read().decode("utf-8", "ignore")
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 0:
                    self._drop_session()
                    continue
                raise
            except Exception:
                # 网络超时/瞬断不丢弃已建立的 session，也不盲目重发（避免最坏 50s 阻塞与登录风暴）
                raise
        return ""

    def get_bytes(self, path, timeout=120):
        """取原始字节（torrents/export 这类二进制响应）。

        call() 一律 decode 成文本，二进制过一遍 utf-8 就废了 —— 种子文件必须
        原样落盘，所以单独开一条。登录/重试逻辑与 call() 一致（锁外发请求）。
        """
        for attempt in (0, 1):
            headers = self._session_headers()
            req = urllib.request.Request(_rt.QB_URL + path, headers=headers)
            try:
                with _rt.OPENER.open(req, timeout=timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 0:
                    self._drop_session()
                    continue
                raise
            except Exception:
                # 网络超时/瞬断不丢弃已建立的 session，也不盲目重发（避免最坏 50s 阻塞与登录风暴）
                raise
        return b""

    def add_seed_file(self, raw, filename, save_path, info_hash="", trackers=None,
                      download_path=None, paused=False, tags="restore"):
        """从种子仓库把 .torrent 加回 qB（原落点 + 原 tracker 凭据）。

        与 add_file 的差别：落点与 downloadPath 都按仓库记录原样传，不再按
        cat_key 反推 —— 恢复做种时位置必须和当初一模一样，否则 qB 又要重下一遍。
        """
        boundary = "----seed" + os.urandom(8).hex()
        fields = {"savepath": _rt._to_qb_path(save_path), "tags": tags, "autoTMM": "false"}
        if download_path:
            fields["downloadPath"] = _rt._to_qb_path(download_path)
        if paused:
            fields["stopped"] = "true"
        buf = []
        for k, v in fields.items():
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                        % (boundary, k, v)).encode())
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                    "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                    % (boundary, filename or "restore.torrent")).encode())
        buf.append(raw)
        buf.append(("\r\n--%s--\r\n" % boundary).encode())
        body = b"".join(buf)
        try:
            res = (self._post_raw("/api/v2/torrents/add", body,
                                  f"multipart/form-data; boundary={boundary}") or "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return bool(info_hash) and self.has_torrent(info_hash)
            raise
        ok = ("Ok" in res or res == "") if not res.startswith("{") else True
        if not ok:
            return False
        if info_hash:
            for _ in range(20):
                try:
                    if self.has_torrent(info_hash):
                        return True
                except Exception:                  # noqa: BLE001
                    return True
                time.sleep(0.25)
            return False
        if trackers:
            try:
                self.call("/api/v2/torrents/addTrackers",
                          {"hash": info_hash, "urls": "\n".join(trackers)})
            except Exception:                      # noqa: BLE001
                pass
        return True

    def add_file(self, raw, filename, cat_key="other", paused=False, info_hash="",
                 disk_id=None):
        """把 .torrent 的字节直接上传给 qB（不让 qB 自己按 URL 去抓）。

        馒头这类私有站给的是带签名的临时地址，qB 抓取偶发 TLS 断连，而我们自己
        抓可以用重试 + 换新签名兜住，所以统一由 finder 取种、原样上传。
        info_hash 已知时按它确认入队结果（比「数量比对」精确）。

        disk_id 未指定时按 cat_key 的大类自动选盘（装满一块再用下一块）；指定则
        强制落到该盘。savepath 显式传，downloadPath 指向该盘自己的 temp_dl，
        保证「下载中 → 完成」的移动始终在同盘内（跨盘会变成复制 + 瞬间占双倍空间）。
        """
        if not disk_id:
            kind = (cat_key or "other").split("/", 1)[0]
            disk_id = _rt.organizer.pick_disk(kind)["id"]
        save = os.path.join(_rt.organizer.disk_dl_root(disk_id), cat_key)
        self.ensure_category(cat_key, disk_id)
        boundary = "----finder" + os.urandom(8).hex()
        fields = {
            "savepath": _rt._to_qb_path(save),
            "downloadPath": _rt._to_qb_path(_rt.organizer.disk_temp_root(disk_id)),
            "category": cat_key,
            "tags": "finder",
        }
        if paused:
            fields["stopped"] = "true"
            fields["firstLastPiecePrio"] = "true"
        buf = []
        for k, v in fields.items():
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                        % (boundary, k, v)).encode())
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                    "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                    % (boundary, filename or "finder.torrent")).encode())
        buf.append(raw)
        buf.append(("\r\n--%s--\r\n" % boundary).encode())
        body = b"".join(buf)
        try:
            res = (self._post_raw("/api/v2/torrents/add", body,
                                  f"multipart/form-data; boundary={boundary}") or "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return bool(info_hash) and self.has_torrent(info_hash)
            raise
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                accepted = "Ok" in res
            else:
                accepted = bool(data.get("success_count") or data.get("pending_count"))
        else:
            accepted = ("Ok" in res or res == "")
        if not accepted:
            return False
        if not paused:
            try:
                _rt.brush.trigger_dl_yield_async(delay=1.5)
            except Exception:      # noqa: BLE001
                pass
        if not info_hash:
            return True
        for _ in range(20):
            try:
                if self.has_torrent(info_hash):
                    return True
            except Exception:      # noqa: BLE001
                return True        # 查不动就别否定 qB 的成功回复
            time.sleep(0.25)
        return False

    def add_brush_file(self, raw, filename, save_path, info_hash="", dl_limit=0):
        """刷流专用加种：落点固定 <盘>/brush，只打 tag=brush，**不建 qB 分类**。

        与 add_file 的三处差异都是刻意为之：

        1. `downloadPath` 显式传成和 `savepath` 一样 → qB 不做「完成后再移动」。
           刷流种不参与入库，多一次目录迁移只多一份失败面。qB 若拒收这个组合，
           这里会退回首传（让 qB 用自己的 temp，同盘 rename 也是瞬时的）。
        2. 不调 `ensure_category()`：qB 的分类树被 finder 当「下载目录映射」用
           （`cat_of_path` 反推 cat_key），凭空多一个 brush 分类会让分类判定歧义。
        3. tag 只有 `brush`，没有 `finder` → `jobs()` 按 tag 直接过滤掉，
           刷流种不会混进影视任务列表。★ 这也是 `brush.py` 删除时的保险之一。
        """
        def _build(with_dlpath):
            boundary = "----brush" + os.urandom(8).hex()
            fields = {
                "savepath": _rt._to_qb_path(save_path),
                "tags": "brush",
            }
            if with_dlpath:
                fields["downloadPath"] = _rt._to_qb_path(save_path)
            if dl_limit and dl_limit > 0:
                fields["dlLimit"] = str(int(dl_limit))
            buf = []
            for k, v in fields.items():
                buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                            % (boundary, k, v)).encode())
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                        "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                        % (boundary, filename or "brush.torrent")).encode())
            buf.append(raw)
            buf.append(("\r\n--%s--\r\n" % boundary).encode())
            body = b"".join(buf)
            res = (self._post_raw("/api/v2/torrents/add", body,
                                  f"multipart/form-data; boundary={boundary}") or "").strip()
            if res.startswith("{"):
                try:
                    data = json.loads(res)
                except ValueError:
                    return "Ok" in res
                return bool(data.get("success_count") or data.get("pending_count"))
            return "Ok" in res or res == ""

        try:
            accepted = _build(True)
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return bool(info_hash) and self.has_torrent(info_hash)
            raise
        if not accepted:
            accepted = _build(False)
        if not accepted:
            return False
        if not info_hash:
            return True
        for _ in range(20):
            try:
                if self.has_torrent(info_hash):
                    return True
            except Exception:      # noqa: BLE001
                return True
            time.sleep(0.25)
        return False

    def add_preview_file(self, raw, filename, save_path, info_hash=""):
        """预览专用加种（.torrent 字节）：落点 temp_dl/preview/<hash>，paused。

        与 add_brush_file 同构（自定义落点、downloadPath=savepath 不做二次 move、
        不建分类），差别在：① tag 用 `preview` 而不是 `brush`；② 显式 paused。
        预览种是临时的 —— 下完这一张、读完字节就删掉（见 _preview_cleanup），
        所以它绝不进正式下载目录，也不占 infoHash 挡住用户后续正式下载。
        """
        boundary = "----prev" + os.urandom(8).hex()
        fields = {
            "savepath": _rt._to_qb_path(save_path),
            "downloadPath": _rt._to_qb_path(save_path),
            "tags": "preview",
            "stopped": "true",
        }
        buf = []
        for k, v in fields.items():
            buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                        % (boundary, k, v)).encode())
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"torrents\"; "
                    "filename=\"%s\"\r\nContent-Type: application/x-bittorrent\r\n\r\n"
                    % (boundary, filename or "preview.torrent")).encode())
        buf.append(raw)
        buf.append(("\r\n--%s--\r\n" % boundary).encode())
        body = b"".join(buf)
        res = (self._post_raw("/api/v2/torrents/add", body,
                              "multipart/form-data; boundary=%s" % boundary) or "").strip()
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                return "Ok" in res
            return bool(data.get("success_count") or data.get("pending_count"))
        return "Ok" in res or res == ""

    def add_preview_url(self, url, save_path):
        """预览专用加种（磁力 URL）：同 add_preview_file，只是走 urls 字段。"""
        form = {
            "urls": url,
            "savepath": save_path,
            "downloadPath": save_path,
            "tags": "preview",
            "stopped": "true",
        }
        try:
            res = (self.call("/api/v2/torrents/add", form) or "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return True     # 已在队列 = 也算「在 qB 里了」
            raise
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                return "Ok" in res
            return bool(data.get("success_count") or data.get("pending_count"))
        return "Ok" in res or res == ""

    def add(self, url, cat_key="other", paused=False, disk_id=None):
        """推送到 qB。paused=True 时暂停加入（先不下载，等选集设置完再恢复）。

        disk_id 未指定时按 cat_key 的大类自动选盘；downloadPath 指向该盘 temp，
        保证下载完成后的移动同盘（跨盘是复制）。
        """
        if not disk_id:
            kind = (cat_key or "other").split("/", 1)[0]
            disk_id = _rt.organizer.pick_disk(kind)["id"]
        save = os.path.join(_rt.organizer.disk_dl_root(disk_id), cat_key)
        self.ensure_category(cat_key, disk_id)
        form = {
            "urls": url,
            "savepath": save,
            "downloadPath": _rt.organizer.disk_temp_root(disk_id),
            "category": cat_key,
            # 打来源标记：外部客户端也从同一个 qB 加种子，qB 本身不记录来源。
            # 有了这个 tag，任务列表才能区分「finder 下的」和「外部加的」。
            # 纯标签，不影响做种 / 校验 / 硬链接。
            "tags": "finder",
        }
        if paused:
            form["stopped"] = "true"
            form["firstLastPiecePrio"] = "true"
        # qB 对「解析不了的磁力」也会先回 pending_count:1，然后悄悄丢掉 ——
        # 只看返回值会报假成功（前端显示已加入，任务列表里却没有）。
        # 所以这里记下判据：磁力能取到 infoHash 就直接查它在不在；
        # 只有 .torrent 上传（无 infoHash）才退化成前后数量比对。
        want = _rt.btih_of(url)
        before = None
        if not want:
            try:
                before = len(self.all_hashes())
            except Exception:  # noqa: BLE001
                before = None
        try:
            res = (self.call("/api/v2/torrents/add", form) or "").strip()
        except urllib.error.HTTPError as exc:
            # qB 对「同一个 infoHash 已在队列里」返回 409。那不是失败：
            # 任务本来就在列表里，用户连点两下不该看到一串 HTTP 报错。
            if exc.code == 409:
                # 409 = qB 认为「这个种子已经在队列里」。但**解析不了的输入也回 409**
                # （实测 `hello world` 就是），所以只有能确认它真在队列里才算成功，
                # 否则前端会显示「已加入下载队列」而实际什么都没加。
                if want:
                    try:
                        return bool(self.has_torrent(want))
                    except Exception:  # noqa: BLE001
                        return False
                # 没有 infoHash 的只有 http(s) 直链（本地上传走 add_file）：那种情况
                # 409 就是重复添加，认它。
                return url.lower().startswith(("http://", "https://"))
            raise
        # qB 5.x 返回 JSON：{"added_torrent_ids":[...],"success_count":1,...}
        # 旧版返回纯文本 "Ok." / "Fails."
        if res.startswith("{"):
            try:
                data = json.loads(res)
            except ValueError:
                accepted = "Ok" in res
            else:
                accepted = bool(data.get("success_count") or data.get("pending_count"))
        else:
            accepted = ("Ok" in res or res == "")
        if not accepted:
            return False
        if not paused:
            try:
                _rt.brush.trigger_dl_yield_async(delay=1.5)
            except Exception:  # noqa: BLE001
                pass

        # 落库确认最多等 3 秒：磁力要先向 tracker/DHT 取元数据，
        # 条目通常一两百毫秒内就出现，慢的时候 qB 还没建好。
        for _ in range(12):
            try:
                if want:
                    if self.has_torrent(want):
                        return True
                elif before is not None and len(self.all_hashes()) > before:
                    return True
            except Exception:  # noqa: BLE001
                return True          # 查不动就别否定 qB 的成功回复，免得误报失败
            time.sleep(0.25)
        return False

    def find_torrent_by_url(self, url):
        """根据磁力链接找回 qB 里对应种子的 hash。返回 (hash, name)，找不到 (None, None)。

        ★ 用 btih_of() 归一化，别自己写正则：磁力链接的 btih 有 hex(40) 和
          base32(32) 两种写法，这里的正则只认前者，于是 base32 磁力永远返回
          (None, None) —— 调用方（/api/files?mode=pick）会报「已入队但未取到
          种子」，而种子其实已经以暂停状态加进 qB 且一个文件优先级都没设。
        """
        want_ih = _rt.btih_of(url or "")
        raw = self.call("/api/v2/torrents/info")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        for t in items:
            ih = (t.get("infohash_v1") or t.get("hash") or "").lower()
            if want_ih and ih == want_ih:
                return t.get("hash"), t.get("name")
        return None, None

    # ---- 全局限速（qB 的 rate limiter，不是刷流那条单种限速）
    #
    # ★ 语义来自 qB 上游源码（webui/api/transfercontroller.cpp）：
    #       void TransferController::setDownloadLimitAction() {
    #           qlonglong limit = params()[u"limit"_s].toLongLong();
    #           if (limit == 0) limit = -1;      // 0 → -1 = 不限
    #           ... setDownloadSpeedLimit(limit);
    #       }
    #   所以「不限」就传 0，qB 会自己转成 -1；绝不传 -1 以外的负数，
    #   也绝不能把 0 当成「0 速度」—— 那会把所有下载掐死。
    def transfer_limits(self):
        """读当前全局限速，返回 {dl, up}（字节/秒，0 = 不限）。qB 不可达抛异常。"""
        out = {}
        for key, path in (("dl", "/api/v2/transfer/downloadLimit"),
                          ("up", "/api/v2/transfer/uploadLimit")):
            raw = (self.call(path) or "").strip()
            try:
                v = int(float(raw or 0))
            except (TypeError, ValueError):
                v = 0
            out[key] = max(0, v)      # qB 内部用 -1 表示不限，对外统一成 0
        return out

    def set_transfer_limits(self, dl=None, up=None):
        """设置全局限速（字节/秒；0 或 None = 不限）。返回设置后的实际值。"""
        if dl is not None:
            self.call("/api/v2/transfer/setDownloadLimit",
                      {"limit": max(0, int(dl))})
        if up is not None:
            self.call("/api/v2/transfer/setUploadLimit",
                      {"limit": max(0, int(up))})
        return self.transfer_limits()

    def files(self, hash_):
        """读种子的文件列表。返回 [{index, name, size, priority, progress}]，按 index 升序。"""
        raw = self.call("/api/v2/torrents/files?hash=" + urllib.parse.quote(hash_))
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        out = []
        for i, f in enumerate(items):
            out.append({
                "index": i,
                "name": f.get("name", ""),
                "size": f.get("size") or 0,
                "priority": f.get("priority") or 0,
                "progress": f.get("progress") or 0,
            })
        return out

    def set_file_prio(self, hash_, indices):
        """只下载 indices 里的文件（其余跳过），并恢复下载。

        qB 5.x 的 /torrents/filePrio 每次只设一个文件：id=文件索引 + priority=0/1。
        逐个设置（选中=1、未选中=0），最后恢复下载。

        已下载完成的文件永远保持 priority=1，不跟着「没选中」被置 0：
        合集包是边下边补的（先拿 914-950、过几天再补 1003-1012），补集时把前面
        几十集置 0 等于让 qB 把它们从任务里摘出去 —— 做种停掉，硬链接那条边虽然
        还在，但下次校验/重新勾选会触发重下。选的是「这次要下哪几集」，
        不是「以前下过的不要了」。
        """
        files = self.files(hash_)
        if not files:
            return False
        want = set(int(i) for i in indices)
        ok = True
        for f in files:
            keep = f["index"] in want or f["progress"] >= 0.999
            prio = "1" if keep else "0"
            if (f["priority"] or 0) == int(prio):
                continue                      # 优先级没变就别发请求，1122 个文件能省一半
            try:
                self.call("/api/v2/torrents/filePrio",
                          {"hash": hash_, "id": str(f["index"]), "priority": prio})
            except Exception:
                ok = False
        self.resume(hash_)
        return ok

    def fetch_metadata(self, source):
        """即时获取磁力/种子的元数据（qB 5.2+ 的 fetchMetadata，不加入下载队列）。

        返回 (name, files, infohash)，其中 files=[{index,name,size}]。
        失败或元数据未就绪时返回 (None, [], None)。
        """
        try:
            raw = self.call("/api/v2/torrents/fetchMetadata", {"source": source})
        except Exception:
            return None, [], None
        if not raw:
            return None, [], None
        try:
            d = json.loads(raw)
        except ValueError:
            return None, [], None
        info = d.get("info") or {}
        name = info.get("name") or ""
        files = []
        fl = info.get("files") or []
        if fl:
            # 多文件种子
            for i, f in enumerate(fl):
                files.append({
                    "index": i,
                    "name": f.get("path") or "",
                    "size": f.get("length") or 0,
                })
        elif info.get("length"):
            # 单文件种子
            files.append({
                "index": 0,
                "name": name,
                "size": info.get("length") or 0,
            })
        ih = d.get("infohash_v1") or d.get("hash") or ""
        return name, files, ih

    _SUBNAMES_CACHE = {}  # hash -> (ts, list[str])

    @classmethod
    def _qb_job_sub_names(cls, h_hex, content_path, save_path):
        """缓存种子根目录下的前若干子目录名（如 ['水果派270-279']），供搜片页精准匹配合集包。"""
        key = str(h_hex or "").strip().lower()
        if not key:
            return []
        now = time.time()
        hit = cls._SUBNAMES_CACHE.get(key)
        if hit and now - hit[0] < 600.0:
            return hit[1]
        subs = []
        root = content_path if (content_path and os.path.isdir(content_path)) else save_path
        if root and os.path.isdir(root):
            try:
                for nm in sorted(os.listdir(root)):
                    if nm.startswith("."):
                        continue
                    p = os.path.join(root, nm)
                    if os.path.isdir(p):
                        subs.append(nm)
                        if len(subs) < 8:
                            # 向下再看一层（处理 /vault/<hash>/水果派/水果派270-279/ 这种两层结构）
                            try:
                                for sub2 in sorted(os.listdir(p)):
                                    if not sub2.startswith(".") and os.path.isdir(os.path.join(p, sub2)):
                                        subs.append(sub2)
                                        if len(subs) >= 12:
                                            break
                            except OSError:
                                pass
                    if len(subs) >= 12:
                        break
            except OSError:
                pass
        uniq = list(dict.fromkeys(subs))[:12]
        if len(cls._SUBNAMES_CACHE) > 500:
            cls._SUBNAMES_CACHE.clear()
        cls._SUBNAMES_CACHE[key] = (now, uniq)
        return uniq

    def jobs(self):
        raw = self.call("/api/v2/torrents/info?sort=added_on&reverse=true")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        self._last_jobs_raw_total = len(items) if isinstance(items, list) else 0
        out = []
        for t in items:
            tags = [x.strip() for x in (t.get("tags") or "").split(",")]
            # 刷流种（tag=brush）不是影视资源：它们落在 <盘>/brush，永不入库，
            # 也不该出现在这里 —— 同时刷几十个会把任务列表刷满。
            if "brush" in tags or "preview" in tags:
                # brush = 刷流种（落在 <盘>/brush）；preview = 图片预览临时种
                # （落在 temp_dl/preview，下完即删）。两者都不是影视资源。
                continue
            # 来源：finder 自己加的种子带 finder 标签，其余一律视为外部来源
            # （用户手动下载 / 直接在 qB WebUI 里加的）。
            # 外部来源的种子 finder 同样会扫到并入库，只是显示上区分一下。
            src = "finder" if "finder" in tags else "external"
            save_path = t.get("save_path") or ""
            # 落点分类：finder 自己的 5 个粗类，或 19 个细分分类
            # （日番 / 国漫 / 华语电影 / Album …）。qB 的 category 字段在外部下载时
            # 可能是空的（它的下载器配置关了自动分类），所以以 save_path 反查为主。
            cat_key = _rt.organizer.cat_of_path(save_path) or (t.get("category") or "")
            h_hex = t.get("hash", "")
            cp_str = t.get("content_path", "")
            sz_raw = int(t.get("size") or t.get("total_size") or 0)
            out.append({
                "hash": h_hex,
                "name": t.get("name", ""),
                "content_path": cp_str,
                "source": src,
                "category": t.get("category") or "",
                "cat_key": cat_key,
                "kind": _rt.organizer.cat_kind(cat_key) or "",
                "save_path": save_path,
                "state": _rt.QB_STATES.get(t.get("state", ""), t.get("state", "")),
                "raw_state": t.get("state", ""),
                "paused": t.get("state", "") in ("pausedDL", "pausedUP",
                                                 "stoppedDL", "stoppedUP"),
                "progress": round((t.get("progress") or 0) * 100, 1),
                "size": _rt.human_size(sz_raw),
                "size_bytes": sz_raw,
                "sub_names": self._qb_job_sub_names(h_hex, cp_str, save_path),
                "dlspeed": _rt.human_size(t.get("dlspeed") or 0) + "/s",
                "seeders": t.get("num_seeds") or 0,
                "eta": t.get("eta"),
                "done": t.get("progress", 0) >= 1,
            })
        return out

    def one(self, hash_):
        """单个种子的实时状态（集管理面板头部用）。qB 不可达返回 {}。

        走 torrents/info?hashes= 只取一条，比拉全量列表轻——面板每 2~3 秒轮询
        一次，全量列表（38 个种子）不值得每次都解析一遍。
        """
        if not hash_:
            return {}
        raw = self.call("/api/v2/torrents/info?hashes=" + str(hash_))
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        if not items:
            return {}
        t = items[0]
        st = t.get("state", "")
        return {
            "hash": t.get("hash", ""),
            "state": _rt.QB_STATES.get(st, st),
            "raw_state": st,
            "paused": st in ("pausedDL", "pausedUP", "stoppedDL", "stoppedUP"),
            "progress": round((t.get("progress") or 0) * 100, 1),
            "size": t.get("size") or 0,
            "size_text": _rt.human_size(t.get("size") or 0),
            "done_text": _rt.human_size(max(0, (t.get("size") or 0) - (t.get("amount_left") or 0))),
            "left": t.get("amount_left") or 0,
            "left_text": _rt.human_size(t.get("amount_left") or 0),
            "dlspeed": _rt.human_size(t.get("dlspeed") or 0) + "/s",
            "eta": t.get("eta"),
            "seeders": t.get("num_seeds") or 0,
            "done": (t.get("progress") or 0) >= 1,
        }

    def pause(self, hashes):
        """暂停种子。hashes 为 hash 或 | 分隔的多个。qB 5.x 用 stop，旧版用 pause。"""
        try:
            self.call("/api/v2/torrents/stop", {"hashes": hashes})
            return True
        except Exception:
            return False

    def resume(self, hashes):
        """恢复种子。qB 5.x 用 start，旧版用 resume。"""
        try:
            self.call("/api/v2/torrents/start", {"hashes": hashes})
            return True
        except Exception:
            return False

    def torrent_index(self):

        """一次取全部种子，建「条目名 → hash」索引（入库器关联种子用）。

        键同时取 content_path 的 basename 与 name：多文件种子的 content_path 就是
        /data/downloads/<分类>/<条目>，与入库器看到的条目名逐字符相同；单文件种子
        content_path 是文件本身，basename 也相同。因此精确 dict 命中即可，
        不需要任何归一化。qB 不可达时抛异常，由调用方决定降级还是报错。
        """
        raw = self.call("/api/v2/torrents/info")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        idx = {}
        for t in items:
            h = t.get("hash") or t.get("infohash_v1") or ""
            if not h:
                continue
            for k in (os.path.basename(t.get("content_path") or ""), t.get("name") or ""):
                if k:
                    idx.setdefault(k, h)   # 同名撞车时保留先出现的
        return idx

    def entry_progress(self):
        """条目名 → 下载进度（0~1），入库器判断「这条到底下完没有」用。

        为什么必须问 qB 而不是看文件：qB 会**预分配**，1385 集的合集包一进队列，
        每个文件在盘上就已经是完整尺寸（内容大部分是零），大小判断永远骗人；
        `.!qB` 后缀也只在开了「临时目录」时才出现。进度只有 qB 自己知道。
        """
        raw = self.call("/api/v2/torrents/info")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            items = []
        out = {}
        for t in items:
            p = t.get("progress")
            if p is None:
                continue
            for k in (os.path.basename(t.get("content_path") or ""), t.get("name") or ""):
                if k:
                    out.setdefault(k, float(p))
        return out

    def all_hashes(self):
        """当前 qB 里所有种子的 hash 集合（校验「到底加进去没有」用）。"""
        raw = self.call("/api/v2/torrents/info?filter=all")
        items = json.loads(raw or "[]")
        return {t.get("hash") or t.get("infohash_v1") or "" for t in items} - {""}

    def has_torrent(self, hash_):
        """按 hash 精确查种子是否存在。比拉全量列表轻，磁力添加后就靠它确认。"""
        raw = self.call(f"/api/v2/torrents/info?hashes={hash_}")
        return bool(json.loads(raw or "[]"))

    def resolve_hash(self, name):
        """按条目名精确找种子 hash；找不到返回空串，qB 不可用则抛异常。"""
        if not name:
            return ""
        return self.torrent_index().get(os.path.basename(name), "") or ""

    def delete_hashes(self, hashes, delete_files=True):
        """按 hash 批量删除种子。hashes 为 list 或 | 分隔字符串。

        HTTP 200 即视为成功——qB 对不存在的 hash 也返回 200，这正好覆盖
        「种子早被手动删掉」的情况。
        """
        if not hashes:
            return True
        h = hashes if isinstance(hashes, str) else "|".join(dict.fromkeys(hashes))
        if not h:
            return True
        self.call("/api/v2/torrents/delete",
                  {"hashes": h, "deleteFiles": "true" if delete_files else "false"},
                  retry=False)   # 见 call() 的说明：删除不能靠「重发一次」兜底
        return True

    def delete_by_hash(self, hashes, delete_files=True):
        """按 hash 删除种子（失败返回 False 不抛异常）。"""
        try:
            return self.delete_hashes(hashes, delete_files=delete_files)
        except Exception:
            return False

