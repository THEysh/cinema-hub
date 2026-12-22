/* 影视助手（Cinema Hub）的 Service Worker —— 只做一件事：让浏览器认为本站「可安装」。
 *
 * ★ 刻意**不**缓存 HTML、接口和视频流：
 *   - index.html 是 6395 行的单文件，被 SW 缓存住就会出现「改完前端、手机上
 *     还是旧页面」；这个项目专门做了 /api/uiver 版本戳来防这件事，SW 再插一脚
 *     只会让它更难排查。
 *   - /api/* 是刷流状态、搜索进度、下载任务，缓存一秒都是错的。
 *   - 视频流在 streamer 的另一个端口，跨源本来就不过这里。
 *
 * 所以缓存清单只有图标和 manifest：它们内容不变、体积小，正好够让安装流程在
 * 断网时也不至于拿不到图标。
 *
 * 改动本文件后浏览器会自动重新拉（server.py 给 /sw.js 的是 no-store），
 * 新 SW 装上立刻 skipWaiting + 清掉旧缓存。
 */

const VER = 'fh-shell-v2';

const SHELL = [
  '/manifest.webmanifest',
  '/icon-192.png',
  '/icon-512.png',
  '/icon-maskable-512.png',
  '/apple-touch-icon.png',
  '/favicon.ico'
];

self.addEventListener('install', (e) => {
  // 不等待旧 SW 退休：这是纯静态壳，没有数据库迁移那种必须串行的理由
  self.skipWaiting();
  e.waitUntil(
    caches.open(VER).then((c) => Promise.all(
      SHELL.map((u) => c.add(u).catch(() => {}))   // 单张失败不影响其余
    ))
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k !== VER).map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;                  // POST 一律直连

  let url;
  try { url = new URL(req.url); } catch (err) { return; }
  if (url.origin !== self.location.origin) return;   // streamer / 海报 / 外链

  // 白名单之外一律不拦：HTML、/api/*、/b/、/s/、/p/ 全部走网络
  if (SHELL.indexOf(url.pathname) === -1) return;

  e.respondWith(
    caches.match(req).then((hit) => hit || fetch(req))
  );
});
