import { memo } from 'react'
import { Gauge, Loader2, RefreshCw, Sparkles, X } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { BrushQbTuneResp } from '@/lib/api'

interface BrushQbTunePanelProps {
  data?: BrushQbTuneResp
  isLoading: boolean
  isFetching: boolean
  applyPending: boolean
  onRefetch: () => void
  onApplyAll: () => void
  onClose: () => void
}

export const BrushQbTunePanel = memo(function BrushQbTunePanel({
  data,
  isLoading,
  isFetching,
  applyPending,
  onRefetch,
  onApplyAll,
  onClose,
}: BrushQbTunePanelProps) {
  return (
    <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/[0.04] p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Gauge className="h-4 w-4 text-emerald-400" />
          <span className="text-xs font-semibold text-emerald-200">qBittorrent 家宽刷流参数体检</span>
          {data?.ok && (
            <Badge variant={data.need_tune ? 'warn' : 'ok'}>
              {data.need_tune
                ? `发现 ${data.need_tune} 项可优化（已达标 ${data.ok_count}/${data.total}）`
                : `全部 ${data.total} 项已达标`}
            </Badge>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Button size="xs" variant="ghost" disabled={isFetching} onClick={onRefetch}>
            <RefreshCw className={cn('h-3 w-3', isFetching && 'animate-spin')} />
            重新检测
          </Button>
          {data?.ok && (data.need_tune ?? 0) > 0 && (
            <Button size="xs" disabled={applyPending} onClick={onApplyAll}>
              {applyPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
              一键应用全部推荐项
            </Button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="text-slate-400 hover:text-white cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {isLoading ? (
        <div className="flex items-center gap-2 py-3 text-xs text-slate-400">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          正在读取 qBittorrent 当前设置…
        </div>
      ) : !data?.ok ? (
        <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-200">
          {data?.error || '无法读取 qB 设置，请确认 qBittorrent 已连接'}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {(data.items || []).map((it) => (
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
  )
})
