import { AlertTriangle, CheckCircle2, Filter, Loader2, Sparkles, X } from 'lucide-react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { ModalShell } from '@/components/ui/ModalShell'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import type { SubDryrunResp } from '@/lib/api'

interface DryrunModalProps {
  open: boolean
  onClose: () => void
  loading: boolean
  result: SubDryrunResp | null
  title?: string
}

export function DryrunModal({ open, onClose, loading, result, title }: DryrunModalProps) {
  const items = result?.items || []
  const errors = result?.errors || []

  return (
    <ModalShell open={open} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-3xl">
      <div className="flex items-center justify-between border-b border-white/[0.07] px-5 py-4">
        <div className="min-w-0">
          <DialogPrimitive.Title className="flex items-center gap-2 text-base font-semibold text-white">
            <Sparkles className="h-4 w-4 text-blue-400" />
            试运行结果{title ? ` · ${title}` : ''}
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-0.5 text-xs text-slate-400">
            只做匹配与规则判定，不会真的加入 qBittorrent 下载队列
          </DialogPrimitive.Description>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1.5 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-4">
        {loading ? (
          <div className="flex flex-col items-center justify-center py-14 text-slate-400 gap-3">
            <Loader2 className="h-7 w-7 animate-spin text-blue-400" />
            <p className="text-sm">正在搜索各源并按当前规则评估…</p>
          </div>
        ) : !result ? (
          <div className="py-12 text-center text-sm text-slate-400">暂无结果</div>
        ) : !result.ok ? (
          <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
            {result.error || '试运行失败'}
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-white/[0.07] bg-white/[0.02] px-4 py-3 text-xs">
              <span className="text-slate-400">
                查询词：<strong className="text-slate-100">{result.query || '-'}</strong>
              </span>
              <span className="text-slate-500">|</span>
              <span className="text-slate-400">
                共扫描 <strong className="tnum text-slate-100">{result.total ?? items.length}</strong> 条
              </span>
              <Badge variant={(result.would_download || 0) > 0 ? 'ok' : 'default'}>
                会下载 {result.would_download ?? 0} 条
              </Badge>
              <Badge variant="default">
                被过滤 {(result.total ?? items.length) - (result.would_download ?? 0)} 条
              </Badge>
            </div>

            {errors.length > 0 && (
              <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200 flex items-start gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-400" />
                <div className="space-y-0.5">
                  {errors.map((e, idx) => (
                    <div key={idx}>{e}</div>
                  ))}
                </div>
              </div>
            )}

            {items.length === 0 ? (
              <div className="py-10 text-center text-sm text-slate-400">
                当前搜索源没有返回任何候选资源（可能尚未发布，或可补充别名重试）
              </div>
            ) : (
              <div className="space-y-2">
                {items.map((it, idx) => {
                  const willDl = it.decision === 'download'
                  return (
                    <div
                      key={`${it.url}-${idx}`}
                      className={`rounded-xl border p-3 transition-colors ${
                        willDl
                          ? 'border-emerald-500/35 bg-emerald-500/[0.07]'
                          : 'border-white/[0.06] bg-white/[0.02]'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                          <div className="text-xs font-medium text-slate-100 break-all leading-snug">
                            {it.title}
                          </div>
                          {it.small_descr && (
                            <div className="mt-0.5 text-[11px] text-slate-400 line-clamp-1">
                              {it.small_descr}
                            </div>
                          )}
                          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
                            <Badge variant="default">{it.source || '未知源'}</Badge>
                            {it.res && <Badge variant="primary">{it.res}</Badge>}
                            {it.sub_label && <Badge variant="ok">{it.sub_label}</Badge>}
                            {it.free && <Badge variant="ok">Free</Badge>}
                            <span className="tnum text-slate-400">{it.size}</span>
                            <span className="tnum text-slate-500">做种 {it.seeders}</span>
                            {it.ep_start != null && (
                              <span className="tnum text-blue-300">
                                {it.ep_end && it.ep_end !== it.ep_start
                                  ? `E${String(it.ep_start).padStart(2, '0')}-E${String(it.ep_end).padStart(2, '0')}`
                                  : `E${String(it.ep_start).padStart(2, '0')}`}
                              </span>
                            )}
                          </div>
                        </div>

                        <div className="shrink-0 text-right">
                          {willDl ? (
                            <span className="inline-flex items-center gap-1 rounded-lg bg-emerald-500/20 px-2.5 py-1 text-xs font-medium text-emerald-300">
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              会下载
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 rounded-lg bg-white/[0.06] px-2.5 py-1 text-[11px] text-slate-300">
                              <Filter className="h-3 w-3 text-slate-400" />
                              {it.reason}
                            </span>
                          )}
                          {willDl && (
                            <div className="mt-1 tnum text-[11px] text-emerald-400/80">
                              评分 {it.score}
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </>
        )}
      </div>

      <div className="flex justify-end border-t border-white/[0.07] px-5 py-3">
        <Button variant="secondary" onClick={onClose}>
          关闭
        </Button>
      </div>
    </ModalShell>
  )
}
