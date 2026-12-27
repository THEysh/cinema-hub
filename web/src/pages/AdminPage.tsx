import { Suspense, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Flame, HardDrive, Layers, Loader2, ShieldCheck, Sliders } from 'lucide-react'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { ErrorBoundary, lazyWithRetry } from '@/components/shared/ErrorBoundary'

const DisksSection = lazyWithRetry(() => import('@/components/admin/DisksSection').then((m) => ({ default: m.DisksSection })))
const ResourcesSection = lazyWithRetry(() =>
  import('@/components/admin/ResourcesSection').then((m) => ({ default: m.ResourcesSection })),
)
const BrushSection = lazyWithRetry(() => import('@/components/admin/BrushSection').then((m) => ({ default: m.BrushSection })))
const MteamCardsSection = lazyWithRetry(() =>
  import('@/components/admin/MteamCardsSection').then((m) => ({ default: m.MteamCardsSection })),
)
const SettingsSection = lazyWithRetry(() =>
  import('@/components/admin/SettingsSection').then((m) => ({ default: m.SettingsSection })),
)

type AdminTab = 'disks' | 'resources' | 'brush' | 'cards' | 'settings'
const VALID_TABS: readonly AdminTab[] = ['disks', 'resources', 'brush', 'cards', 'settings']

function SectionFallback() {
  return (
    <div className="flex items-center justify-center gap-2 rounded-2xl border border-white/[0.06] bg-[#111520]/60 py-16 text-xs text-slate-400">
      <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
      正在加载模块…
    </div>
  )
}

export function AdminPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const urlTab = searchParams.get('tab') as AdminTab | null
  const [tab, setTab] = useState<AdminTab>(() => (urlTab && VALID_TABS.includes(urlTab) ? urlTab : 'disks'))

  useEffect(() => {
    if (urlTab && VALID_TABS.includes(urlTab) && urlTab !== tab) {
      setTab(urlTab)
    }
  }, [urlTab, tab])

  const switchTab = (next: AdminTab) => {
    setTab(next)
    const sp = new URLSearchParams(searchParams)
    sp.set('tab', next)
    setSearchParams(sp, { replace: true })
  }

  const smartQ = useQuery({ queryKey: ['smart'], queryFn: api.smart, staleTime: 60_000 })
  const verQ = useQuery({ queryKey: ['system-version'], queryFn: () => api.systemVersion(true), staleTime: 30 * 60_000 })
  const resQ = useQuery({
    queryKey: ['resources', 'issues', 'all', ''],
    queryFn: () => api.resources({ status: 'issues', limit: 1 }),
    staleTime: 30_000,
  })

  const smartBad = (smartQ.data?.disks || []).some((d) => d.level === 'crit' || d.level === 'alert')
  const issueCnt = resQ.data?.counts?.issues || 0
  const hasUpdate = Boolean(verQ.data?.has_update)

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">管理中心</h1>
          <p className="mt-1 text-xs text-slate-500">
            存储与硬盘健康 · 资源与做种巡检 · PT 自动刷流
          </p>
        </div>

        {/* Clean single-row scrollable segmented tabs on mobile/tablet */}
        <div className="flex max-w-full overflow-x-auto no-scrollbar rounded-xl border border-white/[0.08] bg-[#111520] p-1">
          <button
            type="button"
            onClick={() => switchTab('disks')}
            className={cn(
              'relative inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-lg px-3.5 py-2 sm:py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'disks' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <HardDrive className="h-3.5 w-3.5" />
            存储与硬盘
            {smartBad && <span className="h-1.5 w-1.5 rounded-full bg-red-400" />}
          </button>
          <button
            type="button"
            onClick={() => switchTab('resources')}
            className={cn(
              'relative inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-lg px-3.5 py-2 sm:py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'resources' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            资源与巡检
            {issueCnt > 0 && (
              <span className="tnum rounded bg-red-500/80 px-1.5 py-0.2 text-[10px] text-white">
                {issueCnt}
              </span>
            )}
          </button>
          <button
            type="button"
            onClick={() => switchTab('brush')}
            className={cn(
              'inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-lg px-3.5 py-2 sm:py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'brush' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Flame className="h-3.5 w-3.5" />
            刷流中心
          </button>
          <button
            type="button"
            onClick={() => switchTab('cards')}
            className={cn(
              'inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-lg px-3.5 py-2 sm:py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'cards' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Layers className="h-3.5 w-3.5" />
            馒头卡市
          </button>
          <button
            type="button"
            onClick={() => switchTab('settings')}
            className={cn(
              'relative inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-lg px-3.5 py-2 sm:py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'settings' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Sliders className="h-3.5 w-3.5" />
            系统设置
            {hasUpdate && <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />}
          </button>
        </div>
      </div>

      <ErrorBoundary resetKey={tab} compact>
        <Suspense fallback={<SectionFallback />}>
          {tab === 'disks' && <DisksSection />}
          {tab === 'resources' && <ResourcesSection />}
          {tab === 'brush' && <BrushSection />}
          {tab === 'cards' && <MteamCardsSection />}
          {tab === 'settings' && <SettingsSection />}
        </Suspense>
      </ErrorBoundary>
    </div>
  )
}
