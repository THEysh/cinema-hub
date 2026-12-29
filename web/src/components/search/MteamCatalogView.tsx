import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  CloudDownload,
  CornerDownRight,
  Database,
  Download,
  ExternalLink,
  Film,
  Layers,
  List,
  ListChecks,
  Loader2,
  Pin,
  RefreshCw,
  Search,
  Sparkles,
  Star,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  apiUrl,
  posterUrl,
  streamMetaBatch,
  type CatalogCategory,
  type CatalogItem,
  type MetaItem,
  type SearchRow,
  type TmdbItem,
} from '@/lib/api'
import { cn } from '@/lib/utils'
import { useTier } from '@/components/shared/TierProvider'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { SaveDownloadDialog } from '@/components/search/SaveDownloadDialog'
import { TorrentFilesModal } from '@/components/search/TorrentFilesModal'
import { MediaDetailModal } from '@/components/media/MediaDetailModal'
import { JavDetailModal } from '@/components/shared/JavDetailModal'

const PAGE_LIMIT = 60

// 非影视类子分类（音乐/软件/游戏/电子书/有声书/体育/教育/写真/H-游戏/H-漫画）：跳过 TMDB/JAV 刮削，绝不张冠李戴
const NON_VIDEO_CAT_IDS = new Set([
  '406', '434', '407', '422', '423', '448', '427', '442', '451', '409',
  '411', '413', '425', '433',
])

function shouldScrapeMeta(it: CatalogItem, adultAllowed: boolean): boolean {
  if (it.adult && !adultAllowed) return false
  if (NON_VIDEO_CAT_IDS.has(it.category_id)) return false
  return true
}

function resolvePosterSrc(poster?: string): string {
  if (!poster) return ''
  if (poster.startsWith('/api/')) return apiUrl(poster)
  return posterUrl(poster)
}

function fmtRelativeTs(ts: number): string {
  if (!ts || ts <= 0) return '未同步'
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts))
  if (diff < 60) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  if (diff < 86400 * 30) return `${Math.floor(diff / 86400)} 天前`
  const d = new Date(ts * 1000)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

function fmtCreatedDate(ts: number): string {
  if (!ts || ts <= 0) return ''
  const d = new Date(ts * 1000)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${d.getFullYear()}-${mm}-${dd} ${hh}:${mi}`
}

function toSearchRow(it: CatalogItem): SearchRow {
  return {
    source: it.source,
    category: it.cat_label,
    cat_key: it.cat_key,
    cat_path: it.cat_path,
    adult: it.adult,
    adult_tag: it.adult_tag || undefined,
    labels: it.labels,
    small_descr: it.small_descr || undefined,
    title: it.title,
    size: it.size,
    size_bytes: it.size_bytes,
    seeders: it.seeders,
    leechers: it.leechers,
    url: it.url,
    discount: it.discount,
    free: it.free,
    sub_zh: it.sub_zh,
    sub_label: it.sub_label,
  }
}

/** 从标题或副标题提取轻量归并键，确保 TMDB 尚未返回前同片多规格也能先自动折叠 */
function fallbackTitleKey(it: CatalogItem): { key: string; label: string } {
  // 优先副标题第一段中文片名（如 "新聊斋 | 2026 | 第1季第25集..."）
  const sd = (it.small_descr || '').trim()
  if (sd) {
    const first = sd.split(/[|｜/／【\[]/)[0].trim()
    if (first.length >= 2 && first.length <= 36) {
      const norm = first.toLowerCase().replace(/[^0-9a-z\u3400-\u9fff]+/g, '')
      if (norm.length >= 2) {
        return { key: `sd:${it.mode}:${norm}`, label: first }
      }
    }
  }
  // 退回主标题去规格后缀
  const stripped = it.title
    .replace(/\b(?:S\d{1,2}E\d{1,4}(?:-E?\d{1,4})?|S\d{1,2}|EP?\d{1,4}|2160p|1080[pi]|720p|4K|UHD|WEB-?DL|Blu-?Ray|Remux|HDTV|x26[45]|H\.?26[45]|HEVC|AVC|HDR\d*|DV|DoVi|AAC[\d.]*|DDP[\d.]*|Atmos)\b.*/i, '')
    .replace(/[._-]+/g, ' ')
    .trim()
  const norm = stripped.toLowerCase().replace(/[^0-9a-z\u3400-\u9fff]+/g, '')
  if (norm.length >= 2) {
    return { key: `t:${it.mode}:${norm}`, label: stripped || it.title }
  }
  return { key: `tid:${it.tid}`, label: it.title }
}

interface CatalogFilmGroup {
  key: string
  displayTitle: string
  meta?: MetaItem
  items: CatalogItem[]
  hasFree: boolean
  maxSeeders: number
  resList: string[]
  latestCreated: number
}

export function MteamCatalogView() {
  const qc = useQueryClient()
  const { adultAllowed } = useTier()

  const [parentCatId, setParentCatId] = useState<string>('100')
  const [subCatId, setSubCatId] = useState<string>('')
  const activeCatId = subCatId || parentCatId

  const [viewLayout, setViewLayout] = useState<'flat' | 'grouped'>('flat')
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({})

  const [onlyFree, setOnlyFree] = useState(false)
  const [only4k, setOnly4k] = useState(false)
  const [only1080p, setOnly1080p] = useState(false)
  const [onlySub, setOnlySub] = useState(false)
  const [onlyUndl, setOnlyUndl] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [debouncedKw, setDebouncedKw] = useState('')
  const [sort, setSort] = useState<'newest' | 'seeders' | 'size'>('newest')
  const [offset, setOffset] = useState(0)

  const [syncingAction, setSyncingAction] = useState<'latest' | 'next' | null>(null)
  const [refreshingTid, setRefreshingTid] = useState<string | null>(null)
  const [starringTid, setStarringTid] = useState<string | null>(null)
  const [queuedUrls, setQueuedUrls] = useState<Record<string, boolean>>({})
  const [dlRows, setDlRows] = useState<SearchRow[] | null>(null)
  const [filesTarget, setFilesTarget] = useState<{
    url: string
    title: string
    cat_key?: string
    cat_path?: string
  } | null>(null)

  // 详情弹窗状态（TMDB / JAV）
  const [detailTmdb, setDetailTmdb] = useState<TmdbItem | null>(null)
  const [javDetailCode, setJavDetailCode] = useState<string | null>(null)

  // 视口懒加载元数据缓存（title -> MetaItem）
  const [metaMap, setMetaMap] = useState<Record<string, MetaItem>>({})
  const requestedMetaRef = useRef<Set<string>>(new Set())
  const pendingNormalRef = useRef<Set<string>>(new Set())
  const pendingAdultRef = useRef<Set<string>>(new Set())
  const flushTimerRef = useRef<number | null>(null)
  const observerRef = useRef<IntersectionObserver | null>(null)
  const rowElMapRef = useRef<WeakMap<Element, { title: string; adult: boolean }>>(new WeakMap())
  const metaAbortRef = useRef<AbortController | null>(null)
  const autoSyncedRef = useRef<Set<string>>(new Set())

  useEffect(() => {
    const t = window.setTimeout(() => {
      setDebouncedKw(keyword.trim())
      setOffset(0)
    }, 180)
    return () => window.clearTimeout(t)
  }, [keyword])

  const catsQ = useQuery({
    queryKey: ['mteam-catalog-cats', adultAllowed],
    queryFn: () => api.catalogCategories(false),
    staleTime: 15_000,
  })

  const categories = useMemo(() => catsQ.data?.categories || [], [catsQ.data])
  const normalCats = useMemo(() => categories.filter((c) => !c.adult), [categories])
  const adultCats = useMemo(
    () => (adultAllowed ? categories.filter((c) => c.adult) : []),
    [categories, adultAllowed],
  )
  const configured = catsQ.data?.configured ?? true

  const activeParent: CatalogCategory | undefined = useMemo(
    () => categories.find((c) => c.id === parentCatId),
    [categories, parentCatId],
  )
  const activeChildren = useMemo(() => {
    const ch = activeParent?.children || []
    return ch.length > 1 ? ch : []
  }, [activeParent])

  useEffect(() => {
    if (!adultAllowed && categories.length > 0) {
      const cur = categories.find((c) => c.id === parentCatId)
      if (!cur || cur.adult) {
        setParentCatId('100')
        setSubCatId('')
        setOffset(0)
      }
    }
  }, [adultAllowed, categories, parentCatId])

  const itemsQ = useQuery({
    queryKey: [
      'mteam-catalog-items',
      activeCatId,
      onlyFree,
      only4k,
      only1080p,
      onlySub,
      onlyUndl,
      debouncedKw,
      sort,
      offset,
      adultAllowed,
    ],
    queryFn: () =>
      api.catalogItems({
        cat: activeCatId,
        free: onlyFree,
        res4k: only4k,
        res1080p: only1080p,
        sub: onlySub,
        undl: onlyUndl,
        q: debouncedKw,
        sort,
        limit: PAGE_LIMIT,
        offset,
      }),
    placeholderData: (prev) => prev,
    staleTime: 10_000,
  })

  const items = useMemo(() => itemsQ.data?.items || [], [itemsQ.data])

  // 切换分类或分页时中止旧的在途识别请求
  useEffect(() => {
    if (metaAbortRef.current) {
      metaAbortRef.current.abort()
    }
    metaAbortRef.current = new AbortController()
    pendingNormalRef.current.clear()
    pendingAdultRef.current.clear()
    return () => {
      if (metaAbortRef.current) {
        metaAbortRef.current.abort()
        metaAbortRef.current = null
      }
    }
  }, [activeCatId, offset])

  // 微批量冲刷视口内待识别的标题到 streamMetaBatch：综合区显式 jav=false 走 TMDB，成人区 jav=true 走 JAV
  const scheduleMetaFlush = useCallback(() => {
    if (flushTimerRef.current != null) return
    flushTimerRef.current = window.setTimeout(() => {
      flushTimerRef.current = null
      const signal = metaAbortRef.current?.signal
      const normBatch = Array.from(pendingNormalRef.current).slice(0, 15)
      for (const t of normBatch) {
        pendingNormalRef.current.delete(t)
        requestedMetaRef.current.add(t)
      }
      if (normBatch.length > 0 && !signal?.aborted) {
        void streamMetaBatch(
          normBatch,
          (title, meta) => {
            if (signal?.aborted) return
            if (meta && (meta.poster || meta.title || meta.tmdb_id)) {
              setMetaMap((prev) => ({ ...prev, [title]: meta }))
            }
          },
          signal,
          { jav: false },
        ).catch(() => {})
      }

      const adultBatch = Array.from(pendingAdultRef.current).slice(0, 15)
      for (const t of adultBatch) {
        pendingAdultRef.current.delete(t)
        requestedMetaRef.current.add(t)
      }
      if (adultBatch.length > 0 && !signal?.aborted) {
        void streamMetaBatch(
          adultBatch,
          (title, meta) => {
            if (signal?.aborted) return
            if (meta && (meta.poster || meta.title || meta.jav_code)) {
              setMetaMap((prev) => ({ ...prev, [title]: meta }))
            }
          },
          signal,
          { jav: true },
        ).catch(() => {})
      }

      if (pendingNormalRef.current.size > 0 || pendingAdultRef.current.size > 0) {
        scheduleMetaFlush()
      }
    }, 120)
  }, [])

  const enqueueMetaTitle = useCallback(
    (title: string, isAdult: boolean) => {
      if (!title || requestedMetaRef.current.has(title)) return
      const q = isAdult ? pendingAdultRef.current : pendingNormalRef.current
      if (q.has(title)) return
      q.add(title)
      scheduleMetaFlush()
    },
    [scheduleMetaFlush],
  )

  // 初始化 IntersectionObserver（视口懒加载：滚到附近 240px 内才触发识别）
  useEffect(() => {
    const io = new IntersectionObserver(
      (entries) => {
        for (const ent of entries) {
          if (!ent.isIntersecting) continue
          const info = rowElMapRef.current.get(ent.target)
          if (info) {
            enqueueMetaTitle(info.title, info.adult)
            io.unobserve(ent.target)
          }
        }
      },
      { rootMargin: '240px 0px' },
    )
    observerRef.current = io
    return () => {
      io.disconnect()
      observerRef.current = null
      if (flushTimerRef.current != null) {
        window.clearTimeout(flushTimerRef.current)
        flushTimerRef.current = null
      }
    }
  }, [enqueueMetaTitle])

  // 首屏前 10 条影视资源立即预热，保证首屏秒出海报
  useEffect(() => {
    const firstVisible = items.filter((it) => shouldScrapeMeta(it, adultAllowed)).slice(0, 10)
    for (const it of firstVisible) {
      enqueueMetaTitle(it.title, it.adult)
    }
  }, [items, adultAllowed, enqueueMetaTitle])

  const bindObserve = useCallback(
    (it: CatalogItem) => (el: HTMLDivElement | null) => {
      if (!el || !observerRef.current) return
      if (!shouldScrapeMeta(it, adultAllowed)) return
      if (requestedMetaRef.current.has(it.title)) return
      rowElMapRef.current.set(el, { title: it.title, adult: it.adult })
      observerRef.current.observe(el)
    },
    [adultAllowed],
  )

  const openMetaDetail = useCallback((meta?: MetaItem) => {
    if (!meta) return
    if (meta.jav_code) {
      setJavDetailCode(meta.jav_code)
      return
    }
    if (meta.tmdb_id) {
      setDetailTmdb({
        id: meta.tmdb_id,
        kind: meta.kind || 'movie',
        title: meta.title || '',
        year: meta.year,
        poster: meta.poster,
        vote: meta.vote,
        overview: meta.overview,
        in_lib: meta.in_lib,
      })
    }
  }, [])

  // 按影片折叠视图的分组逻辑（相同 TMDB ID / JAV 番号 / IMDB / 归一化片名 自动合并）
  const filmGroups = useMemo<CatalogFilmGroup[]>(() => {
    if (viewLayout !== 'grouped') return []
    const map = new Map<string, CatalogFilmGroup>()
    for (const it of items) {
      const m = metaMap[it.title]
      let key = ''
      let displayTitle = ''
      if (m?.tmdb_id) {
        key = `tmdb:${m.kind || 'm'}:${m.tmdb_id}`
        displayTitle = m.title || it.title
      } else if (m?.jav_code) {
        key = `jav:${m.jav_code.toUpperCase()}`
        displayTitle = m.title ? `${m.jav_code} · ${m.title}` : m.jav_code
      } else if (it.imdb) {
        key = `imdb:${it.imdb}`
        displayTitle = m?.title || fallbackTitleKey(it).label
      } else {
        const fb = fallbackTitleKey(it)
        key = fb.key
        displayTitle = fb.label
      }
      const existing = map.get(key)
      if (!existing) {
        map.set(key, {
          key,
          displayTitle,
          meta: m,
          items: [it],
          hasFree: it.free,
          maxSeeders: it.seeders,
          resList: it.res ? [it.res.toUpperCase()] : [],
          latestCreated: it.created_ts,
        })
      } else {
        existing.items.push(it)
        if (!existing.meta && m) existing.meta = m
        if (m?.title && existing.displayTitle === it.title) existing.displayTitle = m.title
        if (it.free) existing.hasFree = true
        if (it.seeders > existing.maxSeeders) existing.maxSeeders = it.seeders
        if (it.res) {
          const rUp = it.res.toUpperCase()
          if (!existing.resList.includes(rUp)) existing.resList.push(rUp)
        }
        if (it.created_ts > existing.latestCreated) existing.latestCreated = it.created_ts
      }
    }
    return Array.from(map.values())
  }, [items, metaMap, viewLayout])

  const runSync = useCallback(
    async (targetCat: string, action: 'latest' | 'next', silent = false) => {
      if (syncingAction) return
      setSyncingAction(action)
      try {
        const res = await api.catalogSync(targetCat, action)
        if (!res.ok) {
          if (!silent) toast.error(res.error || '拉取失败')
          return
        }
        await Promise.all([
          qc.invalidateQueries({ queryKey: ['mteam-catalog-cats'] }),
          qc.invalidateQueries({ queryKey: ['mteam-catalog-items'] }),
        ])
        if (!silent) {
          toast.success(
            action === 'latest'
              ? `已刷新最新第 1 页（更新 ${res.fetched ?? 0} 条，本地共 ${res.cached_count ?? 0} 条）`
              : `已加载第 ${res.page ?? 1} 页（新增/更新 ${res.fetched ?? 0} 条，本地共 ${res.cached_count ?? 0} 条）`,
          )
        }
      } catch (err) {
        if (!silent) {
          toast.error(err instanceof Error ? err.message : '拉取馒头分类失败')
        }
      } finally {
        setSyncingAction(null)
      }
    },
    [qc, syncingAction],
  )

  useEffect(() => {
    if (!configured || syncingAction) return
    const prog = itemsQ.data?.progress
    if (!prog || itemsQ.isFetching) return
    if (prog.loaded_pages === 0 && prog.cached_count === 0 && !autoSyncedRef.current.has(activeCatId)) {
      autoSyncedRef.current.add(activeCatId)
      void runSync(activeCatId, 'latest', true)
    }
  }, [configured, syncingAction, itemsQ.data, itemsQ.isFetching, activeCatId, runSync])

  const handleRefreshItem = async (tid: string) => {
    if (refreshingTid) return
    setRefreshingTid(tid)
    try {
      const res = await api.catalogRefreshItem(tid)
      if (!res.ok) {
        toast.error(res.error || '刷新状态失败')
        return
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['mteam-catalog-items'] }),
        qc.invalidateQueries({ queryKey: ['mteam-catalog-cats'] }),
      ])
      if (res.deleted) {
        toast.warning(res.msg || '该种子在站内已删除，已从列表隐藏')
      } else {
        const it = res.item
        toast.success(
          `已更新实时状态：做种 ${it?.seeders ?? 0}${it?.discount ? ` · ${it.discount}` : ''}`,
        )
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '刷新状态失败')
    } finally {
      setRefreshingTid(null)
    }
  }

  const handleToggleFav = async (it: CatalogItem) => {
    if (starringTid) return
    setStarringTid(it.tid)
    const nextFav = !it.is_fav
    try {
      const res = await api.catalogFavorite(it.tid, nextFav)
      if (!res.ok) {
        toast.error(res.error || '收藏操作失败')
        return
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['mteam-catalog-items'] }),
        qc.invalidateQueries({ queryKey: ['mteam-catalog-cats'] }),
      ])
      toast.success(res.msg || (nextFav ? '已加入馒头收藏' : '已取消馒头收藏'))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '收藏操作失败')
    } finally {
      setStarringTid(null)
    }
  }

  const selectParent = (id: string) => {
    if (id === parentCatId && subCatId === '') return
    setParentCatId(id)
    setSubCatId('')
    setOffset(0)
  }

  const selectSub = (id: string) => {
    if (id === subCatId) return
    setSubCatId(id)
    setOffset(0)
  }

  const totalMatched = itemsQ.data?.total || 0
  const progress = itemsQ.data?.progress
  const curPageIdx = Math.floor(offset / PAGE_LIMIT) + 1
  const totalLocalPages = Math.max(1, Math.ceil(totalMatched / PAGE_LIMIT))

  /** 渲染单条种子（平铺视图 & 折叠组内共用） */
  const renderTorrentRow = (it: CatalogItem, opts?: { compact?: boolean }) => {
    const downloaded = it.in_qb || !!queuedUrls[it.url]
    const refreshing = refreshingTid === it.tid
    const starring = starringTid === it.tid
    const meta = metaMap[it.title]
    const pSrc = resolvePosterSrc(meta?.poster)
    const canOpenDetail = !!(meta && (meta.tmdb_id || meta.jav_code))
    const showPosterSlot = !opts?.compact && shouldScrapeMeta(it, adultAllowed)

    return (
      <div
        key={it.tid}
        ref={bindObserve(it)}
        className={cn(
          'group rounded-xl border border-white/[0.07] transition-colors',
          opts?.compact
            ? 'bg-white/[0.02] hover:bg-white/[0.05] px-3 py-2.5'
            : 'bg-[#111520]/85 hover:border-white/[0.15] hover:bg-[#141A28] px-4 py-3',
        )}
      >
        <div className="flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
          <div className="flex items-start gap-3 min-w-0 flex-1">
            {/* 48x72 Lazy Portrait Poster */}
            {showPosterSlot && (
              <button
                type="button"
                disabled={!canOpenDetail}
                onClick={() => openMetaDetail(meta)}
                title={canOpenDetail ? '点击查看影片详情与简介' : undefined}
                className={cn(
                  'relative h-[72px] w-[48px] shrink-0 overflow-hidden rounded-lg border border-white/[0.08] bg-[#0B0E17]',
                  canOpenDetail ? 'cursor-pointer hover:border-blue-400/60' : 'cursor-default',
                )}
              >
                {pSrc ? (
                  <img
                    src={pSrc}
                    alt={meta?.title || it.title}
                    loading="lazy"
                    className="h-full w-full object-cover"
                  />
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-slate-700">
                    <Film className="h-4 w-4" />
                  </div>
                )}
                {meta?.in_lib && (
                  <span className="absolute inset-x-0 bottom-0 bg-emerald-600/90 text-[9px] font-semibold text-white text-center leading-tight py-0.5">
                    在片库
                  </span>
                )}
              </button>
            )}

            <div className="min-w-0 flex-1 space-y-1.5">
              {/* Badges row */}
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span
                  className={cn(
                    'rounded px-1.5 py-0.5 font-medium',
                    it.adult ? 'bg-rose-500/15 text-rose-300' : 'bg-blue-500/15 text-blue-300',
                  )}
                >
                  {it.adult_tag || it.cat_label}
                </span>
                {it.topping_level > 0 && (
                  <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-300">
                    <Pin className="h-2.5 w-2.5" />
                    置顶
                  </span>
                )}
                {it.discount && (
                  <span
                    className={cn(
                      'rounded px-1.5 py-0.5 font-semibold',
                      it.free
                        ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                        : 'bg-sky-500/15 text-sky-300',
                    )}
                  >
                    {it.discount}
                  </span>
                )}
                {it.res && (
                  <span className="rounded bg-violet-500/15 px-1.5 py-0.5 font-medium text-violet-300 uppercase">
                    {it.res}
                  </span>
                )}
                {it.sub_zh && (
                  <span className="rounded bg-teal-500/15 px-1.5 py-0.5 font-medium text-teal-300">
                    {it.sub_label || '中字'}
                  </span>
                )}
                {it.labels.slice(0, 3).map((lb) => (
                  <span
                    key={lb}
                    className="rounded bg-white/[0.06] px-1.5 py-0.5 text-slate-300"
                  >
                    {lb}
                  </span>
                ))}
                {downloaded && (
                  <span className="inline-flex items-center gap-0.5 rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                    <Check className="h-3 w-3" />
                    已下载
                  </span>
                )}

                <span className="text-slate-400 tabular-nums ml-1">{it.size}</span>
                <span
                  className={cn(
                    'tabular-nums font-medium',
                    it.seeders >= 10
                      ? 'text-emerald-400'
                      : it.seeders > 0
                        ? 'text-amber-300'
                        : 'text-slate-500',
                  )}
                >
                  ↑ {it.seeders} 做种
                </span>
                {it.leechers > 0 && (
                  <span className="text-slate-500 tabular-nums">↓ {it.leechers}</span>
                )}
                {it.created_ts > 0 && (
                  <span className="text-slate-500 tabular-nums hidden md:inline">
                    · {fmtCreatedDate(it.created_ts)}
                  </span>
                )}
                {it.stale && (
                  <span
                    title={`此条数据拉取于 ${fmtRelativeTs(it.fetched_at)}，点右侧刷新按钮可获取最新做种数`}
                    className="text-amber-400/80 text-[10px]"
                  >
                    · 缓存较旧
                  </span>
                )}
              </div>

              {/* Recognized TMDB / JAV Strip (clickable -> opens detail modal) */}
              {!opts?.compact && canOpenDetail && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => openMetaDetail(meta)}
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-left transition-colors cursor-pointer',
                      meta?.jav_code
                        ? 'border-rose-400/30 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20'
                        : 'border-blue-400/25 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20',
                    )}
                    title="点击查看详情、评分与简介"
                  >
                    <Film className="h-3 w-3 shrink-0" />
                    <span className="font-medium">
                      {meta?.jav_code ? meta.jav_code : meta?.title}
                      {meta?.year ? ` (${meta.year})` : ''}
                    </span>
                    {meta?.vote != null && meta.vote > 0 && (
                      <span className="inline-flex items-center gap-0.5 text-amber-300 font-semibold">
                        <Star className="h-2.5 w-2.5 fill-amber-400" />
                        {Number(meta.vote).toFixed(1)}
                      </span>
                    )}
                    {meta?.in_lib && (
                      <span className="rounded bg-emerald-500/25 px-1 text-[10px] text-emerald-200">
                        已在片库
                      </span>
                    )}
                  </button>
                </div>
              )}

              {/* Title & Small description (click opens same detail modal as cover) */}
              {canOpenDetail ? (
                <button
                  type="button"
                  onClick={() => openMetaDetail(meta)}
                  title="点击查看影片详情与简介"
                  className="block w-full text-left space-y-1 cursor-pointer group/title"
                >
                  <div className="text-sm font-medium text-slate-100 group-hover/title:text-blue-300 transition-colors break-all leading-snug">
                    {it.title}
                  </div>
                  {it.small_descr && (
                    <p className="text-xs text-slate-400 group-hover/title:text-slate-300 transition-colors line-clamp-2 break-all">
                      {it.small_descr}
                    </p>
                  )}
                </button>
              ) : (
                <div className="space-y-1">
                  <div className="text-sm font-medium text-slate-100 break-all leading-snug">
                    {it.title}
                  </div>
                  {it.small_descr && (
                    <p className="text-xs text-slate-400 line-clamp-2 break-all">{it.small_descr}</p>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Actions */}
          <div className="flex flex-wrap items-center gap-1.5 shrink-0">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              title={it.is_fav ? '取消馒头收藏' : '加入馒头收藏'}
              disabled={starring || !configured}
              onClick={() => void handleToggleFav(it)}
              className={cn(
                'h-8 w-8 p-0',
                it.is_fav
                  ? 'text-amber-400 hover:text-amber-300'
                  : 'text-slate-400 hover:text-amber-300',
              )}
            >
              {starring ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Star className={cn('h-3.5 w-3.5', it.is_fav && 'fill-amber-400')} />
              )}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              title="实时刷新此种子的做种人数与促销状态"
              disabled={refreshing || !configured}
              onClick={() => void handleRefreshItem(it.tid)}
              className="h-8 w-8 p-0 text-slate-400 hover:text-slate-100"
            >
              <RefreshCw className={cn('h-3.5 w-3.5', refreshing && 'animate-spin text-blue-400')} />
            </Button>
            {it.page && (
              <a
                href={it.page}
                target="_blank"
                rel="noreferrer"
                title="在 M-Team 馒头官网打开此种子详情页"
                className="inline-flex h-8 items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-xs font-medium text-slate-300 transition-colors hover:border-blue-400/40 hover:bg-blue-500/10 hover:text-blue-200 whitespace-nowrap"
              >
                <ExternalLink className="h-3.5 w-3.5 shrink-0" />
                馒头
              </a>
            )}
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() =>
                setFilesTarget({
                  url: it.url,
                  title: it.title,
                  cat_key: it.cat_key,
                  cat_path: it.cat_path,
                })
              }
              className="h-8 gap-1 text-xs"
            >
              <ListChecks className="h-3.5 w-3.5" />
              解析文件
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => setDlRows([toSearchRow(it)])}
              className="h-8 gap-1 text-xs"
            >
              <Download className="h-3.5 w-3.5" />
              下载
            </Button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Category Selector & Sync Header */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#111520]/90 p-4 sm:p-5 shadow-xl shadow-black/25 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-blue-500/15 text-blue-400">
              <Database className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-100">馒头分类库（同步官网两级分类）</h2>
                <Badge variant="primary" className="text-[11px]">
                  视口懒识别 · TMDB / JAV
                </Badge>
              </div>
              <p className="text-xs text-slate-400 mt-0.5">
                动态同步官网大类、子分类与我的收藏；滚动时自动识别影片海报与评分，点击可查看详情与简介。
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={!configured || syncingAction !== null}
              onClick={() => void runSync(activeCatId, 'latest')}
              className="gap-1.5"
            >
              {syncingAction === 'latest' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              刷新最新
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={!configured || syncingAction !== null || (progress != null && !progress.has_more)}
              onClick={() => void runSync(activeCatId, 'next')}
              className="gap-1.5"
            >
              {syncingAction === 'next' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <CloudDownload className="h-3.5 w-3.5" />
              )}
              再拉 200 条
            </Button>
          </div>
        </div>

        {!configured && (
          <div className="flex items-center gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-amber-400" />
            <span>尚未配置 M-Team API Key，请先前往「管理中心 → 系统设置」填写后再拉取分类资源。</span>
          </div>
        )}

        {/* Level 1: Normal Categories + Favorites */}
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] font-medium text-slate-500 mr-1">综合区</span>
            {normalCats.map((c) => {
              const active = c.id === parentCatId
              const isFav = !!c.only_fav
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => selectParent(c.id)}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-all cursor-pointer border',
                    active
                      ? isFav
                        ? 'bg-amber-500/90 text-slate-950 border-amber-400 shadow-sm shadow-amber-500/30'
                        : 'bg-blue-600 text-white border-blue-500 shadow-sm shadow-blue-600/30'
                      : isFav
                        ? 'bg-amber-500/10 text-amber-300 border-amber-500/25 hover:bg-amber-500/20'
                        : 'bg-white/[0.03] text-slate-300 border-white/[0.06] hover:bg-white/[0.07] hover:text-white',
                  )}
                >
                  {isFav && <Star className={cn('h-3 w-3', active ? 'fill-slate-950' : 'fill-amber-400')} />}
                  <span>{c.label}</span>
                  {c.cached_count > 0 && (
                    <span
                      className={cn(
                        'rounded px-1.5 py-0.2 text-[10px] tabular-nums',
                        active
                          ? isFav
                            ? 'bg-black/15 text-slate-950'
                            : 'bg-white/20 text-white'
                          : 'bg-white/[0.06] text-slate-400',
                      )}
                    >
                      {c.cached_count}
                    </span>
                  )}
                </button>
              )
            })}
          </div>

          {/* Level 1: Adult Categories (L2 only) */}
          {adultCats.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 pt-2 border-t border-white/[0.05]">
              <span className="text-[11px] font-medium text-rose-400/80 mr-1">成人区</span>
              {adultCats.map((c) => {
                const active = c.id === parentCatId
                const isFav = !!c.only_fav
                return (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => selectParent(c.id)}
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-all cursor-pointer border',
                      active
                        ? isFav
                          ? 'bg-amber-500/90 text-slate-950 border-amber-400 shadow-sm shadow-amber-500/30'
                          : 'bg-rose-600 text-white border-rose-500 shadow-sm shadow-rose-600/30'
                        : isFav
                          ? 'bg-amber-500/10 text-amber-300 border-amber-500/25 hover:bg-amber-500/20'
                          : 'bg-rose-500/[0.05] text-slate-300 border-rose-500/15 hover:bg-rose-500/15 hover:text-white',
                    )}
                  >
                    {isFav && <Star className={cn('h-3 w-3', active ? 'fill-slate-950' : 'fill-amber-400')} />}
                    <span>{c.label}</span>
                    {c.cached_count > 0 && (
                      <span
                        className={cn(
                          'rounded px-1.5 py-0.2 text-[10px] tabular-nums',
                          active
                            ? isFav
                              ? 'bg-black/15 text-slate-950'
                              : 'bg-white/20 text-white'
                            : 'bg-rose-500/15 text-rose-300',
                        )}
                      >
                        {c.cached_count}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          )}

          {/* Level 2: Dynamic Sub-Categories Strip */}
          {activeChildren.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 rounded-xl bg-white/[0.025] border border-white/[0.06] px-3 py-2">
              <span className="inline-flex items-center gap-1 text-[11px] text-slate-500 mr-1">
                <CornerDownRight className="h-3 w-3" />
                {activeParent?.label}子分类
              </span>
              <button
                type="button"
                onClick={() => selectSub('')}
                className={cn(
                  'rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer border',
                  subCatId === ''
                    ? activeParent?.adult
                      ? 'bg-rose-500/25 text-rose-200 border-rose-500/40'
                      : 'bg-blue-500/25 text-blue-200 border-blue-500/40'
                    : 'bg-transparent text-slate-400 border-transparent hover:bg-white/[0.05] hover:text-slate-200',
                )}
              >
                全部
              </button>
              {activeChildren.map((ch) => {
                const subActive = subCatId === ch.id
                return (
                  <button
                    key={ch.id}
                    type="button"
                    onClick={() => selectSub(ch.id)}
                    className={cn(
                      'inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer border',
                      subActive
                        ? activeParent?.adult
                          ? 'bg-rose-500/25 text-rose-200 border-rose-500/40'
                          : 'bg-blue-500/25 text-blue-200 border-blue-500/40'
                        : 'bg-transparent text-slate-400 border-transparent hover:bg-white/[0.05] hover:text-slate-200',
                    )}
                  >
                    <span>{ch.label}</span>
                    {ch.cached_count > 0 && (
                      <span className="text-[10px] text-slate-500 tabular-nums">{ch.cached_count}</span>
                    )}
                  </button>
                )
              })}
            </div>
          )}
        </div>

        {/* Local Filter Bar + View Layout Switcher */}
        <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-white/[0.06]">
          <button
            type="button"
            onClick={() => {
              setOnlyFree((v) => !v)
              setOffset(0)
            }}
            className={cn(
              'rounded-lg px-2.5 py-1.5 text-xs font-medium border transition-colors cursor-pointer',
              onlyFree
                ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                : 'bg-white/[0.03] text-slate-400 border-white/[0.07] hover:text-slate-200',
            )}
          >
            仅免费
          </button>
          <button
            type="button"
            onClick={() => {
              setOnly4k((v) => !v)
              if (!only4k) setOnly1080p(false)
              setOffset(0)
            }}
            className={cn(
              'rounded-lg px-2.5 py-1.5 text-xs font-medium border transition-colors cursor-pointer',
              only4k
                ? 'bg-violet-500/20 text-violet-300 border-violet-500/40'
                : 'bg-white/[0.03] text-slate-400 border-white/[0.07] hover:text-slate-200',
            )}
          >
            4K
          </button>
          <button
            type="button"
            onClick={() => {
              setOnly1080p((v) => !v)
              if (!only1080p) setOnly4k(false)
              setOffset(0)
            }}
            className={cn(
              'rounded-lg px-2.5 py-1.5 text-xs font-medium border transition-colors cursor-pointer',
              only1080p
                ? 'bg-sky-500/20 text-sky-300 border-sky-500/40'
                : 'bg-white/[0.03] text-slate-400 border-white/[0.07] hover:text-slate-200',
            )}
          >
            1080P
          </button>
          <button
            type="button"
            onClick={() => {
              setOnlySub((v) => !v)
              setOffset(0)
            }}
            className={cn(
              'rounded-lg px-2.5 py-1.5 text-xs font-medium border transition-colors cursor-pointer',
              onlySub
                ? 'bg-teal-500/20 text-teal-300 border-teal-500/40'
                : 'bg-white/[0.03] text-slate-400 border-white/[0.07] hover:text-slate-200',
            )}
          >
            仅中字
          </button>
          <button
            type="button"
            onClick={() => {
              setOnlyUndl((v) => !v)
              setOffset(0)
            }}
            className={cn(
              'rounded-lg px-2.5 py-1.5 text-xs font-medium border transition-colors cursor-pointer',
              onlyUndl
                ? 'bg-blue-500/20 text-blue-300 border-blue-500/40'
                : 'bg-white/[0.03] text-slate-400 border-white/[0.07] hover:text-slate-200',
            )}
          >
            只看未下
          </button>

          <div className="relative flex-1 min-w-[170px] max-w-xs ml-auto">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="本地关键词过滤…"
              className="h-8 pl-8 pr-7 text-xs bg-[#0A0D14]"
            />
            {keyword && (
              <button
                type="button"
                onClick={() => setKeyword('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200 cursor-pointer"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          <select
            value={sort}
            onChange={(e) => {
              setSort(e.target.value as 'newest' | 'seeders' | 'size')
              setOffset(0)
            }}
            className="h-8 rounded-lg border border-white/[0.08] bg-[#0A0D14] px-2.5 text-xs text-slate-200 focus:outline-none focus:border-blue-500"
          >
            <option value="newest">最新发布</option>
            <option value="seeders">做种最多</option>
            <option value="size">体积最大</option>
          </select>

          {/* Flat vs Grouped View Toggle */}
          <div className="inline-flex items-center rounded-lg border border-white/[0.08] bg-[#0A0D14] p-0.5">
            <button
              type="button"
              onClick={() => setViewLayout('flat')}
              title="按种子平铺展示"
              className={cn(
                'inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors cursor-pointer',
                viewLayout === 'flat'
                  ? 'bg-blue-600 text-white'
                  : 'text-slate-400 hover:text-slate-200',
              )}
            >
              <List className="h-3 w-3" />
              平铺种子
            </button>
            <button
              type="button"
              onClick={() => setViewLayout('grouped')}
              title="把同一部片的多个规格折叠成一张卡片"
              className={cn(
                'inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors cursor-pointer',
                viewLayout === 'grouped'
                  ? 'bg-blue-600 text-white'
                  : 'text-slate-400 hover:text-slate-200',
              )}
            >
              <Layers className="h-3 w-3" />
              按影片折叠
            </button>
          </div>
        </div>

        {/* Sync Progress Strip */}
        {progress && (
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400 pt-1">
            <div className="flex flex-wrap items-center gap-3">
              <span>
                已缓存 <strong className="text-slate-200 tabular-nums">{progress.cached_count}</strong> 条
                {progress.total_count > 0 && (
                  <>
                    {' '}
                    / 站内约 <strong className="text-slate-200 tabular-nums">{progress.total_count.toLocaleString()}</strong> 条
                  </>
                )}
                {progress.loaded_pages > 0 && (
                  <span className="text-slate-500">（已拉 {progress.loaded_pages} 页）</span>
                )}
              </span>
              {totalMatched !== progress.cached_count && (
                <span className="text-blue-300">当前筛选命中 {totalMatched} 条</span>
              )}
              {viewLayout === 'grouped' && filmGroups.length > 0 && (
                <span className="text-sky-300">已折叠为 {filmGroups.length} 部影片</span>
              )}
            </div>
            <div className="flex items-center gap-1.5">
              <Clock className="h-3.5 w-3.5 text-slate-500" />
              <span className={cn(progress.stale && 'text-amber-300')}>
                上次同步：{fmtRelativeTs(progress.last_sync_at)}
                {progress.stale ? '（超过 24h，建议刷新最新）' : ''}
              </span>
            </div>
          </div>
        )}
      </section>

      {/* Results List */}
      {itemsQ.isLoading && items.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-16 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
          正在读取本地缓存…
        </div>
      ) : syncingAction && items.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-16 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
          正在向馒头拉取最新资源…
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-white/[0.08] bg-[#111520]/50 py-14 text-center space-y-3">
          <Sparkles className="mx-auto h-7 w-7 text-slate-600" />
          <p className="text-sm text-slate-400">
            {activeParent?.only_fav
              ? '你在馒头站内该分区暂无收藏资源；在官网或此处点星标收藏后，点「刷新最新」即可同步。'
              : progress && progress.cached_count > 0
                ? '当前筛选条件下暂无匹配结果，可尝试放宽过滤标签或清空关键词。'
                : '该分类暂未缓存数据，点击上方「刷新最新」拉取第 1 页（200 条）。'}
          </p>
          {(!progress || progress.cached_count === 0) && configured && (
            <Button
              type="button"
              size="sm"
              disabled={syncingAction !== null}
              onClick={() => void runSync(activeCatId, 'latest')}
            >
              <CloudDownload className="h-4 w-4" />
              立即拉取第 1 页
            </Button>
          )}
        </div>
      ) : viewLayout === 'grouped' ? (
        <div className="space-y-3">
          {filmGroups.map((grp) => {
            const head = grp.items[0]
            const pSrc = resolvePosterSrc(grp.meta?.poster)
            const canOpenDetail = !!(grp.meta && (grp.meta.tmdb_id || grp.meta.jav_code))
            const isOpen = !!expandedGroups[grp.key]
            const visibleSub = isOpen ? grp.items : grp.items.slice(0, 1)
            const hiddenCount = grp.items.length - visibleSub.length
            return (
              <div
                key={grp.key}
                ref={bindObserve(head)}
                className="rounded-2xl border border-white/[0.08] bg-[#111520]/90 p-4 space-y-3 shadow-md shadow-black/20"
              >
                <div className="flex items-start gap-3.5">
                  <button
                    type="button"
                    disabled={!canOpenDetail}
                    onClick={() => openMetaDetail(grp.meta)}
                    title={canOpenDetail ? '点击查看影片详情与简介' : undefined}
                    className={cn(
                      'relative h-[96px] w-[64px] shrink-0 overflow-hidden rounded-xl border border-white/[0.1] bg-[#0B0E17]',
                      canOpenDetail ? 'cursor-pointer hover:border-blue-400/60' : 'cursor-default',
                    )}
                  >
                    {pSrc ? (
                      <img
                        src={pSrc}
                        alt={grp.displayTitle}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                    ) : (
                      <div className="flex h-full w-full items-center justify-center text-slate-700">
                        <Film className="h-5 w-5" />
                      </div>
                    )}
                    {grp.meta?.in_lib && (
                      <span className="absolute inset-x-0 bottom-0 bg-emerald-600/90 text-[9px] font-semibold text-white text-center leading-tight py-0.5">
                        在片库
                      </span>
                    )}
                  </button>

                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={!canOpenDetail}
                        onClick={() => openMetaDetail(grp.meta)}
                        className={cn(
                          'text-sm sm:text-base font-semibold text-slate-100 text-left',
                          canOpenDetail && 'hover:text-blue-300 cursor-pointer',
                        )}
                      >
                        {grp.displayTitle}
                      </button>
                      {grp.meta?.year && (
                        <span className="text-xs text-slate-400">{grp.meta.year}</span>
                      )}
                      {grp.meta?.vote != null && grp.meta.vote > 0 && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-semibold text-amber-300">
                          <Star className="h-3 w-3 fill-amber-400" />
                          {Number(grp.meta.vote).toFixed(1)}
                        </span>
                      )}
                      <span className="rounded bg-white/[0.07] px-2 py-0.5 text-[11px] text-slate-300">
                        {grp.items.length} 个版本
                      </span>
                      {grp.hasFree && (
                        <span className="rounded bg-emerald-500/20 border border-emerald-500/30 px-1.5 py-0.5 text-[11px] font-medium text-emerald-300">
                          含免费
                        </span>
                      )}
                      {grp.resList.map((r) => (
                        <span
                          key={r}
                          className="rounded bg-violet-500/15 px-1.5 py-0.5 text-[11px] text-violet-300"
                        >
                          {r}
                        </span>
                      ))}
                      <span className="text-[11px] text-emerald-400 tabular-nums">
                        最高 ↑ {grp.maxSeeders} 做种
                      </span>
                    </div>

                    {grp.meta?.overview && (
                      <p className="text-xs text-slate-400 line-clamp-2 leading-relaxed">
                        {grp.meta.overview}
                      </p>
                    )}

                    {grp.items.length > 1 && (
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedGroups((prev) => ({ ...prev, [grp.key]: !prev[grp.key] }))
                        }
                        className="inline-flex items-center gap-1 text-xs text-blue-400 hover:text-blue-300 cursor-pointer pt-0.5"
                      >
                        <ChevronDown
                          className={cn('h-3.5 w-3.5 transition-transform', isOpen && 'rotate-180')}
                        />
                        {isOpen ? '收起其余版本' : `展开其余 ${hiddenCount} 个版本`}
                      </button>
                    )}
                  </div>
                </div>

                <div className="space-y-1.5 pt-1 border-t border-white/[0.05]">
                  {visibleSub.map((sub) => renderTorrentRow(sub, { compact: true }))}
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        <div className="space-y-2">
          {items.map((it) => renderTorrentRow(it))}
        </div>
      )}

      {/* Footer: Local Pagination + Load Next 200 */}
      {progress && (items.length > 0 || progress.has_more) && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/[0.07] bg-[#111520]/80 px-4 py-3">
          <div className="flex items-center gap-2 text-xs text-slate-400">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={offset <= 0}
              onClick={() => setOffset((o) => Math.max(0, o - PAGE_LIMIT))}
              className="h-8 gap-1"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              上一页
            </Button>
            <span className="tabular-nums px-1">
              第 {curPageIdx} / {totalLocalPages} 页（共 {totalMatched} 条）
            </span>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={offset + PAGE_LIMIT >= totalMatched}
              onClick={() => setOffset((o) => o + PAGE_LIMIT)}
              className="h-8 gap-1"
            >
              下一页
              <ChevronRight className="h-3.5 w-3.5" />
            </Button>
          </div>

          {progress.has_more && configured && (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={syncingAction !== null}
              onClick={() => void runSync(activeCatId, 'next')}
              className="gap-1.5"
            >
              {syncingAction === 'next' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <CloudDownload className="h-3.5 w-3.5" />
              )}
              再拉 200 条（加载第 {progress.loaded_pages + 1} 页）
            </Button>
          )}
        </div>
      )}

      {/* Download, Torrent Files, and TMDB/JAV Detail Modals */}
      <SaveDownloadDialog
        rows={dlRows}
        metaMap={metaMap}
        onClose={() => setDlRows(null)}
        onQueued={(urls) => {
          setQueuedUrls((prev) => {
            const next = { ...prev }
            for (const u of urls) next[u] = true
            return next
          })
        }}
      />
      <TorrentFilesModal
        target={filesTarget}
        onClose={() => setFilesTarget(null)}
        onQueued={(url) => setQueuedUrls((prev) => ({ ...prev, [url]: true }))}
      />
      <MediaDetailModal item={detailTmdb} onClose={() => setDetailTmdb(null)} />
      <JavDetailModal code={javDetailCode} onClose={() => setJavDetailCode(null)} />
    </div>
  )
}
