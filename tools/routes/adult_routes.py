# -*- coding: utf-8 -*-
"""成人片库浏览、缩略图/拼图、实时转码/HLS、文件流与 JAV 刮削（/api/adult/*）路由处理器。"""

from __future__ import annotations

import html as _html
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse


def handle_get(handler, path, qs, srv) -> bool:
    """处理 /api/adult/* 的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/adult/cover":
        rel = (qs.get("rel") or [""])[0]
        f = srv.adult_cover_path(rel)
        if not f:
            handler._send(404, "没有封面", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            with open(f, "rb") as fh:
                data = fh.read()
        except OSError:
            handler._send(404, "读不到封面", "text/plain; charset=utf-8", cache="no-store")
            return True
        handler._send(200, data, srv._sniff_image_type(data), cache="public, max-age=3600")
        return True

    if path == "/api/adult/movies":
        try:
            handler._json(srv.adult_movies_list())
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/fs":
        rel = (qs.get("rel") or [""])[0]
        q_str = (qs.get("q") or [""])[0]
        show_all = (qs.get("show_all") or ["0"])[0] in ("1", "true", "yes")
        try:
            res = srv.adult_fs_list(rel=rel, q=q_str, show_all=show_all)
            handler._json(res, 200 if res.get("ok") else 404)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/thumb":
        rel = (qs.get("rel") or [""])[0]
        try:
            w = int((qs.get("w") or ["480"])[0])
        except (TypeError, ValueError):
            w = 480
        jpg = srv.adult_video_thumb(rel, width=w)
        if not jpg:
            handler._send(404, "无缩略图", "text/plain; charset=utf-8", cache="no-store")
            return True
        handler._send(200, jpg, "image/jpeg", cache="public, max-age=86400")
        return True

    if path == "/api/adult/preview_grid":
        rel = (qs.get("rel") or [""])[0]
        fpath = srv._adult_resolve_file(rel)
        if not fpath:
            handler._json({"ok": False, "error": "文件不存在"}, 404)
            return True
        want_gen = (qs.get("generate") or ["1"])[0].strip().lower() not in ("0", "false", "no")
        info = srv.jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=False)
        if not info:
            if want_gen:
                srv.jav_meta.enqueue_preview_sheet(fpath)
                handler._json({"ok": True, "ready": False, "generating": True})
            else:
                handler._json({"ok": True, "ready": False, "generating": False})
            return True
        img_url = "/api/adult/preview_grid_img?rel=" + urllib.parse.quote(rel, safe="/") + f"&v={info.get('mtime', 0)}"
        handler._json({
            "ok": True,
            "ready": True,
            "generating": False,
            "image_url": img_url,
            "duration": info.get("duration") or 0,
            "cols": info.get("cols") or 8,
            "rows": info.get("rows") or 8,
            "cell_w": info.get("cell_w") or 320,
            "cell_h": info.get("cell_h") or 180,
            "timestamps": info.get("timestamps") or [],
        })
        return True

    if path == "/api/adult/preview_grid_img":
        rel = (qs.get("rel") or [""])[0]
        fpath = srv._adult_resolve_file(rel)
        if not fpath:
            handler._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
            return True
        info = srv.jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=False)
        if not info or not info.get("img_path") or not os.path.isfile(info["img_path"]):
            srv.jav_meta.enqueue_preview_sheet(fpath)
            handler._send(202, "拼图后台生成中，请稍后刷新", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            with open(info["img_path"], "rb") as _fp:
                data = _fp.read()
        except OSError:
            handler._send(404, "读取拼图失败", "text/plain; charset=utf-8", cache="no-store")
            return True
        handler._send(200, data, "image/jpeg", cache="public, max-age=604800")
        return True

    if path == "/api/adult/preview_grid_view":
        rel = (qs.get("rel") or [""])[0]
        fpath = srv._adult_resolve_file(rel)
        if not fpath:
            handler._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
            return True
        info = srv.jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=False)
        if not info:
            srv.jav_meta.enqueue_preview_sheet(fpath)
            handler._send(202, "拼图后台生成中，请稍后刷新", "text/plain; charset=utf-8", cache="no-store")
            return True
        img_u = "/api/adult/preview_grid_img?rel=" + urllib.parse.quote(rel, safe="/") + f"&v={info.get('mtime', 0)}"
        title = _html.escape(os.path.basename(fpath))
        page = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=10,user-scalable=yes'>"
            f"<title>{title} - 8×8 超清拼图</title>"
            "<style>"
            "html,body{margin:0;padding:0;background:#000;min-height:100dvh;display:flex;align-items:center;justify-content:center;cursor:zoom-out;}"
            "img{display:block;max-width:100vw;max-height:100dvh;width:auto;height:auto;cursor:default;}"
            "</style></head><body>"
            f"<img src='{img_u}' alt='{title}' />"
            "<script>"
            "(function(){"
            "var sx=0,sy=0,moved=false,multi=false,timer=0;"
            "function closePage(){"
            "  window.close();"
            "  setTimeout(function(){if(history.length>1)history.back();},120);"
            "}"
            "document.addEventListener('touchstart',function(e){"
            "  if(e.touches.length>1){multi=true;moved=true;clearTimeout(timer);return;}"
            "  multi=false;moved=false;sx=e.touches[0].clientX;sy=e.touches[0].clientY;"
            "},{passive:true});"
            "document.addEventListener('touchmove',function(e){"
            "  if(e.touches.length>1){multi=true;moved=true;return;}"
            "  if(Math.hypot(e.touches[0].clientX-sx,e.touches[0].clientY-sy)>10)moved=true;"
            "},{passive:true});"
            "document.addEventListener('mousedown',function(e){moved=false;sx=e.clientX;sy=e.clientY;});"
            "document.addEventListener('mousemove',function(e){if(e.buttons&&Math.hypot(e.clientX-sx,e.clientY-sy)>8)moved=true;});"
            "document.addEventListener('click',function(e){"
            "  if(moved||multi){moved=false;multi=false;return;}"
            "  if(e.target&&e.target.tagName==='IMG'){return;}"
            "  if(timer){clearTimeout(timer);timer=0;return;}"
            "  timer=setTimeout(function(){timer=0;closePage();},260);"
            "});"
            "document.addEventListener('keydown',function(e){if(e.key==='Escape')closePage();});"
            "})();"
            "</script>"
            "</body></html>"
        )
        handler._send(200, page, "text/html; charset=utf-8", cache="no-store")
        return True

    if path == "/api/adult/stream":
        rel = (qs.get("rel") or [""])[0]
        q_opt = (qs.get("q") or [""])[0].strip().lower()
        _q_map = {
            "1080p": (1920, "22", "8000k", "16000k", "192k"),
            "720p": (1280, "23", "4000k", "8000k", "160k"),
            "480p": (854, "25", "1500k", "3000k", "128k"),
        }
        max_w, crf_v, maxrate_v, bufsize_v, ab_v = _q_map.get(q_opt, (1920, "23", "", "", "128k"))
        try:
            start_sec = max(0.0, float((qs.get("t") or ["0"])[0] or 0))
        except (TypeError, ValueError):
            start_sec = 0.0
        fpath = srv._adult_resolve_file(rel)
        if not fpath:
            handler._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
            return True
        ext = os.path.splitext(fpath)[1].lower()
        if ext not in srv._ADULT_VIDEO_EXTS:
            handler._send(403, "不支持的视频类型", "text/plain; charset=utf-8", cache="no-store")
            return True
        if not shutil.which("ffmpeg"):
            handler._send(503, "容器未安装 ffmpeg", "text/plain; charset=utf-8", cache="no-store")
            return True
        if not srv._ADULT_TRANSCODE_SEM.acquire(timeout=5):
            handler._send(503, "当前转码任务已满，请稍后再试", "text/plain; charset=utf-8", cache="no-store")
            return True
        proc = None
        try:
            try:
                handler.connection.settimeout(srv.STREAM_PROXY_TIMEOUT)
            except OSError:
                pass
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
            if start_sec > 0:
                cmd += ["-ss", f"{start_sec:.2f}"]
            cmd += [
                "-i", fpath,
                "-map", "0:v:0", "-map", "0:a:0?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", crf_v,
                "-pix_fmt", "yuv420p",
                "-vf", f"scale='min({max_w},iw)':-2",
            ]
            if maxrate_v:
                cmd += ["-maxrate", maxrate_v, "-bufsize", bufsize_v]
            cmd += [
                "-c:a", "aac", "-ac", "2", "-b:a", ab_v,
                "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "-f", "mp4",
                "pipe:1",
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            handler.send_response(200)
            handler.send_header("Content-Type", "video/mp4")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.close_connection = True
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                handler.wfile.write(chunk)
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass
            srv._ADULT_TRANSCODE_SEM.release()
        return True

    if path.startswith("/api/adult/hls/"):
        parts = path[len("/api/adult/hls/"):].split("/")
        if len(parts) != 2:
            handler._send(404, "not found", "text/plain; charset=utf-8", cache="no-store")
            return True
        sid, fname = parts
        if not re.match(r"^[0-9a-f]{16}$", sid) or not re.match(r"^(index\.m3u8|seg\d+\.ts)$", fname):
            handler._send(400, "bad hls path", "text/plain; charset=utf-8", cache="no-store")
            return True
        with srv._ADULT_HLS_LOCK:
            sess = srv._ADULT_HLS_SESSIONS.get(sid)
            if sess:
                sess["ts"] = time.time()
                sdir = sess["dir"]
            else:
                sdir = ""
        if not sdir:
            handler._send(404, "session expired", "text/plain; charset=utf-8", cache="no-store")
            return True
        fp = os.path.join(sdir, fname)
        if not os.path.isfile(fp):
            handler._send(404, "segment not ready", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            with open(fp, "rb") as fh:
                data = fh.read()
        except OSError:
            handler._send(404, "read failed", "text/plain; charset=utf-8", cache="no-store")
            return True
        if fname.endswith(".m3u8"):
            handler._send(200, data, "application/vnd.apple.mpegurl", cache="no-store")
        else:
            handler._send(200, data, "video/mp2t", cache="public, max-age=600")
        return True

    if path == "/api/adult/file" or path.startswith("/api/adult/file/"):
        rel = (qs.get("rel") or [""])[0]
        f = srv._adult_resolve_file(rel)
        if not f:
            handler._send(404, "文件不存在", "text/plain; charset=utf-8", cache="no-store")
            return True
        ext = os.path.splitext(f)[1].lower()
        if ext not in srv._ADULT_IMAGE_EXTS and ext not in srv._ADULT_VIDEO_EXTS:
            handler._send(403, "不支持的文件类型", "text/plain; charset=utf-8", cache="no-store")
            return True
        headers_sent = False
        try:
            if ext in srv._ADULT_VIDEO_EXTS:
                try:
                    handler.connection.settimeout(srv.STREAM_PROXY_TIMEOUT)
                except OSError:
                    pass
            st = os.stat(f)
            total = st.st_size
            if ext in srv._ADULT_IMAGE_EXTS:
                with open(f, "rb") as fh:
                    head = fh.read(32)
                ctype = srv._sniff_image_type(head)
                if ctype == "application/octet-stream":
                    ctype = {
                        ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                        ".png": "image/png", ".webp": "image/webp",
                        ".gif": "image/gif", ".bmp": "image/bmp",
                        ".avif": "image/avif",
                    }.get(ext, "application/octet-stream")
            else:
                ctype = srv._ADULT_VIDEO_CTYPES.get(ext, "application/octet-stream")

            rng = (handler.headers.get("Range") or "").strip()
            start, end = 0, total - 1
            code = 200
            if rng.startswith("bytes=") and total > 0:
                spec = rng[6:].split(",")[0].strip()
                a, _, b = spec.partition("-")
                try:
                    if a == "" and b:
                        n = int(b)
                        start = max(0, total - n)
                        end = total - 1
                    else:
                        start = int(a) if a else 0
                        end = int(b) if b else total - 1
                    if start < 0 or start >= total or end < start:
                        handler.send_response(416)
                        handler.send_header("Content-Range", f"bytes */{total}")
                        handler.send_header("Connection", "close")
                        handler.end_headers()
                        return True
                    end = min(end, total - 1)
                    code = 206
                except ValueError:
                    start, end, code = 0, total - 1, 200

            length = max(0, end - start + 1) if total > 0 else 0
            handler.send_response(code)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Length", str(length))
            handler.send_header(
                "Cache-Control",
                "public, max-age=3600" if ext in srv._ADULT_IMAGE_EXTS else "private, max-age=600",
            )
            if code == 206:
                handler.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            handler.send_header("Connection", "close")
            handler.end_headers()
            headers_sent = True
            if length > 0 and not getattr(handler, "_head", False):
                with open(f, "rb") as fh:
                    if start:
                        fh.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = fh.read(min(262144, rem))
                        if not chunk:
                            break
                        handler.wfile.write(chunk)
                        rem -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            handler.close_connection = True
        except OSError:
            if not headers_sent:
                try:
                    handler._send(404, "读取失败", "text/plain; charset=utf-8", cache="no-store")
                except Exception:  # noqa: BLE001
                    pass
            else:
                handler.close_connection = True
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理 /api/adult/* 的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/adult/hls":
        try:
            rel = str(payload.get("rel") or "").strip()
            try:
                t = max(0.0, float(payload.get("t") or 0))
            except (TypeError, ValueError):
                t = 0.0
            handler._json(srv._adult_hls_start(rel, start_sec=t))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/hls/stop":
        try:
            sid = str(payload.get("sid") or "").strip()
            if sid:
                srv._adult_hls_kill(sid)
            handler._json({"ok": True})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/movies/scan":
        try:
            if payload.get("async"):
                job = srv._job_start(
                    "jav_scan",
                    "扫描补刮番号",
                    lambda jid: srv._adult_movies_scan_job(srv._JobResponder(jid)),
                )
                handler._json({"ok": True, "async": True, "job": job})
                return True
            srv._adult_movies_scan_job(handler)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/jav_scrape":
        try:
            rel = str(payload.get("rel") or "").strip()
            raw_code = str(payload.get("code") or "").strip()
            clean = srv._adult_clean_rel(rel)
            if not clean:
                handler._json({"ok": False, "error": "请指定具体的子目录路径"}, 400)
                return True
            dirs = srv._adult_resolve_dirs(clean)
            if not dirs:
                handler._json({"ok": False, "error": "目录不存在"}, 404)
                return True
            target_dir = dirs[0]
            code = srv.jav_meta.extract_code(raw_code) or (raw_code.upper() if raw_code else None)
            if not code:
                code = srv.jav_meta.extract_code(os.path.basename(target_dir))
            if not code:
                try:
                    for fn in sorted(os.listdir(target_dir)):
                        if os.path.splitext(fn)[1].lower() in srv._ADULT_VIDEO_EXTS:
                            code = srv.jav_meta.extract_code(os.path.splitext(fn)[0])
                            if code:
                                break
                except OSError:
                    pass
            if not code:
                handler._json(
                    {"ok": False, "error": "未能从目录或文件名提取番号，请手动输入番号（如 SSIS-001）"},
                    200,
                )
                return True
            jm = srv.jav_meta.get_meta(code, refresh=True)
            if not jm or not jm.get("title"):
                handler._json({"ok": False, "error": f"JavBus 未找到番号 {code}"}, 200)
                return True
            srv.organizer._write_jav_nfo(target_dir, code, refresh=True)
            srv._adult_movies_cache_invalidate()
            threading.Thread(
                target=lambda: srv.organizer.notify_jellyfin(force=True),
                daemon=True,
            ).start()
            parsed_jav = srv.jav_meta.parse_nfo(os.path.join(target_dir, "movie.nfo")) or {
                "code": code,
                "title": jm.get("title") or code,
                "date": jm.get("date") or "",
                "studio": jm.get("maker") or "",
                "actresses": jm.get("actresses") or [],
                "genres": jm.get("genres") or [],
            }
            handler._json({"ok": True, "jav": parsed_jav, "msg": f"已写入 {code} 元数据与封面"})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/jav_scrape_batch":
        try:
            rels = payload.get("rels") or []
            if not isinstance(rels, list) or not rels:
                handler._json({"ok": False, "error": "请至少选择一个目录"}, 400)
                return True
            if payload.get("async"):
                job = srv._job_start(
                    "jav_scrape_batch",
                    f"批量刮削 {len(rels)} 项",
                    lambda jid: srv._adult_jav_scrape_batch_job(srv._JobResponder(jid), rels),
                )
                handler._json({"ok": True, "async": True, "job": job})
                return True
            srv._adult_jav_scrape_batch_job(handler, rels)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/adult/delete":
        try:
            rels = payload.get("rels")
            if rels is None and payload.get("rel"):
                rels = [payload.get("rel")]
            if not isinstance(rels, list) or not rels:
                handler._json({"ok": False, "error": "请至少选择一项要删除的文件或目录"}, 400)
                return True
            if payload.get("async"):
                job = srv._job_start(
                    "adult_delete",
                    f"删除 {len(rels)} 项",
                    lambda jid: srv._adult_delete_job(srv._JobResponder(jid), rels),
                )
                handler._json({"ok": True, "async": True, "job": job})
                return True
            srv._adult_delete_job(handler, rels)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    return False
