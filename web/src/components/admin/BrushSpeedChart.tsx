import { memo } from 'react'
import { Activity } from 'lucide-react'
import { fmtSpeed } from '@/lib/utils'

/**
 * Backend speed_hist entries are `[ts, dl_speed, up_speed]`:
 *   index 1 = download (blue)
 *   index 2 = upload   (emerald)
 */
export const SpeedChart = memo(function SpeedChart({
  hist,
}: {
  hist: Array<[number, number, number]>
}) {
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
})

export const TRAFFIC_UNITS = ['TB', 'GB', 'MB'] as const
export type TrafficUnit = (typeof TRAFFIC_UNITS)[number]

export function fmtTrafficUnit(bytes: number | undefined | null, unit: TrafficUnit): string {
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
export function clampPct(p?: number | null): number {
  const n = Number(p || 0)
  if (!Number.isFinite(n) || n <= 0) return 0
  return Math.min(100, n)
}

export const KEEP_STATE_META: Record<
  string,
  { label: string; variant: 'primary' | 'ok' | 'warn' | 'danger' | 'muted' }
> = {
  claiming: { label: '正在移出刷流区', variant: 'warn' },
  downloading: { label: '普通下载中', variant: 'primary' },
  ingesting: { label: '已下完·等待入库', variant: 'warn' },
  done: { label: '已入库', variant: 'ok' },
  failed: { label: '移出失败', variant: 'danger' },
  gone: { label: '种子已不在 qB', variant: 'muted' },
}
