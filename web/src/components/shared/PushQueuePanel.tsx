import {
  AlertCircle,
  Ban,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  Loader2,
  RotateCw,
  Trash2,
  X,
} from 'lucide-react'
import { usePushQueueStore } from '@/lib/pushQueue'
import { useAppStore } from '@/store/app'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'

/**
 * 全局后台推送队列浮窗（右下角，可折叠，不阻塞继续浏览）：
 * - 展示当前每条推送任务的状态与目标保存路径；
 * - 排队中的影片可随时单独「取消」；
 * - 失败的影片展示真实报错原因，支持单条「重试」、单条「移除」或一键「重试全部失败」。
 */
export function PushQueuePanel() {
  const items = usePushQueueStore((s) => s.items)
  const expanded = usePushQueueStore((s) => s.expanded)
  const setExpanded = usePushQueueStore((s) => s.setExpanded)
  const cancelItem = usePushQueueStore((s) => s.cancelItem)
  const retryItem = usePushQueueStore((s) => s.retryItem)
  const retryAllFailed = usePushQueueStore((s) => s.retryAllFailed)
  const dismissItem = usePushQueueStore((s) => s.dismissItem)
  const clearFinished = usePushQueueStore((s) => s.clearFinished)
  const setDownloadsOpen = useAppStore((s) => s.setDownloadsOpen)

  if (items.length === 0) return null

  const activeCount = items.filter((i) => i.status === 'queued' || i.status === 'pushing').length
  const okCount = items.filter((i) => i.status === 'ok').length
  const errCount = items.filter((i) => i.status === 'error').length
  const doneCount = items.length - activeCount

  return (
    <div
      className="fixed bottom-4 right-3 z-50 w-[min(420px,calc(100vw-24px))] overflow-hidden rounded-2xl border border-white/15 bg-[#101522]/95 shadow-2xl shadow-black/80 backdrop-blur-xl"
      style={{ marginBottom: 'var(--safe-bottom, 0px)' }}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] px-3.5 py-2.5 text-xs">
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          className="flex min-w-0 flex-1 items-center gap-2 text-left cursor-pointer"
        >
          {activeCount > 0 ? (
            <Loader2 className="h-4 w-4 shrink-0 animate-spin text-blue-400" />
          ) : errCount > 0 ? (
            <AlertCircle className="h-4 w-4 shrink-0 text-red-400" />
          ) : (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          )}
          <span className="truncate font-semibold text-white">
            {activeCount > 0
              ? `后台推送中 (${doneCount}/${items.length})`
              : errCount > 0
                ? `推送完成 · ${errCount} 项失败`
                : `全部已入队 (${okCount})`}
          </span>
        </button>

        <div className="flex shrink-0 items-center gap-1">
          {errCount > 0 && (
            <Button size="xs" variant="secondary" onClick={retryAllFailed} title="重试全部失败项">
              <RotateCw className="h-3 w-3" />
              重试失败 ({errCount})
            </Button>
          )}
          {okCount > 0 && (
            <Button
              size="xs"
              variant="ghost"
              onClick={() => setDownloadsOpen(true)}
              title="打开下载进度抽屉"
            >
              <Download className="h-3 w-3" />
              进度
            </Button>
          )}
          <button
            type="button"
            onClick={() => setExpanded(!expanded)}
            className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
            title={expanded ? '折叠' : '展开'}
          >
            {expanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronUp className="h-3.5 w-3.5" />}
          </button>
          {activeCount === 0 && (
            <button
              type="button"
              onClick={clearFinished}
              className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
              title="关闭队列面板"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Per-item List */}
      {expanded && (
        <div className="max-h-72 divide-y divide-white/[0.06] overflow-y-auto">
          {items.map((it) => (
            <div
              key={it.id}
              className={cn(
                'flex items-start justify-between gap-2.5 px-3.5 py-2.5 text-xs',
                it.status === 'error' && 'bg-red-500/[0.06]',
              )}
            >
              <div className="mt-0.5 shrink-0">
                {it.status === 'pushing' && <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-400" />}
                {it.status === 'queued' && <Clock className="h-3.5 w-3.5 text-slate-400" />}
                {it.status === 'ok' && <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />}
                {it.status === 'error' && <AlertCircle className="h-3.5 w-3.5 text-red-400" />}
                {it.status === 'cancelled' && <Ban className="h-3.5 w-3.5 text-slate-500" />}
              </div>

              <div className="min-w-0 flex-1 space-y-0.5">
                <p className="truncate font-medium text-slate-100" title={it.task.row.title}>
                  {it.task.row.title}
                </p>
                <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                  <span className="rounded bg-white/[0.06] px-1.5 py-0.5 font-mono text-slate-300">
                    → {it.task.chosenPath}/
                  </span>
                  {it.status === 'queued' && <span className="text-slate-500">排队中</span>}
                  {it.status === 'pushing' && <span className="text-blue-300">正在推送…</span>}
                  {it.status === 'ok' && <span className="text-emerald-400">已加入下载</span>}
                  {it.status === 'cancelled' && <span className="text-slate-500">已取消</span>}
                </div>
                {it.status === 'error' && it.error && (
                  <p className="text-[11px] leading-snug text-red-300 break-words">{it.error}</p>
                )}
              </div>

              <div className="flex shrink-0 items-center gap-1">
                {it.status === 'queued' && (
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => cancelItem(it.id)}
                    className="h-6 px-2 text-[11px] text-slate-400 hover:text-amber-300"
                    title="取消该项推送"
                  >
                    取消
                  </Button>
                )}
                {(it.status === 'error' || it.status === 'cancelled') && (
                  <>
                    <Button
                      size="xs"
                      variant="secondary"
                      onClick={() => retryItem(it.id)}
                      className="h-6 px-2 text-[11px]"
                      title="重新推送该项"
                    >
                      <RotateCw className="h-3 w-3" />
                      重试
                    </Button>
                    <button
                      type="button"
                      onClick={() => dismissItem(it.id)}
                      className="rounded-md p-1 text-slate-500 hover:bg-white/[0.08] hover:text-slate-200 cursor-pointer"
                      title="放弃并移除"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
