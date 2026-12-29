import { Suspense, useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  BellRing,
  Check,
  Compass,
  Copy,
  Download,
  ExternalLink,
  Film,
  Flame,
  HardDrive,
  Loader2,
  Lock,
  PlayCircle,
  Search,
  Sparkles,
  Wifi,
  Wrench,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, isEmbyServer, mediaServerDisplayName, resolvePortalUrls } from '@/lib/api'
import { copyTextSafe, setLanBaseOrigin } from '@/lib/player'
import { loadRouteScroll, restoreScrollWhenReady, saveRouteScroll } from '@/lib/scrollMemory'
import { cn, fmtSpeed } from '@/lib/utils'
import { useAppStore } from '@/store/app'
import { DownloadDrawer } from '@/components/downloads/DownloadDrawer'
import { SetupWizardModal } from '@/components/settings/SetupWizardModal'
import { ErrorBoundary } from '@/components/shared/ErrorBoundary'
import { RatioGuardModal } from '@/components/shared/RatioGuardModal'
import { useTier } from '@/components/shared/TierProvider'
import { Badge } from '@/components/ui/badge'

const NAV_ITEMS = [
  { to: '/discover', label: '发现', icon: Compass, desc: '影院热榜与探索' },
  { to: '/search', label: '搜片', icon: Search, desc: 'PT 站精准搜片' },
  { to: '/subscriptions', label: '订阅', icon: BellRing, desc: '自动追更与新片追踪' },
  { to: '/library', label: '片库', icon: Film, desc: '已入库媒体墙' },
  { to: '/admin', label: '管理', icon: HardDrive, desc: '磁盘 · 运维 · 刷流' },
] as const

export function AppShell() {
  const navigate = useNavigate()
  const location = useLocation()
  const navType = useNavigationType()
  const qc = useQueryClient()
  const toggleDownloads = useAppStore((s) => s.toggleDownloads)
  const [wizardOpen, setWizardOpen] = useState(false)
  const [wizardAutoDismissed, setWizardAutoDismissed] = useState(false)
  const [lanCopied, setLanCopied] = useState(false)

  // Global SPA scroll position memory: restores previous scrollY on back/forward (POP)
  const routeKey = `${location.pathname}${location.search}`
  const prevPathRef = useRef(location.pathname)
  const restoringRouteRef = useRef(false)

  useEffect(() => {
    try {
      if ('scrollRestoration' in window.history) {
        window.history.scrollRestoration = 'manual'
      }
    } catch {
      // ignore
    }
  }, [])

  useEffect(() => {
    let timer = 0
    const onScroll = () => {
      if (restoringRouteRef.current) return
      if (timer) return
      timer = window.setTimeout(() => {
        timer = 0
        if (!restoringRouteRef.current) {
          saveRouteScroll(routeKey, window.scrollY)
        }
      }, 120)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      if (timer) window.clearTimeout(timer)
      window.removeEventListener('scroll', onScroll)
    }
  }, [routeKey])

  useEffect(() => {
    const prevPath = prevPathRef.current
    prevPathRef.current = location.pathname
    // AdultFolderBrowser handles its own exact data-ready scroll restore for view=fs
    if (location.pathname === '/library' && location.search.includes('view=fs')) {
      return
    }
    if (navType === 'POP') {
      const saved = loadRouteScroll(routeKey)
      if (saved != null && saved > 0) {
        restoringRouteRef.current = true
        const cancel = restoreScrollWhenReady(saved, 700)
        const unlock = window.setTimeout(() => {
          restoringRouteRef.current = false
        }, 720)
        return () => {
          cancel()
          window.clearTimeout(unlock)
          restoringRouteRef.current = false
        }
      }
    } else if (navType === 'PUSH' && prevPath !== location.pathname) {
      return restoreScrollWhenReady(0)
    }
  }, [routeKey, location.pathname, location.search, navType])

  const pingQ = useQuery({ queryKey: ['ping'], queryFn: api.ping, staleTime: 60_000 })
  const portalQ = useQuery({ queryKey: ['portal'], queryFn: api.portal, staleTime: 300_000 })
  const runtimeSettingsQ = useQuery({ queryKey: ['settings'], queryFn: api.settings, staleTime: 300_000 })
  const smartQ = useQuery({ queryKey: ['smart'], queryFn: api.smart, staleTime: 60_000 })

  // 首次空白部署自动弹出开机配置向导（老 .env 用户 needs_setup=false，绝不打扰）
  useEffect(() => {
    if (runtimeSettingsQ.data?.needs_setup && !wizardAutoDismissed) {
      setWizardOpen(true)
    }
  }, [runtimeSettingsQ.data?.needs_setup, wizardAutoDismissed])
  const jobsQ = useQuery({
    queryKey: ['jobs'],
    queryFn: api.jobs,
    refetchInterval: 8000,
    refetchIntervalInBackground: false,
  })
  const brushStQ = useQuery({
    queryKey: ['brush-status'],
    queryFn: api.brushStatus,
    refetchInterval: location.pathname.startsWith('/admin') ? 8000 : 30_000,
    refetchIntervalInBackground: false,
  })
  const subStQ = useQuery({
    queryKey: ['sub-status'],
    queryFn: api.subStatus,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  })

  // Global "/" shortcut to jump to Search (or focus search input if already on /search)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return
      const el = e.target as HTMLElement | null
      if (el && (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || el.isContentEditable)) return
      e.preventDefault()
      if (location.pathname === '/search') {
        const inp = document.querySelector<HTMLInputElement>('main input[type="search"], main input[type="text"], main input:not([type])')
        inp?.focus()
      } else {
        navigate('/search')
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigate, location.pathname])

  const fixIfaceMut = useMutation({
    mutationFn: api.fixQbIface,
    onSuccess: (res) => {
      if (res.ok) {
        toast.success(res.msg || '已修复 qB 网卡并重新汇报')
        qc.invalidateQueries({ queryKey: ['brush-status'] })
      } else {
        toast.error(res.error || '修复失败')
      }
    },
    onError: (err: Error) => toast.error(err.message || '修复失败'),
  })

  const smartHasAlert = (smartQ.data?.disks || []).some((d) => d.level === 'crit' || d.level === 'alert')
  const qbDown = brushStQ.data?.qb_ok === false
  const qbIfaceDead = Boolean(brushStQ.data?.qb_iface?.dead)
  const qbNetDisconnected = !qbDown && (brushStQ.data?.net?.qb_conn === 'disconnected' || qbIfaceDead)
  const qbHasAlert = qbDown || qbNetDisconnected
  const subHasUnread = (subStQ.data?.unread_hits || 0) > 0
  const jobs = jobsQ.data?.jobs || jobsQ.data?.items || []
  const dlSpeed = brushStQ.data?.qb?.dl_speed || 0
  const activeCount = jobs.filter((j) => !(typeof j.done === 'boolean' ? j.done : (j.progress || 0) >= 99.99)).length
  const scope = pingQ.data?.scope
  const { pinEnabled, adultAllowed, openUnlockModal, lockNow } = useTier()
  const brandTapRef = useRef<{ count: number; lastTs: number; reloadTimer: number | null }>({
    count: 0,
    lastTs: 0,
    reloadTimer: null,
  })
  const handleBrandClick = () => {
    const now = Date.now()
    const st = brandTapRef.current
    if (st.reloadTimer !== null) {
      window.clearTimeout(st.reloadTimer)
      st.reloadTimer = null
    }
    if (now - st.lastTs > 2000) {
      st.count = 0
    }
    st.count += 1
    st.lastTs = now
    if (st.count >= 5) {
      st.count = 0
      if (pinEnabled && adultAllowed) {
        void lockNow()
      } else {
        openUnlockModal()
      }
      return
    }
    st.reloadTimer = window.setTimeout(() => {
      st.reloadTimer = null
      if (st.count === 1) {
        window.location.reload()
      }
      st.count = 0
    }, 380)
  }
  const lanUrl = (pingQ.data?.lan_url || '').trim()
  useEffect(() => {
    if (lanUrl) setLanBaseOrigin(lanUrl)
  }, [lanUrl])
  const lanDisplay = lanUrl.replace(/^https?:\/\//i, '')
  const portalUrls = resolvePortalUrls(portalQ.data)
  const mediaLabel = mediaServerDisplayName(portalQ.data)
  const isEmby = isEmbyServer(portalQ.data)

  const copyLanUrl = async () => {
    if (!lanUrl) return
    const ok = await copyTextSafe(lanUrl)
    if (ok) {
      setLanCopied(true)
      toast.success(`已复制局域网地址：${lanUrl}`, {
        description: '同一 Wi-Fi / 局域网下的手机、平板或电视浏览器打开即可访问',
      })
      window.setTimeout(() => setLanCopied(false), 1800)
    } else {
      toast.error('复制失败，请手动复制：' + lanUrl)
    }
  }

  return (
    <div className="cinema-canvas min-h-screen text-slate-100 flex flex-col md:flex-row">
      {/* Desktop / Tablet Cinema Sidebar */}
      <aside className="hidden md:flex md:w-[196px] lg:w-[228px] md:shrink-0 md:flex-col border-r border-white/[0.06] bg-[#0B0E15]/90 backdrop-blur-xl sticky top-0 h-dvh overflow-y-auto no-scrollbar">
        {/* Brand (click to refresh page; 5 rapid taps open 6-digit PIN unlock) */}
        <button
          type="button"
          onClick={handleBrandClick}
          title="点击刷新当前页面"
          className="group flex w-full items-center gap-3 px-5 py-5 text-left transition-opacity hover:opacity-90 cursor-pointer"
        >
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 shadow-lg shadow-blue-600/30 transition-transform duration-300 group-hover:scale-105 group-active:rotate-180">
            <Sparkles className="h-4.5 w-4.5 text-white" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span className="text-[15px] font-semibold tracking-tight text-white">cinema-hub</span>
            </div>
            <p className="text-[11px] text-slate-500 truncate group-hover:text-slate-400">
              影视助手 · 点此刷新
            </p>
          </div>
        </button>

        {/* Main Navigation */}
        <nav className="flex-1 space-y-1 px-3 py-2">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                cn(
                  'group relative flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium transition-all duration-150',
                  isActive
                    ? 'bg-blue-500/15 text-white shadow-inner shadow-blue-500/10'
                    : 'text-slate-400 hover:bg-white/[0.05] hover:text-slate-100',
                )
              }
            >
              {({ isActive }) => (
                <>
                  {isActive && (
                    <span className="absolute left-0 top-1/2 h-5 w-1 -translate-y-1/2 rounded-r-full bg-blue-500" />
                  )}
                  <Icon className={cn('h-4.5 w-4.5', isActive ? 'text-blue-400' : 'text-slate-400 group-hover:text-slate-200')} />
                  <span>{label}</span>
                  {to === '/admin' && smartHasAlert && (
                    <span className="ml-auto h-2 w-2 rounded-full bg-red-500 shadow-[0_0_8px_#ef4444]" />
                  )}
                  {to === '/subscriptions' && subHasUnread && (
                    <span className="ml-auto h-2 w-2 rounded-full bg-red-500 shadow-[0_0_8px_#ef4444]" />
                  )}
                </>
              )}
            </NavLink>
          ))}
        </nav>

        {/* Bottom quick links */}
        <div className="border-t border-white/[0.06] p-3 space-y-1">
          <NavLink
            to="/stream"
            className={({ isActive }) =>
              cn(
                'flex items-center justify-between rounded-lg px-3 py-2 text-xs transition-colors',
                isActive
                  ? 'bg-blue-600/20 text-blue-300 font-medium border border-blue-500/30'
                  : 'text-slate-300 hover:bg-white/[0.06] hover:text-white',
              )
            }
          >
            <span className="flex items-center gap-2">
              <PlayCircle className="h-3.5 w-3.5 text-sky-400" />
              边下边播
            </span>
          </NavLink>
          {portalUrls.jellyfin && (
            <a
              href={portalUrls.jellyfin}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center justify-between rounded-lg px-3 py-2 text-xs text-slate-300 transition-colors hover:bg-white/[0.06] hover:text-white"
            >
              <span className="flex items-center gap-2">
                <Flame className={cn('h-3.5 w-3.5', isEmby ? 'text-emerald-400' : 'text-indigo-400')} />
                打开 {mediaLabel}
              </span>
              <ExternalLink className="h-3 w-3 opacity-60" />
            </a>
          )}
          {portalUrls.qb && (
            <a
              href={portalUrls.qb}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center justify-between rounded-lg px-3 py-2 text-xs text-slate-300 transition-colors hover:bg-white/[0.06] hover:text-white"
            >
              <span className="flex items-center gap-2">
                <Download className="h-3.5 w-3.5 text-emerald-400" />
                打开 qBittorrent
              </span>
              <ExternalLink className="h-3 w-3 opacity-60" />
            </a>
          )}
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Glass Top Bar */}
        <header
          className="sticky top-0 z-30 flex items-center justify-between gap-2 border-b border-white/[0.06] bg-[#090B10]/85 px-3 py-2.5 backdrop-blur-xl md:gap-3 md:px-6 md:py-3 lg:px-7"
          style={{ paddingTop: 'calc(10px + var(--safe-top))' }}
        >
          {/* Mobile Brand (click to refresh page; 5 rapid taps open 6-digit PIN unlock) */}
          <button
            type="button"
            onClick={handleBrandClick}
            title="点击刷新当前页面"
            className="group flex shrink-0 items-center gap-2 whitespace-nowrap md:hidden cursor-pointer min-h-[36px]"
          >
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-blue-500 to-indigo-600 transition-transform duration-300 group-active:rotate-180">
              <Sparkles className="h-3.5 w-3.5 text-white" />
            </div>
            <span className="text-sm font-semibold tracking-tight text-white">cinema-hub</span>
          </button>

          {/* Quick Search Trigger */}
          <button
            type="button"
            onClick={() => navigate('/search')}
            className="hidden md:flex min-w-0 flex-1 max-w-md items-center gap-2 rounded-xl border border-white/[0.08] bg-white/[0.04] px-3 py-2 text-xs text-slate-400 transition-all hover:border-white/[0.16] hover:bg-white/[0.06] hover:text-slate-200 cursor-pointer"
          >
            <Search className="h-3.5 w-3.5 shrink-0 text-slate-500" />
            <span className="truncate">搜索电影、剧集、番剧或磁力资源…</span>
            <kbd className="ml-auto shrink-0 rounded border border-white/[0.1] bg-black/30 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
              /
            </kbd>
          </button>

          {/* Right controls: Mobile quick links + L2 Quick Lock + Scope + Global Download Drawer Pill */}
          <div className="ml-auto flex shrink-0 items-center gap-1.5 sm:gap-2">
            {pinEnabled && adultAllowed && (
              <button
                type="button"
                onClick={async () => {
                  await lockNow()
                  if (location.pathname === '/library' && location.search.includes('sec=adult')) {
                    navigate('/library', { replace: true })
                  }
                }}
                title="当前处于 L2 完整模式，点击立即切回 L1 纯净模式"
                className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-lg border border-amber-500/35 bg-amber-500/10 px-2 py-1.5 text-[11px] font-medium text-amber-200 transition-colors hover:bg-amber-500/20 cursor-pointer min-h-[34px]"
              >
                <Lock className="h-3.5 w-3.5 shrink-0 text-amber-300" />
                <span className="hidden sm:inline">落锁</span>
              </button>
            )}
            <NavLink
              to="/stream"
              className={({ isActive }) =>
                cn(
                  'inline-flex shrink-0 md:hidden items-center gap-1 whitespace-nowrap rounded-lg border px-2 py-1.5 text-[11px] min-h-[34px]',
                  isActive
                    ? 'border-blue-500/40 bg-blue-500/20 text-blue-200'
                    : 'border-white/[0.09] bg-white/[0.04] text-sky-300',
                )
              }
            >
              <PlayCircle className="h-3.5 w-3.5 shrink-0" />
              <span className="hidden min-[360px]:inline">边下边播</span>
            </NavLink>
            {portalUrls.jellyfin && (
              <a
                href={portalUrls.jellyfin}
                target="_blank"
                rel="noopener noreferrer"
                className={cn(
                  'hidden min-[430px]:inline-flex md:hidden shrink-0 items-center gap-1 whitespace-nowrap rounded-lg border border-white/[0.09] bg-white/[0.04] px-2 py-1.5 text-[11px] min-h-[34px]',
                  isEmby ? 'text-emerald-300' : 'text-indigo-300',
                )}
              >
                {mediaLabel}
              </a>
            )}
            {scope === 'lan' && lanUrl && (
              <button
                type="button"
                onClick={copyLanUrl}
                title="同一 Wi-Fi / 局域网下的手机、平板或电视打开此地址即可访问（点击复制）"
                className="hidden xl:inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-emerald-400/20 bg-emerald-500/[0.08] px-2.5 py-1 text-[11px] font-medium text-emerald-200/95 transition-colors hover:border-emerald-400/40 hover:bg-emerald-500/15 cursor-pointer"
              >
                <Wifi className="h-3 w-3 shrink-0 text-emerald-400" />
                <span className="font-mono tnum tracking-tight">{lanDisplay}</span>
                {lanCopied ? (
                  <Check className="h-3 w-3 shrink-0 text-emerald-300" />
                ) : (
                  <Copy className="h-3 w-3 shrink-0 text-emerald-300/75" />
                )}
              </button>
            )}
            {scope && (
              <Badge
                variant={scope === 'wan' ? 'warn' : 'muted'}
                className="hidden lg:inline-flex shrink-0 whitespace-nowrap"
                title={scope === 'lan' ? '当前为局域网直连，同一 Wi-Fi 下的设备可通过左侧地址访问' : undefined}
              >
                {scope === 'wan' ? '外网访问' : '局域网直连'}
              </Badge>
            )}

            <button
              type="button"
              onClick={toggleDownloads}
              className={cn(
                'tnum flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-all cursor-pointer min-h-[34px] sm:gap-2 sm:px-3',
                activeCount > 0 || dlSpeed > 0
                  ? 'border-blue-400/35 bg-blue-500/15 text-blue-200 hover:bg-blue-500/25'
                  : 'border-white/[0.09] bg-white/[0.04] text-slate-300 hover:bg-white/[0.08] hover:text-white',
              )}
            >
              <Download className={cn('h-3.5 w-3.5 shrink-0', dlSpeed > 0 && 'text-blue-400 animate-pulse')} />
              <span>{dlSpeed > 0 ? fmtSpeed(dlSpeed) : '下载'}</span>
              {jobs.length > 0 && (
                <span className="rounded-md bg-white/[0.1] px-1.5 py-0.5 text-[10px] text-slate-200 whitespace-nowrap">
                  {activeCount > 0 ? (
                    <>
                      {activeCount}
                      <span className="hidden sm:inline"> 进行中</span>
                    </>
                  ) : (
                    jobs.length
                  )}
                </span>
              )}
            </button>
          </div>
        </header>

        {/* Global qBittorrent Health Alert Banner (visible on ALL pages when qB is down or disconnected) */}
        {qbHasAlert && (
          <div className="border-b border-red-500/35 bg-red-500/15 px-4 py-2.5 text-xs text-red-100 md:px-7">
            <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0 text-red-400" />
                {qbDown ? (
                  <span className="leading-snug">
                    <strong className="font-semibold text-red-200">qBittorrent 无法连接</strong>
                    <span className="ml-1.5 text-red-200/85">
                      请确认本机 qB 已启动，或电脑局域网 IP 变化后在系统设置更新 qB 地址（推荐填{' '}
                      <code className="rounded bg-black/30 px-1 py-0.5 font-mono text-[11px] text-red-100">
                        http://host.docker.internal:39990
                      </code>
                      ，换 IP 永不断连）
                    </span>
                  </span>
                ) : (
                  <span className="leading-snug">
                    <strong className="font-semibold text-red-200">qBittorrent 网络已断开（当前 0 上传）</strong>
                    <span className="ml-1.5 text-red-200/85">
                      {qbIfaceDead
                        ? `绑定网卡 ${brushStQ.data?.qb_iface?.bound || ''} 已失效，请一键切换到活跃物理网卡`
                        : 'qB 未连上 Tracker 或网络接口异常，所有做种任务暂无法上传'}
                    </span>
                  </span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {qbDown ? (
                  <button
                    type="button"
                    onClick={() => navigate('/admin?tab=settings')}
                    className="rounded-lg border border-red-400/40 bg-red-500/25 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-red-500/40 cursor-pointer"
                  >
                    前往系统设置
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      disabled={fixIfaceMut.isPending}
                      onClick={() => fixIfaceMut.mutate()}
                      className="inline-flex items-center gap-1 rounded-lg border border-red-400/45 bg-red-500/30 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-red-500/45 disabled:opacity-50 cursor-pointer"
                    >
                      <Wrench className="h-3 w-3" />
                      {fixIfaceMut.isPending ? '修复中…' : '一键修复网卡'}
                    </button>
                    <button
                      type="button"
                      onClick={() => navigate('/admin?tab=brush')}
                      className="rounded-lg border border-white/15 bg-white/10 px-2.5 py-1 text-[11px] font-medium text-red-100 hover:bg-white/20 cursor-pointer"
                    >
                      查看刷流中心
                    </button>
                  </>
                )}
              </div>
            </div>
          </div>
        )}

        {/* Page Outlet (wrapped in ErrorBoundary + Suspense so sidebar/topbar never blank out) */}
        <main className="flex-1 px-3.5 py-4 pb-24 md:px-6 md:py-6 md:pb-10 lg:px-7 max-w-[1440px] w-full mx-auto">
          <ErrorBoundary resetKey={routeKey} compact>
            <Suspense
              fallback={
                <div className="flex items-center justify-center gap-2 py-20 text-xs text-slate-400">
                  <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
                  正在加载页面…
                </div>
              }
            >
              <Outlet />
            </Suspense>
          </ErrorBoundary>
        </main>
      </div>

      {/* Mobile Bottom 5-Tab Bar (App-like PWA navigation) */}
      <nav
        className="fixed inset-x-0 bottom-0 z-40 flex items-center justify-around border-t border-white/[0.08] bg-[#0B0E16]/94 px-1.5 pt-1.5 backdrop-blur-2xl md:hidden"
        style={{ paddingBottom: 'calc(6px + var(--safe-bottom))' }}
      >
        {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              cn(
                'relative flex flex-1 min-w-0 min-h-[48px] flex-col items-center justify-center gap-0.5 rounded-xl px-1 py-1 text-[11px] font-medium transition-colors',
                isActive ? 'text-blue-400' : 'text-slate-500',
              )
            }
          >
            <Icon className="h-5 w-5" />
            <span className="truncate">{label}</span>
            {to === '/admin' && smartHasAlert && (
              <span className="absolute right-1/4 top-1.5 h-2 w-2 rounded-full bg-red-500" />
            )}
            {to === '/subscriptions' && subHasUnread && (
              <span className="absolute right-1/4 top-1.5 h-2 w-2 rounded-full bg-red-500" />
            )}
          </NavLink>
        ))}
      </nav>

      {/* Global Download Queue Drawer */}
      <DownloadDrawer />
      {/* Global M-Team Low Share Ratio Protection Modal */}
      <RatioGuardModal />
      {/* First-run Setup Wizard Modal */}
      <SetupWizardModal
        open={wizardOpen}
        onOpenChange={(v) => {
          setWizardOpen(v)
          if (!v) setWizardAutoDismissed(true)
        }}
        initialData={runtimeSettingsQ.data}
      />
    </div>
  )
}
