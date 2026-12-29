import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  ChevronLeft,
  ChevronRight,
  Compass,
  Flame,
  Info,
  Search,
  SlidersHorizontal,
  Star,
} from 'lucide-react'
import { api, posterUrl, type TmdbItem } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { PosterCard } from '@/components/media/PosterCard'
import { MediaDetailModal } from '@/components/media/MediaDetailModal'
import { cn } from '@/lib/utils'

const HOT_BOARDS: Array<{ id: string; title: string; subtitle: string }> = [
  { id: 'trending_day', title: '今日趋势', subtitle: 'TMDB 实时热门 · 电影与剧集' },
  { id: 'now_playing', title: '正在热映', subtitle: '院线热播新片' },
  { id: 'zh_movie', title: '华语热门电影', subtitle: '华语口碑热片' },
  { id: 'zh_tv', title: '华语热门剧集', subtitle: '热门华语剧集' },
  { id: 'upcoming', title: '即将上映', subtitle: '近期院线期待' },
  { id: 'movie_top', title: '高分电影', subtitle: 'TMDB 影史高分' },
  { id: 'tv_top', title: '高分剧集', subtitle: '高口碑剧集榜单' },
]

const MOVIE_GENRES = [
  ['', '全部风格'],
  ['28', '动作'],
  ['12', '冒险'],
  ['16', '动画'],
  ['35', '喜剧'],
  ['80', '犯罪'],
  ['18', '剧情'],
  ['14', '奇幻'],
  ['27', '恐怖'],
  ['878', '科幻'],
  ['53', '惊悚'],
  ['10749', '爱情'],
] as const

const TV_GENRES = [
  ['', '全部风格'],
  ['16', '动画'],
  ['10759', '动作冒险'],
  ['35', '喜剧'],
  ['80', '犯罪'],
  ['18', '剧情'],
  ['10765', '科幻奇幻'],
  ['9648', '悬疑'],
  ['99', '纪录片'],
] as const

const LANGS = [
  ['', '不限语言'],
  ['zh', '华语'],
  ['ja', '日语'],
  ['ko', '韩语'],
  ['en', '英语'],
] as const

function HotRail({
  board,
  onPick,
  eager = false,
}: {
  board: { id: string; title: string; subtitle: string }
  onPick: (it: TmdbItem) => void
  eager?: boolean
}) {
  const sectionRef = useRef<HTMLElement>(null)
  const scrollerRef = useRef<HTMLDivElement>(null)
  const [visible, setVisible] = useState(eager)

  useEffect(() => {
    if (visible) return
    const el = sectionRef.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true)
          io.disconnect()
        }
      },
      { rootMargin: '250px 0px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [visible])

  const q = useQuery({
    queryKey: ['hot', board.id],
    queryFn: () => api.hotBoard(board.id),
    enabled: visible,
    staleTime: 180_000,
    refetchInterval: (query) => (query.state.data?.warming ? 3000 : false),
  })

  const items = q.data?.items || []
  const scrollBy = (dir: number) => {
    const el = scrollerRef.current
    if (!el) return
    el.scrollBy({ left: dir * Math.max(360, el.clientWidth * 0.78), behavior: 'smooth' })
  }

  return (
    <section ref={sectionRef} className="space-y-3">
      <div className="flex items-end justify-between gap-2 px-0.5">
        <div>
          <h2 className="text-base font-semibold tracking-tight text-white md:text-lg">
            {board.title}
          </h2>
          <p className="text-xs text-slate-500">{board.subtitle}</p>
        </div>
        <div className="hidden sm:flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => scrollBy(-1)}
            aria-label="向左滚动"
            className="flex h-8 w-8 items-center justify-center rounded-full border border-white/[0.09] bg-white/[0.04] text-slate-300 transition-colors hover:bg-white/[0.1] hover:text-white cursor-pointer"
          >
            <ChevronLeft className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => scrollBy(1)}
            aria-label="向右滚动"
            className="flex h-8 w-8 items-center justify-center rounded-full border border-white/[0.09] bg-white/[0.04] text-slate-300 transition-colors hover:bg-white/[0.1] hover:text-white cursor-pointer"
          >
            <ChevronRight className="h-4 w-4" />
          </button>
        </div>
      </div>

      {q.isLoading || (q.data?.warming && items.length === 0) ? (
        <div className="flex gap-3.5 overflow-hidden">
          {Array.from({ length: 7 }).map((_, i) => (
            <div key={i} className="w-[138px] shrink-0 sm:w-[158px]">
              <Skeleton className="aspect-[2/3] w-full rounded-xl" />
              <Skeleton className="mt-2 h-3.5 w-3/4" />
            </div>
          ))}
        </div>
      ) : q.data?.error ? (
        <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] px-4 py-3 text-xs text-slate-400">
          {q.data.error}
        </div>
      ) : (
        <div
          ref={scrollerRef}
          className="flex gap-3.5 overflow-x-auto pb-2 snap-x snap-mandatory scroll-smooth"
        >
          {items.map((it, idx) => (
            <PosterCard
              key={`${board.id}-${it.kind}-${it.id}`}
              item={it}
              rank={idx + 1}
              onClick={onPick}
              className="w-[136px] shrink-0 snap-start sm:w-[158px]"
            />
          ))}
        </div>
      )}
    </section>
  )
}

export function DiscoverPage() {
  const navigate = useNavigate()
  const [tab, setTab] = useState<'hot' | 'explore'>('hot')
  const [heroIdx, setHeroIdx] = useState(0)
  const [selected, setSelected] = useState<TmdbItem | null>(null)

  // Explore filter state
  const [kind, setKind] = useState<'movie' | 'tv'>('movie')
  const [sort, setSort] = useState('popularity')
  const [genre, setGenre] = useState('')
  const [lang, setLang] = useState('')
  const [vote, setVote] = useState(0)
  const [queryInput, setQueryInput] = useState('')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const [accItems, setAccItems] = useState<TmdbItem[]>([])

  // Hero pulls from trending_day
  const trendQ = useQuery({
    queryKey: ['hot', 'trending_day'],
    queryFn: () => api.hotBoard('trending_day'),
    staleTime: 180_000,
    refetchInterval: (q) => (q.state.data?.warming ? 3000 : false),
  })

  const heroPool = (trendQ.data?.items || []).filter((x) => x.backdrop).slice(0, 6)
  const hero = heroPool[heroIdx % Math.max(1, heroPool.length)]

  // Gentle auto-advance every 9s
  useEffect(() => {
    if (heroPool.length <= 1 || selected) return
    const t = window.setInterval(() => setHeroIdx((i) => (i + 1) % heroPool.length), 9000)
    return () => window.clearInterval(t)
  }, [heroPool.length, selected])

  // Explore query
  const discQ = useQuery({
    queryKey: ['discover', kind, sort, genre, lang, vote, query, page],
    queryFn: () =>
      api.discover({
        kind,
        mode: query ? 'search' : 'discover',
        sort,
        genre,
        lang,
        vote,
        q: query,
        page,
      }),
    enabled: tab === 'explore',
    staleTime: 120_000,
    refetchInterval: (q) => (q.state.data?.warming ? 3000 : false),
  })

  // Accumulate pages when clicking Load More
  useEffect(() => {
    const items = discQ.data?.items || []
    if (!items.length && discQ.data?.warming) return
    if (page === 1) {
      setAccItems(items)
    } else if (items.length) {
      setAccItems((prev) => {
        const seen = new Set(prev.map((x) => `${x.kind}:${x.id}`))
        const add = items.filter((x) => !seen.has(`${x.kind}:${x.id}`))
        return [...prev, ...add]
      })
    }
  }, [discQ.data, page])

  const resetExplore = (fn: () => void) => {
    fn()
    setPage(1)
    setAccItems([])
  }

  const genres = kind === 'tv' ? TV_GENRES : MOVIE_GENRES

  return (
    <div className="space-y-7">
      {/* Full-bleed Cinema Hero Carousel */}
      {hero ? (
        <section className="relative overflow-hidden rounded-3xl border border-white/[0.09] bg-[#0F131F] shadow-2xl shadow-black/60 min-h-[300px] sm:min-h-[370px] flex items-end">
          {/* Backdrop image */}
          <img
            key={`${hero.kind}-${hero.id}`}
            src={posterUrl(hero.backdrop, 'w1280')}
            alt={hero.title}
            className="absolute inset-0 h-full w-full object-cover object-center transition-opacity duration-700"
          />
          {/* Dramatic Infuse-style dual vignette */}
          <div className="absolute inset-0 bg-gradient-to-r from-[#090B10]/95 via-[#090B10]/65 to-transparent" />
          <div className="absolute inset-0 bg-gradient-to-t from-[#090B10] via-transparent to-black/25" />

          <div className="relative z-10 flex w-full flex-col justify-end p-6 sm:p-9 md:max-w-2xl">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="primary">
                <Flame className="h-3 w-3" />
                今日趋势 #{(heroIdx % heroPool.length) + 1}
              </Badge>
              <Badge variant="default">{hero.kind === 'tv' ? '剧集' : '电影'}</Badge>
              {hero.year && <span className="tnum text-xs text-slate-300">{hero.year}</span>}
              {hero.vote != null && hero.vote > 0 && (
                <span className="tnum inline-flex items-center gap-1 text-xs font-semibold text-amber-300">
                  <Star className="h-3.5 w-3.5 fill-amber-400 text-amber-400" />
                  {Number(hero.vote).toFixed(1)}
                </span>
              )}
              {hero.in_lib && <Badge variant="ok">已在片库</Badge>}
            </div>

            <h1 className="mt-3 text-2xl font-bold tracking-tight text-white drop-shadow sm:text-4xl">
              {hero.title}
            </h1>

            <p className="mt-2.5 line-clamp-3 text-xs leading-relaxed text-slate-200/90 sm:text-sm">
              {hero.overview || '暂无简介，点击查看完整 TMDB 演职员表与分集详情。'}
            </p>

            <div className="mt-5 flex flex-wrap items-center gap-2.5">
              <Button size="lg" onClick={() => setSelected(hero)}>
                <Info className="h-4 w-4" />
                详情与分集
              </Button>
              <Button
                size="lg"
                variant="secondary"
                onClick={() => navigate(`/search?q=${encodeURIComponent(hero.title)}`)}
              >
                <Search className="h-4 w-4" />
                立即搜资源
              </Button>
            </div>
          </div>

          {/* Carousel dots */}
          {heroPool.length > 1 && (
            <div className="absolute bottom-5 right-6 z-10 flex items-center gap-1.5">
              {heroPool.map((h, i) => (
                <button
                  key={`${h.kind}-${h.id}`}
                  type="button"
                  aria-label={`切换到第 ${i + 1} 部`}
                  onClick={() => setHeroIdx(i)}
                  className={cn(
                    'h-1.5 rounded-full transition-all cursor-pointer',
                    i === heroIdx % heroPool.length
                      ? 'w-7 bg-blue-400'
                      : 'w-2 bg-white/30 hover:bg-white/60',
                  )}
                />
              ))}
            </div>
          )}
        </section>
      ) : trendQ.isLoading ? (
        <Skeleton className="h-[320px] w-full rounded-3xl" />
      ) : (
        <div className="flex flex-col items-center justify-center gap-3 rounded-3xl border border-dashed border-white/[0.1] bg-[#0F131F]/60 px-6 py-12 text-center">
          <p className="text-sm text-slate-400">
            {trendQ.isError ? 'TMDB 趋势榜单加载失败，请检查网络或代理设置' : '暂无可展示的趋势海报'}
          </p>
          <Button size="sm" variant="secondary" onClick={() => trendQ.refetch()}>
            重新加载
          </Button>
        </div>
      )}

      {/* Mode Switcher: Hot Rails vs Explore Filter Grid */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] pb-3">
        <div className="inline-flex rounded-xl border border-white/[0.08] bg-[#111520] p-1">
          <button
            type="button"
            onClick={() => setTab('hot')}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-lg px-4 py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'hot' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Flame className="h-3.5 w-3.5" />
            影院热榜
          </button>
          <button
            type="button"
            onClick={() => setTab('explore')}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-lg px-4 py-1.5 text-xs font-semibold transition-all cursor-pointer',
              tab === 'explore' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Compass className="h-3.5 w-3.5" />
            自由探索筛选
          </button>
        </div>

        <p className="text-xs text-slate-500">
          点击任意海报查看简介与演职员，或一键直达全站搜片
        </p>
      </div>

      {/* View 1: Curated Cinema Rails */}
      {tab === 'hot' ? (
        <div className="space-y-8">
          {HOT_BOARDS.map((b, idx) => (
            <HotRail key={b.id} board={b} onPick={setSelected} eager={idx < 2} />
          ))}
        </div>
      ) : (
        /* View 2: TMDB Explore Grid */
        <div className="space-y-5">
          {/* Filter Panel */}
          <div className="rounded-2xl border border-white/[0.07] bg-[#111520]/85 p-4 space-y-3.5">
            <form
              onSubmit={(e) => {
                e.preventDefault()
                resetExplore(() => setQuery(queryInput.trim()))
              }}
              className="flex gap-2"
            >
              <Input
                value={queryInput}
                onChange={(e) => setQueryInput(e.target.value)}
                placeholder="在 TMDB 电影/剧集库中按关键词查找…"
                className="max-w-md"
              />
              <Button type="submit" size="default">
                <Search className="h-4 w-4" />
                查找
              </Button>
              {query && (
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() =>
                    resetExplore(() => {
                      setQueryInput('')
                      setQuery('')
                    })
                  }
                >
                  清除关键词
                </Button>
              )}
            </form>

            {!query && (
              <div className="space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1 text-slate-500 w-12">
                    <SlidersHorizontal className="h-3 w-3" />
                    类型
                  </span>
                  {(['movie', 'tv'] as const).map((k) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() =>
                        resetExplore(() => {
                          setKind(k)
                          setGenre('')
                        })
                      }
                      className={cn(
                        'rounded-lg px-3 py-1 font-medium transition-colors cursor-pointer',
                        kind === k
                          ? 'bg-blue-500/20 text-blue-300 border border-blue-400/35'
                          : 'bg-white/[0.04] text-slate-400 hover:text-slate-200',
                      )}
                    >
                      {k === 'movie' ? '电影' : '剧集'}
                    </button>
                  ))}

                  <span className="ml-3 text-slate-500">排序</span>
                  {(
                    [
                      ['popularity', '最热门'],
                      ['vote', '高评分'],
                      ['newest', '最新上映'],
                    ] as const
                  ).map(([s, lbl]) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => resetExplore(() => setSort(s))}
                      className={cn(
                        'rounded-lg px-2.5 py-1 transition-colors cursor-pointer',
                        sort === s
                          ? 'bg-blue-500/20 text-blue-300 border border-blue-400/35'
                          : 'bg-white/[0.04] text-slate-400 hover:text-slate-200',
                      )}
                    >
                      {lbl}
                    </button>
                  ))}

                  <span className="ml-3 text-slate-500">语言</span>
                  {LANGS.map(([l, lbl]) => (
                    <button
                      key={l || 'all'}
                      type="button"
                      onClick={() => resetExplore(() => setLang(l))}
                      className={cn(
                        'rounded-lg px-2.5 py-1 transition-colors cursor-pointer',
                        lang === l
                          ? 'bg-blue-500/20 text-blue-300 border border-blue-400/35'
                          : 'bg-white/[0.04] text-slate-400 hover:text-slate-200',
                      )}
                    >
                      {lbl}
                    </button>
                  ))}

                  <span className="ml-3 text-slate-500">评分</span>
                  {[0, 6, 7, 8].map((v) => (
                    <button
                      key={v}
                      type="button"
                      onClick={() => resetExplore(() => setVote(v))}
                      className={cn(
                        'tnum rounded-lg px-2.5 py-1 transition-colors cursor-pointer',
                        vote === v
                          ? 'bg-amber-500/20 text-amber-300 border border-amber-400/35'
                          : 'bg-white/[0.04] text-slate-400 hover:text-slate-200',
                      )}
                    >
                      {v === 0 ? '不限' : `≥ ${v}.0`}
                    </button>
                  ))}
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-slate-500 w-12">风格</span>
                  {genres.map(([g, lbl]) => (
                    <button
                      key={g || 'all'}
                      type="button"
                      onClick={() => resetExplore(() => setGenre(g))}
                      className={cn(
                        'rounded-lg px-2.5 py-1 transition-colors cursor-pointer',
                        genre === g
                          ? 'bg-blue-500/20 text-blue-300 border border-blue-400/35'
                          : 'bg-white/[0.04] text-slate-400 hover:text-slate-200',
                      )}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Results Grid */}
          {discQ.isLoading && accItems.length === 0 ? (
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
              {Array.from({ length: 12 }).map((_, i) => (
                <div key={i}>
                  <Skeleton className="aspect-[2/3] w-full rounded-xl" />
                  <Skeleton className="mt-2 h-3.5 w-3/4" />
                </div>
              ))}
            </div>
          ) : discQ.isError && accItems.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-rose-500/20 bg-rose-500/[0.04] py-14 text-center text-sm text-slate-300">
              <span>探索列表加载失败，请检查 TMDB 网络或代理</span>
              <Button size="sm" variant="secondary" onClick={() => discQ.refetch()}>
                重试
              </Button>
            </div>
          ) : accItems.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-white/[0.1] py-16 text-center text-sm text-slate-400">
              {discQ.data?.warming ? '正在从 TMDB 预热推荐数据，请稍候…' : '当前筛选条件下没有找到作品'}
            </div>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
                {accItems.map((it) => (
                  <PosterCard key={`${it.kind}-${it.id}`} item={it} onClick={setSelected} />
                ))}
              </div>
              {(discQ.data?.total_pages || 1) > page && (
                <div className="flex justify-center pt-2">
                  <Button
                    variant="secondary"
                    size="lg"
                    disabled={discQ.isFetching}
                    onClick={() => setPage((p) => p + 1)}
                  >
                    {discQ.isFetching ? '加载中…' : `加载更多（第 ${page} / ${discQ.data?.total_pages} 页）`}
                  </Button>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* Unified TMDB Media Detail Modal */}
      <MediaDetailModal item={selected} onClose={() => setSelected(null)} />
    </div>
  )
}
