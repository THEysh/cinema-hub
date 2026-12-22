import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  BookmarkCheck,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  Download,
  Film,
  Flame,
  FolderInput,
  Gauge,
  Globe,
  HardDrive,
  Info,
  KeyRound,
  ListChecks,
  Loader2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  ScrollText,
  Search,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Star,
  Trash2,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  posterUrl,
  streamMetaBatch,
  type BrushGcResp,
  type BrushItem,
  type MetaItem,
  type SearchRow,
  type TmdbItem,
} from '@/lib/api'
import { parseTorrentTags } from '@/lib/torrentTags'
import { parseAdultTags } from '@/lib/adultTags'
import { cn, fmtBytes, fmtSpeed, qbStateLabel } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { MediaDetailModal } from '@/components/media/MediaDetailModal'
import { JavDetailModal } from '@/components/shared/JavDetailModal'
import { TorrentFilesModal } from '@/components/search/TorrentFilesModal'
import { SaveDownloadDialog } from '@/components/search/SaveDownloadDialog'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'

/**
 * Backend speed_hist entries are `[ts, dl_speed, up_speed]`:
 *   index 1 = download (blue)
 *   index 2 = upload   (emerald)
 */
function SpeedChart({ hist }: { hist: Array<[number, number, number]> }) {
  const pts = hist.slice(-60)
  if (pts.length < 2) return null
  const maxVal = Math.max(1024 * 100, ...pts.flatMap(([, dl, up]) => [dl || 0, up || 0]))
  const w = 600
  const h = 92
  const toPath = (idx: 1 | 2) =>
    pts
      .map((p, i) => {
        const x = (i / Math.max(1, pts.length - 1)) * w
        const y = h - Math.min(1, (p[idx] || 0) / maxVal) * (h - 10) - 4
        return `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`
      })
      .join(' ')

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-[11px] text-slate-400">
        <span className="inline-flex items-center gap-1.5">
          <Activity className="h-3.5 w-3.5 text-blue-400" />
          实时速率曲线（最近 5 分钟 · 峰值 {fmtSpeed(maxVal)}）
        </span>
        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1 text-emerald-400">
            <span className="h-2 w-2 rounded-full bg-emerald-400" />
            上传
          </span>
          <span className="inline-flex items-center gap-1 text-blue-400">
            <span className="h-2 w-2 rounded-full bg-blue-400" />
            下载
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="h-24 w-full rounded-xl border border-white/[0.06] bg-[#0B0E16]/80">
        <path d={toPath(1)} fill="none" stroke="#3B82F6" strokeWidth="2" strokeLinejoin="round" />
        <path d={toPath(2)} fill="none" stroke="#10B981" strokeWidth="2" strokeLinejoin="round" />
      </svg>
    </div>
  )
}

const TRAFFIC_UNITS = ['TB', 'GB', 'MB'] as const
type TrafficUnit = (typeof TRAFFIC_UNITS)[number]

function fmtTrafficUnit(bytes: number | undefined | null, unit: TrafficUnit): string {
  const n = Number(bytes || 0)
  if (!Number.isFinite(n) || n <= 0) return `0 ${unit}`
  const div = unit === 'TB' ? 1024 ** 4 : unit === 'GB' ? 1024 ** 3 : 1024 ** 2
  const val = n / div
  if (unit === 'MB') {
    return `${val >= 100 ? Math.round(val).toLocaleString() : val.toFixed(1)} MB`
  }
  return `${val >= 100 ? val.toFixed(1) : val.toFixed(2)} ${unit}`
}

/** Clamp backend percentage (0..100) safely without double-multiplying. */
function clampPct(p?: number | null): number {
  const n = Number(p || 0)
  if (!Number.isFinite(n) || n <= 0) return 0
  return Math.min(100, n)
}

const KEEP_STATE_META: Record<string, { label: string; variant: 'primary' | 'ok' | 'warn' | 'danger' | 'muted' }> = {
  claiming: { label: '正在移出刷流区', variant: 'warn' },
  downloading: { label: '普通下载中', variant: 'primary' },
  ingesting: { label: '已下完·等待入库', variant: 'warn' },
  done: { label: '已入库', variant: 'ok' },
  failed: { label: '移出失败', variant: 'danger' },
  gone: { label: '种子已不在 qB', variant: 'muted' },
}

export function BrushSection() {
  const qc = useQueryClient()

  // Global qB speed limit inputs
  const [dlLim, setDlLim] = useState('')
  const [upLim, setUpLim] = useState('')
  const [limDirty, setLimDirty] = useState(false)

  // Traffic unit switcher
  const [trafficUnit, setTrafficUnit] = useState<TrafficUnit>(() => {
    try {
      const saved = localStorage.getItem('finder.v2.brushUnit') as TrafficUnit | null
      if (saved && TRAFFIC_UNITS.includes(saved)) return saved
    } catch {
      // ignore
    }
    return 'TB'
  })

  // Collapsible panels
  const [showCfg, setShowCfg] = useState(false)
  const [showQbTune, setShowQbTune] = useState(false)
  const [showLog, setShowLog] = useState(false)
  const [showSplitGuide, setShowSplitGuide] = useState(false)
  const [showAdvCfg, setShowAdvCfg] = useState(false)

  // Strategy form state (guarded by cfgDirty so 5s status polling NEVER clobbers user typing)
  const [cfgDirty, setCfgDirty] = useState(false)
  const [brushMode, setBrushMode] = useState<'recycle' | 'archive'>('recycle')
  const [recycleGoal, setRecycleGoal] = useState<'upload' | 'bonus'>('bonus')
  const [bonusFullAction, setBonusFullAction] = useState<'optimize' | 'stop'>('optimize')
  const [bonusMinSeeders, setBonusMinSeeders] = useState('10')
  const [bonusMaxSeeders, setBonusMaxSeeders] = useState('50')
  const [bonusMinAgeDays, setBonusMinAgeDays] = useState('7')
  const [modes, setModes] = useState<string[]>(['normal', 'adult'])
  const [maxActive, setMaxActive] = useState('3')
  const [quotaRatio, setQuotaRatio] = useState('30')
  const [sizeMin, setSizeMin] = useState('15')
  const [sizeMax, setSizeMax] = useState('150')
  const [keepHours, setKeepHours] = useState('24')
  const [dailyUploadLimitGb, setDailyUploadLimitGb] = useState('0')
  const [brushDlLim, setBrushDlLim] = useState('0')
  const [defaultDisk, setDefaultDisk] = useState('auto')
  const [proxyGuard, setProxyGuard] = useState(true)
  const [uploadPrioEnabled, setUploadPrioEnabled] = useState(true)
  const [uploadCapMbps, setUploadCapMbps] = useState('0')
  const [autoReannounce, setAutoReannounce] = useState(true)
  const [upProtectDl, setUpProtectDl] = useState(true)
  const [fastEvictStale, setFastEvictStale] = useState(true)

  // Candidate UI state
  const [poolScope, setPoolScope] = useState<'all' | 'strict'>('all')
  const [modeFilter, setModeFilter] = useState<'all' | 'normal' | 'adult'>('all')
  const [candSort, setCandSort] = useState<'score' | 'newest' | 'seeders' | 'size'>('score')
  const [candSearch, setCandSearch] = useState('')
  const [candOnlySub, setCandOnlySub] = useState(false)
  const [candOnly4k, setCandOnly4k] = useState(false)
  const [candSubCat, setCandSubCat] = useState<string>('all')
  const [candLimit, setCandLimit] = useState(24)
  const [saveRows, setSaveRows] = useState<SearchRow[] | null>(null)
  const [onlyFit, setOnlyFit] = useState(false)
  const [showInBrush, setShowInBrush] = useState(false)
  const [addingTid, setAddingTid] = useState<string | null>(null)
  const [optimisticTids, setOptimisticTids] = useState<Record<string, true>>({})

  // TMDB recognition cache for both Active Brush items & Free Candidate Pool
  const [metaMap, setMetaMap] = useState<Record<string, MetaItem>>({})
  const [metaLoading, setMetaLoading] = useState(false)
  const [detailTmdb, setDetailTmdb] = useState<TmdbItem | null>(null)
  const [parseTarget, setParseTarget] = useState<{
    url: string
    title: string
    cat_key?: string
    cat_path?: string
    meta?: MetaItem
    isExistingQb?: boolean
  } | null>(null)
  const metaFetchedRef = useRef<Set<string>>(new Set())
  const metaInFlightRef = useRef(false)
  const metaAbortRef = useRef<AbortController | null>(null)
  const [candSentinelEl, setCandSentinelEl] = useState<HTMLDivElement | null>(null)

  // Inline Keep (category picker) popover state
  const [keepTargetHash, setKeepTargetHash] = useState<string | null>(null)
  // 已点「保留入库」的 hash：立刻从「正在刷流」收起，之后只出现在「保留 · 转正入库队列」
  const [keptHashes, setKeptHashes] = useState<Record<string, true>>({})
  // 「放弃」确认弹窗：当前要放弃的 hash；已确认放弃的 hash 立刻收起（等服务端刷新）
  const [dropHash, setDropHash] = useState<string | null>(null)
  const [droppedHashes, setDroppedHashes] = useState<Record<string, true>>({})

  // GC preview report state
  const [gcPreview, setGcPreview] = useState<BrushGcResp | null>(null)

  // M-Team email 2FA code input
  const [loginCode, setLoginCode] = useState('')

  const selectUnit = (u: TrafficUnit) => {
    setTrafficUnit(u)
    try {
      localStorage.setItem('finder.v2.brushUnit', u)
    } catch {
      // ignore
    }
  }

  const cycleUnit = () => {
    const idx = TRAFFIC_UNITS.indexOf(trafficUnit)
    selectUnit(TRAFFIC_UNITS[(idx + 1) % TRAFFIC_UNITS.length])
  }

  const stQ = useQuery({
    queryKey: ['brush-status'],
    queryFn: api.brushStatus,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
  })

  const candQ = useQuery({
    queryKey: ['brush-candidates'],
    queryFn: () => api.brushCandidates(false, true),
    staleTime: 60_000,
    retry: false,
  })

  const loadMoreMut = useMutation({
    mutationFn: (mode: 'normal' | 'adult') => api.brushCandidatesMore(mode),
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '加载失败')
      qc.setQueryData(['brush-candidates'], (prev: Record<string, unknown> | undefined) => ({
        ...(prev || {}),
        ok: true,
        rows: res.rows || [],
        count: res.count ?? 0,
        strict_count: res.strict_count ?? 0,
        pages: res.pages,
      }))
      toast.success(
        `已加载${res.mode === 'adult' ? '成人' : '综合'}区第 ${res.page} 页（新增 ${res.added ?? 0} 条免费种）`,
      )
    },
    onError: (e: Error) => toast.error(e.message || '加载失败'),
  })

  const accQ = useQuery({
    queryKey: ['mteam-account'],
    queryFn: api.mteamAccount,
    // ★ 必须自己轮询：以前这里只有 staleTime，没有 refetchInterval，而这个页面
    //   一开就是几小时（手机 PWA 更是常驻）。staleTime 只决定「回焦点时要不要重拉」，
    //   页面不重新聚焦就永远不重拉 —— 站内上传量于是停在打开页面那一刻的数字，
    //   看起来像「馒头很久没更新」。后端另有 120 秒缓存，60 秒轮询正好每次都是新读数。
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    staleTime: 55_000,
    retry: false,
  })

  const catsQ = useQuery({
    queryKey: ['categories'],
    queryFn: api.categories,
    staleTime: 300_000,
  })

  const disksQ = useQuery({
    queryKey: ['disks'],
    queryFn: api.disks,
    staleTime: 60_000,
  })

  const qbTuneQ = useQuery({
    queryKey: ['brush-qb-tune'],
    queryFn: api.brushQbTune,
    enabled: showQbTune,
    staleTime: 30_000,
    retry: false,
  })

  const qbTuneApplyMut = useMutation({
    mutationFn: (keys?: string[]) => api.brushQbTuneApply(keys),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '写入 qB 参数失败')
      toast.success(r.msg || '已应用家宽刷流推荐参数')
      if (r.report) {
        qc.setQueryData(['brush-qb-tune'], r.report)
      } else {
        qc.invalidateQueries({ queryKey: ['brush-qb-tune'] })
      }
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message || '写入 qB 参数失败'),
  })

  // Sync live limits into inputs unless user is actively typing
  useEffect(() => {
    const qb = stQ.data?.qb
    if (!qb || limDirty) return
    const dlMb = qb.dl_limit ? Math.round((qb.dl_limit / 1048576) * 100) / 100 : 0
    const upMb = qb.up_limit ? Math.round((qb.up_limit / 1048576) * 100) / 100 : 0
    setDlLim(dlMb > 0 ? String(dlMb) : '')
    setUpLim(upMb > 0 ? String(upMb) : '')
  }, [stQ.data?.qb, limDirty])

  // Sync strategy config into form ONLY when not actively editing
  useEffect(() => {
    const c = stQ.data?.config
    if (!c || cfgDirty) return
    setBrushMode('recycle')
    setRecycleGoal(c.recycle_goal === 'bonus' ? 'bonus' : 'upload')
    setBonusFullAction(c.bonus_full_action === 'stop' ? 'stop' : 'optimize')
    setBonusMinSeeders(String(c.bonus_min_seeders ?? 10))
    setBonusMaxSeeders(String(c.bonus_max_seeders ?? 50))
    setBonusMinAgeDays(String(c.bonus_min_age_days ?? 7))
    setModes(Array.isArray(c.modes) && c.modes.length > 0 ? c.modes : ['normal', 'adult'])
    setMaxActive(String(c.max_active ?? 3))
    setQuotaRatio(String(Math.round((c.quota_ratio ?? 0.3) * 100)))
    setSizeMin(String(c.size_min_gb ?? 15))
    setSizeMax(String(c.size_max_gb ?? 150))
    setKeepHours(String(c.keep_hours ?? 24))
    setDailyUploadLimitGb(String(c.daily_upload_limit_gb ?? 0))
    setBrushDlLim(String(c.dl_limit_mbps ?? 0))
    setDefaultDisk(String(c.default_disk ?? 'auto'))
    setProxyGuard(c.proxy_guard !== false)
    setUploadPrioEnabled(c.upload_prio_enabled !== false)
    setUploadCapMbps(String(c.upload_cap_mbps ?? 0))
    setAutoReannounce(c.auto_reannounce !== false)
    setUpProtectDl(c.up_protect_dl !== false)
    setFastEvictStale(c.fast_evict_stale !== false)
  }, [stQ.data?.config, cfgDirty])

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ['brush-status'] })
    qc.invalidateQueries({ queryKey: ['brush-candidates'] })
    qc.invalidateQueries({ queryKey: ['qb-prefs'] })
    qc.invalidateQueries({ queryKey: ['mteam-account'] })
  }

  const limMut = useMutation({
    mutationFn: ({ dl_mbps, up_mbps }: { dl_mbps: number; up_mbps: number }) =>
      api.setSpeedLimit({ dl_mbps, up_mbps }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '限速设置失败')
      setLimDirty(false)
      const dTxt = r.dl_limit ? `${(r.dl_limit / 1048576).toFixed(1)} MB/s` : '不限'
      const uTxt = r.up_limit ? `${(r.up_limit / 1048576).toFixed(1)} MB/s` : '不限'
      toast.success(`qB 全局限速已更新：下载 ${dTxt} · 上传 ${uTxt}`)
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const toggleMut = useMutation({
    mutationFn: (enabled: boolean) => api.brushConfig({ enabled }),
    onSuccess: (_r, enabled) => {
      toast.success(
        enabled ? '已开启自动刷流（自动抢免费种并恢复未下完任务）' : '已暂停刷流（未下完任务已暂停，已下完的继续做种）',
      )
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const saveCfgMut = useMutation({
    mutationFn: () => {
      const qr = Math.min(80, Math.max(5, Number(quotaRatio) || 30))
      const ma = Math.min(10, Math.max(1, Math.round(Number(maxActive) || 3)))
      const sMin = Math.max(1, Number(sizeMin) || 15)
      const sMax = Math.max(sMin + 5, Number(sizeMax) || 150)
      const kh = Math.min(720, Math.max(1, Math.round(Number(keepHours) || 24)))
      const dl = Math.max(0, Number(brushDlLim) || 0)
      return api.brushConfig({
        brush_mode: 'recycle',
        recycle_goal: recycleGoal,
        bonus_full_action: bonusFullAction,
        bonus_min_seeders: Math.min(200, Math.max(1, Math.round(Number(bonusMinSeeders) || 10))),
        bonus_max_seeders: Math.min(
          500,
          Math.max(
            Math.min(200, Math.max(1, Math.round(Number(bonusMinSeeders) || 10))),
            Math.round(Number(bonusMaxSeeders) || 50),
          ),
        ),
        bonus_min_age_days: Math.min(365, Math.max(0, Math.round(Number(bonusMinAgeDays) || 7))),
        modes: modes.length > 0 ? modes : ['normal'],
        max_active: ma,
        quota_ratio: qr / 100,
        size_min_gb: sMin,
        size_max_gb: sMax,
        keep_hours: kh,
        daily_upload_limit_gb: Math.max(0, Math.min(100000, Math.round(Number(dailyUploadLimitGb) || 0))),
        dl_limit_mbps: dl,
        default_disk: defaultDisk || 'auto',
        proxy_guard: proxyGuard,
        upload_prio_enabled: uploadPrioEnabled,
        upload_cap_mbps: Math.max(0, Math.round(Number(uploadCapMbps) || 0)),
        auto_reannounce: autoReannounce,
        up_protect_dl: upProtectDl,
        fast_evict_stale: fastEvictStale,
      })
    },
    onSuccess: () => {
      toast.success('刷流策略已保存并生效')
      setCfgDirty(false)
      setShowCfg(false)
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const fixIfaceMut = useMutation({
    mutationFn: api.fixQbIface,
    onSuccess: (r) => {
      refreshAll()
      if (r.ok) {
        toast.success(r.msg || '已修复 qB 网卡并重新汇报')
      } else {
        toast.error(r.error || '修复 qB 网卡失败')
      }
    },
    onError: (e: Error) => toast.error(e.message || '修复 qB 网卡失败'),
  })

  const netcheckMut = useMutation({
    mutationFn: api.brushNetcheck,
    onSuccess: (r) => {
      refreshAll()
      if (!r.ok) {
        toast.error(`出口探测失败：${r.error || '无法连接 Cloudflare 边缘'}`)
        return
      }
      if (r.proxy_suspect) {
        toast.warning(`仍检测到代理出口：${r.ip} (${r.loc}${r.colo ? ` / ${r.colo}` : ''})`)
      } else {
        toast.success(`验证通过！当前馒头 Tracker 已直连家宽（${r.loc} · ${r.ip}）`)
      }
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const toggleGuardMut = useMutation({
    mutationFn: (next: boolean) => api.brushConfig({ proxy_guard: next }),
    onSuccess: (_r, next) => {
      toast.success(next ? '已开启代理出口自动保护' : '已关闭代理出口保护（请自行确保不走机场节点）')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const addMut = useMutation({
    mutationFn: ({ tid, mode }: { tid: string; mode?: string }) => api.brushAdd(tid, mode || 'normal'),
    onMutate: ({ tid }) => {
      setAddingTid(tid)
    },
    onSuccess: (r, vars) => {
      if (r.ok === false) {
        toast.error(r.error || r.msg || '加入刷流失败')
        return
      }
      setOptimisticTids((prev) => ({ ...prev, [vars.tid]: true }))
      toast.success(r.msg || '已加入刷流')
      refreshAll()
    },
    onError: (e: Error) => {
      toast.error(e.message || '加入刷流失败')
      // Refresh candidates & status so quota/in_brush flags stay accurate
      refreshAll()
    },
    onSettled: () => {
      setAddingTid(null)
    },
  })

  const keepMut = useMutation({
    mutationFn: ({ hash, cat }: { hash: string; cat: string }) => api.brushKeep(hash, cat),
    onMutate: ({ hash }) => {
      // 点击瞬间就从「正在刷流」收起，避免等服务端回包期间闪烁或重复点击
      setKeptHashes((prev) => ({ ...prev, [hash]: true }))
      setKeepTargetHash(null)
    },
    onSuccess: (r, vars) => {
      if (r.ok === false) {
        setKeptHashes((prev) => {
          const next = { ...prev }
          delete next[vars.hash]
          return next
        })
        return toast.error(r.error || r.msg || '标记保留失败')
      }
      toast.success(r.note ? `已标记保留，稍后重试移出：${r.note}` : '已移出刷流区，转为普通下载并将在下完后自动入库')
      refreshAll()
    },
    onError: (e: Error, vars) => {
      setKeptHashes((prev) => {
        const next = { ...prev }
        delete next[vars.hash]
        return next
      })
      toast.error(e.message)
    },
  })

  const unkeepMut = useMutation({
    mutationFn: (hash: string) => api.brushUnkeep(hash),
    onSuccess: (_r, hash) => {
      setKeptHashes((prev) => {
        const next = { ...prev }
        delete next[hash]
        return next
      })
      toast.success('已移出保留记录')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const dropMut = useMutation({
    mutationFn: ({ hash }: { hash: string; tid?: string }) => api.brushDrop(hash),
    onMutate: ({ hash }) => {
      setDroppedHashes((prev) => ({ ...prev, [hash]: true }))
    },
    onSuccess: (r, vars) => {
      if (vars.tid) {
        setOptimisticTids((prev) => {
          const next = { ...prev }
          delete next[vars.tid!]
          return next
        })
      }
      setDropHash(null)
      toast.success(r.msg || '已放弃并删除刷流文件')
      refreshAll()
    },
    onError: (e: Error, vars) => {
      // 失败：条目恢复显示，弹窗保持打开让用户重试或取消
      setDroppedHashes((prev) => {
        const next = { ...prev }
        delete next[vars.hash]
        return next
      })
      toast.error(e.message)
    },
  })

  const cleanMut = useMutation({
    mutationFn: api.brushClean,
    onSuccess: (r) => {
      const n = Number(r.acted || 0)
      toast.success(n > 0 ? `清理完成：处理了 ${n} 个到期/失效刷流种` : '检查完毕，暂无需要清理的刷流种')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const gcPreviewMut = useMutation({
    mutationFn: () => api.brushGc(true),
    onSuccess: (rep) => {
      if (rep.ok === false || rep.error) {
        toast.error(rep.error || '对账检查失败')
        return
      }
      setGcPreview(rep)
      const issues = (rep.orphans?.length || 0) + (rep.dropped?.length || 0) + (rep.synced || 0)
      if (issues === 0 && !rep.offline) {
        toast.success('对账完成：记录、qB 与磁盘三方完全一致，无残留文件')
      }
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const gcRunMut = useMutation({
    mutationFn: () => api.brushGc(false),
    onSuccess: (rep) => {
      if (rep.ok === false || rep.error) {
        toast.error(rep.error || '执行清理失败')
        return
      }
      setGcPreview(null)
      toast.success(
        `对账清理完成：回纳 ${rep.synced || 0} 条 · 清失效 ${rep.dropped?.length || 0} 条 · 释放 ${(rep.freed_h || 0).toFixed(1)} GB`,
      )
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const loginMut = useMutation({
    mutationFn: api.mteamLoginNow,
    onSuccess: (r) => {
      if (r.ok === false) return toast.error(r.error || r.msg || '保活登录失败')
      toast.success(r.msg || '已触发馒头保活登录，几秒后自动更新状态')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const codeMut = useMutation({
    mutationFn: (code: string) => api.mteamSubmitCode(code),
    onSuccess: (r) => {
      if (r.ok === false) return toast.error(r.error || r.msg || '验证码提交失败')
      setLoginCode('')
      toast.success(r.msg || '已提交验证码，几秒后更新登录结果')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const st = stQ.data
  const enabled = !!st?.enabled
  const items = useMemo(
    () => (st?.items || []).filter((it) => !it.keep && !keptHashes[it.hash] && !droppedHashes[it.hash]),
    [st?.items, keptHashes, droppedHashes],
  )
  // 弹窗里展示的条目：从实时列表取（进度/上传量会随轮询更新）；已被放弃则为 undefined
  const dropItem = dropHash ? (st?.items || []).find((it) => it.hash === dropHash) : undefined
  const dropMeta = dropItem ? metaMap[dropItem.name] : undefined
  const keeps = st?.keeps || []
  const rawRows = candQ.data?.rows || []
  const qb = st?.qb
  const disks = st?.disks || []
  const acc = accQ.data && !accQ.data.error ? accQ.data : null
  const cats: string[] = useMemo(() => {
    const list = (catsQ.data?.items || []).map((x) => x.cat).filter(Boolean)
    return list.length > 0 ? Array.from(new Set(list)) : ['movies', 'tv', 'adult']
  }, [catsQ.data?.items])
  const diskList = disksQ.data?.disks || []

  // Combine server active tids + optimistic newly-added tids so added items disappear immediately
  const { activeTidSet, activeHashByTid } = useMemo(() => {
    const s = new Set<string>(Object.keys(optimisticTids))
    const byTid = new Map<string, string>()
    for (const it of items) {
      if (it.tid) {
        const key = String(it.tid)
        s.add(key)
        if (it.hash) byTid.set(key, it.hash)
      }
    }
    return { activeTidSet: s, activeHashByTid: byTid }
  }, [items, optimisticTids])

  // Total disk free bytes for live quota preview in settings
  const totalFreeBytes = useMemo(() => disks.reduce((accB, d) => accB + (d.free || 0), 0), [disks])
  const quotaPreviewGb = useMemo(() => {
    const ratio = Math.min(80, Math.max(5, Number(quotaRatio) || 30)) / 100
    return totalFreeBytes > 0 ? (totalFreeBytes * ratio) / 1024 ** 3 : 0
  }, [totalFreeBytes, quotaRatio])

  // Filtered & sorted candidate rows
  const { visibleRows, hiddenInBrushCount, strictCount } = useMemo(() => {
    let hidden = 0
    let strictCnt = 0
    const kw = candSearch.trim().toLowerCase()
    const out = []
    for (const c of rawRows) {
      if (c.strict !== false) strictCnt++
      const already = Boolean(c.in_brush) || activeTidSet.has(String(c.tid))
      if (already) {
        hidden++
        if (!showInBrush) continue
      }
      if (poolScope === 'strict' && c.strict === false) continue
      if (modeFilter !== 'all' && (c.mode || 'normal') !== modeFilter) continue
      if (onlyFit && c.fit === false) continue
      if (candOnlySub && !c.sub_zh && !c.sub_label) continue
      if (candOnly4k) {
        const rTag = c.res === '2160p' ? '4K' : parseTorrentTags(c.name).res
        if (rTag !== '4K') continue
      }
      if (candSubCat !== 'all') {
        if (modeFilter === 'adult') {
          if (candSubCat === '写真') {
            if (!(c.adult_tag || '').includes('写真')) continue
          } else if (c.adult_tag !== candSubCat) {
            continue
          }
        } else if (modeFilter === 'normal') {
          if (c.cat_label !== candSubCat) continue
        }
      }
      if (kw) {
        const hitName = (c.name || '').toLowerCase().includes(kw)
        const hitDescr = (c.small_descr || '').toLowerCase().includes(kw)
        const hitTmdb = (metaMap[c.name]?.title || '').toLowerCase().includes(kw)
        if (!hitName && !hitDescr && !hitTmdb) continue
      }
      out.push({ ...c, _inBrush: already })
    }
    out.sort((a, b) => {
      if (candSort === 'newest') return (a.age_h ?? 9999) - (b.age_h ?? 9999)
      if (candSort === 'seeders') return (b.seeders || 0) - (a.seeders || 0)
      if (candSort === 'size') return (b.size || 0) - (a.size || 0)
      // Default: strict brush picks first, then highest score
      const ds = (b.strict !== false ? 1 : 0) - (a.strict !== false ? 1 : 0)
      if (ds !== 0) return ds
      return (b.score || 0) - (a.score || 0) || (b.seeders || 0) - (a.seeders || 0)
    })
    return { visibleRows: out, hiddenInBrushCount: hidden, strictCount: strictCnt }
  }, [rawRows, activeTidSet, showInBrush, poolScope, modeFilter, onlyFit, candOnlySub, candOnly4k, candSubCat, candSearch, candSort, metaMap])

  // Reset sub-category when switching mode
  useEffect(() => {
    setCandSubCat('all')
  }, [modeFilter])

  // Reset pagination when filters/sort change
  useEffect(() => {
    setCandLimit(24)
  }, [poolScope, modeFilter, onlyFit, candOnlySub, candOnly4k, candSubCat, candSort, candSearch])

  const displayedCandidates = useMemo(() => visibleRows.slice(0, candLimit), [visibleRows, candLimit])

  // Auto-load next 24 candidates on scroll (callback-ref backed)
  useEffect(() => {
    if (!candSentinelEl || candLimit >= visibleRows.length) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setCandLimit((n) => Math.min(visibleRows.length, n + 24))
        }
      },
      { rootMargin: '360px' },
    )
    io.observe(candSentinelEl)
    return () => io.disconnect()
  }, [candSentinelEl, candLimit, visibleRows.length])

  // Stream TMDB recognition for non-adult active items + currently displayed candidates (batch 20)
  const [metaTick, setMetaTick] = useState(0)
  const [javDetailCode, setJavDetailCode] = useState<string | null>(null)
  const openTmdbDetail = useCallback((meta: MetaItem) => {
    if (meta.jav_code) {
      setJavDetailCode(meta.jav_code)
      return
    }
    if (!meta.tmdb_id) return
    setDetailTmdb({
      id: meta.tmdb_id,
      kind: meta.kind || 'movie',
      title: meta.title || '',
      year: meta.year,
      poster: meta.poster,
      vote: meta.vote,
      overview: meta.overview,
      in_lib: meta.in_lib,
    })
  }, [])

  useEffect(() => {
    if (metaInFlightRef.current) return
    const normalPending: string[] = []
    const adultPending: string[] = []
    const seen = new Set<string>()
    const pushTitle = (name?: string, mode?: string) => {
      if (!name) return
      if (seen.has(name) || metaFetchedRef.current.has(name)) return
      seen.add(name)
      if (mode === 'adult') adultPending.push(name)
      else normalPending.push(name)
    }
    for (const it of items) {
      pushTitle(it.name, it.mode)
      if (normalPending.length + adultPending.length >= 20) break
    }
    if (normalPending.length + adultPending.length < 20) {
      for (const c of displayedCandidates) {
        pushTitle(c.name, c.mode)
        if (normalPending.length + adultPending.length >= 20) break
      }
    }
    const useJav = normalPending.length === 0 && adultPending.length > 0
    const pending = useJav ? adultPending : normalPending
    if (!pending.length) return
    for (const t of pending) metaFetchedRef.current.add(t)

    metaInFlightRef.current = true
    setMetaLoading(true)
    const ac = new AbortController()
    metaAbortRef.current = ac
    const received = new Set<string>()
    streamMetaBatch(
      pending,
      (title, meta) => {
        if (metaAbortRef.current !== ac) return
        received.add(title)
        setMetaMap((prev) => ({ ...prev, [title]: meta }))
      },
      ac.signal,
      { jav: useJav },
    )
      .catch(() => {
        // 请求异常/中断时把未返回的标题移出已抓取集合，允许下次重试
        for (const t of pending) {
          if (!received.has(t)) metaFetchedRef.current.delete(t)
        }
      })
      .finally(() => {
        if (metaAbortRef.current === ac) {
          metaInFlightRef.current = false
          setMetaLoading(false)
          // Trigger next batch if more displayed titles remain unfetched
          setMetaTick((n) => n + 1)
        }
      })
  }, [items, displayedCandidates, metaTick])

  useEffect(
    () => () => {
      if (metaAbortRef.current) metaAbortRef.current.abort()
    },
    [],
  )

  const applyLimits = () => {
    const dl = dlLim.trim() === '' ? 0 : Math.max(0, Number(dlLim) || 0)
    const up = upLim.trim() === '' ? 0 : Math.max(0, Number(upLim) || 0)
    limMut.mutate({ dl_mbps: dl, up_mbps: up })
  }

  const toggleMode = (m: 'normal' | 'adult') => {
    setCfgDirty(true)
    setModes((prev) => {
      if (prev.includes(m)) {
        if (prev.length === 1) {
          toast.info('至少保留一个刷流分区')
          return prev
        }
        return prev.filter((x) => x !== m)
      }
      return [...prev, m]
    })
  }

  const renderActiveBadge = (it: BrushItem) => {
    const pct = clampPct(it.progress)
    if (it.hold === 'free_over') return <Badge variant="danger">免费已过·已扣停</Badge>
    if (it.keep) return <Badge variant="warn">保留转正中</Badge>
    if (it.paused) return <Badge variant="warn">已暂停</Badge>
    if (pct >= 99.9) return <Badge variant="ok">做种上传中</Badge>
    return <Badge variant="primary">{qbStateLabel(it.state)}</Badge>
  }

  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text)
      toast.success(`已复制：${label}`)
    } catch {
      toast.error('复制失败，请手动选中复制')
    }
  }

  const net = st?.net
  const edgeCidrs = (net?.edge_ips && net.edge_ips.length > 0 ? net.edge_ips : ['188.114.97.1', '104.21.48.1']).map(
    (ip) => (ip.includes('/') ? ip : `${ip}/32`),
  )
  // ★ 进程直连列表：放行宿主机原生 qB（qbittorrent.exe）与 WSL（vmmem/vmmemWSL）直连，
  //   确保加密 BT 流量与容器内 M-Team API 100% 走家宽（0 机场流量、无 PT 双出口风险）；
  //   不再把 com.docker.backend.exe 列入直连，避免 Docker Desktop 拉取 GHCR 镜像时走家宽直连触发 EOF。
  const v2rayProcessList = [
    'qbittorrent.exe',
    'vmmem',
    'vmmemWSL',
    'vmmem.exe',
    'vmmemWSL.exe',
  ]
  // 4 条互相独立的 direct 规则（每条只用一个匹配字段，Xray/sing-box 才会按 OR 处理，不会变 AND）
  const v2rayJsonRules = JSON.stringify(
    [
      {
        remarks: 'qB与WSL-进程直连(加密BT与馒头走家宽,不拦Docker拉镜像)',
        outboundTag: 'direct',
        process: v2rayProcessList,
        enabled: true,
      },
      {
        remarks: 'PT-BitTorrent-协议直连(明文BT兜底)',
        outboundTag: 'direct',
        protocol: ['bittorrent'],
        enabled: true,
      },
      {
        remarks: 'M-Team-域名直连(计上传防风控)',
        outboundTag: 'direct',
        domain: ['tracker.m-team.cc', 'domain:m-team.cc', 'domain:m-team.io'],
        enabled: true,
      },
      {
        remarks: 'M-Team-Tracker钉死IP直连',
        outboundTag: 'direct',
        ip: edgeCidrs,
        enabled: true,
      },
    ],
    null,
    2,
  )

  return (
    <div className="space-y-5">
      {/* PT Tracker Egress Compliance Bar (v2rayN TUN / Proxy Guard) */}
      {net?.proxy_suspect ? (
        <div className="rounded-2xl border border-red-500/40 bg-red-500/[0.09] p-4 text-xs text-red-100 space-y-3">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div className="flex items-start gap-2.5">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-red-400" />
              <div className="space-y-1">
                <p className="font-semibold text-red-100">
                  检测到馒头 Tracker 正在走代理出口（{net.ip} · {net.loc}
                  {net.colo ? ` / ${net.colo}` : ''}）
                </p>
                <p className="leading-relaxed text-red-200/85">
                  开启 v2rayN TUN 后未放行直连时，上传量将不计入馒头账号且存在机场共享 IP 风控风险。
                  {net.guard_active
                    ? '已自动触发保护暂停自动刷流与新加种，恢复家宽直连后将自动继续。'
                    : '当前代理自动保护已关闭，请注意避免白刷。'}
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              <Button
                size="xs"
                variant="secondary"
                disabled={netcheckMut.isPending}
                onClick={() => netcheckMut.mutate()}
              >
                <RefreshCw className={cn('h-3.5 w-3.5', netcheckMut.isPending && 'animate-spin')} />
                {netcheckMut.isPending ? '检测中…' : '立即重测'}
              </Button>
              <Button
                size="xs"
                variant={showSplitGuide ? 'default' : 'secondary'}
                onClick={() => setShowSplitGuide((v) => !v)}
              >
                v2rayN 分流配置
              </Button>
              <Button
                size="xs"
                variant="ghost"
                disabled={toggleGuardMut.isPending}
                onClick={() => toggleGuardMut.mutate(!net.proxy_guard)}
              >
                {net.proxy_guard ? '临时关闭保护' : '开启保护'}
              </Button>
            </div>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-white/[0.07] bg-[#111520]/80 px-4 py-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Globe className={cn('h-3.5 w-3.5', net?.ok ? 'text-emerald-400' : 'text-slate-400')} />
            {net?.ok ? (
              <>
                <Badge variant="ok">馒头出口直连正常</Badge>
                <span className="tnum text-slate-300">
                  {net.loc} · {net.ip}
                  {net.colo ? ` (${net.colo})` : ''}
                </span>
                {net.qb_conn && (
                  <span
                    className={cn(
                      'text-[11px]',
                      net.qb_conn === 'disconnected' || st?.qb_iface?.dead
                        ? 'font-semibold text-red-400'
                        : 'text-slate-500',
                    )}
                  >
                    · qB 网络：
                    {net.qb_conn === 'connected'
                      ? '公网可连'
                      : net.qb_conn === 'firewalled'
                        ? '受防火墙限制'
                        : net.qb_conn === 'disconnected'
                          ? '已断开（0 上传）'
                          : net.qb_conn}
                  </span>
                )}
                {(net.qb_conn === 'disconnected' || st?.qb_iface?.dead) && (
                  <button
                    type="button"
                    disabled={fixIfaceMut.isPending}
                    onClick={() => fixIfaceMut.mutate()}
                    className="rounded-md border border-red-400/45 bg-red-500/20 px-2 py-0.5 text-[11px] font-semibold text-red-200 hover:bg-red-500/35 disabled:opacity-50 cursor-pointer"
                    title={
                      st?.qb_iface?.dead
                        ? `绑定网卡 ${st.qb_iface.bound} 已失效，点击切到 ${st.qb_iface.suggest_name || '活跃物理网卡'}`
                        : '重新绑定活跃物理网卡并全部重新汇报'
                    }
                  >
                    {fixIfaceMut.isPending ? '修复中…' : '一键修复网卡'}
                  </button>
                )}
                {st?.upload_prio?.summary && (
                  <span
                    className={cn(
                      'text-[11px]',
                      st.upload_prio.mode === 'yielding' ? 'text-amber-300' : 'text-slate-400',
                    )}
                    title={`上行参考 ${st.upload_prio.cap_mbps ?? 0} Mbps · 刷流种 ${st.upload_prio.t1_count ?? 0} / 高需求老种 ${st.upload_prio.t2_count ?? 0}`}
                  >
                    · 上传调度：{st.upload_prio.summary}
                  </span>
                )}
                {st?.dl_yield?.summary && (
                  <span
                    className={cn(
                      'text-[11px]',
                      st.dl_yield.mode === 'yielding' ? 'text-sky-300 font-medium' : 'text-slate-400',
                    )}
                    title={`检测到普通影片下载时，自动置顶用户任务并把刷流下载软限速至 ${st.dl_yield.limit_mbps ?? 1} MB/s，暂缓拉新；下完自动恢复`}
                  >
                    · 下行避让：{st.dl_yield.summary}
                  </span>
                )}
              </>
            ) : (
              <span className="text-slate-400">
                馒头 Tracker 出口：{net?.error ? `上次检测失败（${net.error}）` : '尚未检测'}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              size="xs"
              variant="ghost"
              disabled={netcheckMut.isPending}
              onClick={() => netcheckMut.mutate()}
            >
              <RefreshCw className={cn('h-3 w-3', netcheckMut.isPending && 'animate-spin')} />
              重测出口
            </Button>
            <Button size="xs" variant="ghost" onClick={() => setShowSplitGuide((v) => !v)}>
              v2rayN TUN 分流指南
            </Button>
          </div>
        </div>
      )}

      {/* v2rayN TUN Split-Tunnel Rule Drawer */}
      {showSplitGuide && (
        <div className="rounded-2xl border border-blue-500/30 bg-[#0F1524]/95 p-4 text-xs space-y-3.5">
          <div className="flex items-center justify-between gap-2">
            <div className="font-semibold text-blue-200">
              开启 v2rayN 时如何让馒头正常计上传且 0 消耗机场流量
            </div>
            <button
              type="button"
              onClick={() => setShowSplitGuide(false)}
              className="text-slate-400 hover:text-white cursor-pointer"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5 space-y-1.5">
              <div className="font-semibold text-emerald-300">方式一（最省心）：关闭 TUN，仅开系统代理</div>
              <p className="leading-relaxed text-slate-400">
                在 v2rayN 底部关闭「开启 TUN」，仅留「自动配置系统代理」。浏览器照常科学上网，Docker 里的 qBittorrent
                完全不走系统代理，天然 100% 家宽直连、0 消耗机场流量。
              </p>
            </div>

            <div className="rounded-xl border border-blue-400/25 bg-blue-500/[0.05] p-3.5 space-y-1.5">
              <div className="font-semibold text-blue-300">方式二（必须开 TUN）：导入下方 4 条直连 JSON 并置顶</div>
              <p className="leading-relaxed text-slate-400">
                下方 JSON 是 4 条独立的 <code className="text-emerald-300">direct</code> 规则：
                <strong className="text-slate-200">Docker/WSL (vmmem) 与 qB 进程</strong>（加密 BT 同样 100% 家宽直连）+{' '}
                <strong className="text-slate-200">BT 协议</strong> +{' '}
                <strong className="text-slate-200">馒头域名</strong> +{' '}
                <strong className="text-slate-200">钉死 Tracker IP</strong>。
              </p>
            </div>
          </div>

          {/* Step-by-step v2rayN JSON import tutorial */}
          <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16]/90 p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-slate-100">v2rayN 导入 JSON 分流规则步骤（必须开 TUN 时按此操作）</span>
              <div className="flex items-center gap-1.5">
                <Button size="xs" variant="default" onClick={() => copyText(v2rayJsonRules, 'v2rayN 4条直连 JSON 规则')}>
                  <Copy className="h-3.5 w-3.5" />
                  一键复制 JSON 规则
                </Button>
                <Button
                  size="xs"
                  variant="secondary"
                  disabled={netcheckMut.isPending}
                  onClick={() => netcheckMut.mutate()}
                >
                  <RefreshCw className={cn('h-3.5 w-3.5', netcheckMut.isPending && 'animate-spin')} />
                  配好了，立即验证
                </Button>
              </div>
            </div>

            <ol className="list-decimal pl-5 space-y-1.5 text-[11px] leading-relaxed text-slate-300">
              <li>
                先点右上角 <strong className="text-blue-300">「一键复制 JSON 规则」</strong>（含{' '}
                <code className="text-emerald-300">com.docker.backend.exe / vmmem</code> 进程直连等 4 条独立{' '}
                <code className="text-emerald-300">direct</code> 规则，每条只带一个匹配字段，避免 AND 不命中）。
              </li>
              <li>
                打开 v2rayN → 顶部菜单 <strong className="text-white">设置 → 路由设置</strong> → 双击当前启用的规则集（如{' '}
                <code className="text-slate-200">绕过大陆</code> / <code className="text-slate-200">V4-绕过大陆</code>）。
              </li>
              <li>
                在规则列表界面点击 <strong className="text-white">导入规则 → 从剪贴板导入</strong>。
              </li>
              <li>
                <strong className="text-amber-300">关键一步：</strong>把刚导入的 4 条规则全部
                <strong className="text-white">「上移 / 置顶」到列表最前面</strong>（必须排在代理规则之前）→ 点确定保存，并
                <strong className="text-white">重新开关一次 TUN（或按 Enter 重载核心）</strong>。
              </li>
              <li>
                点上方 <strong className="text-emerald-300">「配好了，立即验证」</strong> 确认馒头出口为{' '}
                <code className="text-emerald-300">CN</code>；再随便开一个热门种下载，看 v2rayN 底部代理速率保持在{' '}
                <code className="text-emerald-300">0 KB/s</code> 附近，即说明彻底 0 消耗机场流量。
              </li>
            </ol>
          </div>

          {/* Docker Desktop image pull proxy reminder */}
          <div className="rounded-xl border border-amber-500/30 bg-amber-500/[0.06] p-3.5 space-y-1.5">
            <div className="font-semibold text-amber-200">
              配套设置（防止 docker pull 拉镜像失败）：在 Docker Desktop 配置拉镜像代理
            </div>
            <p className="text-[11px] leading-relaxed text-amber-100/80">
              放行 <code className="text-amber-200">qbittorrent.exe / vmmem</code> 直连（不再直连{' '}
              <code className="text-emerald-300">com.docker.backend.exe</code>）后，qB 与馒头默认走家宽，Docker 拉镜像稳定走代理；外网字幕/刮削已通过{' '}
              <code className="text-amber-200">docker-compose.proxy.yml</code> 显式走{' '}
              <code className="text-amber-200">host.docker.internal:10808</code>。如需显式指定拉镜像代理，按以下配置：
            </p>
            <ol className="list-decimal pl-5 space-y-1 text-[11px] leading-relaxed text-amber-100/85">
              <li>
                打开 <strong className="text-white">Docker Desktop → Settings → Resources → Proxies</strong>。
              </li>
              <li>
                上方 <strong className="text-white">Docker Desktop proxy</strong>（管拉镜像）选{' '}
                <strong className="text-white">Manual configuration</strong>：<strong className="text-white">Web Server (HTTP)</strong> 与{' '}
                <strong className="text-white">Secure Web Server (HTTPS)</strong> 均填{' '}
                <code className="rounded bg-black/35 px-1.5 py-0.5 text-emerald-300">http://127.0.0.1:10808</code>
                （拉镜像走 HTTPS，所以两栏都要填，协议头均为 <code className="text-emerald-300">http://</code>）；
                <strong className="text-white">Bypass</strong> 填{' '}
                <code className="rounded bg-black/35 px-1.5 py-0.5 text-slate-200">localhost,127.0.0.1,.local</code>。
              </li>
              <li>
                下方 <strong className="text-white">Containers proxy</strong>（管容器出站）选{' '}
                <strong className="text-emerald-300">No proxy</strong>，确保 qB 全端口直连，点{' '}
                <strong className="text-white">Apply &amp; restart</strong> 即可。
              </li>
            </ol>
          </div>
        </div>
      )}

      {/* Contextual Alert Banners (only shown when actionable) */}
      {st && st.qb_ok === false && (
        <div className="flex items-start gap-2.5 rounded-2xl border border-red-500/35 bg-red-500/10 px-4 py-3 text-xs text-red-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-400" />
          <div>
            <p className="font-semibold">qBittorrent 暂时无法连接</p>
            <p className="mt-0.5 text-red-200/80">为保护数据，刷流引擎本轮已自动跳过，不会修改任何记录或文件。</p>
          </div>
        </div>
      )}

      {st?.error && st.error_kind === 'throttle' && (
        <div className="flex items-center gap-2.5 rounded-2xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-xs text-amber-200">
          <Clock className="h-4 w-4 shrink-0 text-amber-400" />
          <span>
            馒头接口限流中
            {st.throttle?.left ? `（约 ${Math.ceil(st.throttle.left)} 秒后自动恢复）` : '（稍后自动恢复）'}
            ，已在刷流的种子与做种不受影响。
          </span>
        </div>
      )}

      {st?.error && st.error_kind !== 'throttle' && (
        <div className="flex items-center gap-2.5 rounded-2xl border border-red-500/35 bg-red-500/10 px-4 py-3 text-xs text-red-200">
          <AlertTriangle className="h-4 w-4 shrink-0 text-red-400" />
          <span>{st.error}</span>
        </div>
      )}

      {st?.daily_ul?.capped && (
        <div className="flex items-start gap-2.5 rounded-2xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-100">
          <Clock className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <div className="space-y-0.5">
            <p className="font-semibold">
              今日全机上传已达上限（{Number(st.daily_ul.today_gb ?? 0).toFixed(1)} / {st.daily_ul.limit_gb} GB）
            </p>
            <p className="text-amber-200/80">
              已自动将 qB 全局上传限速压至 1 KB/s（全部种子继续做种不掉时魔），明日 00:00 自动恢复；如需立刻放行，可在「策略」中调高或清零每日上传上限。
            </p>
          </div>
        </div>
      )}

      {enabled && st?.blocked && (
        <div className="flex items-center gap-2.5 rounded-2xl border border-amber-500/30 bg-amber-500/[0.08] px-4 py-2.5 text-xs text-amber-200">
          <Info className="h-4 w-4 shrink-0 text-amber-400" />
          <span>自动刷流暂未补种：{st.blocked}</span>
        </div>
      )}

      {/* Main Dashboard Card */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#111520]/90 p-5 shadow-lg shadow-black/25 space-y-5">
        {/* Top Row: Engine Control + Account/Traffic + Keepalive */}
        <div className="grid grid-cols-1 gap-3.5 lg:grid-cols-[minmax(0,3.6fr)_minmax(0,6.4fr)_minmax(0,2fr)]">
          {/* 1. Engine Control Card */}
          <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/80 p-4 flex flex-col justify-between gap-3">
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
                  <Flame className={cn('h-4 w-4', enabled ? 'text-amber-400' : 'text-slate-500')} />
                  自动刷流引擎
                </span>
                <div className="flex items-center gap-1.5">
                  {st?.config?.brush_mode === 'archive' && <Badge variant="primary">刷流并入库</Badge>}
                  <Badge variant={enabled ? 'ok' : 'muted'}>{enabled ? '自动运行中' : '已暂停'}</Badge>
                </div>
              </div>
              <p className="text-[11px] leading-relaxed text-slate-400">
                {enabled
                  ? st?.config?.brush_mode === 'archive'
                    ? `刷流并入库模式：自动抢首发免费种（并发 ${st?.config?.max_active ?? 3} 个），下完后立即按分区默认位置同盘零拷贝入库，qB 继续做种，盘满前自动暂停拉新。`
                    : `自动抢首发免费种（同时下载并发 ${st?.config?.max_active ?? 3} 个，下完转做种不占名额），红海低速自动换血，保种满 ${st?.config?.keep_hours ?? 24}h 自动清理。`
                  : `已暂停未完成下载${st?.paused_count ? `（${st.paused_count} 个）` : ''}，已下完的种子继续做种上传，不影响分享率。`}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                className="flex-1"
                variant={enabled ? 'secondary' : 'default'}
                disabled={toggleMut.isPending}
                onClick={() => toggleMut.mutate(!enabled)}
              >
                {enabled ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                {enabled ? '暂停自动刷流' : '开启自动刷流'}
              </Button>
              <Button
                size="sm"
                variant={showCfg ? 'secondary' : 'ghost'}
                onClick={() => {
                  setCfgDirty(false)
                  setShowCfg((v) => !v)
                }}
              >
                <Settings2 className="h-3.5 w-3.5" />
                策略
              </Button>
              <Button
                size="sm"
                variant={showQbTune ? 'secondary' : 'ghost'}
                title="体检并一键优化 qBittorrent 家宽刷流参数（上传算法/槽位/连接数/磁盘I/O）"
                onClick={() => setShowQbTune((v) => !v)}
              >
                <Gauge className="h-3.5 w-3.5" />
                qB 体检
              </Button>
            </div>
          </div>

          {/* 2. M-Team Site Account + Local Cumulative Traffic */}
          <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/80 p-4 flex flex-col justify-between gap-3">
            <div className="flex items-center justify-between gap-2 text-xs text-slate-400">
              <span className="font-medium text-slate-200">
                {acc ? `M-Team 账号 · ${acc.username || '已连接'}` : '本机 qB 累计流量'}
              </span>
              <div
                className="inline-flex rounded-lg border border-white/[0.08] bg-black/40 p-0.5 text-[10px]"
                title="切换流量显示单位（TB / GB / MB）"
              >
                {TRAFFIC_UNITS.map((u) => (
                  <button
                    key={u}
                    type="button"
                    onClick={() => selectUnit(u)}
                    className={cn(
                      'rounded-md px-1.5 py-0.5 font-semibold transition-all cursor-pointer',
                      trafficUnit === u ? 'bg-blue-500/25 text-blue-300' : 'text-slate-500 hover:text-slate-200',
                    )}
                  >
                    {u}
                  </button>
                ))}
              </div>
            </div>

            {acc ? (() => {
              const realHourly =
                acc.bonus_per_hour != null && Number.isFinite(Number(acc.bonus_per_hour))
                  ? Number(acc.bonus_per_hour)
                  : null
              const displayHourly = realHourly ?? Number(st?.bonus_summary?.hourly ?? 0)
              const displayDaily =
                realHourly != null ? Math.round(realHourly * 24) : Number(st?.bonus_summary?.daily ?? 0)
              return (
                <div className="grid grid-cols-2 items-start gap-x-3 gap-y-2.5 sm:grid-cols-5">
                  <button type="button" onClick={cycleUnit} className="text-left cursor-pointer group">
                    <div className="text-[11px] text-slate-500">站内分享率</div>
                    <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-emerald-300">
                      {Number(acc.ratio || 0).toFixed(2)}
                    </div>
                  </button>
                  <button type="button" onClick={cycleUnit} className="text-left cursor-pointer group">
                    <div className="text-[11px] text-slate-500">站内总上传</div>
                    <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-white group-hover:text-blue-300">
                      {fmtTrafficUnit(acc.uploaded, trafficUnit)}
                    </div>
                  </button>
                  <button type="button" onClick={cycleUnit} className="text-left cursor-pointer group">
                    <div className="text-[11px] text-slate-500">站内总下载</div>
                    <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-white group-hover:text-sky-300">
                      {fmtTrafficUnit(acc.downloaded, trafficUnit)}
                    </div>
                  </button>
                  <div>
                    <div className="text-[11px] text-slate-500">魔力值</div>
                    <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-amber-300">
                      {Math.round(acc.bonus || 0).toLocaleString()}
                    </div>
                  </div>
                  <div
                    title={
                      realHourly != null
                        ? `M-Team 站方实时每小时魔力产出（全机 ${st?.bonus_summary?.seeding_count ?? 0} 做种）`
                        : `按全机 ${st?.bonus_summary?.seeding_count ?? 0} 做种计算（站方接口暂未返回）`
                    }
                  >
                    <div className="text-[11px] text-slate-500">当前时魔</div>
                    <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-violet-300">
                      +{displayHourly.toFixed(1)}
                      <span className="ml-0.5 text-[11px] font-normal text-violet-300/80">/h</span>
                    </div>
                    <div className="tnum mt-0.5 text-[10px] text-slate-400 whitespace-nowrap">
                      ≈ +{displayDaily.toLocaleString()}/天
                    </div>
                  </div>
                </div>
              )
            })() : (
              <button type="button" onClick={cycleUnit} className="text-left cursor-pointer group">
                <div className="tnum text-lg font-bold text-white group-hover:text-blue-300">
                  ↑ {fmtTrafficUnit(qb?.alltime_ul, trafficUnit)}
                </div>
                <div className="tnum mt-0.5 text-xs text-slate-400">
                  ↓ {fmtTrafficUnit(qb?.alltime_dl, trafficUnit)} · 本次 ↑ {fmtTrafficUnit(qb?.session_ul, trafficUnit)}
                </div>
              </button>
            )}

            {acc && (
              <div className="tnum flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-2 text-[11px] text-slate-400">
                <span>
                  本机累计 ↑ {fmtTrafficUnit(qb?.alltime_ul, trafficUnit)} / ↓ {fmtTrafficUnit(qb?.alltime_dl, trafficUnit)}
                </span>
                <span>本次开机 ↑ {fmtTrafficUnit(qb?.session_ul, trafficUnit)}</span>
                <span>全机做种 {st?.bonus_summary?.seeding_count ?? 0}</span>
                {acc.ts ? (
                  // 站方计数本身有延迟（不是实时流水），把「这份数字什么时候读到」摊开，
                  // 用户就不用猜是页面没刷新还是站点没更新。
                  <span className="text-slate-500">
                    读取于 {new Date(acc.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false })}
                  </span>
                ) : null}
              </div>
            )}
          </div>

          {/* 3. M-Team Keepalive Login Card */}
          <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/80 p-3.5 flex flex-col justify-between gap-2.5">
            <div className="flex items-center justify-between gap-1.5 text-xs text-slate-400">
              <span className="font-medium text-slate-200 truncate">馒头防删号保活</span>
              <KeyRound className="h-3.5 w-3.5 shrink-0 text-blue-400" />
            </div>
            <div className="space-y-0.5 text-[11px]">
              <div className="text-slate-300 truncate" title={st?.mteam_login?.user || ''}>
                {st?.mteam_login?.user ? `账号：${st.mteam_login.user}` : '未配置自动保活账号'}
              </div>
              {st?.mteam_login?.last_ok ? (
                <div className="text-emerald-400/90 truncate" title={`上次成功：${st.mteam_login.last_ok}`}>
                  上次：{st.mteam_login.last_ok}
                </div>
              ) : st?.mteam_login?.last_error ? (
                <div className="text-amber-300 truncate" title={st.mteam_login.last_error}>
                  {st.mteam_login.last_error}
                </div>
              ) : (
                <div className="text-slate-500 truncate">每日自动登录防删号</div>
              )}
            </div>

            {st?.mteam_login?.need_code ? (
              <div className="flex items-center gap-1.5">
                <Input
                  value={loginCode}
                  onChange={(e) => setLoginCode(e.target.value)}
                  placeholder="6位邮箱验证码"
                  maxLength={6}
                  className="tnum h-7 text-xs"
                />
                <Button
                  size="xs"
                  disabled={codeMut.isPending || loginCode.trim().length < 6}
                  onClick={() => codeMut.mutate(loginCode.trim())}
                >
                  提交
                </Button>
              </div>
            ) : (
              <Button
                size="xs"
                variant="secondary"
                disabled={loginMut.isPending || st?.mteam_login?.busy || !st?.mteam_login?.configured}
                onClick={() => loginMut.mutate()}
              >
                {loginMut.isPending || st?.mteam_login?.busy ? '登录中…' : '立即保活登录'}
              </Button>
            )}
          </div>
        </div>

        {/* Collapsible qBittorrent Home-Broadband Tuning Panel (Module D) */}
        {showQbTune && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/[0.04] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Gauge className="h-4 w-4 text-emerald-400" />
                <span className="text-xs font-semibold text-emerald-200">qBittorrent 家宽刷流参数体检</span>
                {qbTuneQ.data?.ok && (
                  <Badge variant={qbTuneQ.data.need_tune ? 'warn' : 'ok'}>
                    {qbTuneQ.data.need_tune
                      ? `发现 ${qbTuneQ.data.need_tune} 项可优化（已达标 ${qbTuneQ.data.ok_count}/${qbTuneQ.data.total}）`
                      : `全部 ${qbTuneQ.data.total} 项已达标`}
                  </Badge>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={qbTuneQ.isFetching}
                  onClick={() => void qbTuneQ.refetch()}
                >
                  <RefreshCw className={cn('h-3 w-3', qbTuneQ.isFetching && 'animate-spin')} />
                  重新检测
                </Button>
                {qbTuneQ.data?.ok && (qbTuneQ.data.need_tune ?? 0) > 0 && (
                  <Button
                    size="xs"
                    disabled={qbTuneApplyMut.isPending}
                    onClick={() => qbTuneApplyMut.mutate(undefined)}
                  >
                    {qbTuneApplyMut.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
                    一键应用全部推荐项
                  </Button>
                )}
                <button
                  type="button"
                  onClick={() => setShowQbTune(false)}
                  className="text-slate-400 hover:text-white cursor-pointer"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            {qbTuneQ.isLoading ? (
              <div className="flex items-center gap-2 py-3 text-xs text-slate-400">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                正在读取 qBittorrent 当前设置…
              </div>
            ) : !qbTuneQ.data?.ok ? (
              <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-200">
                {qbTuneQ.data?.error || '无法读取 qB 设置，请确认 qBittorrent 已连接'}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                {(qbTuneQ.data.items || []).map((it) => (
                  <div
                    key={it.key}
                    className={cn(
                      'rounded-xl border px-3 py-2 text-xs space-y-1',
                      it.ok
                        ? 'border-white/[0.06] bg-[#0B0E16]/60'
                        : 'border-amber-500/30 bg-amber-500/[0.06]',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-slate-100">{it.label}</span>
                      <Badge variant={it.ok ? 'ok' : 'warn'}>{it.ok ? '已达标' : '建议优化'}</Badge>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] tnum">
                      <span className="text-slate-400">当前：</span>
                      <span className={it.ok ? 'text-emerald-300' : 'text-amber-200'}>{it.current_text}</span>
                      {!it.ok && (
                        <>
                          <span className="text-slate-500">→</span>
                          <span className="text-slate-400">推荐：</span>
                          <span className="font-medium text-emerald-300">{it.recommended_text}</span>
                        </>
                      )}
                    </div>
                    <p className="text-[10px] leading-relaxed text-slate-400">{it.reason}</p>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Clean Collapsible Strategy Panel (zero legacy clutter, preset-driven) */}
        {showCfg && (
          <div className="rounded-xl border border-blue-500/30 bg-blue-500/[0.04] p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-blue-400" />
                <span className="text-xs font-semibold text-blue-200">刷流策略设置</span>
                <span className="text-[11px] text-slate-400">（仅需调这几项，其余防封/死种/免费止损由引擎自动托管）</span>
              </div>
              <button
                type="button"
                onClick={() => {
                  setCfgDirty(false)
                  setShowCfg(false)
                }}
                className="text-slate-400 hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {/* Single-Layer Brush Mode Switcher: Upload vs Bonus */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-slate-200">选择刷流模式</span>
                <span className="text-[11px] text-slate-400">
                  全部严格 100% 免费 + 5 分钟免费止损，刷流专区与片库隔离（遇到喜欢的点「保留」即可入库）
                </span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {(
                  [
                    {
                      id: 'upload',
                      title: '刷上传（追新热种）',
                      badge: '拉分享率',
                      desc: '专追刚发布的免费热门新种抢上传流量；满保种时长、低上传或龟速占槽时自动循环换血腾空间',
                    },
                    {
                      id: 'bonus',
                      title: '刷时魔（挂魔力养老）',
                      badge: '高魔力',
                      desc: '专捞免费冷门老种赚每小时魔力；0 上传绝不删，未满磁盘配额持续加种，满盘后按下方策略执行',
                    },
                  ] as const
                ).map((opt) => {
                  const active = recycleGoal === opt.id
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => {
                        setCfgDirty(true)
                        setBrushMode('recycle')
                        setRecycleGoal(opt.id)
                      }}
                      className={cn(
                        'rounded-xl border px-3 py-2.5 text-left transition-colors cursor-pointer',
                        active
                          ? opt.id === 'bonus'
                            ? 'border-amber-400/50 bg-amber-500/15 ring-1 ring-amber-400/30'
                            : 'border-blue-400/50 bg-blue-500/15 ring-1 ring-blue-400/30'
                          : 'border-white/[0.08] bg-[#0B0E16]/70 hover:border-white/20',
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-white">{opt.title}</span>
                        <Badge variant={active ? (opt.id === 'bonus' ? 'warn' : 'primary') : 'muted'}>
                          {opt.badge}
                        </Badge>
                      </div>
                      <p className="mt-1 text-[11px] leading-relaxed text-slate-400">{opt.desc}</p>
                    </button>
                  )
                })}
              </div>
            </div>

            {/* 6 Clean Controls */}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 text-xs">
              <div className="space-y-1.5">
                <span className="text-slate-300">刷流分区</span>
                <div className="flex gap-2">
                  {(
                    [
                      { id: 'normal', label: '综合区' },
                      { id: 'adult', label: '成人区（大体积）' },
                    ] as const
                  ).map((m) => {
                    const active = modes.includes(m.id)
                    return (
                      <button
                        key={m.id}
                        type="button"
                        onClick={() => toggleMode(m.id)}
                        className={cn(
                          'flex-1 whitespace-nowrap rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                          active
                            ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                            : 'border-white/[0.08] bg-[#0B0E16]/70 text-slate-400 hover:text-slate-200',
                        )}
                      >
                        {m.label}
                      </button>
                    )
                  })}
                </div>
              </div>

              <label className="space-y-1">
                <span className="flex items-center justify-between text-slate-300">
                  <span>同时下载并发 (1~10)</span>
                  <span className="text-[10px] text-slate-500">
                    {brushMode === 'archive' ? '下完自动入库不占名额' : '下完转做种不占名额'}
                  </span>
                </span>
                <Input
                  type="number"
                  min={1}
                  max={10}
                  value={maxActive}
                  onChange={(e) => {
                    setCfgDirty(true)
                    setMaxActive(e.target.value)
                  }}
                  className="tnum h-8 text-xs"
                />
              </label>

              <label className="space-y-1">
                <span className="flex items-center justify-between text-slate-300">
                  <span>{brushMode === 'archive' ? '在途刷流配额占比 (5%~80%)' : '磁盘配额占比 (5%~80%)'}</span>
                  {quotaPreviewGb > 0 && (
                    <span className="tnum text-[10px] text-amber-300">≈ {quotaPreviewGb.toFixed(0)} GB</span>
                  )}
                </span>
                <Input
                  type="number"
                  min={5}
                  max={80}
                  value={quotaRatio}
                  onChange={(e) => {
                    setCfgDirty(true)
                    setQuotaRatio(e.target.value)
                  }}
                  className="tnum h-8 text-xs"
                />
              </label>

              <div className="space-y-1">
                <span className="text-slate-300">单种体积范围 (GB)</span>
                <div className="flex items-center gap-1.5">
                  <Input
                    type="number"
                    min={1}
                    value={sizeMin}
                    onChange={(e) => {
                      setCfgDirty(true)
                      setSizeMin(e.target.value)
                    }}
                    className="tnum h-8 text-xs"
                  />
                  <span className="text-slate-500">~</span>
                  <Input
                    type="number"
                    min={5}
                    value={sizeMax}
                    onChange={(e) => {
                      setCfgDirty(true)
                      setSizeMax(e.target.value)
                    }}
                    className="tnum h-8 text-xs"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <span className="flex items-center justify-between text-slate-300">
                  <span>{recycleGoal === 'bonus' ? '满盘后策略' : '保种满多久自动删 (小时)'}</span>
                  {recycleGoal === 'bonus' && (
                    <span className="text-[10px] text-amber-300">
                      {bonusFullAction === 'optimize' ? '仅遇 ≥1.5× 时魔才低换高' : '满配额后停拉新 · 一颗不删'}
                    </span>
                  )}
                </span>
                {recycleGoal === 'bonus' ? (
                  <div className="flex gap-1.5">
                    {(
                      [
                        { id: 'optimize', label: '自动优化（换更高时魔）' },
                        { id: 'stop', label: '停手养老（不删）' },
                      ] as const
                    ).map((act) => {
                      const active = bonusFullAction === act.id
                      return (
                        <button
                          key={act.id}
                          type="button"
                          onClick={() => {
                            setCfgDirty(true)
                            setBonusFullAction(act.id)
                          }}
                          className={cn(
                            'flex-1 whitespace-nowrap rounded-lg border px-2 py-1.5 text-[11px] font-medium transition-colors cursor-pointer',
                            active
                              ? 'border-amber-400/45 bg-amber-500/20 text-amber-200'
                              : 'border-white/[0.08] bg-[#0B0E16]/70 text-slate-400 hover:text-slate-200',
                          )}
                        >
                          {act.label}
                        </button>
                      )
                    })}
                  </div>
                ) : (
                  <div className="flex items-center gap-1.5">
                    <Input
                      type="number"
                      min={1}
                      max={720}
                      value={keepHours}
                      onChange={(e) => {
                        setCfgDirty(true)
                        setKeepHours(e.target.value)
                      }}
                      className="tnum h-8 w-20 text-xs"
                    />
                    {[12, 24, 48, 72].map((h) => (
                      <button
                        key={h}
                        type="button"
                        onClick={() => {
                          setCfgDirty(true)
                          setKeepHours(String(h))
                        }}
                        className={cn(
                          'rounded-md border px-2 py-1 text-[11px] tnum cursor-pointer',
                          Number(keepHours) === h
                            ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                            : 'border-white/[0.07] bg-white/[0.03] text-slate-400 hover:text-white',
                        )}
                      >
                        {h}h
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <label className="space-y-1">
                <span className="text-slate-300">刷流存盘</span>
                <select
                  value={defaultDisk}
                  onChange={(e) => {
                    setCfgDirty(true)
                    setDefaultDisk(e.target.value)
                  }}
                  className="h-8 w-full rounded-lg border border-white/[0.1] bg-[#0B0E16] px-2 text-xs text-slate-100 outline-none focus:border-blue-500/60"
                >
                  <option value="auto">自动挑盘</option>
                  {diskList.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.label || d.id.toUpperCase()} ({d.free_gb.toFixed(0)}G)
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {/* Daily Upload Cap (24h calendar day 00:00 reset) */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/70 px-3.5 py-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-slate-200">每日全机上传上限 (GB，0 = 不限)</span>
                    <span className="tnum text-[11px] text-slate-400">
                      今日已传 <strong className="text-emerald-300">{Number(st?.daily_ul?.today_gb ?? 0).toFixed(1)} GB</strong>
                      {Number(dailyUploadLimitGb) > 0 ? ` / ${Number(dailyUploadLimitGb)} GB` : ''}
                    </span>
                    {st?.daily_ul?.capped && <Badge variant="warn">已触发 1 KB/s 保护</Badge>}
                  </div>
                  <p className="text-[11px] text-slate-500">
                    按 24 小时自然日（00:00 重置）统计本机 qB 全机上传；达标后自动将上传限速压至 1 KB/s（保持做种不掉时魔），次日 00:00 自动恢复
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Input
                    type="number"
                    min={0}
                    max={100000}
                    value={dailyUploadLimitGb}
                    onChange={(e) => {
                      setCfgDirty(true)
                      setDailyUploadLimitGb(e.target.value)
                    }}
                    placeholder="0=不限"
                    className="tnum h-8 w-24 text-xs"
                  />
                  {[0, 100, 300, 500].map((gb) => (
                    <button
                      key={gb}
                      type="button"
                      onClick={() => {
                        setCfgDirty(true)
                        setDailyUploadLimitGb(String(gb))
                      }}
                      className={cn(
                        'rounded-md border px-2 py-1 text-[11px] tnum cursor-pointer',
                        Number(dailyUploadLimitGb) === gb
                          ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                          : 'border-white/[0.07] bg-white/[0.03] text-slate-400 hover:text-white',
                      )}
                    >
                      {gb === 0 ? '不限' : `${gb}G`}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Collapsible Advanced Engine Guardrails (clean by default, full control on expand) */}
            {(() => {
              const smartOnCount = [
                proxyGuard,
                uploadPrioEnabled,
                autoReannounce,
                upProtectDl,
                fastEvictStale,
              ].filter(Boolean).length
              return (
                <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/70 overflow-hidden text-xs">
                  <button
                    type="button"
                    onClick={() => setShowAdvCfg((v) => !v)}
                    className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left hover:bg-white/[0.03] transition-colors cursor-pointer"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Settings2 className="h-3.5 w-3.5 text-slate-400" />
                      <span className="font-medium text-slate-200">高级参数与智能护栏</span>
                      <Badge variant={smartOnCount >= 4 ? 'ok' : 'muted'}>
                        已启用 {smartOnCount}/5 项智能优化
                      </Badge>
                      {Number(brushDlLim) > 0 && (
                        <Badge variant="warn">单种限速 {brushDlLim} MB/s</Badge>
                      )}
                      {st?.up_protect_dl?.mode === 'protecting' && (
                        <Badge variant="primary">{st.up_protect_dl.summary}</Badge>
                      )}
                    </div>
                    <span className="inline-flex items-center gap-1 text-[11px] text-slate-400 shrink-0">
                      {showAdvCfg ? '收起' : '展开微调'}
                      {showAdvCfg ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                    </span>
                  </button>

                  {showAdvCfg && (
                    <div className="border-t border-white/[0.06] px-3.5 py-3 space-y-3">
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                        <label className="space-y-1">
                          <span className="text-slate-300">单种下载限速 (MB/s，0 = 不限)</span>
                          <Input
                            type="number"
                            min={0}
                            value={brushDlLim}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setBrushDlLim(e.target.value)
                            }}
                            placeholder="0=不限"
                            className="tnum h-8 text-xs"
                          />
                        </label>
                        <label className="space-y-1">
                          <span className="text-slate-300">家宽上行参考值 (Mbps，0 = 自动)</span>
                          <Input
                            type="number"
                            min={0}
                            max={10000}
                            value={uploadCapMbps}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setUploadCapMbps(e.target.value)
                            }}
                            className="tnum h-8 text-xs"
                            placeholder="0 = 自动"
                          />
                        </label>
                        <div className="space-y-1">
                          <span className="text-slate-300">时魔做种人数范围 (默认 10~50 人)</span>
                          <div className="flex items-center gap-1.5">
                            <Input
                              type="number"
                              min={1}
                              max={200}
                              value={bonusMinSeeders}
                              onChange={(e) => {
                                setCfgDirty(true)
                                setBonusMinSeeders(e.target.value)
                              }}
                              className="tnum h-8 text-xs"
                              title="最小做种人数（避开孤种/0速陷阱）"
                            />
                            <span className="text-slate-500">~</span>
                            <Input
                              type="number"
                              min={1}
                              max={500}
                              value={bonusMaxSeeders}
                              onChange={(e) => {
                                setCfgDirty(true)
                                setBonusMaxSeeders(e.target.value)
                              }}
                              className="tnum h-8 text-xs"
                              title="最大做种人数上限"
                            />
                          </div>
                        </div>
                        <label className="space-y-1">
                          <span className="text-slate-300">时魔老种门槛 (最小发布天数)</span>
                          <Input
                            type="number"
                            min={0}
                            max={365}
                            value={bonusMinAgeDays}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setBonusMinAgeDays(e.target.value)
                            }}
                            className="tnum h-8 text-xs"
                          />
                        </label>
                      </div>

                      <div className="space-y-2 border-t border-white/[0.06] pt-2.5">
                        <label className="flex items-center justify-between gap-3 cursor-pointer">
                          <div>
                            <div className="text-slate-200">代理出口自动保护（推荐国内家宽开启）</div>
                            <div className="text-[11px] text-slate-400">
                              检测到馒头 Tracker 走了非国内代理 IP 时自动暂停防风控，恢复直连后自动继续
                            </div>
                          </div>
                          <input
                            type="checkbox"
                            checked={proxyGuard}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setProxyGuard(e.target.checked)
                            }}
                            className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                          />
                        </label>

                        <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                          <div>
                            <div className="text-slate-200">刷流上传优先调度</div>
                            <div className="text-[11px] text-slate-400">
                              上行带宽紧张（≥75%）时优先保障刷流与高需求种，空闲时自动恢复全员不限速
                            </div>
                          </div>
                          <input
                            type="checkbox"
                            checked={uploadPrioEnabled}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setUploadPrioEnabled(e.target.checked)
                            }}
                            className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                          />
                        </label>

                        <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                          <div>
                            <div className="text-slate-200">首发 90s 与低速下载安全补汇报（Reannounce）</div>
                            <div className="text-[11px] text-slate-400">
                              新种首发连入 Peer 偏少或下载持续低速（每 20 分钟最多 1 次）时自动刷新 Peer 列表
                            </div>
                          </div>
                          <input
                            type="checkbox"
                            checked={autoReannounce}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setAutoReannounce(e.target.checked)
                            }}
                            className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                          />
                        </label>

                        <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                          <div>
                            <div className="text-slate-200">保上传下行自适应让路</div>
                            <div className="text-[11px] text-slate-400">
                              总上传高负载（≥65%）时给在途新种温和软限速，防机械盘卡顿与上行 ACK 拥塞
                            </div>
                          </div>
                          <input
                            type="checkbox"
                            checked={upProtectDl}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setUpProtectDl(e.target.checked)
                            }}
                            className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                          />
                        </label>

                        <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                          <div>
                            <div className="text-slate-200">无 Peer 提前换血与下载期红海/龟速止损（仅循环模式）</div>
                            <div className="text-[11px] text-slate-400">
                              做种无下载者持续 10 分钟，或下载中沦为红海 / 长期龟速（&lt;500 KB/s）持续 15 分钟自动腾槽拉新
                            </div>
                          </div>
                          <input
                            type="checkbox"
                            checked={fastEvictStale}
                            onChange={(e) => {
                              setCfgDirty(true)
                              setFastEvictStale(e.target.checked)
                            }}
                            className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                          />
                        </label>
                      </div>
                    </div>
                  )}
                </div>
              )
            })()}

            <div className="flex justify-end gap-2 pt-1">
              <Button
                size="xs"
                variant="ghost"
                onClick={() => {
                  setCfgDirty(false)
                  setShowCfg(false)
                }}
              >
                取消
              </Button>
              <Button size="xs" disabled={saveCfgMut.isPending} onClick={() => saveCfgMut.mutate()}>
                {saveCfgMut.isPending ? '保存中…' : '保存策略'}
              </Button>
            </div>
          </div>
        )}

        {/* Speeds + Global Limit + Disk Quota */}
        <div className="grid grid-cols-1 gap-3.5 lg:grid-cols-12">
          {/* Live Speeds */}
          <div className="lg:col-span-4 grid grid-cols-2 gap-3">
            <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5">
              <div className="flex items-center gap-1.5 text-xs text-slate-400">
                <ArrowDown className="h-3.5 w-3.5 text-blue-400" />
                实时下载
              </div>
              <div className="tnum mt-1.5 text-lg font-bold text-white">{fmtSpeed(qb?.dl_speed)}</div>
              <div className="tnum mt-1 text-[11px] text-slate-500">
                刷流 {fmtSpeed(qb?.brush_dl_speed)} · 限速 {qb?.dl_limit ? `${(qb.dl_limit / 1048576).toFixed(1)}M` : '不限'}
              </div>
            </div>
            <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5">
              <div className="flex items-center gap-1.5 text-xs text-slate-400">
                <ArrowUp className="h-3.5 w-3.5 text-emerald-400" />
                实时上传
              </div>
              <div className="tnum mt-1.5 text-lg font-bold text-emerald-300">{fmtSpeed(qb?.up_speed)}</div>
              <div className="tnum mt-1 text-[11px] text-slate-500">
                刷流 {fmtSpeed(qb?.brush_up_speed)} · 限速 {qb?.up_limit ? `${(qb.up_limit / 1048576).toFixed(qb.up_limit < 104857 ? 3 : 1)}M` : '不限'}
                {Number(st?.daily_ul?.limit_gb ?? 0) > 0 && (
                  <span className={cn('ml-1.5', st?.daily_ul?.capped ? 'text-amber-300 font-medium' : 'text-slate-400')}>
                    · 今日 {Number(st?.daily_ul?.today_gb ?? 0).toFixed(1)}/{st?.daily_ul?.limit_gb}G
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* qB Global Limit */}
          <div className="lg:col-span-5 rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
                <Gauge className="h-3.5 w-3.5 text-blue-400" />
                qB 全局限速（留空或 0 = 不限）
              </span>
              <span className="tnum text-[11px] text-slate-500">
                连接 {qb?.conns ?? 0} · 做种 {qb?.seeding ?? 0} · 下载 {qb?.downloading ?? 0}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex items-center gap-1">
                <span className="text-[11px] text-blue-300">下</span>
                <Input
                  type="number"
                  min={0}
                  max={2000}
                  step="0.5"
                  value={dlLim}
                  onChange={(e) => {
                    setDlLim(e.target.value)
                    setLimDirty(true)
                  }}
                  placeholder="不限"
                  className="tnum h-7 w-20 text-xs rounded-lg"
                />
              </div>
              <div className="flex items-center gap-1">
                <span className="text-[11px] text-emerald-300">上</span>
                <Input
                  type="number"
                  min={0}
                  max={2000}
                  step="0.5"
                  value={upLim}
                  onChange={(e) => {
                    setUpLim(e.target.value)
                    setLimDirty(true)
                  }}
                  placeholder="不限"
                  className="tnum h-7 w-20 text-xs rounded-lg"
                />
                <span className="text-[11px] text-slate-500">MB/s</span>
              </div>
              <Button size="xs" disabled={limMut.isPending} onClick={applyLimits}>
                应用
              </Button>
              <Button
                size="xs"
                variant="ghost"
                disabled={limMut.isPending}
                onClick={() => {
                  setDlLim('')
                  setUpLim('')
                  setLimDirty(false)
                  limMut.mutate({ dl_mbps: 0, up_mbps: 0 })
                }}
              >
                不限
              </Button>
            </div>
          </div>

          {/* Per-Disk Brush Quota */}
          <div className="lg:col-span-3 rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
                <HardDrive className="h-3.5 w-3.5 text-amber-400" />
                刷流磁盘配额
              </span>
              <span className="tnum text-[11px] text-slate-500">
                占比 {Math.round((st?.config?.quota_ratio ?? 0.1) * 100)}%
              </span>
            </div>
            {disks.length > 0 ? (
              <div className="mt-2 space-y-2">
                {disks.map((dk) => {
                  const pct = dk.quota > 0 ? Math.min(100, (dk.used / dk.quota) * 100) : 0
                  const leftBytes = Math.max(0, dk.quota - dk.used)
                  return (
                    <div key={dk.id} className="tnum text-[11px]">
                      <div className="flex justify-between text-slate-300">
                        <span className="font-medium">{dk.id.toUpperCase()}</span>
                        <span>
                          {fmtBytes(dk.used)} / {fmtBytes(dk.quota)}
                        </span>
                      </div>
                      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-white/[0.08]">
                        <div
                          className={cn(
                            'h-full rounded-full transition-all',
                            pct > 90 ? 'bg-red-400' : pct > 70 ? 'bg-amber-400' : 'bg-emerald-400',
                          )}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                      <div className="mt-0.5 text-[10px] text-slate-500">可再放约 {fmtBytes(leftBytes)}</div>
                    </div>
                  )
                })}
              </div>
            ) : (
              <p className="mt-2 text-xs text-slate-500">暂无在线存储盘</p>
            )}
          </div>
        </div>

        {/* Fixed Real-time SVG Speed History */}
        <SpeedChart hist={st?.speed_hist || []} />
      </section>

      {/* Active Brush Tasks */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-white">正在刷流 ({items.length})</h3>
            {items.length > 0 && (
              <span className="tnum text-xs text-emerald-400">
                刷流累计 ↑ {fmtBytes(st?.uploaded_total)}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              size="xs"
              variant="ghost"
              disabled={gcPreviewMut.isPending}
              onClick={() => gcPreviewMut.mutate()}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              {gcPreviewMut.isPending ? '检查中…' : '对账/清残留'}
            </Button>
            <Button size="xs" variant="secondary" disabled={cleanMut.isPending} onClick={() => cleanMut.mutate()}>
              {cleanMut.isPending ? '清理中…' : '清理到期'}
            </Button>
          </div>
        </div>

        {/* GC Preview Bar */}
        {gcPreview && (
          <div className="rounded-xl border border-amber-500/30 bg-amber-500/[0.06] p-3.5 text-xs space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="font-semibold text-amber-200">
                对账预览：失控待回纳 {gcPreview.synced || 0} 条 · 失效记录 {gcPreview.dropped?.length || 0} 条 · 磁盘孤儿残留{' '}
                {gcPreview.orphans?.length || 0} 项
                {gcPreview.orphans && gcPreview.orphans.length > 0
                  ? `（可释放 ${fmtBytes(gcPreview.orphans.reduce((s, o) => s + (o.size || 0), 0))}）`
                  : ''}
              </div>
              <div className="flex items-center gap-1.5">
                {((gcPreview.orphans?.length || 0) > 0 ||
                  (gcPreview.dropped?.length || 0) > 0 ||
                  (gcPreview.synced || 0) > 0) && (
                  <Button size="xs" variant="danger" disabled={gcRunMut.isPending} onClick={() => gcRunMut.mutate()}>
                    {gcRunMut.isPending ? '清理中…' : '确认执行清理'}
                  </Button>
                )}
                <Button size="xs" variant="ghost" onClick={() => setGcPreview(null)}>
                  关闭
                </Button>
              </div>
            </div>
            {gcPreview.offline ? (
              <p className="text-amber-300">注意：有 {gcPreview.offline} 块盘当前离线未扫描。</p>
            ) : null}
          </div>
        )}

        {items.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            当前没有刷流任务 — 开启顶部「自动刷流」，或直接从下方免费候选池点选加入
          </div>
        ) : (
          <div className="space-y-2.5">
            {items.map((it) => {
              const pct = clampPct(it.progress)
              const pickingKeep = keepTargetHash === it.hash
              const freeLeft = it.free_left_h
              const meta = metaMap[it.name]
              const parsed = parseTorrentTags(it.name)
              const adultParsed =
                it.mode === 'adult' ? parseAdultTags({ name: it.name, code: meta?.jav_code }) : null
              const resLabel = parsed.res
                ? parsed.res.toUpperCase()
                : adultParsed?.res
                  ? adultParsed.res.toUpperCase()
                  : undefined
              const videoSpecs = [parsed.hdr, parsed.source, parsed.codec, parsed.audio]
                .filter((v): v is NonNullable<typeof v> => Boolean(v))
                .slice(0, 3)
              const hasSub = adultParsed
                ? adultParsed.hasSub
                : /(?:中字|中文|国语|國語|简中|繁中|双语|雙語|字幕|\bchs\b|\bcht\b|\bzh\b)/i.test(
                    it.name || '',
                  )
              return (
                <div
                  key={it.hash}
                  className="rounded-2xl border border-white/[0.07] bg-[#111520]/85 p-4 space-y-2.5"
                >
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                    <div className="flex min-w-0 flex-1 items-start gap-3">
                      {meta?.poster && (
                        <button
                          type="button"
                          onClick={() => openTmdbDetail(meta)}
                          className="h-20 w-14 shrink-0 overflow-hidden rounded-lg border border-white/15 bg-[#0B0E16] shadow cursor-pointer"
                          title="查看 TMDB 详情，判断是否值得保留入库"
                        >
                          <img
                            src={posterUrl(meta.poster, 'w185')}
                            alt={meta.title}
                            className="h-full w-full object-cover"
                          />
                        </button>
                      )}
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {renderActiveBadge(it)}
                          {it.mode === 'adult' ? (
                            <span className="rounded-md border border-pink-500/35 bg-pink-500/15 px-1.5 py-0.5 text-[11px] font-medium text-pink-200">
                              {adultParsed?.isUncensored ? `成人 · ${adultParsed.mosaic}` : '成人区'}
                            </span>
                          ) : (
                            <Badge variant="muted">综合区</Badge>
                          )}
                          {resLabel && (
                            <span
                              className={cn(
                                'rounded-md border px-1.5 py-0.5 text-[11px] font-semibold',
                                resLabel === '4K'
                                  ? 'border-blue-400/45 bg-blue-500/20 text-blue-200'
                                  : 'border-white/10 bg-white/[0.06] text-slate-200',
                              )}
                            >
                              {resLabel}
                            </span>
                          )}
                          {videoSpecs.map((spec) => (
                            <span
                              key={spec}
                              className="rounded-md border border-violet-400/30 bg-violet-500/12 px-1.5 py-0.5 text-[10px] font-medium text-violet-200"
                            >
                              {spec}
                            </span>
                          ))}
                          {hasSub && <Badge variant="ok">中字</Badge>}
                          {meta?.jav_code && <Badge variant="primary">JAV · {meta.jav_code}</Badge>}
                          <Badge variant="muted">{it.by === 'auto' ? '自动' : '手动'}</Badge>
                          {it.disk && <Badge variant="muted">{it.disk.toUpperCase()}</Badge>}
                          {freeLeft != null && (
                            <span
                              className={cn(
                                'tnum text-[11px] font-medium',
                                freeLeft <= 0 ? 'text-red-400' : freeLeft < 2 ? 'text-amber-300' : 'text-amber-200/80',
                              )}
                            >
                              {freeLeft <= 0 ? '免费期已结束' : `免费剩 ${freeLeft.toFixed(1)}h`}
                            </span>
                          )}
                        </div>

                        {meta?.title && (
                          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                            <button
                              type="button"
                              onClick={() => openTmdbDetail(meta)}
                              className="inline-flex items-center gap-1 rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-indigo-200 hover:bg-indigo-500/20 cursor-pointer"
                            >
                              <Film className="h-3 w-3 text-indigo-400" />
                              <span className="font-medium">
                                {meta.title}
                                {meta.year ? ` (${meta.year})` : ''}
                              </span>
                            </button>
                            {meta.vote ? (
                              <span className="tnum inline-flex items-center gap-0.5 font-semibold text-amber-300">
                                <Star className="h-3 w-3 fill-amber-400" />
                                {Number(meta.vote).toFixed(1)}
                              </span>
                            ) : null}
                            {meta.in_lib && <Badge variant="ok">已在片库</Badge>}
                          </div>
                        )}

                        <p className="text-sm font-medium text-slate-100 break-all">{it.name}</p>
                        {meta?.overview && (
                          <p className="line-clamp-1 text-xs text-slate-400">{meta.overview}</p>
                        )}

                        {/* Visual progress bar */}
                        <div className="flex items-center gap-2.5">
                          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/[0.07]">
                            <div
                              className={cn(
                                'h-full rounded-full transition-all',
                                it.hold === 'free_over'
                                  ? 'bg-red-400'
                                  : it.paused
                                    ? 'bg-amber-400'
                                    : pct >= 99.9
                                      ? 'bg-emerald-400'
                                      : 'bg-blue-400',
                              )}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="tnum w-12 text-right text-xs font-semibold text-slate-200">
                            {pct.toFixed(1)}%
                          </span>
                        </div>

                        <div className="tnum flex flex-wrap items-center gap-x-3.5 gap-y-1 text-xs text-slate-400">
                          <span>{fmtBytes(it.size)}</span>
                          <span className="text-emerald-400">
                            ↑ {fmtBytes(it.uploaded)}
                            {it.upspeed ? ` (${fmtSpeed(it.upspeed)})` : ''}
                          </span>
                          <span>分享率 {Number(it.ratio || 0).toFixed(2)}</span>
                          {it.dlspeed ? <span className="text-blue-300">↓ {fmtSpeed(it.dlspeed)}</span> : null}
                          {pct >= 99.9 && (
                            <span className="text-slate-400">
                              {st?.config?.brush_mode === 'archive'
                                ? '已下完 · 等待自动入库'
                                : `已做种 ${Number(it.seeding_h || 0).toFixed(1)}h / ${it.keep_hours ?? 24}h`}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 shrink-0">
                      <Button
                        size="xs"
                        variant="secondary"
                        title="解析种子内文件列表、预览图片或调整下载文件"
                        onClick={() =>
                          setParseTarget({
                            url: `qbtorrent:${it.hash}`,
                            title: it.name,
                            cat_key:
                              it.mode === 'adult'
                                ? 'adult'
                                : meta?.kind === 'tv'
                                  ? 'tv'
                                  : meta?.kind === 'movie'
                                    ? 'movies'
                                    : undefined,
                            meta,
                            isExistingQb: true,
                          })
                        }
                      >
                        <ListChecks className="h-3.5 w-3.5" />
                        解析文件
                      </Button>
                      <Button
                        size="xs"
                        variant={pickingKeep ? 'default' : 'secondary'}
                        disabled={keepMut.isPending}
                        onClick={() => setKeepTargetHash(pickingKeep ? null : it.hash)}
                      >
                        <BookmarkCheck className="h-3.5 w-3.5 text-emerald-400" />
                        保留入库
                      </Button>
                      <Button
                        size="xs"
                        variant="danger"
                        disabled={dropMut.isPending}
                        onClick={() => setDropHash(it.hash)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        放弃
                      </Button>
                    </div>
                  </div>

                  {/* Inline Category Picker for Keep-to-Library */}
                  {pickingKeep && (
                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/[0.07] px-3 py-2 text-xs">
                      <span className="inline-flex items-center gap-1 text-emerald-200">
                        <FolderInput className="h-3.5 w-3.5" />
                        选择入库分类（同盘秒级移出刷流区，下完自动入库）：
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {cats.map((cat) => (
                          <Button
                            key={cat}
                            size="xs"
                            variant="secondary"
                            disabled={keepMut.isPending}
                            onClick={() => keepMut.mutate({ hash: it.hash, cat })}
                          >
                            {cat}
                          </Button>
                        ))}
                        <Button size="xs" variant="ghost" onClick={() => setKeepTargetHash(null)}>
                          取消
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </section>

      {/* Kept / Promoted-to-Library Queue */}
      {keeps.length > 0 && (
        <section className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-white">已保留 · 转正入库队列 ({keeps.length})</h3>
            <span className="text-[11px] text-slate-500">已脱离刷流规则，下完后自动整理入片库</span>
          </div>
          <div className="space-y-2">
            {keeps.map((kp) => {
              const meta = KEEP_STATE_META[kp.state] || { label: kp.state, variant: 'muted' as const }
              const pct = clampPct(kp.progress)
              return (
                <div
                  key={kp.hash}
                  className="flex flex-col gap-2 rounded-2xl border border-emerald-500/20 bg-[#111520]/80 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={meta.variant}>{meta.label}</Badge>
                      {kp.auto_archive && <Badge variant="primary">自动入库</Badge>}
                      <Badge variant="muted">分类：{kp.cat}</Badge>
                      {kp.size ? <span className="tnum text-[11px] text-slate-400">{fmtBytes(kp.size)}</span> : null}
                      {kp.state === 'downloading' && (
                        <span className="tnum text-[11px] text-blue-300">下载 {pct.toFixed(1)}%</span>
                      )}
                    </div>
                    <p className="text-xs font-medium text-slate-200 break-all">{kp.name || kp.hash}</p>
                    {kp.error && <p className="text-[11px] text-red-300">{kp.error}</p>}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {kp.state === 'failed' && (
                      <Button
                        size="xs"
                        variant="secondary"
                        disabled={keepMut.isPending}
                        onClick={() => keepMut.mutate({ hash: kp.hash, cat: kp.cat })}
                      >
                        重试移出
                      </Button>
                    )}
                    <Button
                      size="xs"
                      variant="ghost"
                      disabled={unkeepMut.isPending}
                      onClick={() => unkeepMut.mutate(kp.hash)}
                    >
                      移出记录
                    </Button>
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      )}

      {/* Candidate Pool */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-white">免费候选池 ({visibleRows.length})</h3>
              {metaLoading && (
                <span className="inline-flex items-center gap-1 text-[11px] text-indigo-300">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  TMDB 识别中…
                </span>
              )}
              {hiddenInBrushCount > 0 && (
                <button
                  type="button"
                  onClick={() => setShowInBrush((v) => !v)}
                  className="text-[11px] text-slate-400 hover:text-slate-200 underline decoration-dotted cursor-pointer"
                >
                  {showInBrush ? `隐藏 ${hiddenInBrushCount} 个刷流中` : `已隐藏 ${hiddenInBrushCount} 个刷流中`}
                </button>
              )}
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              综合区自动识别 TMDB 海报与评分，成人区仅识别番号（JavBus），无番号资源原样展示
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {/* Scope toggle: All Free vs Strict High-Yield Brush */}
            <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16]/80 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setPoolScope('all')}
                className={cn(
                  'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                  poolScope === 'all' ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-slate-200',
                )}
              >
                全部免费 ({rawRows.length})
              </button>
              <button
                type="button"
                onClick={() => setPoolScope('strict')}
                className={cn(
                  'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                  poolScope === 'strict' ? 'bg-amber-500/80 text-white' : 'text-slate-400 hover:text-slate-200',
                )}
              >
                刷流优选 ({strictCount})
              </button>
            </div>

            {(
              [
                { id: 'all', label: '全部分区' },
                { id: 'normal', label: '综合' },
                { id: 'adult', label: '成人' },
              ] as const
            ).map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => setModeFilter(f.id)}
                className={cn(
                  'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                  modeFilter === f.id
                    ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                    : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                )}
              >
                {f.label}
              </button>
            ))}

            <button
              type="button"
              onClick={() => setOnlyFit((v) => !v)}
              className={cn(
                'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                onlyFit
                  ? 'border-emerald-400/40 bg-emerald-500/20 text-emerald-200'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
              )}
            >
              仅看放得下
            </button>

            <button
              type="button"
              onClick={() => setCandOnlySub((v) => !v)}
              className={cn(
                'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                candOnlySub
                  ? 'border-emerald-400/40 bg-emerald-500/20 text-emerald-200'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
              )}
            >
              仅中字
            </button>

            <button
              type="button"
              onClick={() => setCandOnly4k((v) => !v)}
              className={cn(
                'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                candOnly4k
                  ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
              )}
            >
              仅 4K
            </button>

            {modeFilter === 'adult' &&
              (['all', '有码', '无码', 'H-动漫', '写真'] as const).map((sc) => (
                <button
                  key={`ac-${sc}`}
                  type="button"
                  onClick={() => setCandSubCat(sc)}
                  className={cn(
                    'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
                    candSubCat === sc
                      ? 'border-pink-400/45 bg-pink-500/20 text-pink-200'
                      : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                  )}
                >
                  {sc === 'all' ? '全成人' : sc}
                </button>
              ))}

            {modeFilter === 'normal' &&
              (['all', '电影', '剧集', '动漫'] as const).map((sc) => (
                <button
                  key={`nc-${sc}`}
                  type="button"
                  onClick={() => setCandSubCat(sc)}
                  className={cn(
                    'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
                    candSubCat === sc
                      ? 'border-indigo-400/45 bg-indigo-500/20 text-indigo-200'
                      : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                  )}
                >
                  {sc === 'all' ? '全综合' : sc}
                </button>
              ))}

            <select
              value={candSort}
              onChange={(e) => setCandSort(e.target.value as typeof candSort)}
              className="h-7 rounded-lg border border-white/[0.08] bg-[#111520] px-2 text-xs text-slate-200 outline-none focus:border-blue-500/60"
            >
              <option value="score">刷流优选</option>
              <option value="newest">最新发布</option>
              <option value="seeders">做种最多</option>
              <option value="size">体积最大</option>
            </select>

            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
              <Input
                value={candSearch}
                onChange={(e) => setCandSearch(e.target.value)}
                placeholder="筛选免费片名…"
                className="h-7 w-32 sm:w-40 pl-7 pr-6 text-xs rounded-lg"
              />
              {candSearch && (
                <button
                  type="button"
                  onClick={() => setCandSearch('')}
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-white cursor-pointer"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>

            <Button
              size="xs"
              variant="secondary"
              disabled={candQ.isFetching}
              onClick={() =>
                qc.fetchQuery({ queryKey: ['brush-candidates'], queryFn: () => api.brushCandidates(true, true) })
              }
            >
              <RefreshCw className={cn('h-3.5 w-3.5', candQ.isFetching && 'animate-spin')} />
              刷新候选
            </Button>
          </div>
        </div>

        {candQ.isLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-16" />
            <Skeleton className="h-16" />
          </div>
        ) : candQ.isError ? (
          <div className="rounded-2xl border border-amber-500/30 bg-amber-500/[0.07] py-6 px-4 text-center text-xs text-amber-200">
            {(candQ.error as Error)?.message || '候选池加载失败，请稍后刷新'}
          </div>
        ) : visibleRows.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            {rawRows.length > 0 ? '没有符合当前筛选条件的免费候选种' : '暂无符合策略条件的免费候选种'}
          </div>
        ) : (
          <div className="space-y-2">
            {displayedCandidates.map((c) => {
              const isAdding = addingTid === c.tid
              const already = c._inBrush
              const noRoom = !already && c.fit === false
              const meta = metaMap[c.name]
              const parsed = parseTorrentTags(c.name)
              const resLabel =
                c.res === '2160p'
                  ? '4K'
                  : c.res === '1080p'
                    ? '1080P'
                    : c.res === '720p'
                      ? '720P'
                      : parsed.res
                        ? parsed.res.toUpperCase()
                        : undefined
              const videoSpecs = [parsed.hdr, parsed.source, parsed.codec, parsed.audio].filter(
                (v): v is NonNullable<typeof v> => Boolean(v),
              ).slice(0, 3)
              return (
                <div
                  key={c.tid}
                  className={cn(
                    'flex flex-col gap-3 rounded-2xl border p-4 sm:flex-row sm:items-center sm:justify-between transition-colors',
                    already
                      ? 'border-emerald-500/20 bg-emerald-500/[0.04] opacity-75'
                      : noRoom
                        ? 'border-white/[0.05] bg-[#111520]/60'
                        : 'border-white/[0.07] bg-[#111520]/85 hover:border-white/[0.14]',
                  )}
                >
                  <div className="flex min-w-0 flex-1 items-start gap-3">
                    {meta?.poster && (
                      <button
                        type="button"
                        onClick={() => openTmdbDetail(meta)}
                        className="h-20 w-14 shrink-0 overflow-hidden rounded-lg border border-white/15 bg-[#0B0E16] shadow cursor-pointer"
                        title="查看 TMDB 详情"
                      >
                        <img
                          src={posterUrl(meta.poster, 'w185')}
                          alt={meta.title}
                          loading="lazy"
                          className="h-full w-full object-cover"
                        />
                      </button>
                    )}

                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {c.strict !== false ? (
                          <Badge variant={c.score >= 2 ? 'ok' : 'primary'} className="tnum">
                            刷流优选 {c.score.toFixed(1)}
                          </Badge>
                        ) : (
                          <Badge variant="muted" className="tnum">
                            评分 {c.score.toFixed(1)}
                          </Badge>
                        )}
                        {c.discount && <Badge variant="warn">{c.discount}</Badge>}
                        {c.mode === 'adult' ? (
                          <span className="rounded-md border border-pink-500/35 bg-pink-500/15 px-1.5 py-0.5 text-[11px] font-medium text-pink-200">
                            {c.adult_tag ? `成人 · ${c.adult_tag}` : '成人'}
                          </span>
                        ) : (
                          <Badge variant="muted">{c.cat_label || '综合'}</Badge>
                        )}
                        {resLabel && (
                          <span
                            className={cn(
                              'rounded-md border px-1.5 py-0.5 text-[11px] font-semibold',
                              resLabel === '4K'
                                ? 'border-blue-400/45 bg-blue-500/20 text-blue-200'
                                : 'border-white/10 bg-white/[0.06] text-slate-200',
                            )}
                          >
                            {resLabel}
                          </span>
                        )}
                        {videoSpecs.map((spec) => (
                          <span
                            key={spec}
                            className="rounded-md border border-violet-400/30 bg-violet-500/12 px-1.5 py-0.5 text-[10px] font-medium text-violet-200"
                          >
                            {spec}
                          </span>
                        ))}
                        {(c.sub_label || c.sub_zh) && (
                          <Badge variant="ok">{c.sub_label || '中字'}</Badge>
                        )}
                        {(c.labels || []).slice(0, 3).map((lb) => (
                          <span
                            key={lb}
                            className="rounded-md border border-amber-400/30 bg-amber-500/12 px-1.5 py-0.5 text-[10px] font-medium text-amber-200"
                          >
                            {lb}
                          </span>
                        ))}
                        {meta?.jav_code && <Badge variant="primary">JAV · {meta.jav_code}</Badge>}
                        <Badge variant="muted" className="tnum">
                          {c.size_gb.toFixed(1)} GB
                        </Badge>
                        <span className="tnum text-xs text-emerald-400">做种 {c.seeders}</span>
                        <span className="tnum text-xs text-blue-300">下载 {c.leechers}</span>
                        {c.age_h != null && <span className="tnum text-xs text-slate-400">发布 {c.age_h.toFixed(1)}h</span>}
                        {c.free_left_h != null && (
                          <span className="tnum text-xs text-amber-300">免费剩 {c.free_left_h.toFixed(1)}h</span>
                        )}
                        {c.why && c.why !== '常规' && c.why !== '免费影视' && <Badge variant="primary">{c.why}</Badge>}
                      </div>

                      {meta?.title && (
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                          <button
                            type="button"
                            onClick={() => openTmdbDetail(meta)}
                            className="inline-flex items-center gap-1 rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-indigo-200 hover:bg-indigo-500/20 cursor-pointer"
                          >
                            <Film className="h-3 w-3 text-indigo-400" />
                            <span className="font-medium">
                              {meta.title}
                              {meta.year ? ` (${meta.year})` : ''}
                            </span>
                          </button>
                          {meta.vote ? (
                            <span className="tnum inline-flex items-center gap-0.5 font-semibold text-amber-300">
                              <Star className="h-3 w-3 fill-amber-400" />
                              {Number(meta.vote).toFixed(1)}
                            </span>
                          ) : null}
                          {meta.in_lib && <Badge variant="ok">已在片库</Badge>}
                        </div>
                      )}

                      <p className="text-sm font-medium text-slate-100 break-all">{c.name}</p>
                      {(meta?.overview || c.small_descr) && (
                        <p className="line-clamp-1 text-xs text-slate-400">{meta?.overview || c.small_descr}</p>
                      )}
                      {noRoom && c.quota_left_gb != null && (
                        <p className="tnum text-[11px] text-amber-300/90">
                          配额不足：当前仅剩约 {c.quota_left_gb.toFixed(1)} GB（可在顶部「策略」调大配额占比，或先放弃旧种）
                        </p>
                      )}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    <Button
                      size="sm"
                      variant="outline"
                      className="border-emerald-500/35 text-emerald-200 hover:bg-emerald-500/15"
                      title="下载并整理入片库（选盘与分类，不走刷流隔离目录）"
                      onClick={() => {
                        const row: SearchRow = {
                          title: c.name,
                          url: `mteam:${c.tid}`,
                          source: c.mode === 'adult' ? '馒头·成人' : '馒头',
                          size: `${c.size_gb.toFixed(1)} GB`,
                          size_bytes: c.size,
                          seeders: c.seeders,
                          leechers: c.leechers,
                          free: true,
                          discount: c.discount,
                          cat_key:
                            c.cat_key ||
                            (c.mode === 'adult'
                              ? 'adult'
                              : meta?.kind === 'tv'
                                ? 'tv'
                                : meta?.kind === 'movie'
                                  ? 'movies'
                                  : 'other'),
                          cat_path: c.cat_path,
                          adult: c.mode === 'adult',
                          adult_tag: c.adult_tag,
                          small_descr: c.small_descr,
                          sub_zh: Boolean(c.sub_zh),
                          sub_label: c.sub_label,
                          labels: c.labels,
                        }
                        setSaveRows([row])
                      }}
                    >
                      <Download className="h-3.5 w-3.5" />
                      下载入库
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      title="解析种子内文件列表，可预览图片或选集直接下载入库"
                      onClick={() => {
                        const existingHash = activeHashByTid.get(String(c.tid))
                        setParseTarget({
                          url: existingHash ? `qbtorrent:${existingHash}` : `mteam:${c.tid}`,
                          title: c.name,
                          cat_key:
                            c.mode === 'adult'
                              ? 'adult'
                              : meta?.kind === 'tv'
                                ? 'tv'
                                : meta?.kind === 'movie'
                                  ? 'movies'
                                  : undefined,
                          meta,
                          isExistingQb: Boolean(existingHash),
                        })
                      }}
                    >
                      <ListChecks className="h-3.5 w-3.5" />
                      解析文件
                    </Button>
                    {already ? (
                      <Button size="sm" variant="ghost" disabled className="shrink-0 text-emerald-400">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        已在刷流
                      </Button>
                    ) : (
                      <Button
                        size="sm"
                        variant={noRoom ? 'secondary' : 'default'}
                        disabled={Boolean(addingTid) || noRoom}
                        title={noRoom ? '当前磁盘刷流配额放不下，请先调大配额或放弃旧种' : '立即加入刷流队列'}
                        className="shrink-0"
                        onClick={() => addMut.mutate({ tid: c.tid, mode: c.mode })}
                      >
                        {isAdding ? (
                          <>
                            <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                            加入中…
                          </>
                        ) : noRoom ? (
                          '配额不足'
                        ) : (
                          <>
                            <Plus className="h-3.5 w-3.5" />
                            加入刷流
                          </>
                        )}
                      </Button>
                    )}
                  </div>
                </div>
              )
            })}

            {/* Scroll Sentinel + Fallback Load More + Fetch Older Pages On-Demand */}
            <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
              {candLimit < visibleRows.length && (
                <div ref={setCandSentinelEl}>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => setCandLimit((n) => Math.min(visibleRows.length, n + 24))}
                  >
                    展开更多免费候选（已显示 {displayedCandidates.length} / {visibleRows.length}）
                  </Button>
                </div>
              )}
              {(modeFilter === 'all' || modeFilter === 'normal') && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={loadMoreMut.isPending}
                  onClick={() => loadMoreMut.mutate('normal')}
                  title="向馒头多拉 1 页更早的综合区免费种（单次 1 请求）"
                >
                  <RefreshCw className={cn('h-3.5 w-3.5', loadMoreMut.isPending && loadMoreMut.variables === 'normal' && 'animate-spin')} />
                  加载综合区更早一页（已加载 {candQ.data?.pages?.normal || 1} 页）
                </Button>
              )}
              {(modeFilter === 'all' || modeFilter === 'adult') && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={loadMoreMut.isPending}
                  onClick={() => loadMoreMut.mutate('adult')}
                  title="向馒头多拉 1 页更早的成人区免费种（单次 1 请求）"
                >
                  <RefreshCw className={cn('h-3.5 w-3.5', loadMoreMut.isPending && loadMoreMut.variables === 'adult' && 'animate-spin')} />
                  加载成人区更早一页（已加载 {candQ.data?.pages?.adult || 1} 页）
                </Button>
              )}
            </div>
          </div>
        )}
      </section>

      {/* Collapsible Engine Activity Log */}
      {st?.log && st.log.length > 0 && (
        <section className="rounded-2xl border border-white/[0.06] bg-[#0B0E16]/70">
          <button
            type="button"
            onClick={() => setShowLog((v) => !v)}
            className="flex w-full items-center justify-between px-4 py-2.5 text-xs text-slate-400 hover:text-slate-200 cursor-pointer"
          >
            <span className="inline-flex items-center gap-1.5">
              <ScrollText className="h-3.5 w-3.5" />
              刷流引擎最近日志（{st.log.length} 条）
            </span>
            {showLog ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </button>
          {showLog && (
            <div className="border-t border-white/[0.06] px-4 py-3 font-mono text-[11px] leading-relaxed text-slate-400 space-y-1 max-h-56 overflow-y-auto">
              {[...st.log].reverse().map((line, idx) => (
                <div key={idx}>{line}</div>
              ))}
            </div>
          )}
        </section>
      )}
      {/* Abandon / Drop Confirmation Dialog */}
      <ConfirmDialog
        open={dropHash !== null}
        onOpenChange={(open) => {
          if (!open) setDropHash(null)
        }}
        title="放弃刷流并删除文件？"
        description="将从 qBittorrent 删除该种子及其已下载文件，无法撤销；已产生的上传流量不会回滚。"
        tone="danger"
        confirmLabel="确认放弃并删除"
        cancelLabel="再想想"
        pending={dropMut.isPending}
        onConfirm={() => {
          if (dropHash) dropMut.mutate({ hash: dropHash })
        }}
      >
        {dropItem ? (
          <div className="flex items-start gap-3 rounded-xl border border-white/[0.08] bg-[#0B0E16]/70 p-3">
            {dropMeta?.poster && (
              <img
                src={posterUrl(dropMeta.poster, 'w185')}
                alt={dropMeta.title}
                className="h-16 w-11 shrink-0 rounded-md border border-white/15 bg-[#0B0E16] object-cover"
              />
            )}
            <div className="min-w-0 flex-1 space-y-1.5">
              {dropMeta?.title && (
                <p className="text-xs font-medium text-indigo-200">
                  {dropMeta.title}
                  {dropMeta.year ? ` (${dropMeta.year})` : ''}
                </p>
              )}
              <p className="break-all text-xs font-medium text-slate-100">{dropItem.name}</p>
              <div className="tnum flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-400">
                <span>{fmtBytes(dropItem.size)}</span>
                <span className="text-emerald-400">↑ {fmtBytes(dropItem.uploaded)}</span>
                <span>分享率 {Number(dropItem.ratio || 0).toFixed(2)}</span>
                {dropItem.free_left_h != null && (
                  <span className={dropItem.free_left_h <= 0 ? 'text-red-400' : 'text-amber-300'}>
                    {dropItem.free_left_h <= 0 ? '免费期已结束' : `免费剩 ${dropItem.free_left_h.toFixed(1)}h`}
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <div className="h-1 flex-1 overflow-hidden rounded-full bg-white/[0.08]">
                  <div
                    className="h-full rounded-full bg-red-400"
                    style={{ width: `${clampPct(dropItem.progress)}%` }}
                  />
                </div>
                <span className="tnum text-[11px] font-medium text-slate-300">
                  {clampPct(dropItem.progress).toFixed(1)}%
                </span>
              </div>
            </div>
          </div>
        ) : (
          <p className="rounded-xl border border-amber-500/30 bg-amber-500/[0.07] px-3 py-2 text-xs text-amber-200">
            该刷流任务已不在实时列表（可能已被服务端清理），确认后仍会按 hash 尝试删除。
          </p>
        )}
      </ConfirmDialog>

      {/* Torrent File Parser & Selective Download Modal (same as SearchPage!) */}
      <TorrentFilesModal target={parseTarget} onClose={() => setParseTarget(null)} />

      {/* Direct Download-to-Library Dialog (same as SearchPage!) */}
      <SaveDownloadDialog rows={saveRows} metaMap={metaMap} onClose={() => setSaveRows(null)} />

      {/* TMDB & JAV Detail Modals (same experience as SearchPage!) */}
      <MediaDetailModal item={detailTmdb} onClose={() => setDetailTmdb(null)} />
      <JavDetailModal code={javDetailCode} onClose={() => setJavDetailCode(null)} />
    </div>
  )
}
