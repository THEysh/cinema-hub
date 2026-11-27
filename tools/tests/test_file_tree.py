#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""种子文件列表：按目录分组 + 按类型筛选（2026-11-23 重做）。

用户原话（m21451）：
「选择搜索，点击文件（解析种子），最终得到的结果是没有文件夹的，直接返回了
  所有文件，这个设计你认为是否合理？可以调整或者重新设计吗？」

旧实现在 `renderFileList()` 里把 qB 给的「种子内相对路径」直接平铺成一列
（`<ul class="flist"><li>…</li></ul>`），于是：
  · 一个「两季 + 字幕 + 样片」的季包进来，就是 12 行平铺，看不出哪几集是一季；
  · 想只下正片，得逐个认文件名；样片（sample/预告）和正片混在一起；
  · 几百个文件的合集包更是没法看。

现在锁住的行为（17 项静态 + 12 项 headless 真点）：
  · 按目录分组：组头显示「N 个 · 合计大小」+ 整组勾选框（部分选中是 indeterminate）；
  · 点组头其余区域 = 展开/收起；「展开全部 / 收起全部」一键切；
  · 顶部按类型筛选（视频 / 字幕·文本 / 其他 / 全部），默认只看视频；
  · 勾选状态存在 `fsView.sel` 里：切筛选、换排序、展开收起都不会丢；
  · 样片打「样片」标、认得出集号的打「第 N 集」标；
  · 「全选」只作用于当前筛选出来的那一类；
  · 最终送出的 `indices` 仍是**全部**被勾选的文件（不是当前可见的那些）。

跑法：python tools/tests/test_file_tree.py
      （没装 Chrome 时只跑静态那 17 项，其余打印 skip，不算失败）
"""
import json
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
PAGE = os.path.join(TOOLS, "index.html")

FAILED = []
NOTES = []

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
]

MB = 1024 * 1024


def check(cond, msg):
    if cond:
        print("  ✓ %s" % msg)
    else:
        print("  ✗ %s" % msg)
        FAILED.append(msg)


def note(msg):
    print("  -  %s" % msg)
    NOTES.append(msg)


def skip(msg):
    print("  -  skip %s" % msg)


def _f(i, name, size, prio=1, progress=0.0):
    return {"index": i, "name": name, "size": size, "prio": prio, "progress": progress}


FILES = [
    _f(0, "某剧 (2024)/Season 01/某剧 S01E01.mkv", 1200 * MB),
    _f(1, "某剧 (2024)/Season 01/某剧 S01E02.mkv", 1180 * MB),
    _f(2, "某剧 (2024)/Season 01/某剧 S01E03.mkv", 1210 * MB),
    _f(3, "某剧 (2024)/Season 02/某剧 S02E01.mkv", 1220 * MB),
    _f(4, "某剧 (2024)/Season 02/某剧 S02E02.mkv", 1190 * MB),
    _f(5, "某剧 (2024)/Season 02/某剧 S02E03.mkv", 1230 * MB),
    _f(6, "某剧 (2024)/Season 02/某剧 S02E03.chs.srt", 42 * 1024),
    _f(7, "某剧 (2024)/Sample/sample.mkv", 8 * MB),
    _f(8, "某剧 (2024)/Sample/preview-1080p.mkv", 15 * MB),
    _f(9, "某剧 (2024)/说明.txt", 2 * 1024),
    _f(10, "某剧 (2024)/[最新地址].url", 1 * 1024),
    _f(11, "海报.jpg", 900 * 1024),
    _f(12, "某剧 (2024)/Screens/01.jpg", 480 * 1024, progress=1.0),
    _f(13, "某剧 (2024)/Screens/02.png", 620 * 1024, progress=1.0),
    _f(14, "某剧 (2024)/Screens/03.jpg", 510 * 1024),   # 没下完，不该给「预览」
]
PAYLOAD = {"ok": True, "name": "某剧 (2024) S01-S02 1080p", "files": FILES,
           "infohash": "a" * 40, "existed": True, "pending": False,
           "in_qb": True,
           "save_path": "/data/downloads/tv/日番"}

PRELUDE = """
<script>
(function () {
  const PAY = %s;
  const res = (obj) => ({ ok: true, status: 200, headers: { get: () => 'application/json' },
    json: () => Promise.resolve(obj), text: () => Promise.resolve(JSON.stringify(obj)),
    blob: () => Promise.resolve(new Blob(['FAKEJPEG'], { type: 'image/jpeg' })) });
  window.__PREVIEW = null;
  window.__PICK = null;
  window.fetch = function (u, o) {
    u = String(u);
    if (u.indexOf('/api/files') === 0) {
      const b = JSON.parse((o && o.body) || '{}');
      if (b.mode === 'pick') { window.__PICK = b; return Promise.resolve(res({ ok: true })); }
      return Promise.resolve(res(PAY));
    }
    if (u.indexOf('/api/preview/img') === 0) {
      return Promise.resolve(res({}));   // 字节由 res().blob() 提供
    }
    if (u.indexOf('/api/preview/status') === 0) {
      return Promise.resolve(res({ ok: true, state: 'done', pct: 100, msg: '下完了' }));
    }
    if (u.indexOf('/api/preview') === 0) {
      window.__PREVIEW = JSON.parse((o && o.body) || '{}');
      return Promise.resolve(res({ ok: true, task: 't1', hash: PAY.infohash, index: 11 }));
    }
    if (u.indexOf('/api/portal') === 0) return Promise.resolve(res({ ok: true, auth: 'account' }));
    if (u.indexOf('/api/jobs') === 0) return Promise.resolve(res({ ok: true, jobs: [], total: 0 }));
    return Promise.resolve(res({ ok: true }));
  };
})();
</script>
""" % json.dumps(PAYLOAD, ensure_ascii=False)

PROBE = r"""
<pre id="UIRES" style="display:none"></pre>
<script>
(async function () {
  const out = [];
  const put = () => { document.getElementById('UIRES').textContent = 'UIRES|' + out.join(' || '); };
  const log = (k, v) => { out.push(k + '=' + v); put(); };
  const q = (s) => document.querySelector(s);
  const qa = (s) => Array.prototype.slice.call(document.querySelectorAll(s));
  const T = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : '');
  const tick = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
  try {
    await openFilePicker({ url: 'magnet:?xt=urn:btih:' + 'a'.repeat(40), title: '某剧 (2024) S01-S02' }, null);
    await tick();
    log('chips', qa('.ftool .fchip').map(function (c) {
      return T(c) + (c.classList.contains('on') ? '*' : ''); }).join(' | '));
    log('groups', qa('.fgrp').length);
    log('groupNames', qa('.fgrp .fgname').map(T).join(' | '));
    log('groupMeta', qa('.fgrp .fgmeta').map(T).join(' | '));
    log('rows', qa('li.frow').length);
    log('rowNames', qa('li.frow .fname').slice(0, 3).map(T).join(' | '));
    log('tags', qa('li.frow .ftag').map(T).join(','));
    log('num', T(q('#fnum')));
    // 切到「字幕/文本」
    qa('.ftool .fchip').filter(function (c) { return /字幕/.test(T(c)); })[0].click();
    await tick();
    log('subRows', qa('li.frow').length);
    log('subNum', T(q('#fnum')));
    // 切回视频 + 展开全部
    qa('.ftool .fchip').filter(function (c) { return /^视频/.test(T(c)); })[0].click();
    await tick();
    qa('.ftool .fchip').filter(function (c) { return /展开全部/.test(T(c)); })[0].click();
    await tick();
    log('expandedRows', qa('li.frow').length);
    // 整组取消：Season 01 的组头勾选框
    const g = qa('.fgrp').filter(function (x) { return /Season 01/.test(T(x)); })[0];
    g.querySelector('.fgck').click();
    await tick();
    log('afterGroupOff', T(q('#fnum')));
    log('groupCk', qa('.fgrp').map(function (x) {
      const c = x.querySelector('.fgck');
      return (c.checked ? 'Y' : 'n') + (c.indeterminate ? '~' : ''); }).join(''));
    // 「全选」= 当前筛选那一类
    q('#fall').checked = true;
    q('#fall').dispatchEvent(new Event('change'));
    await tick();
    log('afterFall', T(q('#fnum')));
    // 收起全部
    qa('.ftool .fchip').filter(function (c) { return /收起全部/.test(T(c)); })[0].click();
    await tick();
    log('collapsedRows', qa('li.frow').length);
    // 图片预览：切到「其他」（jpg/png 归这一类），并展开 —— 上一段刚点过「收起全部」
    qa('.ftool .fchip').filter(function (c) { return /^其他/.test(T(c)); })[0].click();
    await tick();
    qa('.ftool .fchip').filter(function (c) { return /展开全部/.test(T(c)); })[0].click();
    await tick();
    log('imgRows', qa('li.frow').length);
    log('prevBtns', qa('li.frow .fview[data-prev]').length);
    log('prevFetch', qa('li.frow .fview.fetch').length);
    log('prevOff', qa('li.frow .fview.off').length);
    const fetchBtn = qa('li.frow .fview.fetch[data-prev]')[0];
    if (fetchBtn) {
      fetchBtn.click();
      await tick();
      log('fetchBody', JSON.stringify(window.__PREVIEW || {}));
      log('dlBtn', qa('li.frow .fview.dl').length);
      log('viewerOnFetch', (document.getElementById('fviewer')
        && document.getElementById('fviewer').classList.contains('on')) ? 'Y' : 'n');
    }
    const doneBtn = qa('li.frow .fview[data-prev]:not(.fetch)')[0];
    if (doneBtn) {
      doneBtn.click();
      await tick();
      const host = document.getElementById('fviewer');
      log('viewerOn', host && host.classList.contains('on') ? 'Y' : 'n');
      const im = document.getElementById('fvimg');
      log('viewerSrc', im ? String(im.getAttribute('src')) : 'none');
      log('viewerNum', T(document.getElementById('fvnum')));
      const nextBtn = host.querySelector('[data-fv="next"]');
      nextBtn.click();
      await tick();
      log('viewerNext', String(document.getElementById('fvimg').getAttribute('src')));
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      await tick();
      log('viewerClosed', document.getElementById('fviewer').classList.contains('on') ? 'n' : 'Y');
    }
    // 最后才真发「下载选中文件」：成功后会 closeFilePicker()，fileState 变 null
    fileState.existed = true;
    await pickAndDownload();
    await tick();
    const p = window.__PICK || {};
    log('pickN', (p.indices || []).length);
    log('pickTotal', p.total);
    log('pickIdx', JSON.stringify((p.indices || []).slice(0, 12)));
    log('tail', ((q('header .brand') || {}).title || 'none'));
  } catch (e) {
    log('ERR', (e && e.message) + ' @ ' + ((e && e.stack) || '').split('\n')[1]);
  }
})();
</script>
"""


def find_chrome():
    for p in CHROME_CANDIDATES:
        if os.path.exists(p):
            return p
    return shutil.which("chrome") or shutil.which("google-chrome") or ""


def run_headless(chrome):
    src = open(PAGE, encoding="utf-8").read()
    html = src.replace("</head>", PRELUDE + "</head>", 1)
    html = html.replace("</body>", PROBE + "</body>", 1)
    tmp = tempfile.mkdtemp(prefix="fstree-")
    try:
        path = os.path.join(tmp, "p.html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(html)
        cmd = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
               "--virtual-time-budget=8000", "--window-size=1280,900",
               "--dump-dom", "file:///" + path.replace("\\", "/")]
        r = subprocess.run(cmd, capture_output=True, timeout=180)
        dom = r.stdout.decode("utf-8", "replace")
        m = re.search(r"UIRES\|(.*?)</pre>", dom, re.S)
        if not m:
            return {}
        got = {}
        for part in m.group(1).split(" || "):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                got[k] = v
        return got
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_static():
    print("[1] 静态：分组渲染、筛选、整组勾选都在，旧的平铺实现已经删掉")
    src = open(PAGE, encoding="utf-8").read()
    check("function fsInitView()" in src, "有独立的视图状态（模式/排序/展开/勾选）")
    check("let fsView = null" in src, "视图状态是模块级变量，切面板不会丢")
    check("const sel = new Map()" in src and "fsView = {mode:" in src,
          "勾选存在 Map 里（不是从 DOM 反查）")
    check("function fsGroupHTML(" in src, "按目录分组的渲染函数")
    check("class=\"fgrp" in src, "组头有独立样式类")
    check("class=\"fgck\"" in src, "组头带整组勾选框")
    check("ck.indeterminate = true" in src, "部分选中时组头是 indeterminate")
    check("function fsKindOf(" in src and "FS_VIDEO_EXT" in src and "FS_SUB_EXT" in src,
          "按扩展名分类（视频/字幕·文本/其他）")
    check("data-mode=\"${mode}\"" in src, "顶部筛选 chip 带 mode")
    check("data-act=\"expand\"" in src and "data-act=\"collapse\"" in src,
          "有「展开全部 / 收起全部」")
    check("data-act=\"sort\"" in src, "有排序切换")
    check("function fsIsSample(" in src and "ftag warn" in src, "样片打标")
    check("ftag ep" in src and "第 ${ep} 集" in src, "认得出集号的打「第 N 集」")
    check("fsSetAll($('#fall').checked, true)" in src,
          "「全选」只作用于当前筛选出来的那一类")
    check("if (fsView) fsView.sel.forEach((on, i) => { if (on) checked.push(i); });" in src,
          "送出去的是全部被勾选的文件，不是当前可见的那些")
    check("querySelectorAll('li input')" not in src,
          "旧的「从 DOM 反查勾选」已经删干净（那种写法切筛选就丢选择）")
    check("fsInitView();\n      fsMarkRange();" in src,
          "打开面板时先建视图、再按区间预选")
    check("（根目录）" in src, "没有目录的文件归到「（根目录）」组")
    check("function fsCanPreview(" in src and "function fsPreviewBtn(" in src,
          "图片行都有「预览」按钮（已下完=预览 / 没下完=下载预览）")
    check("'下载预览'" in src and "class=\"fview${done ? '' : ' fetch'}\"" in src,
          "没下完的图给「下载预览」按钮（带 .fetch 类区分），不再是灰的")
    check("下载中 " in src and "class=\"fview dl\"" in src and "class=\"fview err\"" in src,
          "行内进度：下载中显示「下载中 N%」、失败变「重试」")
    check("function openImgViewer(" in src and "function fsViewerStep(" in src,
          "灯箱：点开 / 左右切 / 关闭")
    check("'/s/' + fileState.infohash + '/' + it.index" in src,
          "已下完的图直接走 streamer 的 /s/<hash>/<index>（同源 + 登录态）")
    check("'/api/preview'" in src and "function fsStartPreview(" in src
          and "function fsPollTick(" in src and "function fsEnsurePoll(" in src,
          "没下完的图走 /api/preview（行内下载：先 POST 拿 task，再全局轮询进度）")
    check("'/api/preview/status?task=' + encodeURIComponent(t.task)" in src,
          "前端轮询 /api/preview/status 更新行内进度")
    check("e.stopPropagation()" in src and "openImgViewer(i)" in src
          and "fsStartPreview(f)" in src,
          "点「预览」不顺手改勾选；已下完开灯箱、没下完行内下载")
    check("fileState.in_qb = !!(d.in_qb || d.existed)" in src,
          "记下种子是否已在 qB（qbtorrent 那条老字段叫 existed，也要算「在 qB 里」）")

    # 后端：/s/<hash>/<idx> 的 Content-Type 必须认图片，否则 <img> 不渲染
    import sys as _sys
    _sys.path.insert(0, TOOLS)
    import streamerlib.core as _core
    for ext, want in ((".jpg", "image/jpeg"), (".JPG", "image/jpeg"), (".png", "image/png"),
                      (".webp", "image/webp"), (".srt", "text/plain; charset=utf-8")):
        check(_core.ctype_of("x" + ext) == want,
              "ctype_of(%s) == %s（实际 %s）" % (ext, want, _core.ctype_of("x" + ext)))


def test_headless(chrome):
    print("[2] headless：真渲染 + 真点（分组/筛选/整组勾选/送出的 indices）")
    got = run_headless(chrome)
    if not got:
        skip("拿不到页面输出（Chrome 起不来？）")
        return 0
    bad = got.get("ERR")
    if bad:
        check(False, "页面里抛异常了：%s" % bad)
        return 0
    chips = got.get("chips", "")
    check("视频 8*" in chips, "默认筛选是「视频」，且标了当前选中：%s" % chips)
    check("字幕/文本 2" in chips and "其他 5" in chips and "全部 15" in chips,
          "四类计数按扩展名分好（视频 8 / 字幕 2 / 其他 5 / 全部 15）")
    check(got.get("groups") == "3", "按目录分成 3 组（S01 / S02 / Sample），实际 %s"
          % got.get("groups"))
    names = got.get("groupNames", "")
    check("Season 01" in names and "Season 02" in names and "Sample" in names,
          "组头是目录路径：%s" % names)
    meta = got.get("groupMeta", "")
    check("3 个" in meta and "GB" in meta, "组头带「N 个 · 合计大小」：%s" % meta)
    check(got.get("rows") == "8", "视频模式下只列 8 个视频行（12 个文件里的样片也算视频）")
    check("某剧 S01E01.mkv" in got.get("rowNames", ""),
          "行里只显示文件名（目录已经由组头承担）：%s" % got.get("rowNames"))
    tags = got.get("tags", "")
    check("第 1 集" in tags and "样片" in tags, "集号与样片都打了标：%s" % tags)
    check("已选 15 / 15" in got.get("num", ""), "面板底部统计算全部文件：%s" % got.get("num"))
    check(got.get("subRows") == "2", "切到「字幕/文本」只剩 2 行，实际 %s" % got.get("subRows"))
    check("已选 15 / 15" in got.get("subNum", ""),
          "切筛选不丢勾选（仍然是 15/15）：%s" % got.get("subNum"))
    check(got.get("expandedRows") == "8", "「展开全部」后视频行都展开")
    check("已选 12 / 15" in got.get("afterGroupOff", ""),
          "点组头勾选框 = 整组取消（Season 01 的 3 个，15→12）：%s" % got.get("afterGroupOff"))
    ck = got.get("groupCk", "")
    check(ck.startswith("n") and "Y" in ck, "组头勾选状态跟着走：%s" % ck)
    check("已选 15 / 15" in got.get("afterFall", ""),
          "「全选」把当前筛选取回来（12→15）：%s" % got.get("afterFall"))
    check(got.get("collapsedRows") == "0", "「收起全部」后没有文件行展开")
    check(got.get("pickN") == "15", "送出的 indices 是全部勾选的 15 个：%s" % got.get("pickN"))
    check(got.get("pickTotal") == "15", "同时带上总数用于后端校验：%s" % got.get("pickTotal"))
    # 「其他」类里 4 张图：海报.jpg(没下完) / 01.jpg(下完) / 02.png(下完) / 03.jpg(没下完)
    check(got.get("prevBtns") == "4", "「其他」里 4 张图现在都有「预览」按钮：%s"
          % got.get("prevBtns"))
    check(got.get("prevFetch") == "2", "两张没下完的（海报.jpg 与 03.jpg）带 .fetch 类：%s"
          % got.get("prevFetch"))
    check(got.get("prevOff") == "0", "没有「灰的点不了」这一档了：%s" % got.get("prevOff"))
    check(got.get("dlBtn") == "1", "点「下载预览」后行内出现「下载中」按钮：%s"
          % got.get("dlBtn"))
    check(got.get("viewerOnFetch") == "n", "点「下载预览」不打开灯箱（留在列表里下）")
    check(got.get("viewerOn") == "Y", "点已下完的图才打开灯箱")
    check((got.get("viewerSrc") or "").startswith("/s/" + "a" * 40 + "/"),
          "已下完的图直接走 /s/<hash>/<index>（秒开，不再下载）：%s" % got.get("viewerSrc"))
    check(got.get("viewerNum") == "1 / 2", "灯箱只列「已下完」的 2 张图：%s"
          % got.get("viewerNum"))
    check((got.get("viewerNext") or "").startswith("/s/" + "a" * 40 + "/"),
          "切到下一张（02.png，也已下完）→ 还是 /s/<hash>/<index>：%s" % got.get("viewerNext"))
    fb = got.get("fetchBody", "")
    check('"index":11' in fb, "点「下载预览」时，请求体带 index=11（海报.jpg）：%s" % fb)
    check(got.get("viewerClosed") == "Y", "Esc 能关掉灯箱")
    check(got.get("tail") not in ("", "none", None),
          "脚本跑到最后一行（后面没被异常打断）：%s" % got.get("tail"))
    return 0


def main():
    chrome = find_chrome()
    test_static()
    if chrome:
        test_headless(chrome)
    else:
        skip("没找到 Chrome/Edge，跳过真点那部分")
    print()
    if FAILED:
        print("FAILED %d" % len(FAILED))
        for m in FAILED:
            print("  - %s" % m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
