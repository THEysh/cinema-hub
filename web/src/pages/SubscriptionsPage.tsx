import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  AlertTriangle,
  BellRing,
  CheckCircle2,
  Compass,
  Edit3,
  Film,
  HardDrive,
  Loader2,
  MoreHorizontal,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Tv,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  posterUrl,
  type SubDryrunResp,
  type SubscriptionItem,
} from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'
import { SubFormDrawer } from '@/components/subscriptions/SubFormDrawer'
import { SubDetailModal } from '@/components/subscriptions/SubDetailModal'
import { DryrunModal } from '@/components/subscriptions/DryrunModal'

type StatusFilter = 'all' | 'active' | 'paused' | 'done' | 'error'
type SortKey = 'created' | 'hit' | 'next'

const TIER_META = {
  hot: { label: '热档', cls: 'border-orange-500/40 bg-orange-500/15 text-orange-300', dot: 'bg-orange-400' },
  warm: { label: '温档', cls: 'border-amber-500/35 bg-amber-500/15 text-amber-300', dot: 'bg-amber-400' },
  cold: { label: '冷档', cls: 'border-slate-500/30 bg-slate-500/15 text-slate-400', dot: 'bg-slate-400' },
} as const

function fmtShortTime(iso?: string) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return '—'
    const now = Date.now()
    const diff = d.getTime() - now
    if (Math.abs(diff) < 60_000) return diff >= 0 ? '即将' : '刚刚'
    if (diff < 0 && -diff < 3600_000) return `${Math.floor(-diff / 60_000)} 分钟前`
    if (diff < 0 && -diff < 86400_000) return `${Math.floor(-diff / 3600_000)} 小时前`
    return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  } catch {
    return '—'
  }
}

function fmtCountdown(sec: number) {
  const s = Math.max(0, Math.round(sec))
  if (s < 60) return `${s} 秒`
  const m = Math.floor(s / 60)
  const r = s % 60
  return r && m < 10 ? `${m} 分 ${r} 秒` : `${m} 分钟`
}

export function SubscriptionsPage() {
  const navigate = useNavigate()
  const qc = useQueryClient()

  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [sortBy, setSortBy] = useState<SortKey>('created')
  const [menuOpenId, setMenuOpenId] = useState<string | null>(null)

  const [drawerOpen, setDrawerOpen] = useState(false)
  const [editing, setEditing] = useState<SubscriptionItem | null>(null)
  const [detailSubId, setDetailSubId] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<SubscriptionItem | null>(null)

  const [dryOpen, setDryOpen] = useState(false)
  const [dryTitle, setDryTitle] = useState('')
  const [dryResult, setDryResult] = useState<SubDryrunResp | null>(null)

  const subsQ = useQuery({
    queryKey: ['subs'],
    queryFn: api.subs,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  })

  const sourcesQ = useQuery({
    queryKey: ['sources'],
    queryFn: api.sources,
    staleTime: 60_000,
  })

  const sourceNameMap = useMemo(() => {
    const m: Record<string, string> = { mteam: '馒头', mteam_adult: '馒头·成人' }
    for (const s of sourcesQ.data?.items || []) m[s.id] = s.name
    return m
  }, [sourcesQ.data])

  // Clear unread badge on visit
  useEffect(() => {
    if ((subsQ.data?.summary?.unread_hits || 0) > 0) {
      api.subMarkAllRead().then(() => {
        qc.invalidateQueries({ queryKey: ['sub-status'] })
      }).catch(() => {})
    }
  }, [subsQ.data?.summary?.unread_hits, qc])

  // Close card dropdown on outside click
  useEffect(() => {
    if (!menuOpenId) return
    const onClick = () => setMenuOpenId(null)
    window.addEventListener('click', onClick)
    return () => window.removeEventListener('click', onClick)
  }, [menuOpenId])

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ['subs'] })
    qc.invalidateQueries({ queryKey: ['sub-status'] })
  }

  const toggleMut = useMutation({
    mutationFn: (sub: SubscriptionItem) => api.subUpdate(sub.id, { enabled: !sub.enabled }),
    onSuccess: (res, sub) => {
      if (!res.ok) return toast.error(res.error || '操作失败')
      toast.success(sub.enabled ? `已暂停「${sub.target.title}」` : `已恢复「${sub.target.title}」`)
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const checkMut = useMutation({
    mutationFn: (sub: SubscriptionItem) => api.subCheck(sub.id),
    onSuccess: (res, sub) => {
      if (!res.ok) return toast.error(res.error || '检查失败')
      const n = res.grabbed?.length || 0
      if (n > 0) {
        toast.success(`「${sub.target.title}」命中并加种 ${n} 条`)
      } else if (res.errors?.length) {
        toast.warning(`「${sub.target.title}」检查完成：${res.errors[0]}`)
      } else {
        toast.info(`「${sub.target.title}」扫描 ${res.scanned ?? 0} 条，暂未发现新达标资源`)
      }
      refreshAll()
      qc.invalidateQueries({ queryKey: ['sub-logs', sub.id] })
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const dryMut = useMutation({
    mutationFn: (sub: SubscriptionItem) => api.subDryrun(sub.id),
    onSuccess: (data) => setDryResult(data),
    onError: (e: Error) => setDryResult({ ok: false, error: e.message }),
  })

  const delMut = useMutation({
    mutationFn: (id: string) => api.subDelete(id),
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '删除失败')
      toast.success('已删除订阅（已下载的种子不受影响）')
      setDeleteTarget(null)
      if (detailSubId === res.id) setDetailSubId(null)
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const items = subsQ.data?.items || []
  const detailSub = useMemo(
    () => (detailSubId ? items.find((s) => s.id === detailSubId) ?? null : null),
    [items, detailSubId],
  )
  const summary = subsQ.data?.summary
  const maxSubs = subsQ.data?.max_subs || 100
  const nearLimit = items.length >= Math.floor(maxSubs * 0.85)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = items.filter((s) => {
      if (statusFilter === 'active' && (!s.enabled || s.state.done)) return false
      if (statusFilter === 'paused' && (s.enabled || s.state.done)) return false
      if (statusFilter === 'done' && !s.state.done) return false
      if (statusFilter === 'error' && !s.state.last_error) return false
      if (q) {
        const hay = `${s.target.title} ${s.target.original_title || ''} ${(s.target.aliases || []).join(' ')}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    list.sort((a, b) => {
      if (sortBy === 'hit') return (b.state.last_hit_at || '').localeCompare(a.state.last_hit_at || '')
      if (sortBy === 'next') return (a.state.next_check_at || '9').localeCompare(b.state.next_check_at || '9')
      return (b.created_at || '').localeCompare(a.created_at || '')
    })
    return list
  }, [items, query, statusFilter, sortBy])

  const openDryrun = (sub: SubscriptionItem) => {
    setDryTitle(sub.target.title)
    setDryResult(null)
    setDryOpen(true)
    dryMut.mutate(sub)
  }

  return (
    <div className="mx-auto max-w-6xl space-y-5">
      {/* Header Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-start gap-3 min-w-0">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-blue-500/15 border border-blue-500/30 text-blue-300">
            <BellRing className="h-5 w-5" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2.5">
              <h1 className="text-xl font-bold tracking-tight text-white">订阅</h1>
              <span
                className={`tnum rounded-full border px-2.5 py-0.5 text-xs font-medium ${
                  nearLimit
                    ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                    : 'border-white/10 bg-white/[0.04] text-slate-300'
                }`}
              >
                {items.length}/{maxSubs}
              </span>
            </div>
            <p className="text-xs text-slate-400">自动追踪新片与追更剧集，命中后第一时间加入 qBittorrent</p>
          </div>
        </div>

        <div className="flex w-full sm:w-auto flex-wrap items-center gap-2">
          <div className="relative w-full sm:w-56">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="筛选订阅片名…"
              className="h-9 pl-8 text-xs"
            />
          </div>

          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}
            className="h-9 rounded-xl border border-white/[0.1] bg-[#0B0F19] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
          >
            <option value="all">全部状态</option>
            <option value="active">运行中</option>
            <option value="paused">已暂停</option>
            <option value="done">已完成</option>
            <option value="error">出错</option>
          </select>

          <select
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as SortKey)}
            className="h-9 rounded-xl border border-white/[0.1] bg-[#0B0F19] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
          >
            <option value="created">按添加时间</option>
            <option value="hit">按最近命中</option>
            <option value="next">按下次检查</option>
          </select>

          <Button
            size="sm"
            onClick={() => {
              setEditing(null)
              setDrawerOpen(true)
            }}
            disabled={items.length >= maxSubs}
          >
            <Plus className="h-4 w-4" />
            新建订阅
          </Button>
        </div>
      </div>

      {/* Overview Status Bar */}
      {summary && (
        <div
          className={`rounded-2xl border px-4 py-3 text-xs transition-colors ${
            summary.throttle.active
              ? 'border-orange-500/45 bg-orange-500/12 text-orange-100'
              : 'border-white/[0.07] bg-white/[0.025] text-slate-300'
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
              <span className="inline-flex items-center gap-1.5 font-medium text-white">
                <span
                  className={`h-2 w-2 rounded-full ${
                    summary.throttle.active
                      ? 'bg-orange-400 animate-pulse'
                      : summary.running
                        ? 'bg-emerald-400'
                        : 'bg-slate-500'
                  }`}
                />
                {summary.throttle.active
                  ? `馒头限流中，约 ${fmtCountdown(summary.throttle.left_sec)}后自动恢复`
                  : summary.running
                    ? '调度运行中'
                    : '调度未运行'}
              </span>

              <span className="tnum text-slate-400">
                近 10 分钟馒头请求 <strong className="text-slate-100">{summary.mteam_req_10m}</strong>
              </span>

              <span className="tnum text-slate-400">
                令牌桶{' '}
                <strong className="text-slate-100">
                  {summary.token_bucket.total_used}/{summary.token_bucket.total_limit}
                </strong>
                /min
              </span>

              {summary.next_check_at && (
                <span className="tnum text-slate-400">
                  下次检查 <strong className="text-slate-100">{fmtShortTime(summary.next_check_at)}</strong>
                </span>
              )}
            </div>

            <div className="tnum flex items-center gap-3 text-slate-400">
              <span className="text-orange-300">热 {summary.tiers.hot}</span>
              <span>·</span>
              <span className="text-amber-300">温 {summary.tiers.warm}</span>
              <span>·</span>
              <span className="text-slate-400">冷 {summary.tiers.cold}</span>
            </div>
          </div>
        </div>
      )}

      {/* List / Empty State */}
      {subsQ.isLoading ? (
        <div className="py-16 text-center text-sm text-slate-400">正在加载订阅列表…</div>
      ) : subsQ.isError ? (
        <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-rose-500/20 bg-rose-500/[0.04] py-14 text-center text-sm text-slate-300">
          <span>订阅列表加载失败，请稍后重试</span>
          <Button size="sm" variant="secondary" onClick={() => subsQ.refetch()}>
            重试
          </Button>
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-white/10 bg-white/[0.02] px-6 py-16 text-center space-y-4">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-blue-500/15 text-blue-300">
            <BellRing className="h-6 w-6" />
          </div>
          <div className="space-y-1">
            <h2 className="text-base font-semibold text-white">还没有任何订阅</h2>
            <p className="text-xs text-slate-400">
              去发现页挑一部心仪的影片点「+ 订阅」，或直接点右上角新建订阅
            </p>
          </div>
          <div className="flex justify-center gap-2.5">
            <Button size="sm" variant="secondary" onClick={() => navigate('/discover')}>
              <Compass className="h-4 w-4" />
              去发现页找片
            </Button>
            <Button
              size="sm"
              onClick={() => {
                setEditing(null)
                setDrawerOpen(true)
              }}
            >
              <Plus className="h-4 w-4" />
              新建订阅
            </Button>
          </div>
        </div>
      ) : filtered.length === 0 ? (
        <div className="rounded-2xl border border-white/[0.06] bg-white/[0.02] py-12 text-center text-sm text-slate-400">
          没有符合当前筛选条件的订阅
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3">
          {filtered.map((sub) => {
            const { target, rule, dest, state } = sub
            const tier = TIER_META[state.tier] || TIER_META.warm
            const posterSrc = target.poster ? posterUrl(target.poster, 'w342') : ''
            const localSet = new Set(sub.local_episodes || [])
            const dlOnlyCount = Object.keys(state.episodes || {}).filter((k) => !localSet.has(Number(k))).length
            const gotCount = localSet.size
            const totalEps = target.total_episodes || 0
            const pct = totalEps > 0 ? Math.min(100, Math.round((gotCount / totalEps) * 100)) : 0
            const menuOpen = menuOpenId === sub.id

            return (
              <div
                key={sub.id}
                onClick={() => setDetailSubId(sub.id)}
                className={`group relative rounded-2xl border p-3.5 sm:p-4 transition-all cursor-pointer ${
                  state.disk_paused || state.last_error
                    ? 'border-rose-500/35 bg-rose-500/[0.04] hover:border-rose-500/50'
                    : !sub.enabled
                      ? 'border-white/[0.06] bg-white/[0.015] opacity-75 hover:opacity-95'
                      : 'border-white/[0.07] bg-white/[0.025] hover:border-blue-500/35 hover:bg-white/[0.04]'
                }`}
              >
                <div className="flex items-start gap-3.5">
                  {/* Poster */}
                  <div className="h-24 w-16 sm:h-28 sm:w-20 shrink-0 overflow-hidden rounded-xl border border-white/10 bg-[#151B2A]">
                    {posterSrc ? (
                      <img src={posterSrc} alt={target.title} loading="lazy" decoding="async" className="h-full w-full object-cover" />
                    ) : (
                      <div className="flex h-full w-full items-center justify-center text-slate-600">
                        {target.type === 'tv' ? <Tv className="h-6 w-6" /> : <Film className="h-6 w-6" />}
                      </div>
                    )}
                  </div>

                  {/* Content */}
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-2 pr-8">
                      <h3 className="text-sm sm:text-base font-semibold text-white truncate">
                        {target.title}
                      </h3>
                      {target.type === 'tv' && (
                        <Badge variant="primary">
                          {target.season != null ? `S${String(target.season).padStart(2, '0')}` : '全季'}
                        </Badge>
                      )}
                      {target.year && <span className="tnum text-xs text-slate-400">({target.year})</span>}
                      {checkMut.isPending && checkMut.variables?.id === sub.id && (
                        <Badge variant="primary" className="gap-1">
                          <Loader2 className="h-3 w-3 animate-spin" />
                          检查中…
                        </Badge>
                      )}

                      {state.done ? (
                        <Badge variant="ok">
                          <CheckCircle2 className="h-3 w-3" />
                          已完成
                        </Badge>
                      ) : !sub.enabled ? (
                        <Badge variant="default">已暂停</Badge>
                      ) : (
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${tier.cls}`}
                        >
                          <span className={`h-1.5 w-1.5 rounded-full ${tier.dot}`} />
                          {tier.label}
                        </span>
                      )}

                      {state.disk_paused && (
                        <span
                          title={state.last_error}
                          className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[11px] text-rose-300"
                        >
                          <HardDrive className="h-3 w-3" />
                          磁盘空间不足
                        </span>
                      )}
                      {!state.disk_paused && state.last_error && (
                        <span
                          title={state.last_error}
                          className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[11px] text-amber-200 max-w-[220px] truncate"
                        >
                          <AlertTriangle className="h-3 w-3 shrink-0" />
                          {state.last_error}
                        </span>
                      )}
                    </div>

                    {/* Rule Tags */}
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      <span className="rounded-md bg-white/[0.06] px-2 py-0.5 text-slate-200">
                        {rule.res.length ? rule.res.join(' / ') : '任意分辨率'}
                      </span>
                      <span className="rounded-md bg-white/[0.06] px-2 py-0.5 text-slate-200">
                        {rule.subtitle === 'zh' ? '中字' : '字幕不限'}
                      </span>
                      <span className="rounded-md bg-white/[0.06] px-2 py-0.5 text-slate-300">
                        {rule.policy === 'wait' ? `等待 ${rule.wait_hours}h` : '严格'}
                      </span>
                      {rule.free_only && (
                        <span className="rounded-md bg-emerald-500/15 px-2 py-0.5 text-emerald-300">
                          仅 Free
                        </span>
                      )}
                      {target.type === 'tv' && (
                        <span className="tnum rounded-md bg-white/[0.05] px-2 py-0.5 text-slate-400">
                          第 {rule.start_episode || 1} 集起
                        </span>
                      )}
                    </div>

                    {/* Progress & Dest */}
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-400">
                      <span>
                        下载到 <strong className="text-slate-200">{dest.disk || '默认盘'}</strong> /{' '}
                        {dest.cat_path || dest.cat_key}
                      </span>
                      <span>
                        源：
                        {sub.sources.map((s) => sourceNameMap[s] || s).join(' · ')}
                      </span>
                      {target.type === 'tv' && (
                        <span className="tnum text-emerald-300">
                          已入库 {gotCount}
                          {totalEps > 0 ? `/${totalEps}` : ''} 集
                          {dlOnlyCount > 0 && (
                            <span className="ml-1.5 text-amber-300">· 下载中 {dlOnlyCount}</span>
                          )}
                        </span>
                      )}
                      {state.last_hit_at && (
                        <span className="tnum text-emerald-300/90">
                          最近命中 {fmtShortTime(state.last_hit_at)}
                        </span>
                      )}
                      {sub.enabled && !state.done && (
                        <span className="tnum">下次检查 {fmtShortTime(state.next_check_at)}</span>
                      )}
                    </div>

                    {/* Episode Progress Bar */}
                    {target.type === 'tv' && totalEps > 0 && (
                      <div className="h-1.5 w-full max-w-md overflow-hidden rounded-full bg-white/[0.07]">
                        <div
                          className="h-full rounded-full bg-gradient-to-r from-blue-500 to-emerald-400 transition-all"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    )}
                  </div>
                </div>

                {/* Overflow Action Menu */}
                <div
                  className="absolute right-3 top-3"
                  onClick={(e) => e.stopPropagation()}
                >
                  <button
                    type="button"
                    onClick={() => setMenuOpenId(menuOpen ? null : sub.id)}
                    className="rounded-lg p-1.5 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
                    aria-label="操作菜单"
                  >
                    <MoreHorizontal className="h-4 w-4" />
                  </button>

                  {menuOpen && (
                    <div className="absolute right-0 top-9 z-30 w-40 rounded-xl border border-white/10 bg-[#141A29] p-1 shadow-2xl shadow-black/70 text-xs">
                      <button
                        type="button"
                        onClick={() => {
                          setMenuOpenId(null)
                          checkMut.mutate(sub)
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-slate-200 hover:bg-white/[0.08] cursor-pointer"
                      >
                        <RefreshCw className="h-3.5 w-3.5 text-blue-400" />
                        立即检查
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setMenuOpenId(null)
                          openDryrun(sub)
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-slate-200 hover:bg-white/[0.08] cursor-pointer"
                      >
                        <Sparkles className="h-3.5 w-3.5 text-amber-400" />
                        试运行
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setMenuOpenId(null)
                          toggleMut.mutate(sub)
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-slate-200 hover:bg-white/[0.08] cursor-pointer"
                      >
                        {sub.enabled ? (
                          <>
                            <Pause className="h-3.5 w-3.5 text-slate-400" />
                            暂停订阅
                          </>
                        ) : (
                          <>
                            <Play className="h-3.5 w-3.5 text-emerald-400" />
                            恢复订阅
                          </>
                        )}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setMenuOpenId(null)
                          setEditing(sub)
                          setDrawerOpen(true)
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-slate-200 hover:bg-white/[0.08] cursor-pointer"
                      >
                        <Edit3 className="h-3.5 w-3.5 text-slate-400" />
                        编辑规则
                      </button>
                      <div className="my-1 border-t border-white/[0.07]" />
                      <button
                        type="button"
                        onClick={() => {
                          setMenuOpenId(null)
                          setDeleteTarget(sub)
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-rose-300 hover:bg-rose-500/15 cursor-pointer"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        删除订阅
                      </button>
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* Drawers & Modals */}
      <SubFormDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        editing={editing}
        onSaved={(item) => {
          refreshAll()
          qc.invalidateQueries({ queryKey: ['sub-logs', item.id] })
        }}
      />

      <SubDetailModal
        sub={detailSub}
        onClose={() => setDetailSubId(null)}
        onEdit={(s) => {
          setDetailSubId(null)
          setEditing(s)
          setDrawerOpen(true)
        }}
        onToggle={(s) => toggleMut.mutate(s)}
        onCheckNow={(s) => checkMut.mutate(s)}
        onDryrun={(s) => openDryrun(s)}
        checking={checkMut.isPending}
      />

      <DryrunModal
        open={dryOpen}
        onClose={() => setDryOpen(false)}
        loading={dryMut.isPending}
        result={dryResult}
        title={dryTitle}
      />

      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(o) => !o && setDeleteTarget(null)}
        title={`删除订阅「${deleteTarget?.target.title || ''}」？`}
        description="删除后将停止后台追踪。已加入 qBittorrent 的种子不受影响，历史防重记录将保留 30 天。"
        confirmLabel="确认删除"
        tone="danger"
        pending={delMut.isPending}
        onConfirm={() => {
          if (deleteTarget) delMut.mutate(deleteTarget.id)
        }}
      />
    </div>
  )
}
