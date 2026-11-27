import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  ArrowDown,
  ArrowUp,
  BookmarkCheck,
  Flame,
  Gauge,
  KeyRound,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Settings2,
  Trash2,
} from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { cn, fmtBytes, fmtSpeed } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'

function SpeedChart({ hist }: { hist: Array<[number, number, number]> }) {
  const pts = hist.slice(-60)
  if (pts.length < 2) return null
  const maxVal = Math.max(1024 * 100, ...pts.flatMap(([, up, dl]) => [up || 0, dl || 0]))
  const w = 600
  const h = 96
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
        <path d={toPath(2)} fill="none" stroke="#3B82F6" strokeWidth="2" strokeLinejoin="round" />
        <path d={toPath(1)} fill="none" stroke="#10B981" strokeWidth="2" strokeLinejoin="round" />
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

export function BrushSection() {
  const qc = useQueryClient()

  const [dlLim, setDlLim] = useState('')
  const [upLim, setUpLim] = useState('')
  const [limDirty, setLimDirty] = useState(false)
  const [showCfg, setShowCfg] = useState(false)
  const [trafficUnit, setTrafficUnit] = useState<TrafficUnit>(() => {
    try {
      const saved = localStorage.getItem('finder.v2.brushUnit') as TrafficUnit | null
      if (saved && TRAFFIC_UNITS.includes(saved)) return saved
    } catch {
      // ignore
    }
    return 'TB'
  })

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

  // Strategy config form state
  const [maxActive, setMaxActive] = useState('3')
  const [quotaRatio, setQuotaRatio] = useState('50')
  const [sizeMin, setSizeMin] = useState('15')
  const [sizeMax, setSizeMax] = useState('150')
  const [brushDlLim, setBrushDlLim] = useState('0')

  const stQ = useQuery({
    queryKey: ['brush-status'],
    queryFn: api.brushStatus,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
  })
  const candQ = useQuery({
    queryKey: ['brush-candidates'],
    queryFn: () => api.brushCandidates(false),
    staleTime: 60_000,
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

  useEffect(() => {
    const c = stQ.data?.config
    if (!c) return
    setMaxActive(String(c.max_active ?? 3))
    setQuotaRatio(String(Math.round((c.quota_ratio ?? 0.5) * 100)))
    setSizeMin(String(c.size_min_gb ?? 15))
    setSizeMax(String(c.size_max_gb ?? 150))
    setBrushDlLim(String((c as { dl_limit_mbps?: number }).dl_limit_mbps ?? 0))
  }, [stQ.data?.config])

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ['brush-status'] })
    qc.invalidateQueries({ queryKey: ['brush-candidates'] })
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
    onSuccess: (r) => {
      toast.success(r.msg || '刷流开关已更新')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const saveCfgMut = useMutation({
    mutationFn: () =>
      api.brushConfig({
        max_active: Number(maxActive) || 3,
        quota_ratio: Math.min(0.95, Math.max(0.02, (Number(quotaRatio) || 50) / 100)),
        size_min_gb: Number(sizeMin) || 0,
        size_max_gb: Number(sizeMax) || 150,
        dl_limit_mbps: Number(brushDlLim) || 0,
      }),
    onSuccess: () => {
      toast.success('刷流策略配置已保存')
      setShowCfg(false)
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const addMut = useMutation({
    mutationFn: ({ tid, mode }: { tid: string; mode?: string }) => api.brushAdd(tid, mode || 'normal'),
    onSuccess: (r) => {
      if (r.ok === false) return toast.error(r.error || '加入刷流失败')
      toast.success(r.msg || '已加入刷流队列')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const keepMut = useMutation({
    mutationFn: (hash: string) => api.brushKeep(hash),
    onSuccess: (r) => {
      toast.success(r.msg || '已标记保留入库')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const dropMut = useMutation({
    mutationFn: (hash: string) => api.brushDrop(hash),
    onSuccess: (r) => {
      toast.success(r.msg || '已放弃该刷流种')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const cleanMut = useMutation({
    mutationFn: api.brushClean,
    onSuccess: (r) => {
      toast.success(r.msg || '已执行一轮清理')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const gcMut = useMutation({
    mutationFn: api.brushGc,
    onSuccess: (r) => {
      toast.success(r.msg || '刷流对账完成')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const loginMut = useMutation({
    mutationFn: api.mteamLoginNow,
    onSuccess: (r) => {
      if (r.ok === false) return toast.error(r.error || '保活登录失败')
      toast.success(r.msg || '馒头保活登录成功')
      refreshAll()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const st = stQ.data
  const enabled = !!st?.enabled
  const items = st?.items || []
  const rows = candQ.data?.rows || []
  const qb = st?.qb
  const disks = st?.disks || []

  const applyLimits = () => {
    const dl = dlLim.trim() === '' ? 0 : Math.max(0, Number(dlLim) || 0)
    const up = upLim.trim() === '' ? 0 : Math.max(0, Number(upLim) || 0)
    limMut.mutate({ dl_mbps: dl, up_mbps: up })
  }

  return (
    <div className="space-y-6">
      {/* Live Bandwidth + Global Speed Limit Card */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#111520]/90 p-5 shadow-lg shadow-black/25 space-y-5">
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {/* Live Speeds */}
          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5">
              <div className="flex items-center gap-1.5 text-xs text-slate-400">
                <ArrowDown className="h-3.5 w-3.5 text-blue-400" />
                实时下载
              </div>
              <div className="tnum mt-1.5 text-xl font-bold text-white">
                {fmtSpeed(qb?.dl_speed)}
              </div>
              <div className="tnum mt-1 text-[11px] text-slate-500">
                限速：{qb?.dl_limit ? `${(qb.dl_limit / 1048576).toFixed(1)} MB/s` : '不限'}
              </div>
            </div>
            <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5">
              <div className="flex items-center gap-1.5 text-xs text-slate-400">
                <ArrowUp className="h-3.5 w-3.5 text-emerald-400" />
                实时上传
              </div>
              <div className="tnum mt-1.5 text-xl font-bold text-emerald-300">
                {fmtSpeed(qb?.up_speed)}
              </div>
              <div className="tnum mt-1 text-[11px] text-slate-500">
                限速：{qb?.up_limit ? `${(qb.up_limit / 1048576).toFixed(1)} MB/s` : '不限'}
              </div>
            </div>
          </div>

          {/* qB Global Speed Limit Controls */}
          <div className="lg:col-span-2 rounded-xl border border-white/[0.07] bg-[#0B0E16]/80 p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
                <Gauge className="h-4 w-4 text-blue-400" />
                qBittorrent 全局下载 / 上传限速（MB/s，留空或 0 = 不限）
              </span>
              <span className="tnum text-[11px] text-slate-500">
                连接数 {qb?.conns ?? 0} · 在做种 {qb?.seeding ?? 0} · 下载中 {qb?.downloading ?? 0}
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="flex items-center gap-1.5">
                <span className="text-xs text-blue-300">下载</span>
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
                  className="tnum h-8 w-24 text-xs rounded-lg"
                />
                <span className="text-[11px] text-slate-500">MB/s</span>
              </div>

              <div className="flex items-center gap-1.5 ml-1">
                <span className="text-xs text-emerald-300">上传</span>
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
                  className="tnum h-8 w-24 text-xs rounded-lg"
                />
                <span className="text-[11px] text-slate-500">MB/s</span>
              </div>

              <Button size="xs" disabled={limMut.isPending} onClick={applyLimits}>
                {limMut.isPending ? '应用中…' : '应用限速'}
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
                全部不限
              </Button>
            </div>
          </div>
        </div>

        {/* Real-time SVG Speed History */}
        <SpeedChart hist={st?.speed_hist || []} />

        {/* Engine switch + Cumulative Stats + Quota */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 pt-1">
          <div className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3.5 flex flex-col justify-between gap-2.5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>自动刷流引擎</span>
              <Badge variant={enabled ? 'ok' : 'muted'}>{enabled ? '运行中' : '已暂停'}</Badge>
            </div>
            <div className="flex gap-1.5">
              <Button
                size="xs"
                className="flex-1"
                variant={enabled ? 'secondary' : 'default'}
                disabled={toggleMut.isPending}
                onClick={() => toggleMut.mutate(!enabled)}
              >
                {enabled ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                {enabled ? '暂停刷流' : '开启刷流'}
              </Button>
              <Button size="xs" variant="ghost" onClick={() => setShowCfg((v) => !v)} title="刷流策略参数">
                <Settings2 className="h-3.5 w-3.5" />
              </Button>
            </div>
          </div>

          <div className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3.5 transition-colors hover:border-blue-400/30">
            <div className="flex items-center justify-between gap-2 text-xs text-slate-400">
              <span>历史累计上传 / 下载</span>
              <div
                className="inline-flex rounded-lg border border-white/[0.08] bg-black/30 p-0.5 text-[10px]"
                title="点击切换流量显示单位（TB / GB / MB）"
              >
                {TRAFFIC_UNITS.map((u) => (
                  <button
                    key={u}
                    type="button"
                    onClick={() => selectUnit(u)}
                    className={cn(
                      'rounded-md px-1.5 py-0.5 font-semibold transition-all cursor-pointer',
                      trafficUnit === u
                        ? 'bg-blue-500/25 text-blue-300 shadow-inner'
                        : 'text-slate-500 hover:text-slate-200',
                    )}
                  >
                    {u}
                  </button>
                ))}
              </div>
            </div>
            <button
              type="button"
              onClick={cycleUnit}
              title="点击切换 TB / GB / MB 单位"
              className="mt-1.5 block w-full text-left cursor-pointer group"
            >
              <div className="tnum text-base font-bold text-white group-hover:text-blue-300 transition-colors">
                ↑ {fmtTrafficUnit(qb?.alltime_ul, trafficUnit)}
              </div>
              <div className="tnum mt-0.5 text-[11px] text-slate-400">
                ↓ {fmtTrafficUnit(qb?.alltime_dl, trafficUnit)} · 本次 ↑ {fmtTrafficUnit(qb?.session_ul, trafficUnit)}
              </div>
            </button>
          </div>

          <div className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3.5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>刷流配额使用</span>
              <Flame className="h-3.5 w-3.5 text-amber-400" />
            </div>
            {disks.length > 0 ? (
              <div className="mt-1.5 space-y-1">
                {disks.map((dk) => {
                  const pct = dk.quota > 0 ? Math.min(100, (dk.used / dk.quota) * 100) : 0
                  return (
                    <div key={dk.id} className="tnum text-[11px]">
                      <div className="flex justify-between text-slate-300">
                        <span>{dk.id.toUpperCase()}</span>
                        <span>
                          {fmtBytes(dk.used)} / {fmtBytes(dk.quota)}
                        </span>
                      </div>
                      <div className="mt-0.5 h-1.5 w-full rounded-full bg-white/[0.08]">
                        <div className="h-full rounded-full bg-amber-400" style={{ width: `${pct}%` }} />
                      </div>
                    </div>
                  )
                })}
              </div>
            ) : (
              <p className="mt-2 text-xs text-slate-500">—</p>
            )}
          </div>

          <div className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3.5 flex flex-col justify-between gap-2">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>馒头保活登录</span>
              <KeyRound className="h-3.5 w-3.5 text-blue-400" />
            </div>
            <div className="text-xs text-slate-300 truncate">
              {st?.mteam_login?.user ? `账号 ${st.mteam_login.user}` : '未配置自动保活'}
            </div>
            <Button size="xs" variant="secondary" disabled={loginMut.isPending} onClick={() => loginMut.mutate()}>
              {loginMut.isPending ? '登录中…' : '立即保活登录'}
            </Button>
          </div>
        </div>

        {/* Collapsible Brush Strategy Config */}
        {showCfg && (
          <div className="rounded-xl border border-blue-500/30 bg-blue-500/[0.05] p-4 space-y-3">
            <div className="text-xs font-semibold text-blue-200">刷流策略配置（立即生效）</div>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-5 text-xs">
              <label className="space-y-1">
                <span className="text-slate-400">最大并发数</span>
                <Input type="number" value={maxActive} onChange={(e) => setMaxActive(e.target.value)} className="h-8 text-xs" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">磁盘配额占比 (%)</span>
                <Input type="number" value={quotaRatio} onChange={(e) => setQuotaRatio(e.target.value)} className="h-8 text-xs" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">最小体积 (GB)</span>
                <Input type="number" value={sizeMin} onChange={(e) => setSizeMin(e.target.value)} className="h-8 text-xs" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">最大体积 (GB)</span>
                <Input type="number" value={sizeMax} onChange={(e) => setSizeMax(e.target.value)} className="h-8 text-xs" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">单种限速 (MB/s)</span>
                <Input type="number" value={brushDlLim} onChange={(e) => setBrushDlLim(e.target.value)} className="h-8 text-xs" />
              </label>
            </div>
            <div className="flex justify-end gap-2">
              <Button size="xs" variant="ghost" onClick={() => setShowCfg(false)}>取消</Button>
              <Button size="xs" disabled={saveCfgMut.isPending} onClick={() => saveCfgMut.mutate()}>
                保存策略
              </Button>
            </div>
          </div>
        )}
      </section>

      {/* Active Brush Items */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-white">正在刷流 ({items.length})</h3>
          <div className="flex items-center gap-1.5">
            <Button size="xs" variant="ghost" disabled={gcMut.isPending} onClick={() => gcMut.mutate()}>
              刷流对账
            </Button>
            <Button size="xs" variant="secondary" disabled={cleanMut.isPending} onClick={() => cleanMut.mutate()}>
              立即清理一轮
            </Button>
          </div>
        </div>
        {items.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            当前没有活跃刷流任务
          </div>
        ) : (
          <div className="space-y-2">
            {items.map((it) => (
              <div
                key={it.hash}
                className="flex flex-col gap-3 rounded-2xl border border-white/[0.07] bg-[#111520]/85 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="text-sm font-medium text-slate-100 break-all">{it.name}</p>
                  <div className="tnum flex flex-wrap items-center gap-3 text-xs text-slate-400">
                    <span>{fmtBytes(it.size)}</span>
                    <span>进度 {((it.progress || 0) * 100).toFixed(1)}%</span>
                    <span className="text-emerald-400">
                      ↑ {fmtBytes(it.uploaded)} ({fmtSpeed(it.upspeed)})
                    </span>
                    {it.dlspeed ? <span className="text-blue-300">↓ {fmtSpeed(it.dlspeed)}</span> : null}
                    {it.free_left_h != null && <span className="text-amber-300">免费剩 {it.free_left_h.toFixed(1)}h</span>}
                  </div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <Button size="xs" variant="secondary" disabled={keepMut.isPending} onClick={() => keepMut.mutate(it.hash)}>
                    <BookmarkCheck className="h-3.5 w-3.5 text-emerald-400" />
                    保留入库
                  </Button>
                  <Button
                    size="xs"
                    variant="danger"
                    disabled={dropMut.isPending}
                    onClick={() => {
                      if (confirm(`确认放弃刷流种「${it.name}」？`)) dropMut.mutate(it.hash)
                    }}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    放弃
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Candidate Pool */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">免费候选池 ({rows.length})</h3>
            <p className="text-xs text-slate-500">按预估可抢上传收益排序，点击即可加入刷流</p>
          </div>
          <Button
            size="xs"
            variant="secondary"
            disabled={candQ.isFetching}
            onClick={() => qc.fetchQuery({ queryKey: ['brush-candidates'], queryFn: () => api.brushCandidates(true) })}
          >
            <RefreshCw className={cn('h-3.5 w-3.5', candQ.isFetching && 'animate-spin')} />
            强制刷新
          </Button>
        </div>

        {candQ.isLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-16" />
            <Skeleton className="h-16" />
          </div>
        ) : rows.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            暂无符合条件的免费候选种
          </div>
        ) : (
          <div className="space-y-2">
            {rows.map((c) => (
              <div
                key={c.tid}
                className="flex flex-col gap-3 rounded-2xl border border-white/[0.07] bg-[#111520]/85 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="primary" className="tnum">评分 {c.score.toFixed(0)}</Badge>
                    {c.discount && <Badge variant="warn">{c.discount}</Badge>}
                    <Badge variant="muted" className="tnum">{c.size_gb.toFixed(1)} GB</Badge>
                    <span className="tnum text-xs text-emerald-400">↑ {c.seeders}</span>
                    <span className="tnum text-xs text-blue-300">↓ {c.leechers} 吸血</span>
                    {c.free_left_h != null && (
                      <span className="tnum text-xs text-amber-300">免费剩 {c.free_left_h.toFixed(1)}h</span>
                    )}
                  </div>
                  <p className="text-sm font-medium text-slate-100 break-all">{c.name}</p>
                  {c.why && <p className="text-xs text-slate-500">{c.why}</p>}
                </div>

                <Button
                  size="sm"
                  variant={c.fit === false ? 'secondary' : 'default'}
                  disabled={addMut.isPending}
                  onClick={() => addMut.mutate({ tid: c.tid, mode: c.mode })}
                >
                  <Plus className="h-3.5 w-3.5" />
                  加入刷流
                </Button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
