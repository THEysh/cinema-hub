import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Gauge, Loader2, RefreshCw, Save, Shield, Sliders, Snail } from 'lucide-react'
import { toast } from 'sonner'
import { api, type QbPrefs } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'

const DL_PRESETS = [
  { label: '不限', mb: 0 },
  { label: '5 MB/s', mb: 5 },
  { label: '15 MB/s', mb: 15 },
  { label: '30 MB/s', mb: 30 },
  { label: '60 MB/s', mb: 60 },
]

interface QbSettingsCardProps {
  compact?: boolean
}

export function QbSettingsCard({ compact = false }: QbSettingsCardProps) {
  const qc = useQueryClient()
  const q = useQuery({
    queryKey: ['qb-prefs'],
    queryFn: api.qbPrefs,
    staleTime: 15_000,
  })

  const [form, setForm] = useState<QbPrefs | null>(null)
  const [dirty, setDirty] = useState(false)

  useEffect(() => {
    if (q.data?.prefs && !dirty) {
      setForm(q.data.prefs)
    }
  }, [q.data?.prefs, dirty])

  const syncAll = () => {
    qc.invalidateQueries({ queryKey: ['qb-prefs'] })
    qc.invalidateQueries({ queryKey: ['brush-status'] })
    qc.invalidateQueries({ queryKey: ['jobs'] })
  }

  const saveMut = useMutation({
    mutationFn: (patch: Partial<QbPrefs>) => api.saveQbPrefs(patch),
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '更新 qB 配置失败')
      setDirty(false)
      toast.success(res.msg || 'qBittorrent 设置已同步生效')
      syncAll()
    },
    onError: (e: Error) => toast.error(e.message || '更新失败'),
  })

  const setField = <K extends keyof QbPrefs>(k: K, v: QbPrefs[K]) => {
    setForm((prev) => (prev ? { ...prev, [k]: v } : prev))
    setDirty(true)
  }

  const quickToggleAlt = () => {
    if (!form) return
    const nextAlt = !form.alt_speed_on
    setForm({ ...form, alt_speed_on: nextAlt })
    saveMut.mutate({ alt_speed_on: nextAlt })
  }

  if (q.isLoading && !form) {
    return (
      <div className="flex items-center gap-2 rounded-xl border border-white/[0.08] bg-white/[0.02] p-4 text-xs text-slate-400">
        <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
        正在读取 qBittorrent 实时参数…
      </div>
    )
  }

  if ((q.isError || q.data?.ok === false) && !form) {
    return (
      <div className="flex items-center justify-between gap-2 rounded-xl border border-amber-400/25 bg-amber-500/[0.07] p-3.5 text-xs text-amber-200">
        <span>{q.data?.error || '暂时无法读取 qBittorrent 参数（请确认 qB 在线）'}</span>
        <Button size="xs" variant="secondary" onClick={() => q.refetch()}>
          <RefreshCw className="h-3 w-3" />
          重试
        </Button>
      </div>
    )
  }

  if (!form) return null

  return (
    <div
      className={cn(
        'rounded-2xl border border-white/[0.08] bg-[#111520]/85 space-y-4',
        compact ? 'p-3.5 space-y-3 rounded-xl bg-[#0D111C]' : 'p-5',
      )}
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sliders className="h-4 w-4 text-blue-400" />
          <h3 className={cn('font-semibold text-white', compact ? 'text-xs' : 'text-sm')}>
            qBittorrent 下载与限速设置
          </h3>
          <Badge variant="muted" className="text-[10px]">
            与刷流限速双向同步
          </Badge>
        </div>
        <div className="flex items-center gap-1.5">
          <Button
            size="xs"
            variant={form.alt_speed_on ? 'default' : 'secondary'}
            disabled={saveMut.isPending}
            onClick={quickToggleAlt}
            className={cn(form.alt_speed_on && 'bg-amber-500/85 hover:bg-amber-500 text-black font-semibold')}
            title="一键切换 qB 备用限速（观影/白天限速模式）"
          >
            <Snail className="h-3.5 w-3.5" />
            {form.alt_speed_on ? '观影限速中' : '备用限速'}
          </Button>
          {dirty && (
            <Button
              size="xs"
              disabled={saveMut.isPending}
              onClick={() => saveMut.mutate(form)}
            >
              {saveMut.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <Save className="h-3 w-3" />}
              保存生效
            </Button>
          )}
        </div>
      </div>

      {/* Group 1: Global Speed Limits */}
      <div className="space-y-2.5 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
            <Gauge className="h-3.5 w-3.5 text-blue-400" />
            全局速度上限（0 = 不限）
          </span>
          <div className="flex flex-wrap items-center gap-1">
            {DL_PRESETS.map((p) => {
              const active = Number(form.dl_limit_mbps) === p.mb
              return (
                <button
                  key={p.mb}
                  type="button"
                  onClick={() => setField('dl_limit_mbps', p.mb)}
                  className={cn(
                    'tnum rounded-md border px-2 py-0.5 text-[10.5px] transition-colors cursor-pointer',
                    active
                      ? 'border-blue-400/55 bg-blue-500/20 text-blue-100'
                      : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-white',
                  )}
                >
                  {p.label}
                </button>
              )
            })}
          </div>
        </div>

        <div className={cn('grid gap-2.5', compact ? 'grid-cols-2' : 'grid-cols-2 sm:grid-cols-4')}>
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>全局下载 (MB/s)</span>
            <Input
              type="number"
              min={0}
              step={0.5}
              value={form.dl_limit_mbps}
              onChange={(e) => setField('dl_limit_mbps', Math.max(0, Number(e.target.value) || 0))}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>全局上传 (MB/s)</span>
            <Input
              type="number"
              min={0}
              step={0.5}
              value={form.up_limit_mbps}
              onChange={(e) => setField('up_limit_mbps', Math.max(0, Number(e.target.value) || 0))}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>备用下载 (MB/s)</span>
            <Input
              type="number"
              min={0}
              step={0.5}
              value={form.alt_dl_limit_mbps}
              onChange={(e) => setField('alt_dl_limit_mbps', Math.max(0, Number(e.target.value) || 0))}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>备用上传 (MB/s)</span>
            <Input
              type="number"
              min={0}
              step={0.5}
              value={form.alt_up_limit_mbps}
              onChange={(e) => setField('alt_up_limit_mbps', Math.max(0, Number(e.target.value) || 0))}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
        </div>
      </div>

      {/* Group 2: Queue & Concurrency */}
      <div className="space-y-2.5 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
        <div className="flex items-center justify-between text-xs">
          <span className="font-medium text-slate-200">任务队列与并发数</span>
          <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer">
            <input
              type="checkbox"
              checked={form.queueing_enabled}
              onChange={(e) => setField('queueing_enabled', e.target.checked)}
              className="h-3.5 w-3.5 accent-blue-500 cursor-pointer"
            />
            启用队列限制
          </label>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>最大同时下载</span>
            <Input
              type="number"
              min={-1}
              value={form.max_active_downloads}
              onChange={(e) => setField('max_active_downloads', Number(e.target.value) || 0)}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>最大同时上传</span>
            <Input
              type="number"
              min={-1}
              value={form.max_active_uploads}
              onChange={(e) => setField('max_active_uploads', Number(e.target.value) || 0)}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
          <label className="space-y-1 text-[11px] text-slate-400">
            <span>最大活跃总数</span>
            <Input
              type="number"
              min={-1}
              value={form.max_active_torrents}
              onChange={(e) => setField('max_active_torrents', Number(e.target.value) || 0)}
              className="h-8 tnum text-xs bg-[#090C14]"
            />
          </label>
        </div>
      </div>

      {/* Group 3: Connections & PT Safety (full mode only) */}
      {!compact && (
        <div className="space-y-2.5 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
          <div className="flex items-center justify-between text-xs">
            <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
              <Shield className="h-3.5 w-3.5 text-emerald-400" />
              连接数与 PT 保种护栏
            </span>
            <span className="text-[11px] text-slate-500">PT 站建议关闭 DHT / PeX / LSD</span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 items-end">
            <label className="space-y-1 text-[11px] text-slate-400">
              <span>全局最大连接</span>
              <Input
                type="number"
                min={-1}
                value={form.max_connec}
                onChange={(e) => setField('max_connec', Number(e.target.value) || 0)}
                className="h-8 tnum text-xs bg-[#090C14]"
              />
            </label>
            <label className="space-y-1 text-[11px] text-slate-400">
              <span>单种最大连接</span>
              <Input
                type="number"
                min={-1}
                value={form.max_connec_per_torrent}
                onChange={(e) => setField('max_connec_per_torrent', Number(e.target.value) || 0)}
                className="h-8 tnum text-xs bg-[#090C14]"
              />
            </label>
            <div className="col-span-2 flex flex-wrap items-center gap-3 pb-1.5 text-xs text-slate-300">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={form.dht}
                  onChange={(e) => setField('dht', e.target.checked)}
                  className="h-3.5 w-3.5 accent-blue-500 cursor-pointer"
                />
                DHT
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={form.pex}
                  onChange={(e) => setField('pex', e.target.checked)}
                  className="h-3.5 w-3.5 accent-blue-500 cursor-pointer"
                />
                PeX
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={form.lsd}
                  onChange={(e) => setField('lsd', e.target.checked)}
                  className="h-3.5 w-3.5 accent-blue-500 cursor-pointer"
                />
                LSD
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={form.incomplete_files_ext}
                  onChange={(e) => setField('incomplete_files_ext', e.target.checked)}
                  className="h-3.5 w-3.5 accent-blue-500 cursor-pointer"
                />
                未完加 .!qB
              </label>
            </div>
          </div>
        </div>
      )}

      {dirty && (
        <div className="flex justify-end gap-2 pt-1">
          <Button
            size="xs"
            variant="ghost"
            onClick={() => {
              if (q.data?.prefs) setForm(q.data.prefs)
              setDirty(false)
            }}
          >
            取消修改
          </Button>
          <Button size="xs" disabled={saveMut.isPending} onClick={() => saveMut.mutate(form)}>
            {saveMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            保存到 qBittorrent
          </Button>
        </div>
      )}
    </div>
  )
}
