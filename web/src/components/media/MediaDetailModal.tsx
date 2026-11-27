import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Calendar, Check, Clock, Film, Search, Star, X } from 'lucide-react'
import { api, posterUrl, type TmdbItem } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { ModalShell } from '@/components/ui/ModalShell'
import { cn } from '@/lib/utils'

interface MediaDetailModalProps {
  item: TmdbItem | null
  onClose: () => void
}

export function MediaDetailModal({ item, onClose }: MediaDetailModalProps) {
  const navigate = useNavigate()
  const [seasonNum, setSeasonNum] = useState<number | null>(null)

  const detailQ = useQuery({
    queryKey: ['tmdb-detail', item?.kind, item?.id],
    queryFn: () => api.tmdbDetail(item!.id, item!.kind),
    enabled: !!item,
    staleTime: 300_000,
  })

  const detail = detailQ.data?.detail || item

  // Default to Season 1 (or first non-zero season) for TV shows
  useEffect(() => {
    if (!item || item.kind !== 'tv') {
      setSeasonNum(null)
      return
    }
    const seasons = detailQ.data?.detail?.seasons || []
    if (seasons.length > 0 && seasonNum === null) {
      const first = seasons.find((s) => s.n > 0) || seasons[0]
      setSeasonNum(first.n)
    }
  }, [item, detailQ.data, seasonNum])

  // Reset season when switching item
  useEffect(() => {
    setSeasonNum(null)
  }, [item?.id, item?.kind])

  const seasonQ = useQuery({
    queryKey: ['tmdb-season', item?.id, seasonNum],
    queryFn: () => api.tmdbSeason(item!.id, seasonNum!),
    enabled: !!item && item.kind === 'tv' && seasonNum !== null,
    staleTime: 300_000,
  })

  const goSearch = (q: string) => {
    onClose()
    navigate(`/search?q=${encodeURIComponent(q)}`)
  }

  const goLibrary = (q: string) => {
    onClose()
    navigate(`/library?q=${encodeURIComponent(q)}`)
  }

  const backdropSrc = detail?.backdrop ? posterUrl(detail.backdrop, 'w1280') : ''
  const posterSrc = detail?.poster ? posterUrl(detail.poster, 'w342') : ''
  const genres = detailQ.data?.detail?.genres || []
  const cast = detailQ.data?.detail?.cast || []
  const directors = detailQ.data?.detail?.directors || []
  const seasons = detailQ.data?.detail?.seasons || []
  const runtime = detailQ.data?.detail?.runtime
  const episodes = seasonQ.data?.season?.episodes || []

  return (
    <ModalShell open={!!item} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-3xl">
          <DialogPrimitive.Title className="sr-only">
            {detail?.title || '影片详情'}
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">
            TMDB 作品元数据与分集信息
          </DialogPrimitive.Description>

          {/* Close floating button */}
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭"
            className="absolute right-4 top-4 z-20 flex h-9 w-9 items-center justify-center rounded-full bg-black/55 text-slate-200 backdrop-blur-md border border-white/15 transition-colors hover:bg-black/80 hover:text-white cursor-pointer"
          >
            <X className="h-4.5 w-4.5" />
          </button>

          <div className="flex-1 overflow-y-auto">
            {/* Hero Backdrop */}
            <div className="relative h-52 w-full bg-[#141A28] sm:h-64 md:h-72">
              {backdropSrc ? (
                <img
                  src={backdropSrc}
                  alt=""
                  className="h-full w-full object-cover object-center"
                />
              ) : (
                <div className="h-full w-full bg-gradient-to-br from-blue-950/60 via-[#121726] to-[#0E121C]" />
              )}
              <div className="absolute inset-0 bg-gradient-to-t from-[#0E121C] via-[#0E121C]/50 to-black/25" />
            </div>

            {/* Body overlapping backdrop */}
            <div className="relative -mt-24 px-5 pb-8 sm:px-7">
              <div className="flex flex-col gap-5 sm:flex-row sm:items-end">
                {/* Poster */}
                <div className="hidden sm:block h-48 w-32 shrink-0 overflow-hidden rounded-2xl border border-white/15 bg-[#151B2A] shadow-2xl shadow-black/70">
                  {posterSrc ? (
                    <img src={posterSrc} alt={detail?.title} className="h-full w-full object-cover" />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center text-slate-600">
                      <Film className="h-8 w-8" />
                    </div>
                  )}
                </div>

                {/* Title & Meta */}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="primary">{detail?.kind === 'tv' ? '剧集' : '电影'}</Badge>
                    {detail?.in_lib && (
                      <Badge variant="ok">
                        <Check className="h-3 w-3" />
                        已在片库
                      </Badge>
                    )}
                    {detail?.vote != null && detail.vote > 0 && (
                      <span className="tnum inline-flex items-center gap-1 text-xs font-semibold text-amber-300">
                        <Star className="h-3.5 w-3.5 fill-amber-400 text-amber-400" />
                        {Number(detail.vote).toFixed(1)}
                        {detail.votes ? <span className="font-normal text-slate-400">({detail.votes})</span> : null}
                      </span>
                    )}
                  </div>

                  <h2 className="mt-2 text-2xl font-bold tracking-tight text-white sm:text-3xl">
                    {detail?.title || '未命名'}
                  </h2>
                  {detail?.original && detail.original !== detail.title && (
                    <p className="mt-0.5 text-xs text-slate-400">{detail.original}</p>
                  )}

                  <div className="tnum mt-2.5 flex flex-wrap items-center gap-3 text-xs text-slate-300">
                    {(detail?.date || detail?.year) && (
                      <span className="inline-flex items-center gap-1">
                        <Calendar className="h-3.5 w-3.5 text-slate-500" />
                        {detail.date || detail.year}
                      </span>
                    )}
                    {runtime ? (
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3.5 w-3.5 text-slate-500" />
                        {runtime} 分钟
                      </span>
                    ) : null}
                    {genres.slice(0, 4).map((g) => (
                      <span key={g} className="rounded-md bg-white/[0.06] px-2 py-0.5 text-[11px] text-slate-300">
                        {g}
                      </span>
                    ))}
                  </div>
                </div>
              </div>

              {/* Action Bar */}
              <div className="mt-5 flex flex-wrap items-center gap-2.5">
                <Button size="lg" onClick={() => goSearch(detail?.title || '')}>
                  <Search className="h-4 w-4" />
                  搜索下载资源
                </Button>
                {detail?.original && detail.original !== detail.title && (
                  <Button size="lg" variant="secondary" onClick={() => goSearch(detail.original!)}>
                    用原名搜种
                  </Button>
                )}
                {detail?.in_lib && (
                  <Button size="lg" variant="secondary" className="text-emerald-300" onClick={() => goLibrary(detail.title || '')}>
                    <Film className="h-4 w-4" />
                    在片库中查看
                  </Button>
                )}
              </div>

              {/* Overview */}
              <div className="mt-6">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">剧情简介</h3>
                {detailQ.isLoading && !detail?.overview ? (
                  <div className="mt-2 space-y-2">
                    <Skeleton className="h-4 w-full" />
                    <Skeleton className="h-4 w-4/5" />
                  </div>
                ) : (
                  <p className="mt-2 text-sm leading-relaxed text-slate-300">
                    {detail?.overview || '暂无中文简介'}
                  </p>
                )}
              </div>

              {/* Credits */}
              {(directors.length > 0 || cast.length > 0) && (
                <div className="mt-6 space-y-3">
                  {directors.length > 0 && (
                    <div className="text-xs text-slate-400">
                      <span className="text-slate-500">导演：</span>
                      <span className="text-slate-200">{directors.join(' / ')}</span>
                    </div>
                  )}
                  {cast.length > 0 && (
                    <div>
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-2.5">主要演员</h3>
                      <div className="flex gap-2.5 overflow-x-auto pb-2">
                        {cast.slice(0, 10).map((c) => (
                          <div
                            key={`${c.name}-${c.role || ''}`}
                            className="w-24 shrink-0 rounded-xl border border-white/[0.06] bg-white/[0.03] p-2 text-center"
                          >
                            <div className="mx-auto h-12 w-12 overflow-hidden rounded-full bg-white/[0.06]">
                              {c.photo ? (
                                <img
                                  src={posterUrl(c.photo, 'w185')}
                                  alt={c.name}
                                  loading="lazy"
                                  className="h-full w-full object-cover"
                                />
                              ) : (
                                <div className="flex h-full w-full items-center justify-center text-xs text-slate-500">
                                  {c.name.slice(0, 1)}
                                </div>
                              )}
                            </div>
                            <p className="mt-1.5 truncate text-[11px] font-medium text-slate-200">{c.name}</p>
                            {c.role && <p className="truncate text-[10px] text-slate-500">{c.role}</p>}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* TV Seasons & Episodes */}
              {detail?.kind === 'tv' && seasons.length > 0 && (
                <div className="mt-7 border-t border-white/[0.07] pt-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-white">分集列表</h3>
                    <div className="flex flex-wrap gap-1.5">
                      {seasons.map((s) => (
                        <button
                          key={s.n}
                          type="button"
                          onClick={() => setSeasonNum(s.n)}
                          className={cn(
                            'rounded-lg px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                            seasonNum === s.n
                              ? 'bg-blue-600 text-white'
                              : 'bg-white/[0.06] text-slate-300 hover:bg-white/[0.12]',
                          )}
                        >
                          {s.n === 0 ? '特别篇' : `第 ${s.n} 季`}
                          {s.eps ? ` (${s.eps})` : ''}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="mt-3 space-y-2">
                    {seasonQ.isLoading ? (
                      <>
                        <Skeleton className="h-16 w-full" />
                        <Skeleton className="h-16 w-full" />
                      </>
                    ) : seasonQ.data?.error ? (
                      <p className="rounded-xl bg-white/[0.03] p-4 text-xs text-slate-400">
                        {seasonQ.data.error}
                      </p>
                    ) : (
                      episodes.map((ep) => (
                        <div
                          key={ep.n}
                          className="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.025] p-2.5 transition-colors hover:border-white/[0.12]"
                        >
                          <div className="relative h-16 w-28 shrink-0 overflow-hidden rounded-lg bg-[#141A28]">
                            {ep.s ? (
                              <img
                                src={posterUrl(ep.s, 'w342')}
                                alt=""
                                loading="lazy"
                                className="h-full w-full object-cover"
                              />
                            ) : (
                              <div className="flex h-full w-full items-center justify-center text-[11px] text-slate-600">
                                E{String(ep.n).padStart(2, '0')}
                              </div>
                            )}
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center justify-between gap-2">
                              <p className="truncate text-xs font-semibold text-slate-100">
                                <span className="tnum text-blue-400 mr-1.5">E{String(ep.n).padStart(2, '0')}</span>
                                {ep.t || `第 ${ep.n} 集`}
                              </p>
                              <button
                                type="button"
                                onClick={() => goSearch(`${detail.title} ${ep.n}`)}
                                className="shrink-0 rounded-md bg-blue-500/15 px-2 py-0.5 text-[11px] text-blue-300 hover:bg-blue-500/25 cursor-pointer"
                              >
                                搜本集
                              </button>
                            </div>
                            <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-slate-400">
                              {ep.o || '暂无简介'}
                            </p>
                            {ep.d && <p className="tnum mt-1 text-[10px] text-slate-500">{ep.d}</p>}
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
    </ModalShell>
  )
}
