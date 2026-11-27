# -*- coding: utf-8 -*-
"""第 51 轮：盘根迁移（`migrate_roots`）。

背景：盘根一改（USB 盘从 E: 变 F:、`D1_ROOT` 从 `H:/lib` 改成 `H:/media`），老记录里的
绝对路径就不属于任何盘根了。第 50 轮只是「止血」（三个判断通道一律跳过，不删东西），
代价是那批记录哪块盘都不算、只在「找漏 → 库里没记录」里露面，得一条条手工处理。

这个测试钉住迁移的语义：
  1. 预览只算不改；
  2. 真迁：`organized` 的键、`target`、`dest`、`files[].to`、`bad_files` 的路径全换前缀；
  3. 迁完台账自洽（记录能找回、失联/回收/死记录三个通道都不误判）；
  4. 幂等（再迁一次 0 条）；
  5. 校验（新旧相同 / 新盘根不在配置里 / 空值都要拒）。
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import time

TOOLS = os.environ.get("TOOLS_DIR") or ""
for cand in (TOOLS,
             os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
             "/app", "/tools"):
    if cand and os.path.isfile(os.path.join(cand, "organizer.py")):
        TOOLS = cand
        break
ok = fail = 0


def check(cond, msg, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        fail += 1
        print("  ✗ %s %s" % (msg, extra))


def mk(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def fresh(tag):
    os.environ["STATE_DIR"] = tempfile.mkdtemp(prefix="r51st_" + tag + "_")
    os.environ["SETTLE_SECONDS"] = "0"
    os.environ["STALE_GRACE"] = "0"
    spec = importlib.util.spec_from_file_location("o51_" + tag,
                                                  os.path.join(TOOLS, "organizer.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


base = tempfile.mkdtemp(prefix="r51base_")
old_root = os.path.join(base, "old_lib")
new_root = os.path.join(base, "new_lib")
for r in (old_root, new_root):
    mk(os.path.join(r, "media", "tv", ".keep"), b"k")
    mk(os.path.join(r, "downloads", "tv", ".keep"), b"k")

pack_old = os.path.join(old_root, "downloads", "tv", "日番", "某剧.S01E01")
tgt_old = os.path.join(old_root, "media", "tv", "某剧", "Season 01", "某剧 S01E01.mkv")
bad_old = os.path.join(old_root, "downloads", "tv", "日番", "坏片.mkv")

o = fresh("mig")
o.DISKS[:] = [{"id": "d1", "root": new_root}]
# 真实情形：盘换了盘符/目录，**数据已经在新根下**，只是台账里还写着旧路径。
pack_new0 = os.path.join(new_root, "downloads", "tv", "日番", "某剧.S01E01")
tgt_new0 = os.path.join(new_root, "media", "tv", "某剧", "Season 01", "某剧 S01E01.mkv")
mk(os.path.join(pack_new0, "某剧.S01E01.mkv"), b"v" * 16)
mk(tgt_new0, b"v" * 16)
with o._lock:
    o._state["organized"][pack_old] = {
        "src": "某剧.S01E01", "category": "tv/日番", "kind": "tv", "ok": True,
        "ts": time.time() - 3600, "dest": os.path.join(old_root, "media"),
        "target": tgt_old, "hash": "a" * 40, "dropped": ["旧名字.mkv"],
        "files": [{"from": "某剧.S01E01.mkv", "to": tgt_old, "state": "ok"}],
    }
    o._state["bad_files"][bad_old] = {"name": "坏片.mkv", "size": 3,
                                      "reason": "文件头不对", "ts": time.time(),
                                      "first_ts": time.time()}
    o._snap_refresh()
o._save_state()

print("[1] 预览：只算不改")
prev = o.migrate_roots(old_root, new_root, dry=True)
check(prev.get("ok") is True, "预览成功", prev)
check(prev.get("records") == 1, "会迁 1 条记录", prev.get("records"))
check(prev.get("bad_files") == 1, "会迁 1 个坏文件路径", prev.get("bad_files"))
check(prev.get("paths") and prev["paths"] >= 4, "路径处数 >= 4（键/target/dest/to/bad）",
      prev.get("paths"))
check(pack_old in o._state["organized"], "预览没有改动台账", list(o._state["organized"]))
check(prev.get("samples") and prev["samples"][0]["new_key"].startswith(new_root),
      "样例里给了新键", prev.get("samples"))

print()
print("[2] 真迁：五个位置的路径都换前缀")
res = o.migrate_roots(old_root, new_root, dry=False)
check(res.get("ok") is True and res.get("saved") is True, "迁移成功且落盘", res)
keys = list(o._state["organized"])
pack_new = os.path.join(new_root, "downloads", "tv", "日番", "某剧.S01E01")
check(pack_new in keys, "记录的键换到新盘根", keys)
rec = o._state["organized"].get(pack_new) or {}
check(rec.get("target", "").startswith(new_root), "target 换到新盘根", rec.get("target"))
check(rec.get("dest", "").startswith(new_root), "dest 换到新盘根", rec.get("dest"))
check(all((f.get("to") or "").startswith(new_root) for f in rec.get("files") or []),
      "files[].to 换到新盘根", [f.get("to") for f in rec.get("files") or []])
check(rec.get("dropped") == ["旧名字.mkv"], "dropped 是名字，不许被当成路径改掉",
      rec.get("dropped"))
bad_new = os.path.join(new_root, "downloads", "tv", "日番", "坏片.mkv")
check(bad_new in o._state["bad_files"] and bad_old not in o._state["bad_files"],
      "bad_files 的路径也换过来了", list(o._state["bad_files"]))
check(o._state["organized"].get(pack_new, {}).get("files"),
      "记录内容没被清空")

print()
print("[3] 迁完台账自洽：三个判断通道都不误判")
check(o._detect_stale() == {}, "不判失联", o._detect_stale())
check(o.missing_files() == [], "回收通道没有候选", o.missing_files())
check(o.dead_entries() == [], "死记录通道没有候选", o.dead_entries())
check(o.path_disk_strict(rec.get("target") or "") is not None, "target 现在能认出盘")

print()
print("[4] 幂等：再迁一次是 0 条")
again = o.migrate_roots(old_root, new_root, dry=False)
check(again.get("records") == 0 and again.get("paths") == 0, "没有可迁的了", again)

print()
print("[5] 校验")
check(o.migrate_roots("", new_root).get("ok") is False, "空旧盘根 → 拒")
check(o.migrate_roots(old_root, "").get("ok") is False, "空新盘根 → 拒")
check(o.migrate_roots(old_root, old_root).get("ok") is False, "新旧相同 → 拒")
res2 = o.migrate_roots(os.path.join(base, "nowhere"), new_root, dry=True)
check(res2.get("ok") is True and res2.get("records") == 0,
      "旧盘根下没有记录 → 0 条（不算错）", res2)
o.DISKS[:] = [{"id": "d1", "root": os.path.join(base, "another")}]
res3 = o.migrate_roots(old_root, os.path.join(base, "unknown_root"), dry=True)
check(res3.get("ok") is False and "已配置" in (res3.get("error") or ""),
      "新盘根不在配置里 → 拒（迁了也白迁）", res3)

print()
print("[6] 源码接线：两个接口都走 organizer.migrate_roots")
src = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
check('"/api/migrate/preview"' in src, "有预览接口")
check('"/api/migrate"' in src, "有执行接口")
check(src.count("organizer.migrate_roots(") >= 2, "两处都调 organizer",
      src.count("organizer.migrate_roots("))
html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
check('id="migOpen"' in html, "入库页有「盘根迁移…」入口")
check("async function migrateFlow(" in html, "有 migrateFlow()")
check("'/api/migrate/preview?old='" in html, "界面上先走预览")
check("confirm: prev.records" in html, "执行时带 confirm（数量校验）")
check("$('#migOpen').onclick" in html, "按钮绑好了")
check("不动任何文件" in html or "只改台账" in html, "确认框里说清了「只改台账」")

print()
print("[7] 无头真点：两次输入 → 预览 → 确认 → POST 带 confirm")

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PRELUDE = """
<script>
(function () {
  const res = (obj) => ({ ok: true, status: 200, headers: { get: () => 'application/json' },
    json: () => Promise.resolve(obj), text: () => Promise.resolve(JSON.stringify(obj)) });
  window.__MIG = [];
  window.fetch = function (u, o) {
    u = String(u);
    if (u.indexOf('/api/migrate/preview') === 0) {
      window.__MIG.push({ url: u });
      return Promise.resolve(res({ ok: true, dry: true, old: '/data', new: '/data/d2',
        disk: 'd2', records: 15, paths: 3267, bad_files: 0, samples: [], qb_hint: 'x' }));
    }
    if (u.indexOf('/api/migrate') === 0) {
      window.__MIG.push({ post: JSON.parse((o && o.body) || '{}') });
      return Promise.resolve(res({ ok: true, dry: false, records: 15, paths: 3267, saved: true }));
    }
    if (u.indexOf('/api/portal') === 0) {
      return Promise.resolve(res({ ok: true, auth: 'account', uiver: 'x',
        disks: [{ id: 'd1', root: '/data', online: true }], stream_same: true }));
    }
    if (u.indexOf('/api/badfiles') === 0) return Promise.resolve(res({ ok: true, total: 0, files: [] }));
    if (u.indexOf('/api/organized') === 0) {
      return Promise.resolve(res({ ok: true, total: 0, pending: 0, recent: [], records: 0,
        limit: 60, paths: [], jellyfin_ok: true, groups: [] }));
    }
    if (u.indexOf('/api/library') === 0) return Promise.resolve(res({ ok: true, groups: [] }));
    if (u.indexOf('/api/jobs') === 0) return Promise.resolve(res({ ok: true, jobs: [], total: 0 }));
    if (u.indexOf('/api/reclaim') === 0) return Promise.resolve(res({ ok: true, files: 0, bytes: 0 }));
    return Promise.resolve(res({ ok: true }));
  };
})();
</script>
"""

PROBE = r"""
<pre id="UIRES" style="display:none"></pre>
<script>
(async function () {
  const out = [];
  const log = (m) => { out.push(m); document.getElementById('UIRES').textContent = out.join('\n'); };
  const q = (s) => document.querySelector(s);
  const qa = (s) => Array.prototype.slice.call(document.querySelectorAll(s));
  const tick = async () => { for (let i = 0; i < 14; i++) await Promise.resolve(); };
  const answer = async (val) => {
    const inp = q('.dlg .dlg-in');
    if (inp) inp.value = val;
    const btns = qa('.dlg .dlg-btn');
    btns[btns.length - 1].click();
    await tick(); await tick();
  };
  try {
    const tab = qa('[data-v="lib"]')[0];
    if (tab) { tab.click(); await tick(); }
    q('#migOpen').click();
    await tick();
    log('dlg1=' + (q('.dlg') ? q('.dlg').textContent.replace(/\s+/g, ' ').trim().slice(0, 30) : 'none'));
    await answer('/data');
    log('dlg2=' + (q('.dlg') ? q('.dlg').textContent.replace(/\s+/g, ' ').trim().slice(0, 30) : 'none'));
    await answer('/data/d2');
    log('mig=' + JSON.stringify(window.__MIG));
    log('confirm=' + (q('.dlg') ? q('.dlg').textContent.replace(/\s+/g, ' ').trim().slice(0, 100) : 'none'));
    await answer('');
    log('after=' + JSON.stringify(window.__MIG));
    log('ovOpen=' + !!(q('.dlg-ov') && q('.dlg-ov').classList.contains('on')));
    log('toast=' + ((q('#toast') || {}).textContent || '').replace(/\s+/g, ' ').trim());
    log('tail=' + ((q('header .brand') || {}).title || 'none'));
  } catch (e) { log('ERR ' + (e && e.message)); }
})();
</script>
"""

if not os.path.exists(CHROME):
    print("  ─ 跳过（这台机器没装 Chrome）")
else:
    import re as _re
    import subprocess as _sp
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    html = html.replace("<head>", "<head>" + PRELUDE, 1).replace("</body>", PROBE + "</body>", 1)
    tmp = os.path.join(tempfile.mkdtemp(prefix="r51ui_"), "p.html")
    open(tmp, "w", encoding="utf-8").write(html)
    r = _sp.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
                 "--virtual-time-budget=9000", "--dump-dom",
                 "file:///" + tmp.replace("\\", "/")],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = _re.search(r'<pre id="UIRES"[^>]*>(.*?)</pre>', r.stdout or "", _re.S)
    body = m.group(1) if m else ""
    check("旧盘根" in body, "第一次弹出的是旧盘根输入框", body[:120])
    check("新盘根" in body, "第二次弹出的是新盘根输入框", body[:120])
    check("/api/migrate/preview" in body, "点完两次就打了预览接口", body[:160])
    check("15 条记录" in body, "确认框里报了记录数", body[:400])
    check('"confirm":15' in body.replace(" ", ""), "POST 带了 confirm=15",
          body[-400:])
    check("ovOpen=false" in body, "跑完对话框收起来了", body[-200:])
    check("已迁移" in body, "有成功提示", body[-200:])
    check("tail=点击刷新页面" in body, "脚本跑到最后一行（没有中途报错）", body[-200:])

shutil.rmtree(base, ignore_errors=True)
print()
print("ok=%d fail=%d" % (ok, fail))
if fail:
    print("失败项：见上面的 ✗")
sys.exit(1 if fail else 0)
