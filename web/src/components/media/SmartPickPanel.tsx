import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  ExternalLink,
  FolderOpen,
  ListChecks,
  Loader2,
  Plus,
  RefreshCw,
  Sparkles,
  X,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, apiUrl, type MetaItem, type SearchRow } from '@/lib/api'
import { parseTorrentTags } from '@/lib/torrentTags'
import { useOwnedStatus } from '@/lib/ownedStatus'
import { enqueueDownloads, resolveAutoSavePath } from '@/lib/pushQueue'
import { useAppStore } from '@/store/app'
import {
  activeTagsOfPrefs,
  buildTvFullCoverCombo,
  customTagId,
  rankSmartPickTop5,
  saveSmartPickPrefs,
  type SmartPickCandidate,
  type SmartPickPrefs,
  type SmartPickRes,
} from '@/lib/smartPick'
import { cn, fmtBytes } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { SaveDownloadDialog } from '@/components/search/SaveDownloadDialog'
import { TorrentFilesModal } from '@/components/search/TorrentFilesModal'

const RES_OPTIONS: Array<{ id: SmartPickRes; label: string }> = [
  { id: 'any', label: '不限' },
  { id: '4K', label: '4K' },
  { id: '1080P', label: '1080P' },
]

const EXTRA_OPTIONS: Array<{ id: string; label: string; tone: 'video' | 'attr' }> = [
  { id: 'HDR', label: 'HDR', tone: 'video' },
  { id: 'DV', label: 'DV', tone: 'video' },
  { id: 'REMUX', label: 'REMUX', tone: 'video' },
  { id: '60fps', label: '60fps', tone: 'video' },
  { id: 'free', label: '免费', tone: 'attr' },
  { id: 'sub', label: '中字', tone: 'attr' },
]

interface SmartPickPanelProps {
  title: string
  original?: string
  year?: string
  releaseDate?: string
  kind: 'movie' | 'tv'
  tmdbId: string | number
  season?: number | null
  prefs: SmartPickPrefs
  onPrefsChange: (next: SmartPickPrefs) => void
  onOpenSearchPage: (q: string) => void
  onCollapse: () => void
}

export function SmartPickPanel({
  title,
  original,
  year,
  releaseDate,
  kind,
  tmdbId,
  season,
  prefs,
  onPrefsChange,
  onOpenSearchPage,
  onCollapse,
}: SmartPickPanelProps) {
  const qc = useQueryClient()
  const setDownloadsOpen = useAppStore((s) => s.setDownloadsOpen)
  const { matchTorrent } = useOwnedStatus()

  const sourcesQ = useQuery({
    queryKey: ['sources'],
    queryFn: api.sources,
    staleTime: 60_000,
  })
  const availSources = useMemo(
    () => (sourcesQ.data?.items || []).filter((s) => !s.adult),
    [sourcesQ.data],
  )
  const hasMteam = useMemo(
    () => availSources.some((s) => s.id === 'mteam'),
    [availSources],
  )
  // Effective selected source IDs: default ['mteam'] when configured, else all non-adult sources ([])
  const selectedSources = useMemo(() => {
    const raw = Array.isArray(prefs.sources) ? prefs.sources : ['mteam']
    if (raw.length === 0) return [] // empty = all non-adult sources
    if (!availSources.length) return raw
    const valid = raw.filter((id) => availSources.some((s) => s.id === id))
    if (valid.length > 0) return valid
    return hasMteam ? ['mteam'] : []
  }, [prefs.sources, availSources, hasMteam])

  const isOnlyMteam = selectedSources.length === 1 && selectedSources[0] === 'mteam'
  const isAllSources = selectedSources.length === 0 || (availSources.length > 0 && selectedSources.length >= availSources.length)

  // Unreleased movie/TV check based on TMDB release_date / first_air_date (YYYY-MM-DD)
  const isUnreleased = useMemo(() => {
    const ds = String(releaseDate || '').trim().slice(0, 10)
    if (!/^\d{4}-\d{2}-\d{2}$/.test(ds)) return false
    const now = new Date()
    const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
    return ds > today
  }, [releaseDate])

  const [rows, setRows] = useState<SearchRow[]>([])
  const [streaming, setStreaming] = useState(false)
  const [doneCount, setDoneCount] = useState(0)
  const [totalSources, setTotalSources] = useState(0)
  const [pushedUrls, setPushedUrls] = useState<Record<string, boolean>>({})
  const [autoPushedRow, setAutoPushedRow] = useState<SmartPickCandidate | null>(null)
  const [addingTag, setAddingTag] = useState(false)
  const [newTagInput, setNewTagInput] = useState('')
  const [epMode, setEpMode] = useState<'all' | 'range'>('all')
  const [epStartStr, setEpStartStr] = useState('')
  const [epEndStr, setEpEndStr] = useState('')
  const [appliedEpRng, setAppliedEpRng] = useState<[number, number] | null>(null)
  const [saveCustomRows, setSaveCustomRows] = useState<SearchRow[] | null>(null)
  const [parseTarget, setParseTarget] = useState<{
    url: string
    title: string
    cat_key: string
    cat_path?: string
    size?: string
    source?: string
    meta?: MetaItem
  } | null>(null)

  const esRef = useRef<EventSource | null>(null)
  const autoPushedOnceRef = useRef(false)

  const itemMeta = useMemo<MetaItem>(
    () => ({
      title,
      year,
      tmdb_id: tmdbId,
      kind,
      season: kind === 'tv' ? season ?? null : null,
    }),
    [title, year, tmdbId, kind, season],
  )

  const stopStream = useCallback(() => {
    if (esRef.current) {
      esRef.current.close()
      esRef.current = null
    }
    setStreaming(false)
  }, [])

  const srcKey = isAllSources ? '__ALL__' : selectedSources.join(',')
  const epRngKey = appliedEpRng ? `${appliedEpRng[0]}-${appliedEpRng[1]}` : ''

  const runSearch = useCallback((epRngOverride?: [number, number] | null, srcOverride?: string[]) => {
    const baseQ = (title || original || '').trim()
    if (!baseQ) return
    const rng = epRngOverride !== undefined ? epRngOverride : appliedEpRng
    const useSrcs = srcOverride !== undefined ? srcOverride : selectedSources
    const q =
      kind === 'tv' && rng
        ? rng[0] === rng[1]
          ? `${baseQ} ${rng[0]}`
          : `${baseQ} ${rng[0]}-${rng[1]}`
        : baseQ
    stopStream()
    setRows([])
    setDoneCount(0)
    setTotalSources(0)
    setAutoPushedRow(null)
    autoPushedOnceRef.current = false
    setStreaming(true)

    const sp = new URLSearchParams({ q })
    if (tmdbId != null && String(tmdbId).trim()) {
      sp.set('tmdb_id', String(tmdbId).trim())
      sp.set('kind', kind)
    }
    if (useSrcs.length > 0 && (availSources.length === 0 || useSrcs.length < availSources.length)) {
      sp.set('src', useSrcs.join(','))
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
        setTotalSources(srcs.length)
      } else if (t === 'src') {
        const batch = (d.rows as SearchRow[]) || []
        if (batch.length) {
          setRows((prev) => [...prev, ...batch])
        }
        setDoneCount((c) => c + 1)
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
      } else if (t === 'done' || t === 'error') {
        stopStream()
      }
    }
    es.onerror = () => {
      if (esRef.current === es) stopStream()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [title, original, kind, tmdbId, epRngKey, srcKey, stopStream])

  // Wait for sources list on initial mount so we don't fire a duplicate search when sourcesQ resolves
  const sourcesReady = !sourcesQ.isLoading
  useEffect(() => {
    if (!sourcesReady) return
    runSearch()
    return () => stopStream()
  }, [sourcesReady, runSearch, stopStream])

  const top5 = useMemo(
    () =>
      rankSmartPickTop5(
        rows,
        {
          title,
          original,
          year,
          kind,
          season: kind === 'tv' && epMode === 'range' ? season : null,
          epRng: kind === 'tv' ? appliedEpRng : null,
        },
        prefs,
        5,
      ),
    [rows, title, original, year, kind, season, appliedEpRng, prefs],
  )

  const tvCombo = useMemo(
    () =>
      kind === 'tv'
        ? buildTvFullCoverCombo(
            rows,
            {
              title,
              original,
              year,
              kind,
              season: epMode === 'all' ? null : season,
              epRng: epMode === 'range' ? appliedEpRng : null,
            },
            prefs,
          )
        : null,
    [rows, title, original, year, kind, epMode, season, appliedEpRng, prefs],
  )

  const pushTvCombo = useCallback(() => {
    if (!tvCombo || !tvCombo.rows.length) return
    const tasks = tvCombo.rows.map((r) => {
      const autoPath = resolveAutoSavePath(r)
      const chosenPath = autoPath && autoPath !== 'other' ? autoPath : 'tv'
      return { row: r, chosenPath, meta: itemMeta }
    })
    enqueueDownloads(tasks, {
      qc,
      setDownloadsOpen,
      onQueued: (urls) => {
        setPushedUrls((prev) => {
          const next = { ...prev }
          for (const u of urls) next[u] = true
          return next
        })
      },
    })
    setPushedUrls((prev) => {
      const next = { ...prev }
      for (const r of tvCombo.rows) next[r.url] = true
      return next
    })
    toast.success(`已推送去重全集组合（${tvCombo.rows.length} 条种子，覆盖 ${tvCombo.coveredEps} 集）`)
  }, [tvCombo, itemMeta, qc, setDownloadsOpen])

  const pushOneClick = useCallback(
    (c: SmartPickCandidate, isAuto = false) => {
      const r = c.row
      const autoPath = resolveAutoSavePath(r)
      const chosenPath =
        autoPath && autoPath !== 'other' ? autoPath : kind === 'tv' ? 'tv' : 'movies'
      enqueueDownloads(
        [{ row: r, chosenPath, meta: itemMeta }],
        {
          qc,
          setDownloadsOpen,
          onQueued: (urls) => {
            setPushedUrls((prev) => {
              const next = { ...prev }
              for (const u of urls) next[u] = true
              return next
            })
          },
        },
      )
      setPushedUrls((prev) => ({ ...prev, [r.url]: true }))
      if (isAuto) {
        setAutoPushedRow(c)
        toast.success(`已自动匹配并推送《${title}》（${c.badgeText} · ↑${r.seeders || 0}做种）`)
      }
    },
    [kind, itemMeta, qc, setDownloadsOpen, title],
  )

  // Optional auto-push when user enabled "完美匹配时自动推下" and streaming finishes with an exact healthy top1
  useEffect(() => {
    if (!prefs.autoPushExact || streaming || autoPushedOnceRef.current || isUnreleased) return
    if (top5.length === 0) return
    const best = top5[0]
    if (best.suspectFake || best.tier !== 'exact' || (best.row.seeders || 0) <= 0) return
    const owned = matchTorrent(best.row, itemMeta)
    if (owned && (owned.kind === 'downloading' || owned.kind === 'seeding')) return
    if (pushedUrls[best.row.url]) return
    autoPushedOnceRef.current = true
    pushOneClick(best, true)
  }, [prefs.autoPushExact, streaming, isUnreleased, top5, matchTorrent, itemMeta, pushedUrls, pushOneClick])

  const updatePrefs = (patch: Partial<SmartPickPrefs>) => {
    const next = { ...prefs, ...patch }
    saveSmartPickPrefs(next)
    onPrefsChange(next)
  }

  const applySources = (nextSrcs: string[]) => {
    // Updating prefs.sources changes srcKey, which triggers the single useEffect search cleanly (no duplicate request)
    updatePrefs({ sources: nextSrcs })
  }

  const toggleSource = (id: string) => {
    const base = isAllSources ? availSources.map((s) => s.id) : selectedSources
    const next = base.includes(id) ? base.filter((x) => x !== id) : [...base, id]
    if (next.length === 0) return // keep at least 1 source selected
    const normalized = availSources.length > 0 && next.length >= availSources.length ? [] : next
    applySources(normalized)
  }

  const toggleExtra = (id: string) => {
    const cur = prefs.extras
    const next = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]
    updatePrefs({ extras: next })
  }

  const addCustomTag = () => {
    const raw = newTagInput.trim()
    if (!raw) {
      setAddingTag(false)
      return
    }
    const id = customTagId(raw)
    const nextCustom = prefs.customTags.includes(raw) ? prefs.customTags : [...prefs.customTags, raw]
    const nextExtras = prefs.extras.includes(id) ? prefs.extras : [...prefs.extras, id]
    updatePrefs({ customTags: nextCustom, extras: nextExtras })
    setNewTagInput('')
    setAddingTag(false)
  }

  const removeCustomTag = (label: string) => {
    const id = customTagId(label)
    updatePrefs({
      customTags: prefs.customTags.filter((x) => x !== label),
      extras: prefs.extras.filter((x) => x !== id),
    })
  }

  const applyEpisodeRange = () => {
    const a = Number(epStartStr.trim())
    const bRaw = epEndStr.trim()
    const b = bRaw ? Number(bRaw) : a
    if (!Number.isFinite(a) || a < 1 || !Number.isFinite(b) || b < 1) {
      toast.error('请输入有效的集数（如 15 或 180 到 202）')
      return
    }
    const lo = Math.min(a, b)
    const hi = Math.max(a, b)
    const nextRng: [number, number] = [lo, hi]
    setAppliedEpRng(nextRng)
  }

  const searchPageQuery = useMemo(() => {
    const parts = [title]
    if (kind === 'tv' && appliedEpRng) {
      parts.push(appliedEpRng[0] === appliedEpRng[1] ? `${appliedEpRng[0]}` : `${appliedEpRng[0]}-${appliedEpRng[1]}`)
    } else if (kind === 'tv' && season != null && season > 0) {
      parts.push(`S${String(season).padStart(2, '0')}`)
    }
    for (const t of activeTagsOfPrefs(prefs)) {
      if (t === '4K' || t === '1080P' || t === 'HDR' || t === 'DV') parts.push(t)
    }
    return parts.join(' ').trim()
  }, [title, kind, season, appliedEpRng, prefs])

  return (
    <div className="mt-4 rounded-2xl border border-blue-400/25 bg-[#0A0E18]/90 p-3.5 space-y-3 shadow-lg shadow-black/30">
      {/* Row 1: Spec preference chips (0ms local re-rank) */}
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="text-slate-400 font-medium shrink-0 mr-0.5">偏好规格：</span>
        {RES_OPTIONS.map((opt) => {
          const on = prefs.res === opt.id
          return (
            <button
              key={opt.id}
              type="button"
              onClick={() => updatePrefs({ res: opt.id })}
              className={cn(
                'rounded-md border px-2 py-0.5 font-medium transition-colors cursor-pointer',
                on
                  ? 'border-blue-400/60 bg-blue-500/25 text-blue-100'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:border-blue-400/35 hover:text-white',
              )}
            >
              {opt.label}
            </button>
          )
        })}
        <span className="text-white/15 px-0.5">|</span>
        {EXTRA_OPTIONS.map((opt) => {
          const on = prefs.extras.includes(opt.id)
          return (
            <button
              key={opt.id}
              type="button"
              onClick={() => toggleExtra(opt.id)}
              className={cn(
                'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium transition-colors cursor-pointer',
                on
                  ? opt.tone === 'attr'
                    ? 'border-emerald-400/55 bg-emerald-500/20 text-emerald-100'
                    : 'border-amber-400/55 bg-amber-500/20 text-amber-100'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:border-blue-400/35 hover:text-white',
              )}
            >
              {on && <Check className="h-2.5 w-2.5" />}
              {opt.label}
            </button>
          )
        })}

        {/* User Custom Tags (persisted in localStorage) */}
        {prefs.customTags.length > 0 && <span className="text-white/15 px-0.5">|</span>}
        {prefs.customTags.map((label) => {
          const id = customTagId(label)
          const on = prefs.extras.includes(id)
          return (
            <span
              key={id}
              className={cn(
                'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium transition-colors',
                on
                  ? 'border-purple-400/55 bg-purple-500/20 text-purple-100'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:border-purple-400/35 hover:text-white',
              )}
            >
              <button
                type="button"
                onClick={() => toggleExtra(id)}
                className="inline-flex items-center gap-1 cursor-pointer"
              >
                {on && <Check className="h-2.5 w-2.5" />}
                <span>{label}</span>
              </button>
              <button
                type="button"
                onClick={() => removeCustomTag(label)}
                className="text-slate-400 hover:text-white cursor-pointer"
                title={`删除自定义标签「${label}」`}
              >
                <X className="h-2.5 w-2.5" />
              </button>
            </span>
          )
        })}

        {addingTag ? (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              addCustomTag()
            }}
            className="inline-flex items-center gap-1"
          >
            <input
              type="text"
              value={newTagInput}
              onChange={(e) => setNewTagInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') {
                  setAddingTag(false)
                  setNewTagInput('')
                }
              }}
              placeholder="如 HHWEB / 国语"
              autoFocus
              className="h-6 w-28 rounded-md border border-purple-400/50 bg-[#0E1320] px-2 text-[11px] text-white outline-none placeholder:text-slate-500"
            />
            <button
              type="submit"
              className="rounded-md border border-purple-400/50 bg-purple-500/25 px-1.5 py-0.5 text-[10.5px] text-purple-100 hover:bg-purple-500/35 cursor-pointer"
            >
              添加
            </button>
            <button
              type="button"
              onClick={() => {
                setAddingTag(false)
                setNewTagInput('')
              }}
              className="text-slate-400 hover:text-white cursor-pointer"
            >
              <X className="h-3 w-3" />
            </button>
          </form>
        ) : (
          <button
            type="button"
            onClick={() => setAddingTag(true)}
            className="inline-flex items-center gap-0.5 rounded-md border border-dashed border-white/20 px-2 py-0.5 text-slate-400 hover:border-purple-400/50 hover:text-purple-200 transition-colors cursor-pointer"
            title="添加自定义偏好标签（如压制组 HHWEB / 音轨 国语 / 粤语 / x265），将长期记住"
          >
            <Plus className="h-2.5 w-2.5" />
            自定义
          </button>
        )}
      </div>

      {/* Row 1.2: Source Selector (defaults to M-Team only to avoid public DHT fakes) */}
      {availSources.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-white/[0.05] pt-2 text-[11px]">
          <span className="text-slate-400 font-medium shrink-0">搜索源：</span>
          {hasMteam && (
            <button
              type="button"
              onClick={() => applySources(['mteam'])}
              className={cn(
                'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium transition-colors cursor-pointer',
                isOnlyMteam
                  ? 'border-blue-400/60 bg-blue-500/25 text-blue-100'
                  : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:text-white',
              )}
              title="默认仅搜馒头（带精确 IMDb 核验，杜绝公开站假种）"
            >
              {isOnlyMteam && <Check className="h-2.5 w-2.5" />}
              仅馒头
            </button>
          )}
          <button
            type="button"
            onClick={() => applySources([])}
            className={cn(
              'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium transition-colors cursor-pointer',
              isAllSources
                ? 'border-sky-400/60 bg-sky-500/20 text-sky-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:text-white',
            )}
          >
            {isAllSources && <Check className="h-2.5 w-2.5" />}
            全部源
          </button>
          <span className="mx-0.5 h-3.5 w-px bg-white/10" />
          {availSources.map((s) => {
            const on = isAllSources || selectedSources.includes(s.id)
            return (
              <button
                key={s.id}
                type="button"
                onClick={() => toggleSource(s.id)}
                className={cn(
                  'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 transition-colors cursor-pointer',
                  on
                    ? 'border-emerald-400/45 bg-emerald-500/15 text-emerald-100'
                    : 'border-white/[0.07] bg-white/[0.02] text-slate-400 hover:text-slate-200',
                )}
              >
                {on && <Check className="h-2.5 w-2.5" />}
                {s.name}
              </button>
            )
          })}
        </div>
      )}

      {/* Unreleased Movie/TV Warning Banner */}
      {isUnreleased && (
        <div className="flex items-center gap-2 rounded-xl border border-amber-400/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
          <span>
            该片预计 <b className="text-amber-100 tnum">{String(releaseDate).slice(0, 10)}</b> 上映，尚未公映；若公开站出现结果极可能为假种或预告，建议直接点上方「+ 订阅」等正片上架自动抓取（已自动禁用自动推下）。
          </span>
        </div>
      )}

      {/* Row 1.5 (TV only): Episode Scope Selector (default Full Series / Full Season) */}
      {kind === 'tv' && (
        <div className="flex flex-wrap items-center gap-2 border-t border-white/[0.05] pt-2 text-[11px]">
          <span className="text-slate-400 font-medium shrink-0">集数范围：</span>
          <button
            type="button"
            onClick={() => {
              setEpMode('all')
              if (appliedEpRng !== null) {
                setAppliedEpRng(null)
              }
            }}
            className={cn(
              'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium transition-colors cursor-pointer',
              epMode === 'all'
                ? 'border-blue-400/60 bg-blue-500/25 text-blue-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:text-white',
            )}
          >
            {epMode === 'all' && <Check className="h-2.5 w-2.5" />}
            全集 / 整季{season ? ` (第${season}季)` : ''}
          </button>
          <button
            type="button"
            onClick={() => setEpMode('range')}
            className={cn(
              'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium transition-colors cursor-pointer',
              epMode === 'range'
                ? 'border-blue-400/60 bg-blue-500/25 text-blue-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:text-white',
            )}
          >
            {epMode === 'range' && <Check className="h-2.5 w-2.5" />}
            指定集数
          </button>
          {epMode === 'range' && (
            <form
              onSubmit={(e) => {
                e.preventDefault()
                applyEpisodeRange()
              }}
              className="inline-flex items-center gap-1.5"
            >
              <input
                type="number"
                min={1}
                value={epStartStr}
                onChange={(e) => setEpStartStr(e.target.value)}
                placeholder="起始集"
                className="tnum h-6 w-16 rounded-md border border-white/15 bg-[#0E1320] px-1.5 text-[11px] text-white outline-none focus:border-blue-400/60"
              />
              <span className="text-slate-500">–</span>
              <input
                type="number"
                min={1}
                value={epEndStr}
                onChange={(e) => setEpEndStr(e.target.value)}
                placeholder="止集(可空)"
                className="tnum h-6 w-20 rounded-md border border-white/15 bg-[#0E1320] px-1.5 text-[11px] text-white outline-none focus:border-blue-400/60"
              />
              <Button type="submit" size="xs" variant="secondary" className="h-6">
                定向检索
              </Button>
            </form>
          )}
        </div>
      )}

      {/* Row 2: Live status strip + auto-push toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-2.5 text-[11px]">
        <div className="flex items-center gap-2 text-slate-300">
          {streaming ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-400" />
              <span className="tnum">
                正在检索全站{totalSources > 0 ? ` (${Math.min(doneCount, totalSources)}/${totalSources})` : ''}… 已收{' '}
                <b className="text-white">{rows.length}</b> 条，实时优选 Top 5
              </span>
            </>
          ) : top5.length > 0 ? (
            <>
              <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
              <span className="tnum">
                已从 <b className="text-white">{rows.length}</b> 条中精选最贴近 Top {top5.length}（同规格优先做种多）
              </span>
            </>
          ) : (
            <span className="inline-flex flex-wrap items-center gap-2 text-amber-300">
              <span>
                {isOnlyMteam ? '馒头暂未检索到匹配资源' : '暂未检索到匹配资源，可切换原名或去搜片页手动查找'}
              </span>
              {isOnlyMteam && availSources.length > 1 && (
                <button
                  type="button"
                  onClick={() => applySources([])}
                  className="rounded-md border border-sky-400/40 bg-sky-500/15 px-2 py-0.5 text-[11px] text-sky-200 hover:bg-sky-500/25 cursor-pointer"
                >
                  扩搜全部源
                </button>
              )}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2.5">
          <label
            className="inline-flex items-center gap-1.5 text-slate-300 cursor-pointer select-none"
            title="开启后：当第 1 名完美命中全部所选标签且有活跃做种时，搜索完毕自动推给 qB；若无完美匹配则停在 Top 5 让你选"
          >
            <input
              type="checkbox"
              checked={prefs.autoPushExact}
              onChange={(e) => updatePrefs({ autoPushExact: e.target.checked })}
              className="h-3.5 w-3.5 accent-emerald-500 cursor-pointer"
            />
            <span>完美匹配自动推下</span>
          </label>
          <button
            type="button"
            onClick={() => runSearch()}
            disabled={streaming}
            className="inline-flex items-center gap-1 text-slate-400 hover:text-white disabled:opacity-40 cursor-pointer"
            title="重新检索"
          >
            <RefreshCw className={cn('h-3 w-3', streaming && 'animate-spin')} />
            重搜
          </button>
          <button
            type="button"
            onClick={onCollapse}
            className="text-slate-400 hover:text-white cursor-pointer"
          >
            收起
          </button>
        </div>
      </div>

      {/* Auto-pushed confirmation banner */}
      {autoPushedRow && (
        <div className="flex items-center justify-between gap-2 rounded-xl border border-emerald-400/35 bg-emerald-500/12 px-3 py-2 text-xs text-emerald-100">
          <div className="min-w-0 truncate">
            <span className="font-semibold">✓ 已自动推送下载：</span>
            <span className="text-emerald-200/90">{autoPushedRow.row.title}</span>
          </div>
          <Button size="xs" variant="ghost" onClick={() => setDownloadsOpen(true)} className="shrink-0 text-emerald-200">
            查看队列
          </Button>
        </div>
      )}

      {/* TV Full-Series Deduplicated Set-Cover Combo Card */}
      {kind === 'tv' && tvCombo && tvCombo.rows.length > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-blue-400/35 bg-blue-500/[0.09] px-3 py-2.5 text-xs">
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-1.5 text-blue-100 font-semibold">
              <Sparkles className="h-3.5 w-3.5 text-blue-300 shrink-0" />
              <span className="tnum">
                一键凑齐{epMode === 'all' ? '全部已出剧集' : '目标区间剧集'}（去重组合：{tvCombo.rows.length} 条 · 覆盖 {tvCombo.coveredEps} 集）
              </span>
              {tvCombo.totalBytes > 0 && (
                <span className="tnum font-normal text-blue-200/80">· {fmtBytes(tvCombo.totalBytes)}</span>
              )}
            </div>
            <p className="text-[11px] text-blue-200/75 tnum">
              覆盖 {tvCombo.rangeText}
              {tvCombo.packCount > 0 && tvCombo.singleCount > 0
                ? `（${tvCombo.packCount} 个合集包 + ${tvCombo.singleCount} 个后续单集，已自动剔除重复集）`
                : '（已按集号自动去重）'}
            </p>
          </div>
          <Button
            size="xs"
            disabled={tvCombo.rows.every((r) => pushedUrls[r.url])}
            onClick={pushTvCombo}
            className="shrink-0"
          >
            {tvCombo.rows.every((r) => pushedUrls[r.url]) ? (
              <>
                <Check className="h-3 w-3 text-emerald-300" />
                全集已推送
              </>
            ) : (
              <>
                <Zap className="h-3 w-3" />
                一键下载全集 ({tvCombo.rows.length}条)
              </>
            )}
          </Button>
        </div>
      )}

      {/* Top 5 Candidate Cards */}
      {top5.length > 0 && (
        <div className="space-y-1.5">
          {top5.map((c, idx) => {
            const r = c.row
            const tags = parseTorrentTags(r.title)
            const owned = matchTorrent(r, itemMeta)
            const pushed = !!pushedUrls[r.url]
            const seed = Number(r.seeders || 0)

            return (
              <div
                key={`${r.url || r.title}-${idx}`}
                className={cn(
                  'rounded-xl border px-3 py-2 transition-colors',
                  idx === 0 && c.tier === 'exact'
                    ? 'border-emerald-400/35 bg-emerald-500/[0.06]'
                    : 'border-white/[0.07] bg-white/[0.025] hover:border-white/[0.15]',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  {/* Left: rank + closeness pill + spec tags + size/seeders */}
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="tnum rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-bold text-slate-200">
                        #{idx + 1}
                      </span>
                      <span
                        className={cn(
                          'inline-flex items-center rounded-md border px-1.5 py-0.5 text-[10px] font-semibold',
                          c.suspectFake
                            ? 'border-rose-400/55 bg-rose-500/20 text-rose-200'
                            : c.tier === 'exact'
                              ? 'border-emerald-400/50 bg-emerald-500/20 text-emerald-100'
                              : c.tier === 'close'
                                ? 'border-sky-400/50 bg-sky-500/20 text-sky-100'
                                : 'border-amber-400/45 bg-amber-500/15 text-amber-200',
                        )}
                      >
                        {c.badgeText}
                      </span>
                      {c.hitEpText && (
                        <Badge variant="ok" className="tnum font-semibold">
                          🎯 {c.hitEpText}
                        </Badge>
                      )}
                      {owned && (
                        <span
                          title={owned.detail || owned.label}
                          className="inline-flex items-center rounded-md border border-emerald-400/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200"
                        >
                          {owned.label}
                        </span>
                      )}
                      {r.free && <Badge variant="warn" className="font-semibold">免费</Badge>}
                      {tags.res && <Badge variant={tags.res === '4K' ? 'primary' : 'default'}>{tags.res}</Badge>}
                      {tags.hdr && <Badge variant="warn">{tags.hdr}</Badge>}
                      {(r.sub_label || r.sub_zh) && <Badge variant="ok">{r.sub_label || '中字'}</Badge>}
                      {r.size && r.size !== '-' && (
                        <span className="tnum text-[11px] font-medium text-slate-300">{r.size}</span>
                      )}
                      <span
                        className={cn(
                          'tnum text-[11px] font-semibold',
                          seed >= 20 ? 'text-emerald-400' : seed >= 5 ? 'text-amber-300' : 'text-slate-500',
                        )}
                      >
                        ↑ {seed} 做种
                      </span>
                      {r.source && <span className="text-[10.5px] text-slate-500">{r.source}</span>}
                    </div>
                    <p className="truncate text-xs text-slate-200" title={r.title}>
                      {r.title}
                    </p>
                  </div>

                  {/* Right: Parse / Custom Save / 1-click Download */}
                  <div className="flex items-center gap-1 shrink-0">
                    <Button
                      size="xs"
                      variant="ghost"
                      title="解析种子内文件 / 单独选集"
                      onClick={() =>
                        setParseTarget({
                          url: r.url,
                          title: r.title,
                          cat_key: r.cat_key || (kind === 'tv' ? 'tv' : 'movies'),
                          cat_path: r.cat_path,
                          size: r.size,
                          source: r.source,
                          meta: itemMeta,
                        })
                      }
                    >
                      <ListChecks className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      title="自定义保存目录或目标硬盘"
                      onClick={() => setSaveCustomRows([r])}
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="xs"
                      variant={pushed ? 'secondary' : owned?.kind === 'seeding' || owned?.kind === 'downloading' ? 'secondary' : 'default'}
                      disabled={pushed}
                      onClick={() => pushOneClick(c, false)}
                    >
                      {pushed ? (
                        <>
                          <Check className="h-3 w-3 text-emerald-400" />
                          已推送
                        </>
                      ) : (
                        <>
                          <Zap className="h-3 w-3" />
                          下载
                        </>
                      )}
                    </Button>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* Footer link to full SearchPage */}
      <div className="flex items-center justify-between pt-1 text-[11px] text-slate-500">
        <span>点击「⚡ 下载」将按智能分类直接推入后台下载队列</span>
        <button
          type="button"
          onClick={() => onOpenSearchPage(searchPageQuery)}
          className="inline-flex items-center gap-1 text-blue-400 hover:text-blue-300 cursor-pointer"
        >
          <span>去搜片页查看全部{rows.length > 0 ? ` (${rows.length})` : ''}</span>
          <ExternalLink className="h-3 w-3" />
        </button>
      </div>

      {/* Custom Save Dialog (optional, when user clicks folder icon) */}
      <SaveDownloadDialog
        rows={saveCustomRows}
        metaMap={saveCustomRows ? { [saveCustomRows[0].title]: itemMeta } : undefined}
        onClose={() => setSaveCustomRows(null)}
        onQueued={(urls) =>
          setPushedUrls((prev) => {
            const next = { ...prev }
            for (const u of urls) next[u] = true
            return next
          })
        }
      />

      {/* Torrent Files Parser Modal (optional, when user clicks parse icon) */}
      <TorrentFilesModal
        target={parseTarget}
        intent={
          kind === 'tv' && (season != null || appliedEpRng != null)
            ? { wantSeason: season ?? null, wantRng: appliedEpRng, wantTags: [] }
            : null
        }
        onClose={() => setParseTarget(null)}
        onQueued={() => {
          if (parseTarget) {
            setPushedUrls((prev) => ({ ...prev, [parseTarget.url]: true }))
          }
        }}
      />
    </div>
  )
}
