import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { Check, CheckSquare, Film, FolderOpen, LayoutGrid, Lock, RefreshCw, Search, Trash2, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, apiUrl, resolvePortalUrls, waitAsyncJob } from '@/lib/api'
import { parseTorrentTags, type ParsedTorrentTags } from '@/lib/torrentTags'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { LibraryDetailModal } from '@/components/library/LibraryDetailModal'
import { AdultFolderBrowser } from '@/components/library/AdultFolderBrowser'
import { AdultMovieWall } from '@/components/library/AdultMovieWall'
import { useTier } from '@/components/shared/TierProvider'
import { BatchActionBar } from '@/components/shared/BatchActionBar'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'

const MEDIA_KINDS = [
  ['all', '全部影视'],
  ['movies', '电影'],
  ['tv', '剧集'],
  ['music', '音乐'],
  ['books', '图书'],
  ['other', '其他'],
] as const

export function LibraryPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const qc = useQueryClient()

  const { adultAllowed } = useTier()
  // Completely isolated spaces: TMDB Media Library vs Adult Zone (Poster Wall + Directory Browser)
  // Synced with URL searchParams so iOS left-edge swipe back & browser back step cleanly through levels!
  const rawSection: 'media' | 'adult' = searchParams.get('sec') === 'adult' ? 'adult' : 'media'
  const section: 'media' | 'adult' = adultAllowed ? rawSection : 'media'
  const adultView: 'wall' | 'fs' = searchParams.get('view') === 'fs' ? 'fs' : 'wall'
  const adultActress = searchParams.get('actress') || ''
  const adultRel = searchParams.get('rel') || ''

  const pushNav = (patch: Record<string, string | null>, replace = false) => {
    const next = new URLSearchParams(searchParams)
    for (const [k, v] of Object.entries(patch)) {
      if (!v) next.delete(k)
      else next.set(k, v)
    }
    setSearchParams(next, { replace })
  }

  const setSection = (sec: 'media' | 'adult') => {
    if (sec === 'media') {
      pushNav({ sec: null, view: null, actress: null, rel: null })
    } else {
      pushNav({ sec: 'adult' })
    }
  }

  const setAdultView = (v: 'wall' | 'fs') => {
    if (v === 'wall') {
      pushNav({ sec: 'adult', view: null, rel: null })
    } else {
      pushNav({ sec: 'adult', view: 'fs', actress: null })
    }
  }

  const [kind, setKind] = useState<string>('all')
  const [q, setQ] = useState(searchParams.get('q') || '')
  const [sortBy, setSortBy] = useState<'recent' | 'title' | 'year' | 'eps'>('recent')
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const [batchMode, setBatchMode] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(new Set())
  const [batchConfirm, setBatchConfirm] = useState<'delete' | 'reidentify' | null>(null)
  const [batchBusy, setBatchBusy] = useState(false)

  const exitBatch = () => {
    setBatchMode(false)
    setSelectedKeys(new Set())
    setBatchConfirm(null)
  }

  const toggleSelectKey = (key: string) => {
    setSelectedKeys((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const libQ = useQuery({
    queryKey: ['library'],
    queryFn: api.library,
    staleTime: 180_000,
    placeholderData: (prev) => prev,
  })
  const portalQ = useQuery({
    queryKey: ['portal'],
    queryFn: api.portal,
    staleTime: 300_000,
  })

  const orgMut = useMutation({
    mutationFn: api.organizeNow,
    onSuccess: (res) => {
      toast.success(res.msg || '已触发立即整理扫描')
      qc.invalidateQueries({ queryKey: ['library'] })
    },
    onError: (err: Error) => toast.error(err.message || '触发整理失败'),
  })

  const groups = libQ.data?.groups || []
  const mediaGroups = useMemo(() => groups.filter((g) => g.kind !== 'adult'), [groups])
  const mediaTagsMap = useMemo(() => {
    const resRank = (r?: string) => (r === '4K' ? 3 : r === '1080p' ? 2 : r === '720p' ? 1 : 0)
    const hdrRank = (h?: string) => (h === 'DV' ? 3 : h === 'HDR10+' ? 2 : h === 'HDR' ? 1 : 0)
    const m = new Map<string, ParsedTorrentTags>()
    for (const g of mediaGroups) {
      const best: ParsedTorrentTags = {}
      for (const it of g.items || []) {
        const t = parseTorrentTags(it.src || '')
        if (resRank(t.res) > resRank(best.res)) best.res = t.res
        if (hdrRank(t.hdr) > hdrRank(best.hdr)) best.hdr = t.hdr
        if (t.source === 'REMUX') best.source = 'REMUX'
        else if (!best.source && t.source) best.source = t.source
        if (!best.audio && t.audio) best.audio = t.audio
      }
      m.set(g.key, best)
    }
    return m
  }, [mediaGroups])
  const selected = useMemo(
    () => (selectedKey ? mediaGroups.find((g) => g.key === selectedKey) ?? null : null),
    [mediaGroups, selectedKey],
  )

  const mediaCounts = useMemo(() => {
    const m: Record<string, number> = { all: mediaGroups.length }
    for (const g of mediaGroups) {
      const k = g.kind || 'other'
      m[k] = (m[k] || 0) + 1
    }
    return m
  }, [mediaGroups])

  const filteredMedia = useMemo(() => {
    const kw = q.trim().toLowerCase()
    const list = mediaGroups.filter((g) => {
      if (kind !== 'all' && (g.kind || 'other') !== kind) return false
      if (kw) {
        const hitTitle = (g.title || '').toLowerCase().includes(kw)
        const hitSrc = (g.items || []).some((it) => (it.src || '').toLowerCase().includes(kw))
        if (!hitTitle && !hitSrc) return false
      }
      return true
    })
    return list.sort((a, b) => {
      if (sortBy === 'title') return (a.title || '').localeCompare(b.title || '', 'zh-CN')
      if (sortBy === 'year') return Number(b.year || 0) - Number(a.year || 0)
      if (sortBy === 'eps') return (b.n_eps || b.files || 0) - (a.n_eps || a.files || 0)
      return (b.ts || 0) - (a.ts || 0)
    })
  }, [mediaGroups, kind, q, sortBy])

  const [renderLimit, setRenderLimit] = useState(60)
  useEffect(() => {
    setRenderLimit(60)
  }, [section, kind, q, sortBy])

  const displayedMedia = useMemo(
    () => filteredMedia.slice(0, renderLimit),
    [filteredMedia, renderLimit],
  )

  const portalUrls = resolvePortalUrls(portalQ.data)

  const selectedGroups = useMemo(
    () => filteredMedia.filter((g) => selectedKeys.has(g.key)),
    [filteredMedia, selectedKeys],
  )

  const batchSummary = useMemo(() => {
    const srcSet = new Set<string>()
    let skippedGroups = 0
    for (const g of selectedGroups) {
      const valid = (g.items || []).filter((it) => it.src && !it.manual)
      if (valid.length === 0) {
        skippedGroups += 1
      } else {
        for (const it of valid) srcSet.add(it.src)
      }
    }
    return { srcs: Array.from(srcSet), skippedGroups }
  }, [selectedGroups])

  const runBatchAction = async (action: 'delete' | 'reidentify') => {
    const srcs = [...batchSummary.srcs]
    if (srcs.length === 0) {
      toast.error('所选条目均为直读盘/手动条目，没有可操作的入库源记录')
      setBatchConfirm(null)
      return
    }
    // 批量删除改为立即关闭确认框并在后台异步执行，绝不阻塞页面操作
    if (action === 'delete') {
      setBatchConfirm(null)
      setSelectedKeys(new Set())
      setBatchMode(false)
      const tid = toast.loading(`正在后台删除 ${srcs.length} 条入库记录…`, {
        description: '您可以继续浏览，完成后会在右下角卡片提醒',
      })
      void (async () => {
        try {
          const res = await api.deleteLibraryEntries(srcs)
          let finalMsg = res.msg
          let ok = Boolean(res.ok)
          if (res.async && res.job) {
            const done = await waitAsyncJob(res.job, (progressText) => {
              if (progressText) toast.loading(progressText, { id: tid })
            })
            ok = done.ok
            finalMsg = done.msg || done.error
          }
          if (ok) {
            toast.success('后台批量删除完成', {
              id: tid,
              description: finalMsg || `已删除 ${srcs.length} 条入库记录`,
            })
            qc.invalidateQueries({ queryKey: ['library'] })
            qc.invalidateQueries({ queryKey: ['subs'] })
          } else {
            toast.error('后台批量删除失败', {
              id: tid,
              description: finalMsg || '请稍后重试',
            })
          }
        } catch (err) {
          toast.error('后台批量删除失败', {
            id: tid,
            description: err instanceof Error ? err.message : '网络异常',
          })
        }
      })()
      return
    }

    setBatchBusy(true)
    const tid = toast.loading(`正在批量重新识别 ${srcs.length} 条入库记录…`)
    try {
      const res = await api.reidentifyBatch(srcs)
      let finalMsg = res.msg
      let ok = Boolean(res.ok)
      if (res.async && res.job) {
        const done = await waitAsyncJob(res.job, (progressText) => {
          if (progressText) toast.loading(progressText, { id: tid })
        })
        ok = done.ok
        finalMsg = done.msg || done.error
      }
      if (ok) {
        toast.success(finalMsg || '批量重新识别完成', { id: tid })
        setSelectedKeys(new Set())
        setBatchConfirm(null)
        qc.invalidateQueries({ queryKey: ['library'] })
      } else {
        toast.error(finalMsg || '批量操作失败', { id: tid })
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '批量操作异常', { id: tid })
    } finally {
      setBatchBusy(false)
    }
  }

  return (
    <div className="space-y-6">
      {/* Header + Clean Space Separation */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight text-white">
              {section === 'adult' ? (adultView === 'wall' ? '成人影片墙' : '成人目录浏览') : '媒体片库'}
            </h1>
            <Badge variant="default" className="tnum">
              {section === 'adult'
                ? adultView === 'wall'
                  ? 'adult/movies 海报墙'
                  : '真实磁盘目录浏览'
                : `${mediaGroups.length} 部影视`}
            </Badge>
            {(libQ.data?.pending || 0) > 0 && (
              <Badge variant="warn" className="tnum">
                {libQ.data?.pending} 待整理
              </Badge>
            )}
          </div>
          <p className="text-xs text-slate-500">
            {section === 'adult'
              ? adultView === 'wall'
                ? '番号影片 2:3 竖版海报墙 · 点击看详情、演员、网页直播或外部播放器原画'
                : '直连磁盘按真实文件夹结构浏览 · 里番、合集与无番号目录原样呈现'
              : '电影 / 剧集 / 音乐 / 图书海报墙 · 点击查看详情、播放或重识别'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-xl border border-white/[0.08] bg-[#111520] p-1">
            <button
              type="button"
              onClick={() => setSection('media')}
              className={cn(
                'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition-all cursor-pointer',
                section === 'media' ? 'bg-blue-600 text-white shadow' : 'text-slate-400 hover:text-slate-200',
              )}
            >
              <Film className="h-3.5 w-3.5" />
              影视图书 ({mediaGroups.length})
            </button>
            {adultAllowed && (
              <button
                type="button"
                onClick={() => setSection('adult')}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition-all cursor-pointer',
                  section === 'adult'
                    ? 'bg-rose-600 text-white shadow'
                    : 'text-slate-400 hover:text-rose-200',
                )}
              >
                <Lock className="h-3.5 w-3.5" />
                成人区
              </button>
            )}
          </div>

          <Button
            variant="secondary"
            size="sm"
            disabled={orgMut.isPending}
            onClick={() => orgMut.mutate()}
          >
            <RefreshCw className={cn('h-3.5 w-3.5', orgMut.isPending && 'animate-spin')} />
            {orgMut.isPending ? '扫描中…' : '立即整理'}
          </Button>
        </div>
      </div>

      {/* Filter & Search Bar */}
      <div className="flex flex-wrap items-center gap-2.5">
        {section === 'media' && (
          <div className="flex flex-wrap gap-1.5">
            {MEDIA_KINDS.map(([k, lbl]) => {
              const n = mediaCounts[k] || 0
              if (k !== 'all' && n === 0) return null
              return (
                <button
                  key={k}
                  type="button"
                  onClick={() => setKind(k)}
                  className={cn(
                    'tnum rounded-xl px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                    kind === k ? 'bg-blue-600 text-white shadow' : 'bg-white/[0.05] text-slate-300 hover:bg-white/[0.1]',
                  )}
                >
                  {lbl} <span className="opacity-70">{n}</span>
                </button>
              )
            })}
          </div>
        )}

        {section === 'adult' && (
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              onClick={() => setAdultView('wall')}
              className={cn(
                'inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                adultView === 'wall'
                  ? 'bg-rose-600 text-white shadow'
                  : 'bg-white/[0.05] text-slate-300 hover:bg-white/[0.1]',
              )}
            >
              <LayoutGrid className="h-3.5 w-3.5" />
              番号影片墙
            </button>
            <button
              type="button"
              onClick={() => setAdultView('fs')}
              className={cn(
                'inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                adultView === 'fs'
                  ? 'bg-rose-600 text-white shadow'
                  : 'bg-white/[0.05] text-slate-300 hover:bg-white/[0.1]',
              )}
            >
              <FolderOpen className="h-3.5 w-3.5" />
              目录浏览
            </button>
          </div>
        )}

        <div className="ml-auto flex flex-wrap items-center gap-2 w-full sm:w-auto">
          <div className="relative w-full sm:w-56">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={q}
              onChange={(e) => {
                setQ(e.target.value)
                if (searchParams.get('q')) {
                  const next = new URLSearchParams(searchParams)
                  next.delete('q')
                  setSearchParams(next, { replace: true })
                }
              }}
              placeholder={
                section === 'adult'
                  ? adultView === 'wall'
                    ? '搜番号 / 片名 / 演员 / 标签…'
                    : '按目录名、番号或文件名筛选…'
                  : '搜索片名或目录…'
              }
              className="h-9 pl-8 pr-8 text-xs"
            />
            {q && (
              <button
                type="button"
                onClick={() => setQ('')}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200 cursor-pointer"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
          {section === 'media' && (
            <>
              <select
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value as typeof sortBy)}
                className="h-9 rounded-xl border border-white/[0.1] bg-[#111520] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
              >
                <option value="recent">最近入库</option>
                <option value="title">片名排序</option>
                <option value="year">年份最新</option>
                <option value="eps">集数最多</option>
              </select>
              <Button
                size="sm"
                variant={batchMode ? 'default' : 'secondary'}
                onClick={() => (batchMode ? exitBatch() : setBatchMode(true))}
              >
                <CheckSquare className="h-3.5 w-3.5" />
                {batchMode ? '完成' : '批量管理'}
              </Button>
            </>
          )}
        </div>
      </div>

      {/* Main Content */}
      {libQ.isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
          {Array.from({ length: 12 }).map((_, i) => (
            <div key={i}>
              <Skeleton className="aspect-[2/3] w-full rounded-xl" />
              <Skeleton className="mt-2 h-3.5 w-3/4" />
            </div>
          ))}
        </div>
      ) : section === 'adult' ? (
        adultView === 'wall' ? (
          <AdultMovieWall
            searchQuery={q}
            jellyfinUrl={portalUrls.jellyfin}
            activeActress={adultActress}
            onSelectActress={(act) => pushNav({ sec: 'adult', view: null, actress: act || null })}
            onOpenFolder={(targetRel) => {
              pushNav({ sec: 'adult', view: 'fs', actress: null, rel: targetRel || null })
            }}
          />
        ) : (
          <AdultFolderBrowser
            searchQuery={q}
            jellyfinUrl={portalUrls.jellyfin}
            rel={adultRel}
            onChangeRel={(nextRel) => pushNav({ sec: 'adult', view: 'fs', rel: nextRel || null })}
          />
        )
      ) : filteredMedia.length === 0 ? (
        <div className="rounded-3xl border border-dashed border-white/[0.1] py-16 text-center text-sm text-slate-400">
          当前分类下没有片库条目
        </div>
      ) : (
        <>
        <div
          className={cn(
            'grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6',
            batchMode && 'pb-24',
          )}
        >
          {displayedMedia.map((g) => {
            const img = g.poster ? apiUrl(g.poster) : ''
            const checked = batchMode && selectedKeys.has(g.key)
            const mtags = mediaTagsMap.get(g.key)
            return (
              <button
                key={g.key}
                type="button"
                onClick={() => (batchMode ? toggleSelectKey(g.key) : setSelectedKey(g.key))}
                className="group flex flex-col text-left focus:outline-none cursor-pointer"
              >
                <div
                  className={cn(
                    'relative aspect-[2/3] w-full overflow-hidden rounded-xl border bg-[#131826] shadow-lg shadow-black/40 transition-all duration-300',
                    checked
                      ? 'border-blue-400 ring-2 ring-blue-500/80'
                      : 'border-white/[0.08] group-hover:-translate-y-1 group-hover:border-blue-400/40',
                  )}
                >
                  {img ? (
                    <img
                      src={img}
                      alt={g.title}
                      loading="lazy"
                      decoding="async"
                      className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
                    />
                  ) : (
                    <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-[#161C2C] to-[#0E121B] p-3 text-center text-slate-500">
                      <Film className="h-7 w-7 opacity-40" />
                      <span className="line-clamp-3 text-[11px]">{g.title}</span>
                    </div>
                  )}
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/85 via-black/30 to-transparent" />

                  {batchMode && (
                    <span
                      className={cn(
                        'absolute left-2 top-2 z-10 flex h-6 w-6 items-center justify-center rounded-lg border transition-all',
                        checked
                          ? 'border-blue-400 bg-blue-600 text-white shadow'
                          : 'border-white/40 bg-black/55 text-transparent backdrop-blur-sm',
                      )}
                    >
                      <Check className="h-3.5 w-3.5" />
                    </span>
                  )}

                  {mtags && (mtags.res || mtags.hdr || mtags.source === 'REMUX') && (
                    <div
                      className={cn(
                        'pointer-events-none absolute top-2 flex flex-wrap gap-1 max-w-[78%]',
                        batchMode ? 'left-9' : 'left-2',
                      )}
                    >
                      {mtags.res === '4K' && (
                        <span className="rounded bg-indigo-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          4K
                        </span>
                      )}
                      {mtags.res === '1080p' && (
                        <span className="rounded bg-slate-800/85 px-1.5 py-0.5 text-[10px] font-semibold text-slate-100 border border-white/15 shadow backdrop-blur-sm">
                          1080p
                        </span>
                      )}
                      {mtags.hdr && (
                        <span className="rounded bg-amber-500/90 px-1.5 py-0.5 text-[10px] font-semibold text-slate-950 shadow backdrop-blur-sm">
                          {mtags.hdr}
                        </span>
                      )}
                      {mtags.source === 'REMUX' && (
                        <span className="rounded bg-emerald-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                          REMUX
                        </span>
                      )}
                    </div>
                  )}

                  {g.failed ? (
                    <span className="absolute right-2 top-2 rounded-md bg-red-500/90 px-1.5 py-0.5 text-[10px] font-semibold text-white">
                      异常 {g.failed}
                    </span>
                  ) : null}

                  <div className="absolute inset-x-2 bottom-2 flex items-center justify-between gap-1 text-[10px]">
                    <span className="rounded bg-black/60 px-1.5 py-0.5 font-medium text-slate-200 backdrop-blur-sm border border-white/10">
                      {g.kind === 'tv' ? '剧集' : g.kind === 'movies' ? '电影' : g.kind}
                    </span>
                    {(g.n_eps || 0) > 0 ? (
                      <span className="tnum rounded bg-blue-500/80 px-1.5 py-0.5 font-semibold text-white">
                        {(g.n_seasons || 0) > 1 ? `${g.n_seasons}季 · ${g.n_eps}集` : `${g.n_eps} 集`}
                      </span>
                    ) : (g.files || 0) > 1 ? (
                      <span className="tnum rounded bg-black/60 px-1.5 py-0.5 text-slate-200">
                        {g.files} 文件
                      </span>
                    ) : null}
                  </div>
                </div>
                <div className="mt-2 px-0.5">
                  <p className="truncate text-[13px] font-medium text-slate-100 group-hover:text-blue-300">
                    {g.title}
                  </p>
                  <p className="tnum mt-0.5 text-[11px] text-slate-500">
                    {g.year || (g.disks || []).join(', ').toUpperCase() || '—'}
                  </p>
                </div>
              </button>
            )
          })}
        </div>
        {displayedMedia.length < filteredMedia.length && (
          <div className="flex justify-center pt-2">
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setRenderLimit((n) => n + 60)}
            >
              加载更多（已显示 {displayedMedia.length} / {filteredMedia.length}）
            </Button>
          </div>
        )}
        </>
      )}

      <LibraryDetailModal
        group={selected}
        jellyfinUrl={portalUrls.jellyfin}
        onClose={() => setSelectedKey(null)}
      />

      {section === 'media' && batchMode && (
        <BatchActionBar
          selectedCount={selectedGroups.length}
          totalCount={filteredMedia.length}
          onSelectAll={() => setSelectedKeys(new Set(filteredMedia.map((g) => g.key)))}
          onClear={() => setSelectedKeys(new Set())}
          onExit={exitBatch}
          busy={batchBusy}
        >
          <Button
            size="xs"
            variant="secondary"
            disabled={batchBusy || selectedGroups.length === 0}
            onClick={() => setBatchConfirm('reidentify')}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            批量重新识别
          </Button>
          <Button
            size="xs"
            variant="danger"
            disabled={batchBusy || selectedGroups.length === 0}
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
            ? `批量删除 ${selectedGroups.length} 部影视？`
            : `批量重新识别 ${selectedGroups.length} 部影视？`
        }
        description={
          batchConfirm === 'delete'
            ? `将删除对应的 ${batchSummary.srcs.length} 条入库记录与硬链接文件（并同步清理已失联的种子任务）。`
            : `将对对应的 ${batchSummary.srcs.length} 条入库源重跑识别链、修正目录与 NFO 并通知 Jellyfin 刷新。`
        }
        confirmLabel={batchConfirm === 'delete' ? '确认删除' : '开始重新识别'}
        pending={batchBusy}
        onConfirm={() => {
          if (batchConfirm) void runBatchAction(batchConfirm)
        }}
      >
        <div className="space-y-2 text-xs text-slate-300">
          <ul className="max-h-36 space-y-1 overflow-y-auto rounded-xl border border-white/[0.08] bg-white/[0.02] p-2.5">
            {selectedGroups.slice(0, 6).map((g) => (
              <li key={g.key} className="truncate text-slate-200">
                · {g.title}
                {g.year ? <span className="ml-1 text-slate-500">({g.year})</span> : null}
              </li>
            ))}
            {selectedGroups.length > 6 && (
              <li className="text-slate-500">…及其他 {selectedGroups.length - 6} 部</li>
            )}
          </ul>
          {batchSummary.skippedGroups > 0 && (
            <p className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
              提示：有 {batchSummary.skippedGroups} 部属于直读盘/手动整理条目，没有入库源记录，将自动跳过。
            </p>
          )}
        </div>
      </ConfirmDialog>
    </div>
  )
}
