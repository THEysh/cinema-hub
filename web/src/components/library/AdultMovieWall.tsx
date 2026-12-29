import { useEffect, useMemo, useRef, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  Check,
  CheckSquare,
  Copy,
  ExternalLink,
  Film,
  FolderOpen,
  Grid2x2,
  LayoutGrid,
  Loader2,
  Play,
  RefreshCw,
  ScanSearch,
  Smartphone,
  Sparkles,
  Trash2,
  User,
  Users,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  apiUrl,
  jfOpenUrl,
  waitAsyncJob,
  type AdultMovieItem,
} from '@/lib/api'
import {
  copyTextSafe,
  copyTextSync,
  getCachedPlayUrl,
  launchExternalPlayer,
  playerDisplayName,
  prefetchPlayUrl,
  useExternalPlayer,
} from '@/lib/player'
import { cn, fmtBytes } from '@/lib/utils'
import { parseAdultTags, parseAdultVideoTags, type ParsedAdultTags } from '@/lib/adultTags'
import { loadRouteScroll, restoreScrollWhenReady, saveRouteScroll } from '@/lib/scrollMemory'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { ModalShell } from '@/components/ui/ModalShell'
import { AdultVideoPlayer } from '@/components/library/AdultVideoPlayer'
import { BatchActionBar } from '@/components/shared/BatchActionBar'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'
import { PlayerPicker } from '@/components/shared/PlayerPicker'
import {
  CopyStreamLinkButton,
  applyQualityToPlayUrl,
  qualityLabelOf,
  type StreamQualityId,
} from '@/components/shared/CopyStreamLinkButton'

interface AdultMovieWallProps {
  searchQuery: string
  jellyfinUrl?: string
  activeActress?: string
  onSelectActress?: (actress: string) => void
  onOpenFolder: (rel: string) => void
}

export function AdultMovieWall({
  searchQuery,
  jellyfinUrl,
  activeActress: controlledActress,
  onSelectActress,
  onOpenFolder,
}: AdultMovieWallProps) {
  const qc = useQueryClient()
  const [extPlayer] = useExternalPlayer()
  // 默认按「主角」一层展示；可随时切换到「全部影片」
  const [wallMode, setWallMode] = useState<'actress' | 'all'>('actress')
  const [sortBy, setSortBy] = useState<'recent' | 'date' | 'code'>('recent')
  const [actressSortBy, setActressSortBy] = useState<'count' | 'recent' | 'name'>('count')
  const [mosaicFilter, setMosaicFilter] = useState<'all' | 'uncensored' | 'censored'>('all')
  const [onlySub, setOnlySub] = useState(false)
  const [only4k, setOnly4k] = useState(false)
  const [localActress, setLocalActress] = useState('')
  const activeActress = controlledActress !== undefined ? controlledActress : localActress
  const prevActressRef = useRef(activeActress)
  const setActiveActress = (val: string) => {
    if (!activeActress && val) {
      saveRouteScroll(`adult-wall:${wallMode}`, window.scrollY)
    }
    if (onSelectActress) onSelectActress(val)
    else setLocalActress(val)
  }

  // Remember scrollY on the actress/all wall and restore when returning from an actress detail list
  useEffect(() => {
    if (activeActress) return
    let timer = 0
    const onScroll = () => {
      if (timer) return
      timer = window.setTimeout(() => {
        timer = 0
        saveRouteScroll(`adult-wall:${wallMode}`, window.scrollY)
      }, 120)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      if (timer) window.clearTimeout(timer)
      window.removeEventListener('scroll', onScroll)
    }
  }, [activeActress, wallMode])

  useEffect(() => {
    const prev = prevActressRef.current
    prevActressRef.current = activeActress
    if (!prev && activeActress) {
      // Entering an actress detail list: start cleanly at top
      return restoreScrollWhenReady(0)
    }
    if (prev && !activeActress) {
      // Returning to actress wall: restore the exact previous scroll position
      const saved = loadRouteScroll(`adult-wall:${wallMode}`)
      if (saved != null && saved > 0) {
        return restoreScrollWhenReady(saved, 700)
      }
    }
  }, [activeActress, wallMode])
  const [selectedRel, setSelectedRel] = useState<string | null>(null)
  const [playingRel, setPlayingRel] = useState<string | null>(null)
  const [playingTime, setPlayingTime] = useState<number>(0)
  const [sheetHoverIdx, setSheetHoverIdx] = useState<number | null>(null)
  const modalBodyRef = useRef<HTMLDivElement | null>(null)
  const [rescrapeOpen, setRescrapeOpen] = useState(false)
  const [rescrapeCode, setRescrapeCode] = useState('')
  const [batchMode, setBatchMode] = useState(false)
  const [selectedRels, setSelectedRels] = useState<Set<string>>(new Set())
  const [batchConfirm, setBatchConfirm] = useState<'scrape' | 'delete' | null>(null)
  const [batchBusy, setBatchBusy] = useState(false)
  const modalHistPushedRef = useRef(false)

  const exitBatch = () => {
    setBatchMode(false)
    setSelectedRels(new Set())
    setBatchConfirm(null)
  }

  const toggleSelectRel = (rel: string) => {
    setSelectedRels((prev) => {
      const next = new Set(prev)
      if (next.has(rel)) next.delete(rel)
      else next.add(rel)
      return next
    })
  }

  // 支持 iOS 左滑返回关闭番号详情弹窗
  useEffect(() => {
    const onPop = () => {
      if (modalHistPushedRef.current) {
        modalHistPushedRef.current = false
        setSelectedRel(null)
        setPlayingRel(null)
        setRescrapeOpen(false)
      }
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  const moviesQ = useQuery({
    queryKey: ['adult-movies'],
    queryFn: () => api.adultMovies(),
    staleTime: 180_000,
    placeholderData: (prev) => prev,
  })

  const scanMut = useMutation({
    mutationFn: async () => {
      const res = await api.adultMoviesScan()
      if (!res.ok) throw new Error(res.error || '扫描补刮失败')
      if (res.async && res.job) {
        const outcome = await waitAsyncJob(res.job, () => {})
        if (!outcome.ok) throw new Error(outcome.error || outcome.msg || '扫描补刮失败')
        return outcome.msg || '补刮完成'
      }
      return res.msg || '补刮完成'
    },
    onSuccess: (msg) => {
      toast.success(msg)
      qc.invalidateQueries({ queryKey: ['adult-movies'] })
      qc.invalidateQueries({ queryKey: ['adult-fs'] })
    },
    onError: (err: Error) => toast.error(err.message || '扫描补刮失败'),
  })

  const rescrapeMut = useMutation({
    mutationFn: ({ rel, code }: { rel: string; code: string }) => api.adultJavScrape(rel, code),
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '重刮失败')
      toast.success(res.msg || '已更新番号元数据与封面')
      setRescrapeOpen(false)
      qc.invalidateQueries({ queryKey: ['adult-movies'] })
      qc.invalidateQueries({ queryKey: ['adult-fs'] })
    },
    onError: (err: Error) => toast.error(err.message || '重刮失败'),
  })

  const allItems = moviesQ.data?.items || []
  const unscraped = moviesQ.data?.unscraped || 0

  const tagsMap = useMemo(() => {
    const m = new Map<string, ParsedAdultTags>()
    for (const it of allItems) {
      m.set(
        it.rel,
        parseAdultTags({
          rel: it.rel,
          name: it.name,
          code: it.code,
          videos: it.videos,
          origNames: it.orig_names,
          hasSubFile: it.has_sub_file,
        }),
      )
    }
    return m
  }, [allItems])

  // 当前范围（某主角或全部影片）下各快捷标签的数量统计
  const scopeBase = useMemo(() => {
    const kw = searchQuery.trim().toLowerCase()
    return allItems.filter((it) => {
      if (activeActress) {
        const acts = it.actresses.length > 0 ? it.actresses : ['未知']
        if (!acts.includes(activeActress)) return false
      }
      if (!kw) return true
      if (it.code.toLowerCase().includes(kw)) return true
      if (it.title.toLowerCase().includes(kw)) return true
      if ((it.studio || '').toLowerCase().includes(kw)) return true
      if (it.actresses.some((a) => a.toLowerCase().includes(kw))) return true
      if (it.genres.some((g) => g.toLowerCase().includes(kw))) return true
      return false
    })
  }, [allItems, searchQuery, activeActress])

  const tagCounts = useMemo(() => {
    let uncensored = 0
    let censored = 0
    let sub = 0
    let k4 = 0
    for (const it of scopeBase) {
      const t = tagsMap.get(it.rel)
      if (!t) continue
      if (t.isUncensored) uncensored++
      else censored++
      if (t.hasSub) sub++
      if (t.res === '4K') k4++
    }
    return { total: scopeBase.length, uncensored, censored, sub, k4 }
  }, [scopeBase, tagsMap])

  const filtered = useMemo(() => {
    const list = scopeBase.filter((it) => {
      const t = tagsMap.get(it.rel)
      if (mosaicFilter === 'uncensored' && !t?.isUncensored) return false
      if (mosaicFilter === 'censored' && t?.isUncensored) return false
      if (onlySub && !t?.hasSub) return false
      if (only4k && t?.res !== '4K') return false
      return true
    })
    return [...list].sort((a, b) => {
      if (sortBy === 'date') return (b.date || '').localeCompare(a.date || '')
      if (sortBy === 'code') return a.code.localeCompare(b.code)
      return (b.mtime || 0) - (a.mtime || 0)
    })
  }, [scopeBase, tagsMap, mosaicFilter, onlySub, only4k, sortBy])

  // 按主角聚合：一部多人共演片（有 A 也有 B）会同时出现在 A 和 B 的名下；无演员归入「未知」
  const actressGroups = useMemo(() => {
    const kw = searchQuery.trim().toLowerCase()
    const map = new Map<
      string,
      {
        name: string
        items: AdultMovieItem[]
        cover: string
        latestMtime: number
        latestDate: string
        uncensoredCount: number
        subCount: number
      }
    >()
    for (const it of allItems) {
      const acts = it.actresses.length > 0 ? it.actresses : ['未知']
      const itTags = tagsMap.get(it.rel)
      for (const act of acts) {
        let g = map.get(act)
        if (!g) {
          g = {
            name: act,
            items: [],
            cover: it.poster_url || '',
            latestMtime: it.mtime || 0,
            latestDate: it.date || '',
            uncensoredCount: 0,
            subCount: 0,
          }
          map.set(act, g)
        }
        g.items.push(it)
        if (itTags?.isUncensored) g.uncensoredCount += 1
        if (itTags?.hasSub) g.subCount += 1
        if ((it.mtime || 0) >= g.latestMtime) {
          g.latestMtime = it.mtime || 0
          if (it.poster_url) g.cover = it.poster_url
        }
        if ((it.date || '') > g.latestDate) {
          g.latestDate = it.date || ''
        }
      }
    }
    let arr = Array.from(map.values())
    if (kw) {
      arr = arr.filter(
        (g) =>
          g.name.toLowerCase().includes(kw) ||
          g.items.some(
            (it) =>
              it.code.toLowerCase().includes(kw) ||
              it.title.toLowerCase().includes(kw) ||
              it.genres.some((x) => x.toLowerCase().includes(kw)),
          ),
      )
    }
    return arr.sort((a, b) => {
      // 「未知」固定沉底（除非按名字搜）
      if (a.name === '未知' && b.name !== '未知') return 1
      if (b.name === '未知' && a.name !== '未知') return -1
      if (actressSortBy === 'recent') return b.latestMtime - a.latestMtime
      if (actressSortBy === 'name') return a.name.localeCompare(b.name, 'zh-Hans-CN')
      if (b.items.length !== a.items.length) return b.items.length - a.items.length
      return b.latestMtime - a.latestMtime
    })
  }, [allItems, tagsMap, searchQuery, actressSortBy])

  const showingActressWall = wallMode === 'actress' && !activeActress

  useEffect(() => {
    setSelectedRels(new Set())
    setBatchConfirm(null)
    if (showingActressWall) setBatchMode(false)
  }, [showingActressWall, activeActress])

  const selectedMovies = useMemo(
    () => filtered.filter((it) => selectedRels.has(it.rel)),
    [filtered, selectedRels],
  )

  const runBatchAction = async (action: 'scrape' | 'delete') => {
    const rels = selectedMovies.map((it) => it.rel)
    if (rels.length === 0) {
      setBatchConfirm(null)
      return
    }
    setBatchBusy(true)
    const tid = toast.loading(
      action === 'delete'
        ? `正在删除 ${rels.length} 部影片…`
        : `正在批量重刮 ${rels.length} 部影片…`,
    )
    try {
      const res =
        action === 'delete'
          ? await api.adultDelete(rels)
          : await api.adultJavScrapeBatch(rels)
      let ok = Boolean(res.ok)
      let finalMsg = res.msg || res.error
      if (res.async && res.job) {
        const done = await waitAsyncJob(res.job, (progressText) => {
          if (progressText) toast.loading(progressText, { id: tid })
        })
        ok = done.ok
        finalMsg = done.msg || done.error
      }
      if (ok) {
        toast.success(finalMsg || (action === 'delete' ? '批量删除完成' : '批量重刮完成'), { id: tid })
        setSelectedRels(new Set())
        setBatchConfirm(null)
        if (action === 'delete') setBatchMode(false)
        qc.invalidateQueries({ queryKey: ['adult-movies'] })
        qc.invalidateQueries({ queryKey: ['adult-fs'] })
      } else {
        toast.error(finalMsg || '批量操作失败', { id: tid })
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '批量操作异常', { id: tid })
    } finally {
      setBatchBusy(false)
    }
  }

  const [renderLimit, setRenderLimit] = useState(60)
  useEffect(() => {
    setRenderLimit(60)
  }, [searchQuery, activeActress, wallMode, sortBy, filtered.length])

  const selected: AdultMovieItem | null = useMemo(() => {
    if (!selectedRel) return null
    return allItems.find((it) => it.rel === selectedRel) || null
  }, [allItems, selectedRel])

  const activeVideo = useMemo(() => {
    if (!selected || !playingRel) return null
    return selected.videos.find((v) => v.rel === playingRel) || null
  }, [selected, playingRel])

  const openModal = (it: AdultMovieItem) => {
    if (!modalHistPushedRef.current) {
      try {
        window.history.pushState({ javModal: it.rel }, '')
        modalHistPushedRef.current = true
      } catch {
        // ignore
      }
    }
    setSelectedRel(it.rel)
    setPlayingRel(null)
    setPlayingTime(0)
    setSheetHoverIdx(null)
    setRescrapeOpen(false)
    setRescrapeCode(it.code)
  }

  const closeModal = (skipHistoryBack?: unknown) => {
    const skip = skipHistoryBack === true
    setSelectedRel(null)
    setPlayingRel(null)
    setPlayingTime(0)
    setSheetHoverIdx(null)
    setRescrapeOpen(false)
    if (modalHistPushedRef.current) {
      modalHistPushedRef.current = false
      if (!skip) {
        try {
          window.history.back()
        } catch {
          // ignore
        }
      }
    }
  }

  const copyPath = async (p: string) => {
    const ok = await copyTextSafe(p)
    if (ok) toast.success('已复制到剪贴板')
    else toast.info(p)
  }

  const primaryVideo = selected?.videos?.[0] || null
  const previewGridQ = useQuery({
    queryKey: ['adult-preview-grid', primaryVideo?.rel || ''],
    queryFn: () => api.adultPreviewGrid(primaryVideo!.rel, true),
    enabled: Boolean(selected && primaryVideo?.rel),
    staleTime: 600_000,
    retry: 1,
    refetchInterval: (q) => (q.state.data?.generating && !q.state.data?.ready ? 2500 : false),
  })

  const fmtTimecode = (sec: number) => {
    const s = Math.max(0, Math.floor(sec || 0))
    const hh = Math.floor(s / 3600)
    const mm = Math.floor((s % 3600) / 60)
    const ss = s % 60
    const pad = (n: number) => String(n).padStart(2, '0')
    return hh > 0 ? `${hh}:${pad(mm)}:${pad(ss)}` : `${pad(mm)}:${pad(ss)}`
  }

  const jumpToPlayAt = (rel: string, sec: number) => {
    setPlayingRel(rel)
    setPlayingTime(Math.max(0, Math.floor(sec)))
    if (modalBodyRef.current) {
      modalBodyRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }

  // 详情弹窗打开时后台预取首个视频直链，保证 iOS Safari 点任意清晰度均可同步零延迟复制
  useEffect(() => {
    const firstRel = selected?.videos?.[0]?.rel
    if (!firstRel) return
    void prefetchPlayUrl({ kind: 'adult', rel: firstRel })
  }, [selected?.videos])

  const openExternal = async (
    rel: string,
    title: string,
    forcePlayer?: 'copy_url',
    quality: StreamQualityId = 'original',
  ) => {
    try {
      const target = forcePlayer || (extPlayer === 'web' ? 'vlc' : extPlayer)
      const qLabel = qualityLabelOf(quality)
      if (target === 'copy_url') {
        const cached = getCachedPlayUrl({ kind: 'adult', rel })
        if (cached) {
          const finalUrl = applyQualityToPlayUrl(cached, quality)
          const ok = copyTextSync(finalUrl)
          toast.success(
            ok
              ? `已复制 ${qLabel} 播放直链，可粘贴至任意播放器打开`
              : `已生成 ${qLabel} 播放直链，请点右侧按钮复制`,
            {
              duration: ok ? 4000 : 10000,
              action: {
                label: ok ? '再次复制' : '点此复制',
                onClick: () => {
                  const ok2 = copyTextSync(finalUrl)
                  if (ok2) toast.success(`已复制 ${qLabel} 播放直链`)
                  else copyPath(finalUrl)
                },
              },
            },
          )
          return
        }
      }
      const res = await launchExternalPlayer({ kind: 'adult', rel, title }, target)
      if (!res.ok) return toast.error(res.error || '唤起外部播放器失败')
      if (res.player === 'copy_url') {
        const finalUrl = res.url ? applyQualityToPlayUrl(res.url, quality) : ''
        const copiedFinal = finalUrl && quality !== 'original' ? copyTextSync(finalUrl) : Boolean(res.copied)
        toast.success(
          copiedFinal
            ? `已复制 ${qLabel} 播放直链，可粘贴至任意播放器打开`
            : `已生成 ${qLabel} 播放直链，请点右侧按钮复制`,
          {
            action: finalUrl
              ? {
                  label: copiedFinal ? '再次复制' : '点此复制',
                  onClick: () => {
                    const ok2 = copyTextSync(finalUrl)
                    if (ok2) toast.success(`已复制 ${qLabel} 播放直链`)
                    else copyPath(finalUrl)
                  },
                }
              : undefined,
          },
        )
        return
      }
      toast.success(`正在唤起 ${playerDisplayName(res.player)} 播原画${res.hasSub ? '（已附带外挂字幕）' : ''}…`, {
        action: res.url
          ? {
              label: '复制直链',
              onClick: () => copyPath(res.url!),
            }
          : undefined,
      })
    } catch (e) {
      toast.error((e as Error).message || '唤起外部播放器失败')
    }
  }

  return (
    <div className="space-y-4">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-white/[0.08] bg-[#111520]/90 px-3.5 py-2.5 text-xs">
        {/* Mode Switcher: 按主角 / 全部影片 */}
        <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16] p-0.5">
          <button
            type="button"
            onClick={() => {
              setWallMode('actress')
              setActiveActress('')
            }}
            className={cn(
              'inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer',
              wallMode === 'actress'
                ? 'bg-rose-600 text-white shadow'
                : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Users className="h-3 w-3" />
            按主角 ({actressGroups.length})
          </button>
          <button
            type="button"
            onClick={() => {
              setWallMode('all')
              setActiveActress('')
            }}
            className={cn(
              'inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer',
              wallMode === 'all'
                ? 'bg-rose-600 text-white shadow'
                : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <LayoutGrid className="h-3 w-3" />
            全部影片 ({allItems.length})
          </button>
        </div>

        {activeActress && (
          <>
            <Button
              size="xs"
              variant="ghost"
              onClick={() => setActiveActress('')}
              className="h-7 px-2 text-rose-200 hover:text-white"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              返回主角墙
            </Button>
            <span className="inline-flex items-center gap-1 rounded-full border border-rose-400/40 bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-medium text-rose-200">
              <User className="h-3 w-3" />
              {activeActress} · {filtered.length} 部
            </span>
          </>
        )}

        {!activeActress && (
          <span className="tnum text-slate-400">
            {showingActressWall
              ? `${actressGroups.length} 位主角 · ${allItems.length} 部影片`
              : `共 ${filtered.length} 部影片`}
          </span>
        )}

        <div className="ml-auto flex flex-wrap items-center gap-2">
          {showingActressWall ? (
            <select
              value={actressSortBy}
              onChange={(e) => setActressSortBy(e.target.value as typeof actressSortBy)}
              className="h-7 rounded-lg border border-white/[0.1] bg-[#0B0E16] px-2 text-[11px] text-slate-200 focus:border-rose-400/60 focus:outline-none"
            >
              <option value="count">作品最多</option>
              <option value="recent">最近更新</option>
              <option value="name">名字排序</option>
            </select>
          ) : (
            <select
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as typeof sortBy)}
              className="h-7 rounded-lg border border-white/[0.1] bg-[#0B0E16] px-2 text-[11px] text-slate-200 focus:border-rose-400/60 focus:outline-none"
            >
              <option value="recent">最近入库</option>
              <option value="date">发行日期</option>
              <option value="code">番号排序</option>
            </select>
          )}

          {!showingActressWall && (
            <button
              type="button"
              onClick={() => (batchMode ? exitBatch() : setBatchMode(true))}
              className={cn(
                'inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer',
                batchMode
                  ? 'border-rose-400 bg-rose-600 text-white shadow'
                  : 'border-white/[0.1] bg-white/[0.04] text-slate-200 hover:bg-white/[0.1]',
              )}
            >
              <CheckSquare className="h-3 w-3" />
              {batchMode ? '完成' : '批量管理'}
            </button>
          )}

          <button
            type="button"
            disabled={scanMut.isPending}
            onClick={() => scanMut.mutate()}
            className="inline-flex items-center gap-1 rounded-lg border border-rose-400/30 bg-rose-500/10 px-2.5 py-1 text-[11px] font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-50 cursor-pointer"
            title="扫描 adult/movies 里尚未生成 movie.nfo 的老番号目录并批量补刮"
          >
            {scanMut.isPending ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <ScanSearch className="h-3 w-3" />
            )}
            {scanMut.isPending
              ? '补刮中…'
              : unscraped > 0
                ? `扫描补刮 (${unscraped})`
                : '扫描补刮'}
          </button>

          <button
            type="button"
            onClick={() => moviesQ.refetch()}
            className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2 py-1 text-[11px] text-slate-400 hover:text-slate-200 cursor-pointer"
            title="刷新影片墙"
          >
            <RefreshCw className={cn('h-3 w-3', moviesQ.isFetching && 'animate-spin')} />
          </button>
        </div>
      </div>

      {/* Quick Tag Filter Bar (for All Movies & Actress Detail views) */}
      {!showingActressWall && scopeBase.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <button
            type="button"
            onClick={() => setMosaicFilter('all')}
            className={cn(
              'tnum rounded-lg border px-2.5 py-1 font-medium transition-colors cursor-pointer',
              mosaicFilter === 'all'
                ? 'border-rose-400/50 bg-rose-500/20 text-rose-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            全部 {tagCounts.total}
          </button>
          <button
            type="button"
            onClick={() => setMosaicFilter((v) => (v === 'uncensored' ? 'all' : 'uncensored'))}
            className={cn(
              'tnum rounded-lg border px-2.5 py-1 font-medium transition-colors cursor-pointer',
              mosaicFilter === 'uncensored'
                ? 'border-fuchsia-400/55 bg-fuchsia-500/25 text-fuchsia-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            无码/破解 {tagCounts.uncensored}
          </button>
          <button
            type="button"
            onClick={() => setMosaicFilter((v) => (v === 'censored' ? 'all' : 'censored'))}
            className={cn(
              'tnum rounded-lg border px-2.5 py-1 font-medium transition-colors cursor-pointer',
              mosaicFilter === 'censored'
                ? 'border-slate-400/50 bg-slate-500/25 text-slate-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            有码 {tagCounts.censored}
          </button>
          <span className="mx-0.5 h-4 w-px bg-white/10" />
          <button
            type="button"
            onClick={() => setOnlySub((v) => !v)}
            className={cn(
              'tnum rounded-lg border px-2.5 py-1 font-medium transition-colors cursor-pointer',
              onlySub
                ? 'border-emerald-400/50 bg-emerald-500/20 text-emerald-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            仅中字 {tagCounts.sub}
          </button>
          <button
            type="button"
            onClick={() => setOnly4k((v) => !v)}
            className={cn(
              'tnum rounded-lg border px-2.5 py-1 font-medium transition-colors cursor-pointer',
              only4k
                ? 'border-blue-400/50 bg-blue-500/20 text-blue-100'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            仅 4K {tagCounts.k4}
          </button>
          {(mosaicFilter !== 'all' || onlySub || only4k) && (
            <button
              type="button"
              onClick={() => {
                setMosaicFilter('all')
                setOnlySub(false)
                setOnly4k(false)
              }}
              className="rounded-lg px-2 py-1 text-[11px] text-slate-400 hover:text-white cursor-pointer"
            >
              重置筛选
            </button>
          )}
        </div>
      )}

      {/* Poster Wall Grid (Actress Wall OR Movie Poster Wall) */}
      {moviesQ.isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
          {Array.from({ length: 12 }).map((_, i) => (
            <div key={i}>
              <Skeleton className="aspect-[2/3] w-full rounded-xl" />
              <Skeleton className="mt-2 h-3.5 w-3/4" />
            </div>
          ))}
        </div>
      ) : showingActressWall ? (
        actressGroups.length === 0 ? (
          <div className="rounded-3xl border border-dashed border-white/[0.1] py-16 px-6 text-center space-y-3">
            <Users className="mx-auto h-9 w-9 text-slate-600" />
            <p className="text-sm text-slate-300">
              {allItems.length === 0
                ? 'adult/movies 里还没有已刮削的番号影片'
                : '没有符合当前搜索条件的主角或影片'}
            </p>
            <p className="text-xs text-slate-500">
              {allItems.length === 0
                ? '下载有番号的影片时选择 adult/movies 分类将自动按「主角/番号」入库；如果目录里已有老文件，可点上方「扫描补刮」。'
                : '试试清空搜索词。'}
            </p>
            {allItems.length === 0 && (
              <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
                <Button size="sm" disabled={scanMut.isPending} onClick={() => scanMut.mutate()}>
                  {scanMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ScanSearch className="h-3.5 w-3.5" />}
                  扫描补刮 adult/movies
                </Button>
                <Button size="sm" variant="secondary" onClick={() => onOpenFolder('movies')}>
                  <FolderOpen className="h-3.5 w-3.5" />
                  去目录浏览查看
                </Button>
              </div>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
            {actressGroups.map((g) => (
              <button
                key={g.name}
                type="button"
                onClick={() => setActiveActress(g.name)}
                className="group flex flex-col text-left focus:outline-none cursor-pointer"
              >
                <div className="relative aspect-[2/3] w-full overflow-hidden rounded-xl border border-white/[0.08] bg-[#131826] shadow-lg shadow-black/40 transition-all duration-300 group-hover:-translate-y-1 group-hover:border-rose-400/50">
                  {g.cover ? (
                    <img
                      src={apiUrl(g.cover)}
                      alt={g.name}
                      loading="lazy"
                      decoding="async"
                      className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
                    />
                  ) : (
                    <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-[#161C2C] to-[#0E121B] p-3 text-center text-slate-500">
                      <User className="h-8 w-8 opacity-40" />
                      <span className="line-clamp-2 text-xs">{g.name}</span>
                    </div>
                  )}
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/90 via-black/35 to-transparent" />
                  {(g.uncensoredCount > 0 || g.subCount > 0) && (
                    <div className="pointer-events-none absolute left-2 top-2 flex flex-wrap gap-1 max-w-[65%]">
                      {g.uncensoredCount > 0 && (
                        <span className="tnum rounded bg-fuchsia-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          无码 {g.uncensoredCount}
                        </span>
                      )}
                      {g.subCount > 0 && (
                        <span className="tnum rounded bg-emerald-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          中字 {g.subCount}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="absolute right-2 top-2">
                    <span className="tnum rounded-md bg-rose-500/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow">
                      {g.items.length} 部
                    </span>
                  </div>
                  <div className="absolute inset-x-2.5 bottom-2.5">
                    <p className="truncate text-sm font-bold text-white drop-shadow">{g.name}</p>
                    <p className="tnum mt-0.5 truncate text-[10px] text-slate-300/85">
                      {g.latestDate ? `最新 ${g.latestDate}` : g.items[0]?.code || ''}
                    </p>
                  </div>
                </div>
              </button>
            ))}
          </div>
        )
      ) : filtered.length === 0 ? (
        <div className="rounded-3xl border border-dashed border-white/[0.1] py-16 px-6 text-center space-y-3">
          <Film className="mx-auto h-9 w-9 text-slate-600" />
          <p className="text-sm text-slate-300">
            {allItems.length === 0
              ? 'adult/movies 里还没有已刮削的番号影片'
              : '没有符合当前筛选条件的番号影片'}
          </p>
          <p className="text-xs text-slate-500">
            {allItems.length === 0
              ? '下载有番号的影片时选择 adult/movies 分类将自动刮削上墙；如果目录里已有老文件，可点上方「扫描补刮」一键生成海报。'
              : '试试清空搜索词或取消演员筛选。'}
          </p>
          {allItems.length === 0 && (
            <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
              <Button size="sm" disabled={scanMut.isPending} onClick={() => scanMut.mutate()}>
                {scanMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ScanSearch className="h-3.5 w-3.5" />}
                扫描补刮 adult/movies
              </Button>
              <Button size="sm" variant="secondary" onClick={() => onOpenFolder('movies')}>
                <FolderOpen className="h-3.5 w-3.5" />
                去目录浏览查看
              </Button>
            </div>
          )}
        </div>
      ) : (
        <>
        <div
          className={cn(
            'grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6',
            batchMode && 'pb-24',
          )}
        >
          {filtered.slice(0, renderLimit).map((it) => {
            const checked = batchMode && selectedRels.has(it.rel)
            const tags = tagsMap.get(it.rel)
            return (
              <button
                key={it.rel}
                type="button"
                onClick={() => (batchMode ? toggleSelectRel(it.rel) : openModal(it))}
                className="group flex flex-col text-left focus:outline-none cursor-pointer"
              >
                <div
                  className={cn(
                    'relative aspect-[2/3] w-full overflow-hidden rounded-xl border bg-[#131826] shadow-lg shadow-black/40 transition-all duration-300',
                    checked
                      ? 'border-rose-400 ring-2 ring-rose-500/80'
                      : 'border-white/[0.08] group-hover:-translate-y-1 group-hover:border-rose-400/50',
                  )}
                >
                  {it.poster_url ? (
                    <img
                      src={apiUrl(it.poster_url)}
                      alt={it.title}
                      loading="lazy"
                      decoding="async"
                      className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
                    />
                  ) : (
                    <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-[#161C2C] to-[#0E121B] p-3 text-center text-slate-500">
                      <Film className="h-7 w-7 opacity-40" />
                      <span className="line-clamp-3 text-[11px]">{it.code}</span>
                    </div>
                  )}
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/85 via-black/30 to-transparent" />

                  {batchMode && (
                    <span
                      className={cn(
                        'absolute left-2 top-2 z-10 flex h-6 w-6 items-center justify-center rounded-lg border transition-all',
                        checked
                          ? 'border-rose-400 bg-rose-600 text-white shadow'
                          : 'border-white/40 bg-black/55 text-transparent backdrop-blur-sm',
                      )}
                    >
                      <Check className="h-3.5 w-3.5" />
                    </span>
                  )}

                  {/* Top-left / top-right spec badges (无码破解 / 流出 / 无码 · 中字 · 4K) */}
                  {tags && (tags.isUncensored || tags.hasSub || tags.res === '4K') && (
                    <div
                      className={cn(
                        'pointer-events-none absolute top-2 z-10 flex flex-wrap gap-1 max-w-[calc(100%-16px)]',
                        batchMode ? 'left-9' : 'left-2',
                      )}
                    >
                      {tags.isUncensored && (
                        <span className="rounded bg-fuchsia-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          {tags.mosaic}
                        </span>
                      )}
                      {tags.hasSub && (
                        <span className="rounded bg-emerald-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          中字
                        </span>
                      )}
                      {tags.res === '4K' && (
                        <span className="rounded bg-blue-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          4K
                        </span>
                      )}
                    </div>
                  )}

                  <div className="absolute inset-x-2 bottom-2 flex items-center justify-between gap-1 text-[10px]">
                    <span className="rounded bg-rose-500/85 px-1.5 py-0.5 font-semibold text-white backdrop-blur-sm">
                      {it.code}
                    </span>
                    {it.date ? (
                      <span className="tnum rounded bg-black/65 px-1.5 py-0.5 text-slate-200 backdrop-blur-sm border border-white/10">
                        {it.date.slice(0, 4)}
                      </span>
                    ) : null}
                  </div>
                </div>
                <div className="mt-2 px-0.5">
                  <p
                    className="truncate text-[13px] font-medium text-slate-100 group-hover:text-rose-300"
                    title={it.title}
                  >
                    {it.title}
                  </p>
                  <p className="mt-0.5 truncate text-[11px] text-slate-400">
                    {it.actresses.length > 0 ? it.actresses.slice(0, 3).join(' / ') : it.studio || '—'}
                  </p>
                </div>
              </button>
            )
          })}
        </div>
        {renderLimit < filtered.length && (
          <div className="flex justify-center pt-2">
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setRenderLimit((n) => n + 60)}
            >
              加载更多（已显示 {Math.min(renderLimit, filtered.length)} / {filtered.length}）
            </Button>
          </div>
        )}
        </>
      )}

      {/* JAV Detail Modal */}
      <ModalShell open={!!selected} onOpenChange={(o) => !o && closeModal()} maxWidthClass="md:max-w-3xl">
        <DialogPrimitive.Title className="sr-only">
          {selected ? `${selected.code} ${selected.title}` : '番号详情'}
        </DialogPrimitive.Title>
        <DialogPrimitive.Description className="sr-only">
          番号影片详情、演员、播放与管理操作
        </DialogPrimitive.Description>

        <button
          type="button"
          onClick={closeModal}
          aria-label="关闭"
          className="absolute right-4 top-4 z-20 flex h-9 w-9 items-center justify-center rounded-full bg-black/60 text-slate-200 backdrop-blur-md border border-white/15 hover:bg-black/85 hover:text-white cursor-pointer"
        >
          <X className="h-4.5 w-4.5" />
        </button>

        {selected && (
          <div className="flex-1 overflow-y-auto">
            {/* Optional Fanart Header Backdrop */}
            {selected.fanart_url && !activeVideo && (
              <div className="relative h-36 sm:h-44 w-full overflow-hidden border-b border-white/[0.07] bg-[#0B0E16]">
                <img
                  src={apiUrl(selected.fanart_url)}
                  alt={selected.title}
                  className="h-full w-full object-cover opacity-55"
                />
                <div className="absolute inset-0 bg-gradient-to-t from-[#111520] via-[#111520]/40 to-transparent" />
              </div>
            )}

            {/* Inline Web Video Player (supports native MP4 + real-time transcoding for WMV/MKV/AVI/HEVC) */}
            <div ref={modalBodyRef} />
            {activeVideo && (
              <div className="border-b border-white/[0.08] bg-black">
                <div className="flex items-center justify-between px-4 py-2 text-xs text-slate-300 bg-[#0B0E16]">
                  <span className="truncate">
                    {activeVideo.name}
                    {playingTime > 0 ? (
                      <span className="ml-2 tnum text-rose-300">从 {fmtTimecode(playingTime)} 播放</span>
                    ) : null}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setPlayingRel(null)
                      setPlayingTime(0)
                    }}
                    className="ml-3 shrink-0 rounded-md border border-white/15 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-white/10 cursor-pointer"
                  >
                    收起播放器
                  </button>
                </div>
                <AdultVideoPlayer
                  rel={activeVideo.rel}
                  fileUrl={activeVideo.file_url}
                  playableNative={activeVideo.playable_native}
                  posterUrl={selected.fanart_url || selected.poster_url}
                  ext={activeVideo.ext}
                  initialTime={playingTime}
                  className="max-h-[60vh]"
                />
              </div>
            )}

            <div className={cn('p-5 sm:p-7 space-y-5', selected.fanart_url && !activeVideo && '-mt-14 relative z-10')}>
              {/* Poster + Metadata */}
              <div className="flex flex-col gap-5 sm:flex-row">
                <div className="h-52 w-36 shrink-0 overflow-hidden rounded-2xl border border-white/15 bg-[#151B2A] shadow-xl">
                  {selected.poster_url ? (
                    <img
                      src={apiUrl(selected.poster_url)}
                      alt={selected.title}
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center text-slate-600">
                      <Film className="h-9 w-9" />
                    </div>
                  )}
                </div>

                <div className="min-w-0 flex-1 space-y-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="primary">JAV · {selected.code}</Badge>
                    {(() => {
                      const st = tagsMap.get(selected.rel)
                      if (!st) return null
                      return (
                        <>
                          <span
                            className={cn(
                              'inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-semibold',
                              st.isUncensored
                                ? 'border-fuchsia-400/50 bg-fuchsia-500/20 text-fuchsia-200'
                                : 'border-white/15 bg-white/[0.06] text-slate-300',
                            )}
                          >
                            {st.mosaic}
                          </span>
                          {st.hasSub && <Badge variant="ok">中字</Badge>}
                          {st.res && (
                            <Badge variant={st.res === '4K' ? 'primary' : 'default'}>
                              {st.res === '4K' ? '4K' : st.res.toUpperCase()}
                            </Badge>
                          )}
                          {st.fps60 && <Badge variant="warn">60fps</Badge>}
                          {st.hdr && <Badge variant="default">{st.hdr}</Badge>}
                        </>
                      )
                    })()}
                    {selected.date && <Badge variant="muted">{selected.date}</Badge>}
                    {selected.studio && <Badge variant="default">{selected.studio}</Badge>}
                    {selected.total_size > 0 && (
                      <Badge variant="muted" className="tnum">
                        {fmtBytes(selected.total_size)}
                      </Badge>
                    )}
                  </div>

                  <h2 className="text-lg font-bold tracking-tight text-white sm:text-xl break-words">
                    {selected.title}
                  </h2>

                  {selected.actresses.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-xs text-slate-400">出演：</span>
                      {selected.actresses.map((act) => (
                        <button
                          key={act}
                          type="button"
                          onClick={() => {
                            setWallMode('actress')
                            setActiveActress(act)
                            closeModal(true)
                          }}
                          className="inline-flex items-center gap-1 rounded-full border border-rose-400/30 bg-rose-500/10 px-2.5 py-0.5 text-xs text-rose-200 hover:bg-rose-500/25 cursor-pointer"
                          title={`点击筛选「${act}」的全部影片`}
                        >
                          <User className="h-3 w-3" />
                          {act}
                        </button>
                      ))}
                    </div>
                  )}

                  {selected.genres.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {selected.genres.map((g) => (
                        <span
                          key={g}
                          className="rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-300"
                        >
                          {g}
                        </span>
                      ))}
                    </div>
                  )}

                  {/* Primary Action Buttons */}
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    {selected.videos[0] && (
                      <Button
                        size="default"
                        onClick={() => setPlayingRel(selected.videos[0].rel)}
                      >
                        <Play className="h-4 w-4 fill-current" />
                        网页播放
                      </Button>
                    )}

                    {selected.videos[0] && (
                      <Button
                        variant="secondary"
                        size="default"
                        onClick={() => openExternal(selected.videos[0].rel, `${selected.code} ${selected.title}`)}
                      >
                        <Smartphone className="h-4 w-4 text-sky-400" />
                        {`用 ${playerDisplayName(extPlayer === 'web' ? 'vlc' : extPlayer)} 播原画`}
                      </Button>
                    )}
                    {selected.videos[0] && (
                      <CopyStreamLinkButton
                        sourceHints={[selected.videos[0].name, selected.videos[0].rel, selected.title]}
                        onCopy={(q) =>
                          void openExternal(selected.videos[0].rel, `${selected.code} ${selected.title}`, 'copy_url', q)
                        }
                      />
                    )}
                    {selected.videos.length > 0 && <PlayerPicker variant="inline" includeWeb={false} />}

                    {jellyfinUrl && (
                      <Button asChild variant="secondary" size="default">
                        <a
                          href={jfOpenUrl({
                            title: selected.code,
                            year: selected.date?.slice(0, 4),
                            kind: 'movie',
                          })}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          <ExternalLink className="h-4 w-4" />
                          Jellyfin
                        </a>
                      </Button>
                    )}

                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => {
                        const targetRel = selected.rel
                        closeModal(true)
                        onOpenFolder(targetRel)
                      }}
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      打开原目录
                    </Button>

                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => {
                        setRescrapeCode(selected.code)
                        setRescrapeOpen((v) => !v)
                      }}
                    >
                      <Sparkles className="h-3.5 w-3.5 text-rose-300" />
                      重刮番号
                    </Button>

                    {selected.host_path && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => copyPath(selected.host_path || '')}
                      >
                        <Copy className="h-3.5 w-3.5" />
                        复制路径
                      </Button>
                    )}
                  </div>
                </div>
              </div>

              {/* Inline Rescrape Form */}
              {rescrapeOpen && (
                <form
                  onSubmit={(e) => {
                    e.preventDefault()
                    rescrapeMut.mutate({ rel: selected.rel, code: rescrapeCode.trim() })
                  }}
                  className="flex flex-wrap items-center gap-2 rounded-xl border border-rose-400/30 bg-rose-500/[0.08] p-3 text-xs"
                >
                  <Sparkles className="h-3.5 w-3.5 shrink-0 text-rose-300" />
                  <input
                    type="text"
                    value={rescrapeCode}
                    onChange={(e) => setRescrapeCode(e.target.value)}
                    placeholder="输入正确番号（如 SSIS-001）"
                    autoFocus
                    className="min-w-[180px] flex-1 rounded-lg border border-white/15 bg-[#0B0E16] px-2.5 py-1.5 text-xs text-white placeholder:text-slate-500 focus:border-rose-400/60 focus:outline-none"
                  />
                  <Button size="xs" type="submit" disabled={rescrapeMut.isPending}>
                    {rescrapeMut.isPending && <Loader2 className="h-3 w-3 animate-spin" />}
                    开始重刮
                  </Button>
                  <Button size="xs" type="button" variant="ghost" onClick={() => setRescrapeOpen(false)}>
                    取消
                  </Button>
                </form>
              )}

              {/* 8×8 (64帧) 时间轴拼图大图（点击任意格直接跳转该时间点播放） */}
              {primaryVideo && (
                <div className="space-y-2.5 border-t border-white/[0.07] pt-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Grid2x2 className="h-3.5 w-3.5 text-rose-400" />
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                        时间轴拼图（8×8 · 64 帧）
                      </h3>
                      {previewGridQ.data?.ready && previewGridQ.data.duration ? (
                        <span className="tnum rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-400">
                          总时长 {fmtTimecode(previewGridQ.data.duration)}
                        </span>
                      ) : null}
                      {sheetHoverIdx !== null && previewGridQ.data?.timestamps?.[sheetHoverIdx] != null && (
                        <span className="tnum rounded bg-rose-500/20 border border-rose-400/35 px-1.5 py-0.5 text-[10px] font-medium text-rose-200">
                          点击跳转 {fmtTimecode(previewGridQ.data.timestamps[sheetHoverIdx])} 播放
                        </span>
                      )}
                    </div>
                    {previewGridQ.data?.ready && previewGridQ.data.image_url && (
                      <div className="flex items-center gap-1.5">
                        <a
                          href={apiUrl(
                            `/api/adult/preview_grid_view?rel=${encodeURIComponent(primaryVideo.rel)}`,
                          )}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 rounded-lg border border-white/15 bg-white/[0.06] px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-white/[0.12] hover:text-white"
                        >
                          <ExternalLink className="h-3 w-3" />
                          高清原图
                        </a>
                      </div>
                    )}
                  </div>

                  {previewGridQ.isLoading || previewGridQ.data?.generating ? (
                    <div className="flex aspect-video w-full flex-col items-center justify-center gap-2 rounded-xl border border-white/[0.08] bg-[#0B0E16] text-xs text-slate-400">
                      <Loader2 className="h-5 w-5 animate-spin text-rose-400" />
                      <span>正在抽取 8×8（64 帧）时间轴拼图（首次约 4~8 秒，后续秒开）…</span>
                    </div>
                  ) : previewGridQ.data?.ready && previewGridQ.data.image_url ? (
                    <div
                      className="relative w-full overflow-hidden rounded-xl border border-white/[0.1] bg-black shadow-lg"
                      style={{
                        aspectRatio: `${(previewGridQ.data.cols || 8) * (previewGridQ.data.cell_w || 320)} / ${(previewGridQ.data.rows || 8) * (previewGridQ.data.cell_h || 180)}`,
                      }}
                      onMouseLeave={() => setSheetHoverIdx(null)}
                    >
                      <img
                        src={apiUrl(previewGridQ.data.image_url)}
                        alt={`${selected.code} 8×8 时间轴拼图`}
                        className="block h-full w-full select-none"
                      />
                      {/* 8×8 透明交互层：悬停高亮时间点，点击直接跳到该秒开播 */}
                      <div className="absolute inset-0 grid grid-cols-8 grid-rows-8">
                        {(previewGridQ.data.timestamps || []).map((sec, idx) => (
                          <button
                            key={idx}
                            type="button"
                            onMouseEnter={() => setSheetHoverIdx(idx)}
                            onClick={() => jumpToPlayAt(primaryVideo.rel, sec)}
                            title={`跳转到 ${fmtTimecode(sec)} 播放`}
                            className="group relative border border-transparent hover:border-rose-400/90 hover:bg-rose-500/10 focus:outline-none cursor-pointer transition-colors"
                          >
                            <span className="pointer-events-none tnum absolute bottom-0.5 right-0.5 rounded bg-black/80 px-1 py-0.2 text-[9px] font-medium text-white opacity-0 group-hover:opacity-100 transition-opacity">
                              {fmtTimecode(sec)}
                            </span>
                          </button>
                        ))}
                      </div>
                    </div>
                  ) : (
                    <div className="flex items-center justify-between rounded-xl border border-dashed border-white/[0.1] bg-white/[0.02] px-3.5 py-3 text-xs text-slate-500">
                      <span>未能生成时间轴拼图</span>
                      <Button size="xs" variant="ghost" onClick={() => previewGridQ.refetch()}>
                        <RefreshCw className="h-3 w-3" />
                        重试
                      </Button>
                    </div>
                  )}
                </div>
              )}

              {/* Video Files List (when > 1 video or for explicit file inspection) */}
              {selected.videos.length > 0 && (
                <div className="space-y-2 border-t border-white/[0.07] pt-4">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                    视频文件 ({selected.videos.length})
                  </h3>
                  <div className="space-y-1.5">
                    {selected.videos.map((v) => {
                      const vt = parseAdultVideoTags(v.name, v.rel, v.orig_names?.length ? v.orig_names : selected.orig_names)
                      return (
                      <div
                        key={v.rel}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.07] bg-white/[0.025] px-3 py-2 text-xs"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {vt.isUncensored && (
                              <span className="rounded bg-fuchsia-500/25 border border-fuchsia-400/40 px-1.5 py-0.5 text-[10px] font-medium text-fuchsia-200">
                                {vt.mosaic}
                              </span>
                            )}
                            {vt.hasSub && (
                              <span className="rounded bg-emerald-500/20 border border-emerald-400/35 px-1.5 py-0.5 text-[10px] font-medium text-emerald-200">
                                中字
                              </span>
                            )}
                            {vt.res && (
                              <span className="rounded bg-blue-500/20 border border-blue-400/35 px-1.5 py-0.5 text-[10px] font-medium text-blue-200">
                                {vt.res === '4K' ? '4K' : vt.res.toUpperCase()}
                              </span>
                            )}
                            <p className="truncate font-mono text-[11px] text-slate-200">{v.name}</p>
                          </div>
                          <p className="tnum text-[10px] text-slate-500">
                            {v.ext} · {fmtBytes(v.size)}
                          </p>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button size="xs" variant="secondary" onClick={() => setPlayingRel(v.rel)}>
                            <Play className="h-3 w-3" />
                            播放
                          </Button>
                          <Button
                            size="xs"
                            variant="ghost"
                            onClick={() => openExternal(v.rel, v.name)}
                          >
                            <Smartphone className="h-3 w-3" />
                            外部
                          </Button>
                        </div>
                      </div>
                      )
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </ModalShell>

      {!showingActressWall && batchMode && (
        <BatchActionBar
          selectedCount={selectedMovies.length}
          totalCount={filtered.length}
          onSelectAll={() => setSelectedRels(new Set(filtered.map((it) => it.rel)))}
          onClear={() => setSelectedRels(new Set())}
          onExit={exitBatch}
          busy={batchBusy}
        >
          <Button
            size="xs"
            variant="secondary"
            disabled={batchBusy || selectedMovies.length === 0}
            onClick={() => setBatchConfirm('scrape')}
          >
            <Sparkles className="h-3.5 w-3.5" />
            批量重刮番号
          </Button>
          <Button
            size="xs"
            variant="danger"
            disabled={batchBusy || selectedMovies.length === 0}
            onClick={() => setBatchConfirm('delete')}
          >
            <Trash2 className="h-3.5 w-3.5" />
            批量删除
          </Button>
        </BatchActionBar>
      )}

      <ConfirmDialog
        open={batchConfirm !== null}
        onOpenChange={(open) => {
          if (!open && !batchBusy) setBatchConfirm(null)
        }}
        tone={batchConfirm === 'delete' ? 'danger' : 'default'}
        title={
          batchConfirm === 'delete'
            ? `永久删除 ${selectedMovies.length} 部番号影片？`
            : `批量重刮 ${selectedMovies.length} 部番号影片？`
        }
        description={
          batchConfirm === 'delete'
            ? '将从磁盘永久删除所选影片的整个目录（含视频、封面与 NFO）并通知 Jellyfin 刷新，不可恢复。'
            : '将从 JavBus 重新拉取所选影片的元数据、演员与封面，覆盖 movie.nfo 并通知 Jellyfin 刷新。'
        }
        confirmLabel={batchConfirm === 'delete' ? '确认删除' : '开始重刮'}
        pending={batchBusy}
        onConfirm={() => {
          if (batchConfirm) void runBatchAction(batchConfirm)
        }}
      >
        <ul className="max-h-36 space-y-1 overflow-y-auto rounded-xl border border-white/[0.08] bg-white/[0.02] p-2.5 text-xs text-slate-300">
          {selectedMovies.slice(0, 6).map((it) => (
            <li key={it.rel} className="truncate">
              <span className="mr-1.5 font-mono text-rose-300">{it.code}</span>
              {it.title}
            </li>
          ))}
          {selectedMovies.length > 6 && (
            <li className="text-slate-500">…及其他 {selectedMovies.length - 6} 部</li>
          )}
        </ul>
      </ConfirmDialog>
    </div>
  )
}
