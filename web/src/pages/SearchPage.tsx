import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import {
  Check,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  Database,
  Download,
  Film,
  ListChecks,
  Loader2,
  Search,
  SlidersHorizontal,
  Sparkles,
  Star,
  X,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  apiUrl,
  posterUrl,
  streamMetaBatch,
  type MetaItem,
  type SearchRow,
  type TmdbItem,
} from '@/lib/api'
import { parseTorrentTags } from '@/lib/torrentTags'
import { buildTvFullCoverCombo } from '@/lib/smartPick'
import { useOwnedStatus } from '@/lib/ownedStatus'
import {
  computeSelectionCoverage,
  extractGroupFacets,
  facetLabelOf,
  fillMissingWithFallback,
  filterGroupRows,
  matchesKeywordFilter,
  parseSearchIntent,
  parseTitleSeasonRange,
  pickIntentRows,
  rowMatchesAllFacets,
} from '@/lib/episodeIntent'
import { cn, fmtBytes } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { SaveDownloadDialog } from '@/components/search/SaveDownloadDialog'
import { TorrentFilesModal } from '@/components/search/TorrentFilesModal'
import { MteamCatalogView } from '@/components/search/MteamCatalogView'
import { MediaDetailModal } from '@/components/media/MediaDetailModal'
import { JavDetailModal } from '@/components/shared/JavDetailModal'
import { BatchActionBar } from '@/components/shared/BatchActionBar'

type SrcStatus = { status: string; count: number; retry?: number }

const CAT_LABELS: Record<string, string> = {
  all: '全部分类',
  movies: '电影',
  tv: '剧集',
  adult: '成人',
  music: '音乐',
  books: '图书',
  other: '其他',
}

interface ShowGroup {
  t: 'grp'
  key: string
  show: string
  season: number | null
  rows: SearchRow[]
  maxSeed: number
  coveredEps: Set<number>
}

type RenderUnit = ShowGroup | { t: 'one'; r: SearchRow }

function gkeyOf(r: SearchRow): string {
  if (!r.show) return ''
  const n = String(r.show)
    .toLowerCase()
    .replace(/[^0-9a-z\u3400-\u9fff]+/g, '')
  if (n.length < 2) return ''
  return `${n}#${r.season || ''}`
}

function fmtElapsed(raw: number): string {
  // Backend sends milliseconds (e.g. 5322); guard if already small seconds
  const sec = raw > 100 ? raw / 1000 : raw
  return `${sec.toFixed(1)}s`
}

export function SearchPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const viewMode: 'search' | 'catalog' = searchParams.get('view') === 'catalog' ? 'catalog' : 'search'

  const switchView = (next: 'search' | 'catalog') => {
    const sp = new URLSearchParams(searchParams)
    if (next === 'catalog') {
      sp.set('view', 'catalog')
    } else {
      sp.delete('view')
    }
    setSearchParams(sp, { replace: true })
  }

  const initialQ = searchParams.get('q') || ''
  const [inputQ, setInputQ] = useState(initialQ)
  const [activeQ, setActiveQ] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [rows, setRows] = useState<SearchRow[]>([])
  const [srcState, setSrcState] = useState<Record<string, SrcStatus>>({})
  const [resolved, setResolved] = useState<{ title?: string; en?: string; ja?: string; year?: string } | null>(null)
  const [wantRng, setWantRng] = useState<[number, number] | null>(null)
  const [wantTags, setWantTags] = useState<string[]>([])
  const [coverage, setCoverage] = useState<{
    lo?: number
    hi?: number
    found?: number
    total?: number
    missing?: number[]
    missing_text?: string
    unlabeled?: number
    season_warn?: boolean
    seasons?: number[]
    truncated?: boolean
  } | null>(null)
  const [elapsed, setElapsed] = useState<number | null>(null)
  const [showCovGrid, setShowCovGrid] = useState(true)

  // TMDB auto-recognition cache (title -> MetaItem) + unified scroll-driven progressive window
  const [metaMap, setMetaMap] = useState<Record<string, MetaItem>>({})
  const [metaLoading, setMetaLoading] = useState(false)
  const [renderLimit, setRenderLimit] = useState(20)
  const [metaTick, setMetaTick] = useState(0)
  const [detailTmdb, setDetailTmdb] = useState<TmdbItem | null>(null)

  // Filters, sort, grouping & multi-select
  const [fCat, setFCat] = useState('all')
  const [fSrc, setFSrc] = useState('')
  const [fEp, setFEp] = useState<number | null>(null)
  const [resFilter, setResFilter] = useState<'any' | '4K' | '1080P'>('any')
  const [specHdr, setSpecHdr] = useState(false)
  const [specDv, setSpecDv] = useState(false)
  const [specRemux, setSpecRemux] = useState(false)
  const [specFps60, setSpecFps60] = useState(false)
  const [onlyFree, setOnlyFree] = useState(false)
  const [onlySub, setOnlySub] = useState(false)
  const [onlyUnowned, setOnlyUnowned] = useState(false)
  const { matchTorrent, matchGroup } = useOwnedStatus()
  const [refine, setRefine] = useState('')
  const [sortBy, setSortBy] = useState<'score' | 'sub' | 'seeders' | 'size'>('score')
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({})
  const [checkedUrls, setCheckedUrls] = useState<Record<string, boolean>>({})
  const [groupFilter, setGroupFilter] = useState<Record<string, string>>({})
  const [groupFacets, setGroupFacets] = useState<Record<string, string[]>>({})
  const [groupFallbackMap, setGroupFallbackMap] = useState<Record<string, Record<string, string>>>({})
  const [groupGridOpen, setGroupGridOpen] = useState<Record<string, boolean>>({})
  const [groupAutoHint, setGroupAutoHint] = useState<
    Record<string, { count: number; coveredEps: number; dupSkipped: number }>
  >({})
  const autoCheckedGroupsRef = useRef<Set<string>>(new Set())

  // Selected indexers
  const [showSources, setShowSources] = useState(false)
  const [pickedSources, setPickedSources] = useState<string[] | null>(() => {
    try {
      const raw = JSON.parse(localStorage.getItem('finder.picks') || 'null')
      return Array.isArray(raw) ? raw : null
    } catch {
      return null
    }
  })

  // Download & Torrent File Parser modals
  const [queuedUrls, setQueuedUrls] = useState<Record<string, boolean>>({})
  const [batchMode, setBatchMode] = useState(false)
  const [saveRows, setSaveRows] = useState<SearchRow[] | null>(null)
  const [parseTarget, setParseTarget] = useState<{
    url: string
    title: string
    cat_key?: string
    cat_path?: string
    meta?: MetaItem
  } | null>(null)

  const esRef = useRef<EventSource | null>(null)
  const metaAbortRef = useRef<AbortController | null>(null)
  const metaFetchedRef = useRef<Set<string>>(new Set())
  const metaInFlightRef = useRef(false)
  const [listSentinelEl, setListSentinelEl] = useState<HTMLDivElement | null>(null)

  const sourcesQ = useQuery({
    queryKey: ['sources'],
    queryFn: api.sources,
    staleTime: 300_000,
  })

  const stopStream = useCallback(() => {
    if (esRef.current) {
      esRef.current.close()
      esRef.current = null
    }
    setStreaming(false)
  }, [])

  const runSearch = useCallback(
    (rawQuery: string, exactTmdb?: { id?: string; kind?: string }) => {
      const q = rawQuery.trim()
      if (!q) return
      stopStream()
      if (metaAbortRef.current) metaAbortRef.current.abort()
      metaFetchedRef.current.clear()
      metaInFlightRef.current = false

      setActiveQ(q)
      setRows([])
      setMetaMap({})
      setRenderLimit(20)
      setSrcState({})
      setResolved(null)
      setWantRng(null)
      setWantTags([])
      setGroupFacets({})
      setGroupFallbackMap({})
      setGroupGridOpen({})
      setCoverage(null)
      setElapsed(null)
      setFCat('all')
      setFSrc('')
      setFEp(null)
      setRefine('')
      setOpenGroups({})
      setCheckedUrls({})
      setGroupFilter({})
      setGroupAutoHint({})
      autoCheckedGroupsRef.current.clear()
      setStreaming(true)

      const sp = new URLSearchParams({ q })
      if (pickedSources && pickedSources.length > 0) {
        sp.set('src', pickedSources.join(','))
      }
      if (exactTmdb?.id && /^\d+$/.test(exactTmdb.id)) {
        sp.set('tmdb_id', exactTmdb.id)
        if (exactTmdb.kind) sp.set('kind', exactTmdb.kind)
      }

      const es = new EventSource(apiUrl(`/api/search/stream?${sp.toString()}`))
      esRef.current = es

      es.onmessage = (ev) => {
        if (esRef.current !== es) return
        let d: Record<string, unknown>
        try {
          d = JSON.parse(ev.data)
        } catch {
          return
        }
        const t = d.type
        if (t === 'meta') {
          const srcs = (d.sources as string[]) || []
          if (Array.isArray(d.want_eps) && d.want_eps.length === 2) {
            setWantRng([Number(d.want_eps[0]), Number(d.want_eps[1])])
          }
          if (Array.isArray(d.want_tags)) {
            setWantTags(d.want_tags.map((x) => String(x)))
          }
          setSrcState(Object.fromEntries(srcs.map((s) => [s, { status: 'run', count: 0 }])))
        } else if (t === 'src') {
          const name = String(d.source || '')
          const batch = (d.rows as SearchRow[]) || []
          if (batch.length) {
            setRows((prev) => [...prev, ...batch])
          }
          setSrcState((prev) => {
            const cur = prev[name] || { status: 'run', count: 0 }
            const total = cur.count + (Number(d.count) || 0)
            const st = d.status === 'empty' && total > 0 ? 'ok' : String(d.status || 'ok')
            return { ...prev, [name]: { status: st, count: total, retry: Number(d.retry_after || 0) } }
          })
        } else if (t === 'resolve') {
          setResolved((d.resolved as typeof resolved) || null)
        } else if (t === 'rescore') {
          const updates = new Map(((d.rows as Array<{ k: string; s: number }>) || []).map((x) => [x.k, x.s]))
          if (updates.size) {
            setRows((prev) =>
              prev.map((r) => {
                const key = r.url || r.title
                const s = updates.get(key)
                return s != null ? { ...r, score: s } : r
              }),
            )
          }
        } else if (t === 'extend') {
          setSrcState((prev) =>
            Object.fromEntries(Object.entries(prev).map(([k, v]) => [k, { ...v, status: 'run' }])),
          )
        } else if (t === 'coverage') {
          setCoverage(d as typeof coverage)
        } else if (t === 'error') {
          toast.error(String(d.message || '搜索出错'))
        } else if (t === 'done') {
          setElapsed(Number(d.elapsed || 0))
          stopStream()
        }
      }

      es.onerror = () => {
        if (esRef.current !== es) return
        stopStream()
      }
    },
    [pickedSources, stopStream],
  )

  const lastSearchSigRef = useRef('')

  useEffect(() => {
    const q = searchParams.get('q') || ''
    const tid = searchParams.get('tmdb_id') || searchParams.get('tmdb') || ''
    const kd = searchParams.get('kind') || ''
    const sig = `${q}|${tid}|${kd}`
    if (q && sig !== lastSearchSigRef.current) {
      lastSearchSigRef.current = sig
      setInputQ(q)
      runSearch(q, tid ? { id: tid, kind: kd || undefined } : undefined)
    }
  }, [searchParams, runSearch])

  useEffect(
    () => () => {
      stopStream()
      if (metaAbortRef.current) metaAbortRef.current.abort()
    },
    [stopStream],
  )

  const catCounts = useMemo(() => {
    const m: Record<string, number> = { all: rows.length }
    for (const r of rows) {
      const k = r.cat_key || 'other'
      m[k] = (m[k] || 0) + 1
    }
    return m
  }, [rows])

  const srcList = useMemo(() => {
    const m = new Map<string, number>()
    for (const r of rows) {
      if (!r.source) continue
      m.set(r.source, (m.get(r.source) || 0) + 1)
    }
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1])
  }, [rows])

  const epHitMap = useMemo(() => {
    const map = new Map<number, SearchRow[]>()
    if (!wantRng) return map
    const [lo, hi] = wantRng
    for (const r of rows) {
      const a = r.hit_lo ?? r.ep_start
      const b = r.hit_hi ?? r.ep_end ?? a
      if (a == null || b == null) continue
      const s = Math.max(lo, a)
      const e = Math.min(hi, b)
      for (let ep = s; ep <= e; ep++) {
        const arr = map.get(ep) || []
        arr.push(r)
        map.set(ep, arr)
      }
    }
    return map
  }, [rows, wantRng])

  const matchesSpecFilters = useCallback(
    (r: SearchRow) => {
      if (onlyFree && !r.free) return false
      if (onlySub && !r.sub_zh && !r.sub_label) return false
      if (resFilter !== 'any' || specHdr || specDv || specRemux || specFps60) {
        const pt = parseTorrentTags(r.title)
        if (resFilter === '4K' && pt.res !== '4K') return false
        if (resFilter === '1080P' && pt.res !== '1080p') return false
        if (specHdr && !pt.hdr) return false
        if (specDv && pt.hdr !== 'DV') return false
        if (specRemux && pt.source !== 'REMUX') return false
        if (specFps60 && !/\b(60fps|60p|50fps|hfr)\b/i.test(r.title || '')) return false
      }
      return true
    },
    [onlyFree, onlySub, resFilter, specHdr, specDv, specRemux, specFps60],
  )

  const visibleRows = useMemo(() => {
    const rq = refine.trim().toLowerCase()
    const list = rows.filter((r) => {
      if (fCat !== 'all' && (r.cat_key || 'other') !== fCat) return false
      if (fSrc && r.source !== fSrc) return false
      if (!matchesSpecFilters(r)) return false
      if (fEp != null) {
        const a = r.hit_lo ?? r.ep_start
        const b = r.hit_hi ?? r.ep_end ?? a
        if (a == null || b == null || fEp < a || fEp > b) return false
      }
      if (rq && !matchesKeywordFilter(r, rq)) {
        return false
      }
      return true
    })
    return list.sort((a, b) => {
      if (sortBy === 'sub') {
        const d = (b.sub_zh ? 1 : 0) - (a.sub_zh ? 1 : 0)
        if (d !== 0) return d
      } else if (sortBy === 'seeders') {
        const d = (b.seeders || 0) - (a.seeders || 0)
        if (d !== 0) return d
      } else if (sortBy === 'size') {
        const d = (b.size_bytes || 0) - (a.size_bytes || 0)
        if (d !== 0) return d
      }
      return (b.score || 0) - (a.score || 0) || (b.seeders || 0) - (a.seeders || 0)
    })
  }, [rows, fCat, fSrc, fEp, matchesSpecFilters, refine, sortBy])

  // Original-style hybrid grouping: >=2 same show+season collapse into a ShowGroup;
  // movies & singletons stay flat in natural relevance order!
  const renderUnits: RenderUnit[] = useMemo(() => {
    const out: RenderUnit[] = []
    const seen = new Map<string, ShowGroup>()
    for (const r of visibleRows) {
      const k = gkeyOf(r)
      if (!k) {
        out.push({ t: 'one', r })
        continue
      }
      let g = seen.get(k)
      if (!g) {
        g = {
          t: 'grp',
          key: k,
          show: r.show || '',
          season: r.season ?? null,
          rows: [],
          maxSeed: 0,
          coveredEps: new Set(),
        }
        seen.set(k, g)
        out.push(g)
      }
      g.rows.push(r)
      g.maxSeed = Math.max(g.maxSeed, r.seeders || 0)
      if (wantRng && r.hit_ep && r.hit_lo != null) {
        const hi = r.hit_hi ?? r.hit_lo
        if (hi - r.hit_lo <= 500) {
          for (let ep = r.hit_lo; ep <= hi; ep++) g.coveredEps.add(ep)
        }
      }
    }
    const isOwnedHide = (r: SearchRow, groupMeta?: MetaItem) => {
      const ow = matchTorrent(r, metaMap[r.title] || groupMeta)
      return Boolean(ow && (ow.kind === 'downloading' || ow.kind === 'seeding' || ow.kind === 'in_lib'))
    }
    const finalUnits: RenderUnit[] = []
    for (const u of out) {
      if (u.t !== 'grp') {
        if (!onlyUnowned || !isOwnedHide(u.r)) finalUnits.push(u)
        continue
      }
      const repMeta = u.rows.map((r) => metaMap[r.title]).find((m) => m && (m.tmdb_id || m.jav_code || m.in_lib))
      const keptRows = onlyUnowned ? u.rows.filter((r) => !isOwnedHide(r, repMeta)) : u.rows
      if (keptRows.length === 0) continue
      if (keptRows.length === 1) {
        finalUnits.push({ t: 'one', r: keptRows[0] })
        continue
      }
      keptRows.sort((a, b) => {
        const ea = a.ep_start
        const eb = b.ep_start
        if (ea == null && eb == null) return (b.seeders || 0) - (a.seeders || 0)
        if (ea == null) return 1
        if (eb == null) return -1
        if (ea !== eb) return ea - eb
        return (b.seeders || 0) - (a.seeders || 0)
      })
      finalUnits.push({ ...u, rows: keptRows })
    }
    return finalUnits
  }, [visibleRows, wantRng, onlyUnowned, matchTorrent, metaMap])

  // Reset progressive render window when filters or sort change
  useEffect(() => {
    setRenderLimit(20)
  }, [fCat, fSrc, fEp, resFilter, specHdr, specDv, specRemux, specFps60, onlyFree, onlySub, onlyUnowned, refine, sortBy])

  const displayedUnits = useMemo(
    () => renderUnits.slice(0, renderLimit),
    [renderUnits, renderLimit],
  )

  // Progressive TMDB recognition: recognizes ALL currently rendered (displayedUnits)
  // non-adult items in batches of 20. Scrolling down expands renderLimit by +20 and
  // automatically streams TMDB posters/ratings/overviews for the newly visible batch!
  useEffect(() => {
    if (!displayedUnits.length || metaInFlightRef.current) return
    const timer = window.setTimeout(() => {
      if (metaInFlightRef.current) return
      const normalTitles: string[] = []
      const adultTitles: string[] = []
      const seen = new Set<string>()
      for (const u of displayedUnits) {
        const rep = u.t === 'grp' ? u.rows[0] : u.r
        if (!rep || !rep.title) continue
        if (!seen.has(rep.title) && !metaFetchedRef.current.has(rep.title)) {
          seen.add(rep.title)
          if (rep.adult) adultTitles.push(rep.title)
          else normalTitles.push(rep.title)
        }
        if (normalTitles.length + adultTitles.length >= 20) break
      }
      const useJav = normalTitles.length === 0 && adultTitles.length > 0
      const titles = useJav ? adultTitles : normalTitles
      if (!titles.length) return
      for (const t of titles) metaFetchedRef.current.add(t)

      metaInFlightRef.current = true
      const ac = new AbortController()
      metaAbortRef.current = ac
      setMetaLoading(true)
      streamMetaBatch(
        titles,
        (title, meta) => {
          if (metaAbortRef.current !== ac) return
          setMetaMap((prev) => ({ ...prev, [title]: meta }))
        },
        ac.signal,
        { jav: useJav },
      )
        .catch(() => {})
        .finally(() => {
          if (metaAbortRef.current === ac) {
            metaInFlightRef.current = false
            setMetaLoading(false)
            setMetaTick((n) => n + 1)
          }
        })
    }, streaming ? 450 : 60)
    return () => window.clearTimeout(timer)
  }, [displayedUnits, streaming, metaTick])

  // Unified bottom IntersectionObserver (callback-ref backed so DOM remounts/rescore never detach it!)
  useEffect(() => {
    if (!listSentinelEl || renderLimit >= renderUnits.length) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setRenderLimit((n) => Math.min(renderUnits.length, n + 20))
        }
      },
      { rootMargin: '420px' },
    )
    io.observe(listSentinelEl)
    return () => io.disconnect()
  }, [listSentinelEl, renderLimit, renderUnits.length])

  const toggleSource = (id: string) => {
    const allIds = (sourcesQ.data?.items || []).map((x) => x.id)
    const cur = new Set(pickedSources ?? allIds)
    if (cur.has(id)) cur.delete(id)
    else cur.add(id)
    const next = cur.size === allIds.length ? null : Array.from(cur)
    setPickedSources(next)
    try {
      if (next) localStorage.setItem('finder.picks', JSON.stringify(next))
      else localStorage.removeItem('finder.picks')
    } catch {
      // ignore
    }
  }

  const [javDetailCode, setJavDetailCode] = useState<string | null>(null)
  const openTmdbDetail = (meta: MetaItem) => {
    if (meta.jav_code) {
      setJavDetailCode(meta.jav_code)
      return
    }
    if (!meta.tmdb_id) return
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

  const searchIntent = useMemo(
    () => parseSearchIntent(activeQ, wantRng, wantTags),
    [activeQ, wantRng, wantTags],
  )
  const hasIntent = searchIntent.wantSeason != null || searchIntent.wantRng != null

  // 指定集数时，按当前已筛选的规格标签自动计算「去重凑齐组合」（复用发现页算法）
  const intentCombo = useMemo(() => {
    if (!wantRng || !visibleRows.length) return null
    const extras: string[] = []
    if (specHdr) extras.push('HDR')
    if (specDv) extras.push('DV')
    if (specRemux) extras.push('REMUX')
    if (specFps60) extras.push('60fps')
    if (onlyFree) extras.push('free')
    if (onlySub) extras.push('sub')
    return buildTvFullCoverCombo(
      visibleRows,
      {
        title: activeQ,
        kind: 'tv',
        season: searchIntent.wantSeason ?? null,
        epRng: wantRng,
      },
      {
        res: resFilter,
        extras,
        customTags: [],
        autoPushExact: false,
        sources: [],
      },
    )
  }, [wantRng, visibleRows, activeQ, searchIntent.wantSeason, resFilter, specHdr, specDv, specRemux, specFps60, onlyFree, onlySub])

  const defaultTagsForGroup = useCallback(
    (g: ShowGroup): string[] => {
      const base = new Set<string>(searchIntent.wantTags || [])
      if (resFilter === '4K') base.add('4K')
      if (resFilter === '1080P') base.add('1080P')
      if (specHdr) base.add('HDR')
      if (specDv) base.add('DV')
      if (specRemux) base.add('REMUX')
      if (specFps60) base.add('60fps')
      if (onlyFree) base.add('free')
      if (onlySub) base.add('sub')
      // Only auto-activate tags that actually exist in this group
      const avail = new Set(extractGroupFacets(g.rows).map((f) => f.id))
      return Array.from(base).filter((t) => avail.has(t))
    },
    [searchIntent.wantTags, resFilter, specHdr, specDv, specRemux, specFps60, onlyFree, onlySub],
  )

  const applyGroupIntentPick = useCallback(
    (g: ShowGroup, filterText: string, tagsOverride?: string[]) => {
      if (!hasIntent) return
      const activeTags = tagsOverride ?? groupFacets[g.key] ?? defaultTagsForGroup(g)
      const filtered = filterGroupRows(g.rows, filterText)
      const pick = pickIntentRows(filtered, searchIntent, { selectedTags: activeTags })
      const pickSet = new Set(pick.urls)
      setCheckedUrls((prev) => {
        const next = { ...prev }
        for (const r of g.rows) next[r.url] = pickSet.has(r.url)
        return next
      })
      setGroupFallbackMap((prev) => {
        if (!prev[g.key] || Object.keys(prev[g.key]).length === 0) return prev
        const next = { ...prev }
        delete next[g.key]
        return next
      })
      setGroupAutoHint((prev) => ({
        ...prev,
        [g.key]: {
          count: pick.urls.length,
          coveredEps: pick.coveredEps,
          dupSkipped: pick.dupSkipped,
        },
      }))
    },
    [hasIntent, searchIntent, groupFacets, defaultTagsForGroup],
  )

  const toggleGroup = useCallback(
    (g: ShowGroup) => {
      const opening = !openGroups[g.key]
      setOpenGroups((p) => ({ ...p, [g.key]: opening }))
      if (opening && hasIntent && !autoCheckedGroupsRef.current.has(g.key)) {
        autoCheckedGroupsRef.current.add(g.key)
        const initTags = groupFacets[g.key] ?? defaultTagsForGroup(g)
        if (initTags.length > 0 && !groupFacets[g.key]) {
          setGroupFacets((p) => ({ ...p, [g.key]: initTags }))
        }
        applyGroupIntentPick(g, groupFilter[g.key] || '', initTags)
      }
    },
    [openGroups, hasIntent, applyGroupIntentPick, groupFilter, groupFacets, defaultTagsForGroup],
  )

  const updateGroupFilter = useCallback(
    (g: ShowGroup, nextVal: string) => {
      setGroupFilter((p) => ({ ...p, [g.key]: nextVal }))
      if (hasIntent) {
        autoCheckedGroupsRef.current.add(g.key)
        applyGroupIntentPick(g, nextVal)
      }
    },
    [hasIntent, applyGroupIntentPick],
  )

  const toggleGroupFacet = useCallback(
    (g: ShowGroup, tagId: string) => {
      const cur = groupFacets[g.key] || []
      let next: string[]
      if (cur.includes(tagId)) {
        next = cur.filter((t) => t !== tagId)
      } else {
        // Switching resolution (4K <-> 1080P) replaces the other resolution cleanly
        next = cur.filter((t) => !((tagId === '4K' && t === '1080P') || (tagId === '1080P' && t === '4K')))
        next.push(tagId)
      }
      setGroupFacets((p) => ({ ...p, [g.key]: next }))
      if (hasIntent) {
        autoCheckedGroupsRef.current.add(g.key)
        applyGroupIntentPick(g, groupFilter[g.key] || '', next)
      }
    },
    [groupFacets, hasIntent, applyGroupIntentPick, groupFilter],
  )

  const handleGroupFallbackFill = useCallback(
    (g: ShowGroup) => {
      const activeTags = groupFacets[g.key] || []
      const res = fillMissingWithFallback(g.rows, searchIntent, checkedUrls, activeTags)
      if (!res.addedUrls.length) {
        toast.info('当前组内没有更多可补齐缺失集数的源')
        return
      }
      setCheckedUrls((prev) => {
        const next = { ...prev }
        for (const u of res.addedUrls) next[u] = true
        return next
      })
      setGroupFallbackMap((prev) => ({
        ...prev,
        [g.key]: { ...(prev[g.key] || {}), ...res.tierByUrl },
      }))
      toast.success(`已放宽规格补齐 ${res.filledEps} 集（新增勾选 ${res.addedUrls.length} 条）`)
    },
    [groupFacets, searchIntent, checkedUrls],
  )

  const handleClearGroupFallback = useCallback(
    (g: ShowGroup) => {
      const fb = groupFallbackMap[g.key]
      if (!fb) return
      const fbUrls = Object.keys(fb)
      setCheckedUrls((prev) => {
        const next = { ...prev }
        for (const u of fbUrls) next[u] = false
        return next
      })
      setGroupFallbackMap((prev) => {
        const next = { ...prev }
        delete next[g.key]
        return next
      })
    },
    [groupFallbackMap],
  )

  // When top-level "结果内过滤" changes while a ShowGroup is already open, keep intent auto-selection synced
  useEffect(() => {
    if (!hasIntent) return
    const openKeys = Object.entries(openGroups)
      .filter(([, v]) => v)
      .map(([k]) => k)
    if (!openKeys.length) return
    const openSet = new Set(openKeys)
    for (const u of renderUnits) {
      if (u.t === 'grp' && openSet.has(u.key)) {
        applyGroupIntentPick(u, groupFilter[u.key] || '')
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refine, hasIntent])

  const renderSeasonBadge = (r: SearchRow) => {
    const sr = parseTitleSeasonRange(r.title, r.season)
    if (!sr) return null
    const txt = sr.sLo === sr.sHi ? `S${sr.sLo}` : `S${String(sr.sLo).padStart(2, '0')}–S${String(sr.sHi).padStart(2, '0')}`
    const wantS = searchIntent.wantSeason
    if (wantS != null) {
      const hitS = wantS >= sr.sLo && wantS <= sr.sHi
      return (
        <Badge
          variant={hitS ? 'ok' : 'muted'}
          className={cn('tnum', hitS && 'font-semibold')}
          title={hitS ? `命中目标第 ${wantS} 季` : `该种子为 ${txt}，与搜索的 S${wantS} 不同`}
        >
          {hitS ? `✔ ${txt}` : txt}
        </Badge>
      )
    }
    return <Badge variant="primary" className="tnum">{txt}</Badge>
  }

  const renderEpRangeBadge = (r: SearchRow) => {
    if (r.ep_start == null) return null
    const lo = r.ep_start
    const hi = r.ep_end && r.ep_end > lo ? r.ep_end : lo
    const txt = hi > lo ? `全包 ${lo}–${hi}集` : `第 ${lo} 集`
    return (
      <Badge variant="primary" className="tnum" title={`此种子自身包含的集数范围：${txt}`}>
        {txt}
      </Badge>
    )
  }

  const renderHitBadge = (r: SearchRow) => {
    const rng = searchIntent.wantRng
    if (!rng) return null
    const a = r.hit_lo ?? r.ep_start
    const b = r.hit_hi ?? r.ep_end ?? a
    if (a == null || b == null) return null
    const lo = Math.max(rng[0], a)
    const hi = Math.min(rng[1], b)
    if (lo > hi) return null
    const n = hi - lo + 1
    if (coverage?.season_warn && r.season != null && r.season > 1 && searchIntent.wantSeason == null) {
      return (
        <Badge variant="warn" className="tnum">
          ⚠ S{r.season} · 含 {n > 1 ? `${lo}–${hi}` : lo}
        </Badge>
      )
    }
    return (
      <Badge
        variant="ok"
        className="tnum font-semibold"
        title="点右侧「解析文件」将自动预选这部分目标集数"
      >
        🎯 含目标 {n > 1 ? `${lo}–${hi} (${n}集)` : `第 ${lo} 集`}
      </Badge>
    )
  }

  const renderRowCard = (
    r: SearchRow,
    idx: number,
    opts?: { checkbox?: boolean; hidePoster?: boolean; groupMeta?: MetaItem; fallbackLabel?: string },
  ) => {
    const tags = parseTorrentTags(r.title)
    const queued = !!queuedUrls[r.url]
    const seed = r.seeders || 0
    const meta = metaMap[r.title]
    const effectiveMeta = meta || opts?.groupMeta
    const owned = matchTorrent(r, effectiveMeta)
    const checked = !!checkedUrls[r.url]
    const showCheckbox = !!(opts?.checkbox || batchMode)
    const isOwnedDone = owned?.kind === 'seeding' || owned?.kind === 'in_lib'

    return (
      <div
        key={`${r.url || r.title}-${idx}`}
        onClick={
          batchMode
            ? (e) => {
                if ((e.target as HTMLElement).closest('button, a, input, select')) return
                setCheckedUrls((prev) => ({ ...prev, [r.url]: !prev[r.url] }))
              }
            : undefined
        }
        className={cn(
          'group flex flex-col gap-3 rounded-2xl border bg-[#111520]/85 p-3.5 sm:p-4 transition-all hover:border-white/[0.15] hover:bg-[#141927] sm:flex-row sm:items-center sm:justify-between',
          checked
            ? 'border-blue-500/45 bg-blue-500/[0.06] ring-1 ring-blue-500/40'
            : owned?.kind === 'downloading'
              ? 'border-blue-400/30 bg-blue-500/[0.04]'
              : isOwnedDone
                ? 'border-emerald-500/20 bg-[#111520]/65 opacity-85 hover:opacity-100'
                : 'border-white/[0.07]',
          batchMode && 'cursor-pointer',
        )}
      >
        <div className="flex min-w-0 flex-1 items-start gap-3">
          {showCheckbox && (
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => setCheckedUrls((prev) => ({ ...prev, [r.url]: e.target.checked }))}
              className="mt-1 h-4 w-4 rounded accent-blue-500 cursor-pointer shrink-0"
            />
          )}

          {/* TMDB Poster Thumbnail */}
          {!opts?.hidePoster && meta?.poster && (
            <button
              type="button"
              onClick={() => openTmdbDetail(meta)}
              className="h-16 w-11 shrink-0 overflow-hidden rounded-lg border border-white/15 bg-[#0B0E16] shadow cursor-pointer"
              title="查看 TMDB 详情"
            >
              <img src={posterUrl(meta.poster, 'w185')} alt={meta.title} className="h-full w-full object-cover" />
            </button>
          )}

          <div className="min-w-0 flex-1 space-y-1.5">
            {/* High-signal structured tags: Site -> Season -> Torrent Own Range -> Intent Hit -> Quality */}
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant="default">{r.adult ? '馒头 · 成人' : r.source}</Badge>
              {r.adult_tag && (
                <span
                  className={cn(
                    'inline-flex items-center rounded-md border px-1.5 py-0.5 text-[10px] font-semibold',
                    r.adult_tag === '无码'
                      ? 'border-rose-400/45 bg-rose-500/20 text-rose-200'
                      : r.adult_tag === '有码'
                        ? 'border-fuchsia-400/45 bg-fuchsia-500/20 text-fuchsia-200'
                        : 'border-white/15 bg-white/[0.06] text-slate-300',
                  )}
                >
                  {r.adult_tag}
                </span>
              )}
              {(r.labels || []).slice(0, 4).map((lb) => (
                <span
                  key={lb}
                  className={cn(
                    'inline-flex items-center rounded-md border px-1.5 py-0.5 text-[10px] font-medium',
                    /破解|AI/i.test(lb)
                      ? 'border-cyan-400/40 bg-cyan-500/15 text-cyan-200'
                      : 'border-white/15 bg-white/[0.05] text-slate-300',
                  )}
                >
                  {lb}
                </span>
              ))}
              {owned && (
                <span
                  title={owned.detail || owned.label}
                  className={cn(
                    'tnum inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10px] font-semibold',
                    owned.kind === 'downloading'
                      ? 'border-blue-400/50 bg-blue-500/25 text-blue-100 animate-pulse'
                      : owned.kind === 'seeding' && owned.exactSeed
                        ? 'border-emerald-400/60 bg-emerald-500/28 text-emerald-100'
                        : owned.kind === 'missing_ep' || owned.kind === 'missing_season'
                          ? 'border-sky-400/45 bg-sky-500/20 text-sky-200'
                          : owned.kind === 'brushing'
                            ? 'border-purple-400/45 bg-purple-500/20 text-purple-200'
                            : 'border-emerald-400/35 bg-emerald-500/12 text-emerald-300',
                  )}
                >
                  {owned.label}
                </span>
              )}
              {renderSeasonBadge(r)}
              {renderEpRangeBadge(r)}
              {renderHitBadge(r)}
              {opts?.fallbackLabel && checked && (
                <span
                  className="inline-flex items-center rounded-md border border-sky-400/45 bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200"
                  title="目标规格缺集时，由系统放宽规格自动补齐"
                >
                  {opts.fallbackLabel}
                </span>
              )}
              {r.discount && (
                <Badge variant={r.free ? 'warn' : 'primary'} className="font-semibold">
                  {r.discount}
                </Badge>
              )}
              {tags.res && <Badge variant={tags.res === '4K' ? 'primary' : 'default'}>{tags.res}</Badge>}
              {tags.hdr && <Badge variant="warn">{tags.hdr}</Badge>}
              {tags.source && <Badge variant="muted">{tags.source}</Badge>}
              {tags.codec && <Badge variant="muted">{tags.codec}</Badge>}
              {(r.sub_label || r.sub_zh) && <Badge variant="ok">{r.sub_label || '中字'}</Badge>}
              {r.size && r.size !== '-' && (
                <span className="tnum text-[11px] font-medium text-slate-300 ml-1">{r.size}</span>
              )}
              {seed > 0 && (
                <span
                  className={cn(
                    'tnum text-[11px] font-semibold',
                    seed >= 20 ? 'text-emerald-400' : seed >= 5 ? 'text-amber-300' : 'text-slate-500',
                  )}
                >
                  ↑ {seed} 做种
                </span>
              )}
            </div>

            {/* JAV Recognition Strip (clickable -> opens JavDetailModal) */}
            {!opts?.hidePoster && meta?.jav_code && (
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setJavDetailCode(meta.jav_code!)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-rose-400/30 bg-rose-500/10 px-2 py-0.5 text-rose-100 hover:bg-rose-500/20 cursor-pointer text-left"
                  title="点击查看番号详情与剧照预览"
                >
                  <Badge variant="primary" className="text-[10px]">JAV · {meta.jav_code}</Badge>
                  <span className="font-medium">
                    {meta.title}
                    {meta.year ? ` (${meta.year})` : ''}
                  </span>
                </button>
                {meta.actresses && meta.actresses.length > 0 && (
                  <span className="text-slate-400">出演：{meta.actresses.slice(0, 6).join(' / ')}</span>
                )}
                {meta.in_lib && <Badge variant="ok">片库已有</Badge>}
              </div>
            )}

            {/* TMDB Recognition Strip */}
            {!opts?.hidePoster && meta?.title && !meta?.jav_code && (
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => openTmdbDetail(meta)}
                  className="inline-flex items-center gap-1 rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-indigo-200 hover:bg-indigo-500/20 cursor-pointer"
                >
                  <Film className="h-3 w-3 text-indigo-400" />
                  <span>
                    {meta.title}
                    {meta.year ? ` (${meta.year})` : ''}
                  </span>
                  {meta.vote ? (
                    <span className="tnum inline-flex items-center gap-0.5 text-amber-300 ml-1">
                      <Star className="h-2.5 w-2.5 fill-amber-400" />
                      {Number(meta.vote).toFixed(1)}
                    </span>
                  ) : null}
                </button>
                {meta.in_lib && <Badge variant="ok">片库已有</Badge>}
              </div>
            )}

            <p className="text-sm font-medium leading-snug text-slate-100 break-all group-hover:text-white">
              {r.title}
            </p>
            {r.small_descr && <p className="text-xs text-slate-400 line-clamp-1">{r.small_descr}</p>}
          </div>
        </div>

        {/* Clean 2-action controls: Parse Files + Download (picks path) */}
        <div className="flex shrink-0 items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            title="解析种子内文件列表，勾选需要的集数或文件下载"
            onClick={() =>
              setParseTarget({
                url: r.url,
                title: r.title,
                cat_key: r.cat_key,
                cat_path: r.cat_path,
                meta,
              })
            }
          >
            <ListChecks className="h-3.5 w-3.5" />
            解析文件
          </Button>
          <Button
            size="sm"
            variant={queued || owned?.kind === 'downloading' || isOwnedDone ? 'secondary' : 'default'}
            onClick={() => setSaveRows([r])}
            className={
              queued
                ? 'text-emerald-300 border-emerald-500/30'
                : owned?.kind === 'downloading'
                  ? 'text-blue-200 border-blue-400/35'
                  : isOwnedDone
                    ? 'text-emerald-200 border-emerald-500/25'
                    : ''
            }
          >
            {queued ? (
              <Check className="h-3.5 w-3.5" />
            ) : (
              <Download className="h-3.5 w-3.5" />
            )}
            {queued
              ? '已加入'
              : owned?.kind === 'downloading'
                ? '队列中'
                : owned?.kind === 'seeding' && owned.exactSeed
                  ? '已在做种'
                  : isOwnedDone
                    ? '洗版/重下'
                    : '下载'}
          </Button>
        </div>
      </div>
    )
  }

  const selectedBatchRows = useMemo(
    () => visibleRows.filter((r) => checkedUrls[r.url]),
    [visibleRows, checkedUrls],
  )

  return (
    <div className={cn('space-y-5', batchMode && viewMode === 'search' && 'pb-24')}>
      {/* Top Mode Switcher: Full-site Search vs M-Team Category Catalog */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex items-center rounded-xl border border-white/[0.08] bg-[#111520]/90 p-1 shadow-sm">
          <button
            type="button"
            onClick={() => switchView('search')}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium transition-all cursor-pointer',
              viewMode === 'search'
                ? 'bg-blue-600 text-white shadow-sm shadow-blue-600/30'
                : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Search className="h-3.5 w-3.5" />
            全站搜索
          </button>
          <button
            type="button"
            onClick={() => switchView('catalog')}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium transition-all cursor-pointer',
              viewMode === 'catalog'
                ? 'bg-blue-600 text-white shadow-sm shadow-blue-600/30'
                : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Database className="h-3.5 w-3.5" />
            馒头分类库
          </button>
        </div>
        <span className="text-xs text-slate-500 hidden sm:inline">
          {viewMode === 'catalog'
            ? '按站内分类分页拉取并缓存到本地，筛选排序秒开'
            : '支持多源聚合检索与剧集集号区间定向搜集'}
        </span>
      </div>

      {viewMode === 'catalog' ? (
        <MteamCatalogView />
      ) : (
        <>
      {/* Clean Search Bar Card (removed redundant download-location strip) */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#111520]/90 p-4 sm:p-5 shadow-xl shadow-black/25 space-y-3.5">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            const q = inputQ.trim()
            if (!q) return
            setSearchParams({ q })
            runSearch(q)
          }}
          className="flex flex-wrap gap-2.5"
        >
          <div className="relative flex-1 min-w-[220px]">
            <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
            <Input
              value={inputQ}
              onChange={(e) => setInputQ(e.target.value)}
              placeholder="搜片名，或输入「海贼王 1100-1200」按集号区间定向搜集…"
              className="pl-10 pr-9 h-11 text-sm bg-[#0A0D14]"
              autoFocus
            />
            {inputQ && (
              <button
                type="button"
                onClick={() => setInputQ('')}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200 cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
          <Button type="submit" size="lg" disabled={streaming}>
            {streaming ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
            {streaming ? '检索中' : '全站搜索'}
          </Button>
          {streaming && (
            <Button type="button" variant="secondary" size="lg" onClick={stopStream}>
              停止
            </Button>
          )}
          <Button type="button" variant="outline" size="lg" onClick={() => setShowSources((v) => !v)}>
            <SlidersHorizontal className="h-4 w-4" />
            源 ({pickedSources ? pickedSources.length : '默认'})
          </Button>
        </form>

        {/* Source Picker */}
        {showSources && (sourcesQ.data?.items || []).length > 0 && (
          <div className="rounded-xl border border-white/[0.07] bg-[#0B0E16] p-3 space-y-2">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>勾选本次参与聚合搜索的站点</span>
              <button
                type="button"
                onClick={() => {
                  setPickedSources(null)
                  localStorage.removeItem('finder.picks')
                }}
                className="text-blue-400 hover:text-blue-300 cursor-pointer"
              >
                恢复默认全选
              </button>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {(sourcesQ.data?.items || []).map((s) => {
                const on = pickedSources === null || pickedSources.includes(s.id)
                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => toggleSource(s.id)}
                    className={cn(
                      'rounded-lg border px-2.5 py-1 text-xs transition-colors cursor-pointer',
                      on
                        ? 'border-blue-400/40 bg-blue-500/15 text-blue-200'
                        : 'border-white/[0.08] bg-white/[0.03] text-slate-500 hover:text-slate-300',
                    )}
                  >
                    {s.name}
                    {s.private ? ' · PT' : ''}
                  </button>
                )
              })}
            </div>
          </div>
        )}

        {/* Live Source Status Strip */}
        {Object.keys(srcState).length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            {Object.entries(srcState).map(([name, st]) => (
              <span
                key={name}
                className={cn(
                  'tnum inline-flex items-center gap-1 rounded-md border px-2 py-0.5',
                  st.status === 'run'
                    ? 'border-blue-400/30 bg-blue-500/10 text-blue-300'
                    : st.status === 'throttled'
                      ? 'border-amber-400/35 bg-amber-500/10 text-amber-300'
                      : st.count > 0
                        ? 'border-emerald-400/30 bg-emerald-500/10 text-emerald-300'
                        : 'border-white/[0.07] bg-white/[0.03] text-slate-500',
                )}
              >
                {st.status === 'run' && <Loader2 className="h-3 w-3 animate-spin" />}
                <span>{name}</span>
                {st.count > 0 && <span className="font-semibold">{st.count}</span>}
                {st.status === 'throttled' && <span>限流</span>}
              </span>
            ))}
            {metaLoading && (
              <span className="inline-flex items-center gap-1 text-indigo-300 ml-2">
                <Loader2 className="h-3 w-3 animate-spin" />
                识别 TMDB 海报…
              </span>
            )}
            {elapsed != null && !streaming && (
              <span className="tnum ml-auto text-slate-500">
                耗时 {fmtElapsed(elapsed)} · 共 {rows.length} 条
              </span>
            )}
          </div>
        )}

        {/* TMDB Resolved Bilingual Bar */}
        {resolved && (resolved.title || resolved.en || resolved.ja) && (
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <Sparkles className="h-3.5 w-3.5 text-blue-400" />
            <span>已自动扩展多语言检索：</span>
            {[resolved.title, resolved.en, resolved.ja].filter(Boolean).map((x) => (
              <Badge key={x} variant="default">
                {x}
              </Badge>
            ))}
          </div>
        )}

        {/* Original-inspired Season + Episode Range + Spec Intent Bar */}
        {(searchIntent.wantSeason != null || wantRng || searchIntent.wantTags.length > 0) && (
          <div className="rounded-xl border border-blue-400/25 bg-blue-500/[0.07] p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-2 text-blue-100">
                <b>
                  已识别意图：
                  {searchIntent.wantSeason != null ? `第 ${searchIntent.wantSeason} 季` : ''}
                  {searchIntent.wantSeason != null && wantRng ? ' · ' : ''}
                  {wantRng
                    ? wantRng[0] === wantRng[1]
                      ? `第 ${wantRng[0]} 集`
                      : `第 ${wantRng[0]}–${wantRng[1]} 集（共 ${wantRng[1] - wantRng[0] + 1} 集）`
                    : ''}
                </b>
                {searchIntent.wantTags.map((tid) => (
                  <span
                    key={tid}
                    className="inline-flex items-center gap-1 rounded-md border border-blue-400/40 bg-blue-500/20 px-1.5 py-0.5 text-[11px] font-medium text-blue-100"
                  >
                    <span>{facetLabelOf(tid)} 优先</span>
                    <button
                      type="button"
                      onClick={() => setWantTags((prev) => prev.filter((x) => x !== tid))}
                      className="text-blue-200/70 hover:text-white cursor-pointer"
                      title="取消此规格偏好"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
                {wantRng && (
                  <span className="tnum">
                    命中 <b className="text-emerald-300">{coverage?.found ?? epHitMap.size}</b> 集
                  </span>
                )}
                {coverage?.missing_text && (
                  <span className="text-amber-300">· 缺 {coverage.missing_text}</span>
                )}
                {coverage?.unlabeled ? (
                  <span className="text-slate-300">· 另有 {coverage.unlabeled} 条合集包未标集号</span>
                ) : null}
                {coverage?.season_warn && searchIntent.wantSeason == null && (
                  <Badge variant="warn">⚠ 混用多季号 S{(coverage.seasons || []).join('/S')}，请核对</Badge>
                )}
                <span className="text-blue-200/70">（点任意种子「解析文件」会自动预选对应集数）</span>
              </div>
              <div className="flex items-center gap-1.5">
                {fEp != null && (
                  <Button size="xs" variant="ghost" onClick={() => setFEp(null)}>
                    取消定位 (E{fEp})
                  </Button>
                )}
                {wantRng && wantRng[1] - wantRng[0] <= 200 && (
                  <Button size="xs" variant="ghost" onClick={() => setShowCovGrid((v) => !v)}>
                    {showCovGrid ? '收起集号格' : '展开集号格'}
                  </Button>
                )}
              </div>
            </div>

            {showCovGrid && wantRng && wantRng[1] - wantRng[0] <= 200 && (
              <div className="flex flex-wrap gap-1 max-h-32 overflow-y-auto pr-1">
                {Array.from({ length: wantRng[1] - wantRng[0] + 1 }, (_, i) => wantRng[0] + i).map((ep) => {
                  const hit = epHitMap.has(ep)
                  const active = fEp === ep
                  return (
                    <button
                      key={ep}
                      type="button"
                      disabled={!hit}
                      onClick={() => setFEp(active ? null : ep)}
                      className={cn(
                        'tnum h-7 min-w-[40px] rounded-md px-1.5 text-[11px] font-medium transition-all',
                        active
                          ? 'bg-blue-500 text-white shadow'
                          : hit
                            ? 'border border-emerald-500/35 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/30 cursor-pointer'
                            : 'border border-dashed border-white/[0.1] bg-transparent text-slate-600 cursor-default',
                      )}
                      title={hit ? `第 ${ep} 集：命中 ${epHitMap.get(ep)?.length} 个资源（点击定位）` : `第 ${ep} 集暂未找到`}
                    >
                      {ep}
                    </button>
                  )
                })}
              </div>
            )}

            {wantRng && intentCombo && intentCombo.rows.length > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-400/30 bg-[#0B1222]/85 px-3.5 py-2.5">
                <div className="min-w-0 space-y-0.5 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5 font-medium text-blue-100">
                    <Sparkles className="h-3.5 w-3.5 shrink-0 text-sky-400" />
                    <span>
                      一键凑齐第 {wantRng[0] === wantRng[1] ? wantRng[0] : `${wantRng[0]}–${wantRng[1]}`} 集（去重组合：
                      <b className="tnum text-white">{intentCombo.rows.length}</b> 条 · 覆盖{' '}
                      <b className="tnum text-emerald-300">{intentCombo.coveredEps}</b> 集）
                    </span>
                    {intentCombo.totalBytes > 0 && (
                      <span className="tnum text-[11px] text-slate-400">· {fmtBytes(intentCombo.totalBytes)}</span>
                    )}
                  </div>
                  <div className="text-[11px] text-slate-400">
                    覆盖 {intentCombo.rangeText}（
                    {intentCombo.packCount > 0 ? `${intentCombo.packCount} 个合集包` : ''}
                    {intentCombo.packCount > 0 && intentCombo.singleCount > 0 ? ' + ' : ''}
                    {intentCombo.singleCount > 0 ? `${intentCombo.singleCount} 个单集` : ''}
                    ，已按当前规格标签精选做种最多并自动剔除重复集）
                  </div>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  {intentCombo.rows.length === 1 && intentCombo.packCount === 1 && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        const r = intentCombo.rows[0]
                        setParseTarget({
                          url: r.url,
                          title: r.title,
                          cat_key: r.cat_key,
                          cat_path: r.cat_path,
                          meta: metaMap[r.title],
                        })
                      }}
                    >
                      <ListChecks className="h-3.5 w-3.5" />
                      解析仅下 {wantRng[0] === wantRng[1] ? `E${wantRng[0]}` : `${wantRng[0]}–${wantRng[1]}集`}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    onClick={() => setSaveRows(intentCombo.rows)}
                  >
                    <Zap className="h-3.5 w-3.5" />
                    一键下载目标集 ({intentCombo.rows.length}条)
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Filters & Sort Bar */}
      {rows.length > 0 && (
        <section className="flex flex-wrap items-center gap-2">
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(catCounts).map(([k, n]) => (
              <button
                key={k}
                type="button"
                onClick={() => setFCat(k)}
                className={cn(
                  'tnum rounded-lg px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                  fCat === k ? 'bg-blue-600 text-white' : 'bg-white/[0.05] text-slate-300 hover:bg-white/[0.1]',
                )}
              >
                {CAT_LABELS[k] || k} <span className="opacity-70">{n}</span>
              </button>
            ))}
          </div>

          <div className="h-4 w-px bg-white/10 hidden sm:block" />

          {/* 分辨率单选（对齐发现页偏好规格） */}
          <div className="flex flex-wrap items-center gap-1">
            {(
              [
                ['any', '不限'],
                ['4K', '4K'],
                ['1080P', '1080P'],
              ] as const
            ).map(([val, lbl]) => (
              <button
                key={val}
                type="button"
                onClick={() => setResFilter(val)}
                className={cn(
                  'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
                  resFilter === val
                    ? 'border-blue-400/45 bg-blue-500/20 text-blue-200'
                    : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                )}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="h-4 w-px bg-white/10 hidden sm:block" />

          {/* 画质/规格多选 */}
          {(
            [
              ['HDR', specHdr, () => setSpecHdr((v) => !v)],
              ['DV', specDv, () => setSpecDv((v) => !v)],
              ['REMUX', specRemux, () => setSpecRemux((v) => !v)],
              ['60fps', specFps60, () => setSpecFps60((v) => !v)],
            ] as const
          ).map(([lbl, on, toggle]) => (
            <button
              key={lbl}
              type="button"
              onClick={toggle}
              className={cn(
                'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
                on
                  ? 'border-violet-400/45 bg-violet-500/20 text-violet-200'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
              )}
            >
              {lbl}
            </button>
          ))}

          <div className="h-4 w-px bg-white/10 hidden sm:block" />

          <button
            type="button"
            onClick={() => setOnlyFree((v) => !v)}
            className={cn(
              'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              onlyFree
                ? 'border-amber-400/45 bg-amber-500/20 text-amber-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            {onlyFree ? '✓ 免费' : '免费'}
          </button>
          <button
            type="button"
            onClick={() => setOnlySub((v) => !v)}
            className={cn(
              'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              onlySub
                ? 'border-emerald-400/45 bg-emerald-500/20 text-emerald-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            {onlySub ? '✓ 中字' : '中字'}
          </button>
          <button
            type="button"
            onClick={() => setOnlyUnowned((v) => !v)}
            className={cn(
              'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              onlyUnowned
                ? 'border-sky-400/45 bg-sky-500/20 text-sky-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            只看未下
          </button>

          {srcList.length > 1 && (
            <select
              value={fSrc}
              onChange={(e) => setFSrc(e.target.value)}
              className="h-7 rounded-lg border border-white/[0.09] bg-[#111520] px-2 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
            >
              <option value="">全部站点 ({srcList.length})</option>
              {srcList.map(([s, n]) => (
                <option key={s} value={s}>
                  {s} ({n})
                </option>
              ))}
            </select>
          )}

          <div className="ml-auto flex items-center gap-2">
            <Input
              value={refine}
              onChange={(e) => setRefine(e.target.value)}
              placeholder="结果内过滤…"
              className="h-8 w-36 sm:w-44 text-xs rounded-lg"
            />
            <select
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as typeof sortBy)}
              className="h-8 rounded-lg border border-white/[0.09] bg-[#111520] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
            >
              <option value="score">综合匹配</option>
              <option value="sub">中字优先</option>
              <option value="seeders">做种最多</option>
              <option value="size">体积最大</option>
            </select>
            <Button
              size="xs"
              variant={batchMode ? 'default' : 'secondary'}
              className="h-8"
              onClick={() => {
                if (batchMode) {
                  setBatchMode(false)
                  setCheckedUrls({})
                } else {
                  setBatchMode(true)
                }
              }}
            >
              <CheckSquare className="h-3.5 w-3.5" />
              {batchMode ? '完成' : '批量选择'}
            </Button>
          </div>
        </section>
      )}

      {/* Results Area (Automatic original-style hybrid grouping!) */}
      {!activeQ ? (
        <div className="rounded-3xl border border-dashed border-white/[0.09] bg-[#111520]/40 px-6 py-16 text-center">
          <Search className="mx-auto h-9 w-9 text-slate-600" />
          <h2 className="mt-3 text-base font-medium text-slate-200">精准搜索 PT 电影、剧集与番剧</h2>
          <p className="mt-1.5 text-xs text-slate-500 max-w-md mx-auto leading-relaxed">
            自动识别 TMDB 海报与评分；同剧同季自动归组选集；点击「解析文件」可只勾选需要的集数下载，点击「下载」弹出位置选择器。
          </p>
        </div>
      ) : renderUnits.length === 0 ? (
        <div className="rounded-2xl border border-white/[0.07] bg-[#111520]/50 py-14 text-center text-sm text-slate-400">
          {streaming ? '正在并发拉取各站结果，先返回先显示…' : '没有符合当前筛选条件的结果，可放宽上方过滤标签'}
        </div>
      ) : (
        <div className="space-y-3">
          {displayedUnits.map((unit, idx) => {
            if (unit.t === 'one') {
              return renderRowCard(unit.r, idx)
            }
            const g = unit
            const isOpen = !!openGroups[g.key]
            const repMeta = g.rows.map((r) => metaMap[r.title]).find((m) => m?.title)
            const grpOwned = matchGroup(g.rows, repMeta, g.season)
            const filterVal = groupFilter[g.key] || ''
            const activeFacets = groupFacets[g.key] || []
            const fbMap = groupFallbackMap[g.key] || {}
            const groupRows = filterGroupRows(g.rows, filterVal).filter(
              (r) => activeFacets.length === 0 || rowMatchesAllFacets(r, activeFacets) || Boolean(fbMap[r.url]),
            )
            const visiblePicked = groupRows.filter((r) => checkedUrls[r.url])
            const facetChips = isOpen ? extractGroupFacets(g.rows) : []
            const autoHint = groupAutoHint[g.key]
            const selCov = isOpen
              ? computeSelectionCoverage(g.rows, checkedUrls, fbMap, searchIntent.wantRng)
              : null
            const isGridOpen = !!groupGridOpen[g.key]
            const activeFacetLabel = activeFacets.length > 0 ? activeFacets.map(facetLabelOf).join(' · ') : ''

            return (
              <div
                key={g.key}
                className="overflow-hidden rounded-2xl border border-white/[0.09] bg-[#111520]/90 transition-colors hover:border-white/[0.15]"
              >
                {/* Show Group Header (with TMDB mini poster) */}
                <div
                  onClick={() => toggleGroup(g)}
                  className="flex items-center justify-between gap-3 px-4 py-3.5 cursor-pointer hover:bg-white/[0.025]"
                >
                  <div className="flex items-center gap-3 min-w-0">
                    {repMeta?.poster && (
                      <img
                        src={posterUrl(repMeta.poster, 'w185')}
                        alt=""
                        className="h-12 w-8 shrink-0 rounded-md object-cover border border-white/15"
                      />
                    )}
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        {isOpen ? (
                          <ChevronDown className="h-4 w-4 text-blue-400 shrink-0" />
                        ) : (
                          <ChevronRight className="h-4 w-4 text-slate-400 shrink-0" />
                        )}
                        <span className="text-sm font-semibold text-white">
                          {repMeta?.title || g.show}
                        </span>
                        {g.season != null && <Badge variant="primary">第 {g.season} 季</Badge>}
                        {grpOwned.libBadge && (
                          <Badge
                            variant={grpOwned.libBadge.kind === 'in_lib' ? 'ok' : 'primary'}
                            title={grpOwned.libBadge.detail}
                          >
                            {grpOwned.libBadge.label}
                          </Badge>
                        )}
                        {grpOwned.seedBadge && (
                          <span
                            className={cn(
                              'tnum inline-flex items-center rounded-md border px-1.5 py-0.5 text-[10px] font-semibold',
                              grpOwned.seedBadge.kind === 'downloading'
                                ? 'border-blue-400/50 bg-blue-500/25 text-blue-100 animate-pulse'
                                : 'border-emerald-400/50 bg-emerald-500/22 text-emerald-100',
                            )}
                          >
                            {grpOwned.seedBadge.label}
                          </span>
                        )}
                        {repMeta?.vote ? (
                          <span className="tnum inline-flex items-center gap-0.5 text-xs font-semibold text-amber-300">
                            <Star className="h-3 w-3 fill-amber-400" />
                            {Number(repMeta.vote).toFixed(1)}
                          </span>
                        ) : null}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
                        <Badge variant="default" className="tnum">{g.rows.length} 个资源</Badge>
                        {g.maxSeed > 0 && (
                          <span className="tnum text-emerald-400">最高做种 {g.maxSeed}</span>
                        )}
                        {g.coveredEps.size > 0 && (
                          <Badge variant="ok" className="tnum">本组合计覆盖 {g.coveredEps.size} 集</Badge>
                        )}
                      </div>
                    </div>
                  </div>
                  <span className="shrink-0 text-xs font-medium text-blue-400">
                    {isOpen ? '收起' : '展开资源'}
                  </span>
                </div>

                {/* Expanded Show Group Body */}
                {isOpen && (
                  <div className="border-t border-white/[0.07] bg-[#0B0E16]/75 p-4 space-y-3">
                    {/* Shared TMDB Hero Card inside Group */}
                    {repMeta?.title && (
                      <div className="flex items-start gap-3.5 rounded-xl border border-white/[0.07] bg-[#121726]/80 p-3">
                        {repMeta.poster && (
                          <img
                            src={posterUrl(repMeta.poster, 'w185')}
                            alt=""
                            className="h-20 w-14 shrink-0 rounded-lg object-cover border border-white/15"
                          />
                        )}
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-white">
                              {repMeta.title} {repMeta.year ? `(${repMeta.year})` : ''}
                            </span>
                            {repMeta.in_lib && <Badge variant="ok">已在片库</Badge>}
                            {repMeta.tmdb_id && (
                              <button
                                type="button"
                                onClick={() => openTmdbDetail(repMeta)}
                                className="text-[11px] text-blue-400 hover:text-blue-300 cursor-pointer"
                              >
                                查看完整分集与详情 →
                              </button>
                            )}
                          </div>
                          {repMeta.overview && (
                            <p className="line-clamp-2 text-xs leading-relaxed text-slate-400">
                              {repMeta.overview}
                            </p>
                          )}
                        </div>
                      </div>
                    )}

                    {/* Multi-select + Flexible Group Filter + Intent Auto-Pick Toolbar */}
                    <div className="space-y-2 rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2.5 text-xs">
                      <div className="flex flex-wrap items-center gap-2">
                        <label className="inline-flex items-center gap-2 text-slate-300 cursor-pointer shrink-0">
                          <input
                            type="checkbox"
                            checked={groupRows.length > 0 && groupRows.every((r) => checkedUrls[r.url])}
                            onChange={(e) => {
                              const on = e.target.checked
                              setCheckedUrls((prev) => {
                                const next = { ...prev }
                                for (const r of groupRows) next[r.url] = on
                                return next
                              })
                            }}
                            className="h-4 w-4 accent-blue-500 cursor-pointer"
                          />
                          <span className="tnum">
                            全选 ({visiblePicked.length}/{groupRows.length}
                            {groupRows.length < g.rows.length ? ` · 共 ${g.rows.length}` : ''})
                          </span>
                        </label>

                        <div className="relative flex items-center flex-1 min-w-[200px] max-w-md">
                          <Search className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-slate-500" />
                          <Input
                            type="text"
                            value={filterVal}
                            onChange={(e) => updateGroupFilter(g, e.target.value)}
                            placeholder="组内过滤：关键词（如 friDay WEB-DL）或集号（如 2 / 1-9）"
                            className="h-7 w-full pl-8 pr-7 text-xs rounded-lg bg-[#0A0D14]/80"
                          />
                          {filterVal && (
                            <button
                              type="button"
                              onClick={() => updateGroupFilter(g, '')}
                              title="清空组内过滤"
                              className="absolute right-2 text-slate-400 hover:text-white cursor-pointer"
                            >
                              <X className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>

                        {hasIntent && (
                          <Button
                            size="xs"
                            variant="secondary"
                            title="按当前搜索意图（季号/集号范围）自动去重勾选当前列表中的匹配资源"
                            onClick={() => applyGroupIntentPick(g, filterVal)}
                          >
                            <Sparkles className="h-3 w-3 text-blue-400" />
                            按意图勾选
                          </Button>
                        )}

                        <div className="ml-auto">
                          <Button
                            size="xs"
                            variant={selCov && selCov.missingEps.length > 0 && visiblePicked.length > 0 ? 'secondary' : 'default'}
                            disabled={visiblePicked.length === 0}
                            onClick={() => setSaveRows(visiblePicked)}
                            className={cn(
                              selCov &&
                                selCov.missingEps.length > 0 &&
                                visiblePicked.length > 0 &&
                                'border border-amber-400/45 text-amber-200 hover:bg-amber-500/20',
                            )}
                          >
                            <Download className="h-3 w-3" />
                            {selCov && visiblePicked.length > 0
                              ? selCov.missingEps.length === 0
                                ? `下载选中 (${selCov.coveredCount}集 · 齐全)`
                                : `下载选中 (${selCov.coveredCount}/${selCov.totalWant}集 · 缺${selCov.missingEps.length}集)`
                              : `下载选中 (${visiblePicked.length})`}
                          </Button>
                        </div>
                      </div>

                      {/* Dynamic Multi-Select Spec & Release-Group Facet Chips */}
                      {facetChips.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 border-t border-white/[0.05] pt-2">
                          <span className="text-[11px] text-slate-500 shrink-0">规格筛选：</span>
                          {facetChips.map((chip) => {
                            const active = activeFacets.includes(chip.id)
                            return (
                              <button
                                key={chip.id}
                                type="button"
                                onClick={() => toggleGroupFacet(g, chip.id)}
                                className={cn(
                                  'tnum inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors cursor-pointer',
                                  active
                                    ? chip.category === 'res'
                                      ? 'border-blue-400/60 bg-blue-500/25 text-blue-100'
                                      : chip.category === 'video'
                                        ? 'border-amber-400/55 bg-amber-500/20 text-amber-100'
                                        : chip.category === 'attr'
                                          ? 'border-emerald-400/55 bg-emerald-500/20 text-emerald-100'
                                          : 'border-indigo-400/55 bg-indigo-500/20 text-indigo-100'
                                    : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:border-blue-400/35 hover:text-white',
                                )}
                              >
                                {active && <Check className="h-2.5 w-2.5" />}
                                <span>{chip.label}</span>
                                <span className="opacity-60">{chip.count}</span>
                              </button>
                            )
                          })}
                          {activeFacets.length > 0 && (
                            <button
                              type="button"
                              onClick={() => {
                                setGroupFacets((p) => ({ ...p, [g.key]: [] }))
                                if (hasIntent) applyGroupIntentPick(g, filterVal, [])
                              }}
                              className="text-[11px] text-slate-400 hover:text-white ml-1 cursor-pointer"
                            >
                              清空规格
                            </button>
                          )}
                        </div>
                      )}

                      {/* Real-time 0ms Selection Coverage & Tiered Fallback Strategy Bar */}
                      {selCov ? (
                        <div
                          className={cn(
                            'rounded-lg border px-2.5 py-2 space-y-2 transition-colors',
                            selCov.missingEps.length === 0 && selCov.fallbackCount === 0
                              ? 'border-emerald-400/30 bg-emerald-500/[0.08]'
                              : selCov.missingEps.length === 0 && selCov.fallbackCount > 0
                                ? 'border-sky-400/35 bg-sky-500/[0.08]'
                                : 'border-amber-400/35 bg-amber-500/[0.08]',
                          )}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                            <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                              {selCov.missingEps.length === 0 ? (
                                <span
                                  className={cn(
                                    'font-semibold tnum',
                                    selCov.fallbackCount > 0 ? 'text-sky-200' : 'text-emerald-200',
                                  )}
                                >
                                  ✓ 已选 {selCov.coveredCount}/{selCov.totalWant} 集齐全
                                </span>
                              ) : (
                                <span className="font-semibold text-amber-200 tnum">
                                  ⚠ 已选 {selCov.coveredCount}/{selCov.totalWant} 集
                                </span>
                              )}
                              {activeFacetLabel && (
                                <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] text-slate-200">
                                  {activeFacetLabel}
                                </span>
                              )}
                              {selCov.fallbackCount > 0 && (
                                <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] text-sky-200 tnum">
                                  含 {selCov.fallbackCount} 集降级补齐
                                </span>
                              )}
                              {selCov.totalBytes > 0 && (
                                <span className="text-slate-400 tnum">· {fmtBytes(selCov.totalBytes)}</span>
                              )}
                              {selCov.missingEps.length > 0 && (
                                <span className="text-amber-300/95 tnum">
                                  · 缺{' '}
                                  <button
                                    type="button"
                                    onClick={() => updateGroupFilter(g, String(selCov.missingEps[0]))}
                                    className="underline decoration-dotted hover:text-amber-100 cursor-pointer"
                                    title="点击快速定位首个缺失集"
                                  >
                                    {selCov.missingText}
                                  </button>
                                </span>
                              )}
                            </div>

                            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                              {selCov.missingEps.length > 0 && selCov.availableMissingCount > 0 && (
                                <Button
                                  size="xs"
                                  variant="secondary"
                                  onClick={() => handleGroupFallbackFill(g)}
                                  className="h-6 border border-sky-400/45 bg-sky-500/20 text-sky-100 hover:bg-sky-500/30"
                                >
                                  <Sparkles className="h-3 w-3 text-sky-300" />
                                  放宽规格补齐缺失的 {selCov.availableMissingCount} 集
                                </Button>
                              )}
                              {selCov.fallbackCount > 0 && (
                                <Button
                                  size="xs"
                                  variant="ghost"
                                  onClick={() => handleClearGroupFallback(g)}
                                  className="h-6 text-[11px] text-sky-300 hover:text-white"
                                >
                                  仅保留{activeFacetLabel ? ` ${activeFacetLabel}` : '主规格'}
                                </Button>
                              )}
                              <button
                                type="button"
                                onClick={() => setGroupGridOpen((p) => ({ ...p, [g.key]: !p[g.key] }))}
                                className="inline-flex items-center gap-0.5 rounded-md border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-300 hover:text-white cursor-pointer"
                              >
                                集号格 {isGridOpen ? '▴' : '▾'}
                              </button>
                            </div>
                          </div>

                          {/* Collapsible 4-State Episode Coverage Grid */}
                          {isGridOpen && searchIntent.wantRng && (
                            <div className="space-y-1.5 border-t border-white/[0.06] pt-2">
                              <div className="flex flex-wrap gap-1 max-h-28 overflow-y-auto pr-1">
                                {Array.from(
                                  { length: searchIntent.wantRng[1] - searchIntent.wantRng[0] + 1 },
                                  (_, i) => searchIntent.wantRng![0] + i,
                                ).map((ep) => {
                                  const st = selCov.epStates.get(ep) || 'none'
                                  const clickable = st !== 'none'
                                  return (
                                    <button
                                      key={ep}
                                      type="button"
                                      disabled={!clickable}
                                      onClick={() => clickable && updateGroupFilter(g, String(ep))}
                                      title={
                                        st === 'primary'
                                          ? `第 ${ep} 集：已勾选（主规格），点击定位`
                                          : st === 'fallback'
                                            ? `第 ${ep} 集：已勾选（降级补齐），点击定位`
                                            : st === 'available'
                                              ? `第 ${ep} 集：未勾选但组内有源，点击定位`
                                              : `第 ${ep} 集：当前组内无源`
                                      }
                                      className={cn(
                                        'tnum rounded px-1.5 py-0.5 text-[10.5px] font-medium border transition-colors',
                                        st === 'primary'
                                          ? 'border-emerald-400/50 bg-emerald-500/25 text-emerald-100 hover:bg-emerald-500/35 cursor-pointer'
                                          : st === 'fallback'
                                            ? 'border-sky-400/50 bg-sky-500/25 text-sky-100 hover:bg-sky-500/35 cursor-pointer'
                                            : st === 'available'
                                              ? 'border-amber-400/50 border-dashed bg-amber-500/15 text-amber-200 hover:bg-amber-500/25 cursor-pointer'
                                              : 'border-white/[0.05] bg-white/[0.02] text-slate-600 cursor-default',
                                      )}
                                    >
                                      {ep}
                                    </button>
                                  )
                                })}
                              </div>
                              <div className="flex flex-wrap items-center gap-3 text-[10px] text-slate-400">
                                <span className="inline-flex items-center gap-1">
                                  <span className="h-2 w-2 rounded-sm bg-emerald-400/80" /> 已选主规格
                                </span>
                                <span className="inline-flex items-center gap-1">
                                  <span className="h-2 w-2 rounded-sm bg-sky-400/80" /> 已选降级补齐
                                </span>
                                <span className="inline-flex items-center gap-1">
                                  <span className="h-2 w-2 rounded-sm border border-amber-400/70 bg-amber-500/30" /> 未选有源（点击定位）
                                </span>
                                <span className="inline-flex items-center gap-1">
                                  <span className="h-2 w-2 rounded-sm bg-slate-700" /> 无源
                                </span>
                              </div>
                            </div>
                          )}
                        </div>
                      ) : (
                        hasIntent &&
                        autoHint &&
                        autoHint.count > 0 && (
                          <div className="border-t border-white/[0.05] pt-1.5 text-[11px] text-emerald-300/90 tnum">
                            已按意图自动勾选 {autoHint.count} 条
                            {autoHint.coveredEps > 0 ? `（覆盖 ${autoHint.coveredEps} 集` : ''}
                            {autoHint.dupSkipped > 0
                              ? `${autoHint.coveredEps > 0 ? '，' : '（'}同集去重跳过 ${autoHint.dupSkipped} 个其他版本`
                              : ''}
                            {autoHint.coveredEps > 0 || autoHint.dupSkipped > 0 ? '）' : ''}
                          </div>
                        )
                      )}
                    </div>

                    {/* Episode Rows */}
                    <div className="space-y-2">
                      {groupRows.length === 0 ? (
                        <p className="py-4 text-center text-xs text-slate-500">
                          本组内没有匹配当前筛选条件的资源
                        </p>
                      ) : (
                        groupRows.map((r, ri) =>
                          renderRowCard(r, ri, {
                            checkbox: true,
                            hidePoster: true,
                            groupMeta: repMeta,
                            fallbackLabel: fbMap[r.url],
                          }),
                        )
                      )}
                    </div>
                  </div>
                )}
              </div>
            )
          })}

          {/* Unified bottom scroll sentinel for progressive list + TMDB expansion */}
          {renderLimit < renderUnits.length && (
            <div ref={setListSentinelEl} className="flex items-center justify-center pt-2">
              <Button
                size="sm"
                variant="secondary"
                onClick={() => setRenderLimit((n) => Math.min(renderUnits.length, n + 20))}
              >
                {metaLoading ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-400" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5 text-indigo-400" />
                )}
                展开更多搜索结果与 TMDB 详情（已显示 {displayedUnits.length} / {renderUnits.length}）
              </Button>
            </div>
          )}
        </div>
      )}

      {/* Single / Batch Save Location Modal */}
      <SaveDownloadDialog
        rows={saveRows}
        metaMap={metaMap}
        onClose={() => setSaveRows(null)}
        onQueued={(urls) =>
          setQueuedUrls((prev) => {
            const next = { ...prev }
            for (const u of urls) next[u] = true
            return next
          })
        }
      />

      {/* Torrent File Parser & Selective Download Modal (auto pre-selects search intent!) */}
      <TorrentFilesModal
        target={parseTarget}
        intent={searchIntent}
        onClose={() => setParseTarget(null)}
        onQueued={(u) => setQueuedUrls((prev) => ({ ...prev, [u]: true }))}
      />

      {/* TMDB Detail Modal */}
      <MediaDetailModal item={detailTmdb} onClose={() => setDetailTmdb(null)} />
      <JavDetailModal code={javDetailCode} onClose={() => setJavDetailCode(null)} />

      {/* Batch Multi-Select Download Bar */}
      {batchMode && visibleRows.length > 0 && (
        <BatchActionBar
          selectedCount={selectedBatchRows.length}
          totalCount={visibleRows.length}
          onSelectAll={() => {
            const next: Record<string, boolean> = {}
            for (const r of visibleRows) next[r.url] = true
            setCheckedUrls(next)
          }}
          onClear={() => setCheckedUrls({})}
          onExit={() => {
            setBatchMode(false)
            setCheckedUrls({})
          }}
        >
          <Button
            size="xs"
            disabled={selectedBatchRows.length === 0}
            onClick={() => {
              setSaveRows(selectedBatchRows)
            }}
          >
            <Download className="h-3.5 w-3.5" />
            批量下载 ({selectedBatchRows.length})
          </Button>
        </BatchActionBar>
      )}
        </>
      )}
    </div>
  )
}
