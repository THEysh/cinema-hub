import { useEffect, useRef, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  ChevronLeft,
  ChevronRight,
  Clock,
  Copy,
  Film,
  Image as ImageIcon,
  Library,
  Loader2,
  Search,
  User,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { copyTextSafe } from '@/lib/clipboard'
import { api, apiUrl } from '@/lib/api'
import { cn } from '@/lib/utils'
import { ModalShell } from '@/components/ui/ModalShell'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

interface JavDetailModalProps {
  code: string | null
  onClose: () => void
}

/**
 * 全站统一的番号详情弹窗（供搜片页 / 刷流运行中 / 刷流候选池等处二次打开查看）：
 * - 横版高清封面 + 2:3 竖版海报 + 发行日 / 片长 / 厂商 / 系列 / 导演
 * - 全部出演女主角（点击可直搜该演员的全部资源）
 * - 剧照预览图廊（点击支持大图左右滑动）
 * - 快捷按钮：复制番号 / 搜同番号更多源 / 已在片库直跳片库观看
 * - 接入 history.pushState + popstate，支持 iOS 左滑返回关闭
 */
export function JavDetailModal({ code, onClose }: JavDetailModalProps) {
  const navigate = useNavigate()
  const [previewIdx, setPreviewIdx] = useState<number | null>(null)
  const [previewLoaded, setPreviewLoaded] = useState(false)
  const [fanartErr, setFanartErr] = useState(false)
  const [sampleState, setSampleState] = useState<Record<number, 'ok' | 'err'>>({})
  const [sampleRetry, setSampleRetry] = useState<Record<number, number>>({})
  const histPushedRef = useRef(false)
  const touchStartX = useRef<number | null>(null)

  const detailQ = useQuery({
    queryKey: ['jav-detail', code],
    queryFn: () => api.javDetail(code!),
    enabled: !!code,
    staleTime: 300_000,
  })

  useEffect(() => {
    setPreviewIdx(null)
    setFanartErr(false)
    setSampleState({})
    setSampleRetry({})
  }, [code])

  // iOS 左滑返回关闭弹窗
  useEffect(() => {
    if (!code) return
    if (!histPushedRef.current) {
      try {
        window.history.pushState({ javDetail: code }, '')
        histPushedRef.current = true
      } catch {
        // ignore
      }
    }
    const onPop = () => {
      if (histPushedRef.current) {
        histPushedRef.current = false
        setPreviewIdx(null)
        onClose()
      }
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [code, onClose])

  const handleClose = () => {
    setPreviewIdx(null)
    if (histPushedRef.current) {
      histPushedRef.current = false
      try {
        window.history.back()
      } catch {
        // ignore
      }
    }
    onClose()
  }

  const d = detailQ.data
  const gallery: { full: string; thumb: string }[] = d
    ? [
        ...(d.fanart_url ? [{ full: d.fanart_url, thumb: d.fanart_url }] : []),
        ...(d.samples || []).map((u) => ({ full: `${u}&q=full`, thumb: `${u}&q=thumb` })),
      ]
    : []

  useEffect(() => {
    setPreviewLoaded(false)
  }, [previewIdx, code])

  const copyCode = async (txt: string) => {
    const ok = await copyTextSafe(txt)
    if (ok) toast.success(`已复制番号 ${txt}`)
    else toast.info(txt)
  }

  const jumpSearch = (q: string) => {
    handleClose()
    navigate(`/search?q=${encodeURIComponent(q)}`)
  }

  const jumpLibrary = () => {
    const act = d?.lib_actress || d?.actresses?.[0] || ''
    handleClose()
    if (act) {
      navigate(`/library?sec=adult&actress=${encodeURIComponent(act)}`)
    } else {
      navigate('/library?sec=adult')
    }
  }

  return (
    <>
      <ModalShell open={!!code} onOpenChange={(o) => !o && handleClose()} maxWidthClass="md:max-w-3xl">
        <DialogPrimitive.Title className="sr-only">
          {d ? `${d.code} ${d.title}` : code || '番号详情'}
        </DialogPrimitive.Title>
        <DialogPrimitive.Description className="sr-only">
          番号详情、演员、标签与剧照预览
        </DialogPrimitive.Description>

        <button
          type="button"
          onClick={handleClose}
          aria-label="关闭"
          className="absolute right-4 top-4 z-20 flex h-9 w-9 items-center justify-center rounded-full bg-black/60 text-slate-200 backdrop-blur-md border border-white/15 hover:bg-black/85 hover:text-white cursor-pointer"
        >
          <X className="h-4.5 w-4.5" />
        </button>

        {detailQ.isLoading ? (
          <div className="flex min-h-[280px] flex-col items-center justify-center gap-2.5 p-8 text-xs text-slate-400">
            <Loader2 className="h-6 w-6 animate-spin text-rose-400" />
            <span>正在加载 {code} 详情…</span>
          </div>
        ) : detailQ.isError || !d?.ok ? (
          <div className="flex min-h-[220px] flex-col items-center justify-center gap-3 p-8 text-center">
            <Film className="h-8 w-8 text-slate-600" />
            <p className="text-sm text-slate-300">
              {d?.error || (detailQ.error as Error)?.message || `未找到番号 ${code} 的详情`}
            </p>
            <div className="flex items-center gap-2">
              {code && (
                <Button size="sm" variant="secondary" onClick={() => copyCode(code)}>
                  <Copy className="h-3.5 w-3.5" />
                  复制番号
                </Button>
              )}
              <Button size="sm" variant="ghost" onClick={handleClose}>
                关闭
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex-1 overflow-y-auto">
            {/* Fanart Header Backdrop (clickable to enlarge) */}
            {d.fanart_url && !fanartErr && (
              <button
                type="button"
                onClick={() => setPreviewIdx(0)}
                className="group relative block h-40 sm:h-48 w-full overflow-hidden border-b border-white/[0.07] bg-[#0B0E16] cursor-pointer"
                title="点击查看高清横版封面大图"
              >
                <img
                  src={apiUrl(d.fanart_url)}
                  alt={d.title}
                  onError={() => setFanartErr(true)}
                  className="h-full w-full object-cover opacity-65 transition-transform duration-500 group-hover:scale-105"
                />
                <div className="absolute inset-0 bg-gradient-to-t from-[#0E121C] via-[#0E121C]/40 to-transparent" />
              </button>
            )}

            <div className={cn('p-5 sm:p-7 space-y-5', d.fanart_url && !fanartErr && '-mt-14 relative z-10')}>
              {/* Poster + Metadata */}
              <div className="flex flex-col gap-5 sm:flex-row">
                <div className="h-52 w-36 shrink-0 overflow-hidden rounded-2xl border border-white/15 bg-[#151B2A] shadow-xl">
                  <img
                    src={apiUrl(d.poster_url)}
                    alt={d.title}
                    className="h-full w-full object-cover"
                  />
                </div>

                <div className="min-w-0 flex-1 space-y-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="primary">JAV · {d.code}</Badge>
                    {d.in_lib && <Badge variant="ok">片库已有</Badge>}
                    {d.date && <Badge variant="muted">{d.date}</Badge>}
                    {d.length && (
                      <Badge variant="muted" className="inline-flex items-center gap-1">
                        <Clock className="h-3 w-3" />
                        {d.length}
                      </Badge>
                    )}
                    {d.maker && <Badge variant="default">{d.maker}</Badge>}
                    {d.series && <Badge variant="muted">系列：{d.series}</Badge>}
                  </div>

                  <h2 className="text-lg font-bold tracking-tight text-white sm:text-xl break-words">
                    {d.title}
                  </h2>

                  {d.director && (
                    <p className="text-xs text-slate-400">导演：{d.director}</p>
                  )}

                  {d.actresses.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-xs text-slate-400">出演：</span>
                      {d.actresses.map((act) => (
                        <button
                          key={act}
                          type="button"
                          onClick={() => jumpSearch(act)}
                          className="inline-flex items-center gap-1 rounded-full border border-rose-400/30 bg-rose-500/10 px-2.5 py-0.5 text-xs text-rose-200 hover:bg-rose-500/25 cursor-pointer"
                          title={`点击搜索「${act}」的全部资源`}
                        >
                          <User className="h-3 w-3" />
                          {act}
                        </button>
                      ))}
                    </div>
                  )}

                  {d.genres.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {d.genres.map((g) => (
                        <span
                          key={g}
                          className="rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-300"
                        >
                          {g}
                        </span>
                      ))}
                    </div>
                  )}

                  {/* Quick Actions */}
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    {d.in_lib && (
                      <Button size="sm" onClick={jumpLibrary}>
                        <Library className="h-3.5 w-3.5" />
                        去片库观看
                      </Button>
                    )}
                    <Button size="sm" variant="secondary" onClick={() => jumpSearch(d.code)}>
                      <Search className="h-3.5 w-3.5" />
                      搜同番号资源
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => copyCode(d.code)}>
                      <Copy className="h-3.5 w-3.5" />
                      复制番号
                    </Button>
                  </div>
                </div>
              </div>

              {/* Sample Preview Gallery (fast thumb grid + on-demand full lightbox) */}
              {d.samples && d.samples.length > 0 && (
                <div className="space-y-2.5 border-t border-white/[0.07] pt-4">
                  <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    <ImageIcon className="h-3.5 w-3.5 text-rose-400" />
                    剧照预览 ({d.samples.length})
                  </div>
                  <div className="grid grid-cols-3 gap-2 sm:grid-cols-4">
                    {d.samples.map((surl, idx) => {
                      const st = sampleState[idx]
                      const retry = sampleRetry[idx] || 0
                      const thumbUrl = `${surl}&q=thumb${retry ? `&r=${retry}` : ''}`
                      return (
                        <button
                          key={surl}
                          type="button"
                          onClick={() => {
                            if (st === 'err') {
                              setSampleState((prev) => {
                                const next = { ...prev }
                                delete next[idx]
                                return next
                              })
                              setSampleRetry((prev) => ({ ...prev, [idx]: retry + 1 }))
                            } else {
                              setPreviewIdx(idx + 1)
                            }
                          }}
                          className="group relative aspect-[4/3] overflow-hidden rounded-xl border border-white/[0.08] bg-[#0B0E16] cursor-pointer hover:border-rose-400/50"
                        >
                          {!st && (
                            <div className="absolute inset-0 animate-pulse bg-white/[0.04]" />
                          )}
                          {st === 'err' ? (
                            <div className="flex h-full w-full flex-col items-center justify-center gap-1 text-[10px] text-slate-500 hover:text-slate-300">
                              <ImageIcon className="h-4 w-4 opacity-50" />
                              <span>点击重试</span>
                            </div>
                          ) : (
                            <img
                              key={thumbUrl}
                              src={apiUrl(thumbUrl)}
                              alt={`${d.code} sample ${idx + 1}`}
                              loading="lazy"
                              decoding="async"
                              onLoad={() => setSampleState((prev) => ({ ...prev, [idx]: 'ok' }))}
                              onError={() => setSampleState((prev) => ({ ...prev, [idx]: 'err' }))}
                              className={cn(
                                'h-full w-full object-cover transition-all duration-300 group-hover:scale-105',
                                st === 'ok' ? 'opacity-100' : 'opacity-0',
                              )}
                            />
                          )}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </ModalShell>

      {/* Full-size Sample / Fanart Preview Lightbox */}
      <ModalShell
        open={previewIdx !== null && gallery.length > 0}
        onOpenChange={(o) => !o && setPreviewIdx(null)}
        maxWidthClass="md:max-w-5xl"
      >
        {previewIdx !== null && gallery[previewIdx] && (
          <div className="flex flex-col overflow-hidden bg-[#0B0E16]">
            <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] px-4 py-2.5 text-xs">
              <div className="flex items-center gap-2">
                <span className="font-medium text-white">
                  {previewIdx === 0 ? `${d?.code} 高清封面` : `${d?.code} 剧照 ${previewIdx} / ${gallery.length - 1}`}
                </span>
                {previewIdx > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.05] px-1.5 py-0.5 text-[10px] text-slate-300">
                    {previewLoaded ? (
                      '高清原图'
                    ) : (
                      <>
                        <Loader2 className="h-2.5 w-2.5 animate-spin text-rose-400" />
                        加载高清中…
                      </>
                    )}
                  </span>
                )}
              </div>
              <div className="flex items-center gap-1">
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={previewIdx <= 0}
                  onClick={() => setPreviewIdx((i) => (i !== null && i > 0 ? i - 1 : i))}
                >
                  <ChevronLeft className="h-4 w-4" />
                </Button>
                <span className="tnum px-1 text-slate-400">
                  {previewIdx + 1} / {gallery.length}
                </span>
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={previewIdx >= gallery.length - 1}
                  onClick={() => setPreviewIdx((i) => (i !== null && i < gallery.length - 1 ? i + 1 : i))}
                >
                  <ChevronRight className="h-4 w-4" />
                </Button>
                <Button size="xs" variant="ghost" onClick={() => setPreviewIdx(null)}>
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>
            <div
              className="relative flex min-h-[300px] max-h-[78vh] items-center justify-center bg-black p-3 select-none"
              onTouchStart={(e) => {
                touchStartX.current = e.touches[0]?.clientX ?? null
              }}
              onTouchEnd={(e) => {
                const sx = touchStartX.current
                touchStartX.current = null
                if (sx === null) return
                const dx = (e.changedTouches[0]?.clientX ?? sx) - sx
                if (dx > 50) setPreviewIdx((i) => (i !== null && i > 0 ? i - 1 : i))
                else if (dx < -50) setPreviewIdx((i) => (i !== null && i < gallery.length - 1 ? i + 1 : i))
              }}
            >
              {!previewLoaded && gallery[previewIdx].thumb !== gallery[previewIdx].full && (
                <img
                  src={apiUrl(gallery[previewIdx].thumb)}
                  alt={`${d?.code} thumb placeholder`}
                  className="pointer-events-none absolute max-h-[74vh] max-w-full object-contain opacity-70 blur-[1px]"
                />
              )}
              <img
                key={gallery[previewIdx].full}
                src={apiUrl(gallery[previewIdx].full)}
                alt={`${d?.code} preview`}
                onLoad={() => setPreviewLoaded(true)}
                onError={() => setPreviewLoaded(true)}
                className={cn(
                  'relative z-10 max-h-[74vh] max-w-full object-contain transition-opacity duration-200',
                  previewLoaded ? 'opacity-100' : 'opacity-0',
                )}
              />
            </div>
          </div>
        )}
      </ModalShell>
    </>
  )
}
