import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, Film, Loader2, RefreshCw, Search, Star, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, apiUrl, type TmdbSearchCandidate } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { ModalShell } from '@/components/ui/ModalShell'

interface ManualMatchModalProps {
  src: string | null
  defaultTitle?: string
  defaultKind?: 'movie' | 'tv'
  onClose: () => void
}

/**
 * 手动/重新识别弹窗：
 * - 支持一键自动重识别；
 * - 支持按片名手动搜索 TMDB 候选列表（电影/剧集切换），人工确认准确条目后落盘改名并重写 NFO。
 */
export function ManualMatchModal({
  src,
  defaultTitle = '',
  defaultKind = 'movie',
  onClose,
}: ManualMatchModalProps) {
  const qc = useQueryClient()
  const [q, setQ] = useState('')
  const [kind, setKind] = useState<'movie' | 'tv'>(defaultKind)
  const [items, setItems] = useState<TmdbSearchCandidate[]>([])
  const [searched, setSearched] = useState(false)

  const searchMut = useMutation({
    mutationFn: ({ kw, k }: { kw: string; k: 'movie' | 'tv' }) => api.tmdbSearch(kw, k),
    onSuccess: (res) => {
      setSearched(true)
      if (res.ok === false) {
        toast.error(res.error || 'TMDB 搜索失败')
        setItems([])
        return
      }
      setItems(res.items || [])
    },
    onError: (e: Error) => {
      setSearched(true)
      toast.error(e.message || 'TMDB 搜索失败')
    },
  })

  useEffect(() => {
    if (!src) return
    const initQ = (defaultTitle || src).trim()
    setQ(initQ)
    setKind(defaultKind)
    setItems([])
    setSearched(false)
    if (initQ) {
      searchMut.mutate({ kw: initQ, k: defaultKind })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [src])

  const autoReidMut = useMutation({
    mutationFn: () => api.reidentify(src!),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '自动重识别失败')
      toast.success(res.msg || '已重新识别并更新元数据')
      qc.invalidateQueries({ queryKey: ['library'] })
      qc.invalidateQueries({ queryKey: ['lib-detail'] })
      onClose()
    },
    onError: (e: Error) => toast.error(e.message || '自动重识别失败'),
  })

  const matchMut = useMutation({
    mutationFn: (cand: TmdbSearchCandidate) => api.manualMatch(src!, cand.tmdb_id, cand.kind),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '手动匹配失败')
      toast.success(res.msg || '已按所选 TMDB 条目重新整理并刷新 Jellyfin')
      qc.invalidateQueries({ queryKey: ['library'] })
      qc.invalidateQueries({ queryKey: ['lib-detail'] })
      onClose()
    },
    onError: (e: Error) => toast.error(e.message || '手动匹配失败'),
  })

  return (
    <ModalShell open={!!src} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-2xl">
      <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
        <div className="min-w-0 pr-2">
          <DialogPrimitive.Title className="text-base font-semibold text-white">
            手动识别 / 更改 TMDB 匹配
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-0.5 truncate text-[11px] text-slate-400">
            {src}
          </DialogPrimitive.Description>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="space-y-4 p-5 overflow-y-auto max-h-[75vh]">
        {/* Search Bar + Auto-Reidentify Fallback */}
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (q.trim()) searchMut.mutate({ kw: q.trim(), k: kind })
          }}
          className="flex flex-wrap items-center gap-2"
        >
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value as 'movie' | 'tv')}
            className="h-9 rounded-xl border border-white/[0.1] bg-[#0B0F19] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
          >
            <option value="movie">电影</option>
            <option value="tv">剧集</option>
          </select>
          <Input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="输入片名或英文原名搜索 TMDB…"
            className="h-9 flex-1 min-w-[180px] text-xs"
          />
          <Button size="sm" type="submit" disabled={searchMut.isPending || !q.trim()}>
            {searchMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
            搜索
          </Button>
          <Button
            size="sm"
            type="button"
            variant="secondary"
            disabled={autoReidMut.isPending || matchMut.isPending}
            onClick={() => autoReidMut.mutate()}
            title="不选候选，直接重跑系统自动识别链"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${autoReidMut.isPending ? 'animate-spin' : ''}`} />
            自动重识别
          </Button>
        </form>

        {/* Candidate List */}
        {searchMut.isPending ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
            正在检索 TMDB 候选条目…
          </div>
        ) : items.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-10 text-center text-xs text-slate-500">
            {searched ? '没有找到匹配的 TMDB 条目，试试换英文原名或切换电影/剧集类型' : '输入片名后点击搜索'}
          </div>
        ) : (
          <div className="space-y-2.5">
            {items.map((it) => {
              const picking = matchMut.isPending && matchMut.variables?.tmdb_id === it.tmdb_id
              return (
                <div
                  key={`${it.kind}-${it.tmdb_id}`}
                  className="flex items-start gap-3 rounded-xl border border-white/[0.07] bg-white/[0.025] p-3 transition-colors hover:border-blue-400/35"
                >
                  <div className="h-20 w-14 shrink-0 overflow-hidden rounded-lg border border-white/10 bg-[#0B0E16]">
                    {it.poster ? (
                      <img src={apiUrl(it.poster)} alt={it.title} className="h-full w-full object-cover" />
                    ) : (
                      <div className="flex h-full w-full items-center justify-center text-slate-600">
                        <Film className="h-5 w-5" />
                      </div>
                    )}
                  </div>
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-semibold text-white">{it.title}</span>
                      {it.year && <Badge variant="muted">{it.year}</Badge>}
                      <Badge variant="default">TMDB #{it.tmdb_id}</Badge>
                      {(it.vote || 0) > 0 && (
                        <span className="tnum inline-flex items-center gap-0.5 text-[11px] text-amber-300">
                          <Star className="h-3 w-3 fill-amber-400 text-amber-400" />
                          {it.vote?.toFixed(1)}
                        </span>
                      )}
                    </div>
                    {it.original && <p className="truncate text-[11px] text-slate-400">{it.original}</p>}
                    {it.overview && (
                      <p className="line-clamp-2 text-[11px] leading-relaxed text-slate-400">{it.overview}</p>
                    )}
                  </div>
                  <Button
                    size="xs"
                    disabled={matchMut.isPending || autoReidMut.isPending}
                    onClick={() => matchMut.mutate(it)}
                    className="shrink-0 self-center"
                  >
                    {picking ? <Loader2 className="h-3 w-3 animate-spin" /> : <Check className="h-3 w-3" />}
                    {picking ? '匹配中…' : '选择此项'}
                  </Button>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </ModalShell>
  )
}
