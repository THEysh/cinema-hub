import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BellRing,
  Compass,
  Download,
  ExternalLink,
  Film,
  Flame,
  HardDrive,
  PlayCircle,
  Search,
  Sparkles,
} from 'lucide-react'
import { api, apiUrl, resolvePortalUrls } from '@/lib/api'
import { loadRouteScroll, restoreScrollWhenReady, saveRouteScroll } from '@/lib/scrollMemory'
import { cn, fmtSpeed } from '@/lib/utils'
import { useAppStore } from '@/store/app'
import { DownloadDrawer } from '@/components/downloads/DownloadDrawer'
import { SetupWizardModal } from '@/components/settings/SetupWizardModal'
import { Badge } from '@/components/ui/badge'

const NAV_ITEMS = [
  { to: '/discover', label: '发现', icon: Compass, desc: '影院热榜与探索' },
  { to: '/search', label: '搜片', icon: Search, desc: '全站资源聚合' },
  { to: '/subscriptions', label: '订阅', icon: BellRing, desc: '自动追更与新片追踪' },
  { to: '/library', label: '片库', icon: Film, desc: '已入库媒体墙' },
  { to: '/admin', label: '管理', icon: HardDrive, desc: '磁盘 · 运维 · 刷流' },
] as const

export function AppShell() {
  const navigate = useNavigate()
  const location = useLocation()
  const navType = useNavigationType()
  const toggleDownloads = useAppStore((s) => s.toggleDownloads)
  const [wizardOpen, setWizardOpen] = useState(false)
  const [wizardAutoDismissed, setWizardAutoDismissed] = useState(false)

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
    refetchInterval: 8000,
    refetchIntervalInBackground: false,
  })
  const subStQ = useQuery({
    queryKey: ['sub-status'],
    queryFn: api.subStatus,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  })

  // Global "/" shortcut to jump to Search
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes((e.target as HTMLElement)?.tagName)) {
        e.preventDefault()
        navigate('/search')
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigate])

  const smartHasAlert = (smartQ.data?.disks || []).some((d) => d.level === 'crit' || d.level === 'alert')
  const subHasUnread = (subStQ.data?.unread_hits || 0) > 0
  const jobs = jobsQ.data?.jobs || jobsQ.data?.items || []
  const dlSpeed = brushStQ.data?.qb?.dl_speed || 0
  const activeCount = jobs.filter((j) => !(typeof j.done === 'boolean' ? j.done : (j.progress || 0) >= 99.99)).length
  const scope = pingQ.data?.scope
  const portalUrls = resolvePortalUrls(portalQ.data)

  return (
    <div className="cinema-canvas min-h-screen text-slate-100 flex flex-col md:flex-row">
      {/* Desktop Cinema Sidebar */}
      <aside className="hidden md:flex md:w-[228px] md:shrink-0 md:flex-col border-r border-white/[0.06] bg-[#0B0E15]/90 backdrop-blur-xl sticky top-0 h-screen">
        {/* Brand (click to refresh page) */}
        <button
          type="button"
          onClick={() => window.location.reload()}
          title="点击刷新当前页面"
          className="group flex w-full items-center gap-3 px-5 py-5 text-left transition-opacity hover:opacity-90 cursor-pointer"
        >
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 shadow-lg shadow-blue-600/30 transition-transform duration-300 group-hover:scale-105 group-active:rotate-180">
            <Sparkles className="h-4.5 w-4.5 text-white" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span className="text-[15px] font-semibold tracking-tight text-white">找片助手</span>
              <span className="rounded bg-blue-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-blue-300">
                v2
              </span>
            </div>
            <p className="text-[11px] text-slate-500 truncate group-hover:text-slate-400">
              Cinema Media Hub · 点此刷新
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
          <a
            href={apiUrl('/stream/')}
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center justify-between rounded-lg px-3 py-2 text-xs text-slate-300 transition-colors hover:bg-white/[0.06] hover:text-white"
          >
            <span className="flex items-center gap-2">
              <PlayCircle className="h-3.5 w-3.5 text-sky-400" />
              边下边播
            </span>
            <ExternalLink className="h-3 w-3 opacity-60" />
          </a>
          {portalUrls.jellyfin && (
            <a
              href={portalUrls.jellyfin}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center justify-between rounded-lg px-3 py-2 text-xs text-slate-300 transition-colors hover:bg-white/[0.06] hover:text-white"
            >
              <span className="flex items-center gap-2">
                <Flame className="h-3.5 w-3.5 text-indigo-400" />
                打开 Jellyfin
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
          className="sticky top-0 z-30 flex items-center justify-between gap-3 border-b border-white/[0.06] bg-[#090B10]/80 px-4 py-3 backdrop-blur-xl md:px-7"
          style={{ paddingTop: 'calc(12px + var(--safe-top))' }}
        >
          {/* Mobile Brand (click to refresh page) */}
          <button
            type="button"
            onClick={() => window.location.reload()}
            title="点击刷新当前页面"
            className="group flex items-center gap-2 md:hidden cursor-pointer"
          >
            <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-blue-500 to-indigo-600 transition-transform duration-300 group-active:rotate-180">
              <Sparkles className="h-3.5 w-3.5 text-white" />
            </div>
            <span className="text-sm font-semibold text-white">找片助手</span>
          </button>

          {/* Quick Search Trigger */}
          <button
            type="button"
            onClick={() => navigate('/search')}
            className="hidden md:flex w-full max-w-md items-center gap-2.5 rounded-xl border border-white/[0.08] bg-white/[0.04] px-3.5 py-2 text-xs text-slate-400 transition-all hover:border-white/[0.16] hover:bg-white/[0.06] hover:text-slate-200 cursor-pointer"
          >
            <Search className="h-3.5 w-3.5 text-slate-500" />
            <span>搜索电影、剧集、番剧或磁力资源…</span>
            <kbd className="ml-auto rounded border border-white/[0.1] bg-black/30 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
              /
            </kbd>
          </button>

          {/* Right controls: Mobile quick links + Scope + Global Download Drawer Pill */}
          <div className="ml-auto flex items-center gap-2">
            <a
              href={apiUrl('/stream/')}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex md:hidden items-center gap-1 rounded-lg border border-white/[0.09] bg-white/[0.04] px-2 py-1.5 text-[11px] text-sky-300"
            >
              边下边播
            </a>
            {portalUrls.jellyfin && (
              <a
                href={portalUrls.jellyfin}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex md:hidden items-center gap-1 rounded-lg border border-white/[0.09] bg-white/[0.04] px-2 py-1.5 text-[11px] text-indigo-300"
              >
                Jellyfin
              </a>
            )}
            {scope && (
              <Badge variant={scope === 'wan' ? 'warn' : 'muted'} className="hidden sm:inline-flex">
                {scope === 'wan' ? '外网访问' : '局域网直连'}
              </Badge>
            )}

            <button
              type="button"
              onClick={toggleDownloads}
              className={cn(
                'tnum flex items-center gap-2 rounded-xl border px-3 py-1.5 text-xs font-medium transition-all cursor-pointer',
                activeCount > 0 || dlSpeed > 0
                  ? 'border-blue-400/35 bg-blue-500/15 text-blue-200 hover:bg-blue-500/25'
                  : 'border-white/[0.09] bg-white/[0.04] text-slate-300 hover:bg-white/[0.08] hover:text-white',
              )}
            >
              <Download className={cn('h-3.5 w-3.5', dlSpeed > 0 && 'text-blue-400 animate-pulse')} />
              <span>{dlSpeed > 0 ? fmtSpeed(dlSpeed) : '下载队列'}</span>
              {jobs.length > 0 && (
                <span className="rounded-md bg-white/[0.1] px-1.5 py-0.5 text-[10px] text-slate-200">
                  {activeCount > 0 ? `${activeCount} 进行中` : jobs.length}
                </span>
              )}
            </button>
          </div>
        </header>

        {/* Page Outlet */}
        <main className="flex-1 px-4 py-5 pb-24 md:px-7 md:py-6 md:pb-10 max-w-[1440px] w-full mx-auto">
          <Outlet />
        </main>
      </div>

      {/* Mobile Bottom 4-Tab Bar (App-like PWA navigation) */}
      <nav
        className="fixed inset-x-0 bottom-0 z-40 flex items-center justify-around border-t border-white/[0.08] bg-[#0B0E16]/92 px-2 pt-2 backdrop-blur-2xl md:hidden"
        style={{ paddingBottom: 'calc(8px + var(--safe-bottom))' }}
      >
        {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              cn(
                'relative flex min-w-[64px] flex-col items-center gap-1 rounded-xl px-3 py-1 text-[11px] font-medium transition-colors',
                isActive ? 'text-blue-400' : 'text-slate-500',
              )
            }
          >
            <Icon className="h-5 w-5" />
            <span>{label}</span>
            {to === '/admin' && smartHasAlert && (
              <span className="absolute right-3 top-1 h-2 w-2 rounded-full bg-red-500" />
            )}
            {to === '/subscriptions' && subHasUnread && (
              <span className="absolute right-3 top-1 h-2 w-2 rounded-full bg-red-500" />
            )}
          </NavLink>
        ))}
      </nav>

      {/* Global Download Queue Drawer */}
      <DownloadDrawer />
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
