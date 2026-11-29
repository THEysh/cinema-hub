import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { Film, Lock, RefreshCw, Search, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, apiUrl, resolvePortalUrls } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { LibraryDetailModal } from '@/components/library/LibraryDetailModal'
import { AdultFolderBrowser } from '@/components/library/AdultFolderBrowser'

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

  // Completely isolated spaces: TMDB Media Library vs Directory-based Adult Zone
  const [section, setSection] = useState<'media' | 'adult'>('media')
  const [kind, setKind] = useState<string>('all')
  const [q, setQ] = useState(searchParams.get('q') || '')
  const [sortBy, setSortBy] = useState<'recent' | 'title' | 'year' | 'eps'>('recent')
  const [selectedKey, setSelectedKey] = useState<string | null>(null)

  const libQ = useQuery({
    queryKey: ['library'],
    queryFn: api.library,
    staleTime: 30_000,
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

  const portalUrls = resolvePortalUrls(portalQ.data)

  return (
    <div className="space-y-6">
      {/* Header + Clean Space Separation */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight text-white">
              {section === 'adult' ? '成人目录浏览' : '媒体片库'}
            </h1>
            <Badge variant="default" className="tnum">
              {section === 'adult' ? '真实磁盘目录浏览' : `${mediaGroups.length} 部影视`}
            </Badge>
            {(libQ.data?.pending || 0) > 0 && (
              <Badge variant="warn" className="tnum">
                {libQ.data?.pending} 待整理
              </Badge>
            )}
          </div>
          <p className="text-xs text-slate-500">
            {section === 'adult'
              ? '直连磁盘按真实文件夹结构浏览 · 自动匹配同名封面或截取视频帧 · 支持图片与 GIF 动图渲染'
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
              成人目录
            </button>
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

        <div className="ml-auto flex items-center gap-2 w-full sm:w-auto">
          <div className="relative flex-1 sm:w-56">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={q}
              onChange={(e) => {
                setQ(e.target.value)
                if (searchParams.get('q')) setSearchParams({})
              }}
              placeholder={section === 'adult' ? '按目录名或文件名筛选…' : '搜索片名或目录…'}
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
          )}
        </div>
      </div>

      {/* Main Content */}
      {libQ.isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-5 lg:grid-cols-6">
          {Array.from({ length: 12 }).map((_, i) => (
            <div key={i}>
              <Skeleton className="aspect-[2/3] w-full rounded-xl" />
              <Skeleton className="mt-2 h-3.5 w-3/4" />
            </div>
          ))}
        </div>
      ) : section === 'adult' ? (
        <AdultFolderBrowser
          searchQuery={q}
          jellyfinUrl={portalUrls.jellyfin}
        />
      ) : filteredMedia.length === 0 ? (
        <div className="rounded-3xl border border-dashed border-white/[0.1] py-16 text-center text-sm text-slate-400">
          当前分类下没有片库条目
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-5 lg:grid-cols-6">
          {filteredMedia.map((g) => {
            const img = g.poster ? apiUrl(g.poster) : ''
            return (
              <button
                key={g.key}
                type="button"
                onClick={() => setSelectedKey(g.key)}
                className="group flex flex-col text-left focus:outline-none cursor-pointer"
              >
                <div className="relative aspect-[2/3] w-full overflow-hidden rounded-xl border border-white/[0.08] bg-[#131826] shadow-lg shadow-black/40 transition-all duration-300 group-hover:-translate-y-1 group-hover:border-blue-400/40">
                  {img ? (
                    <img
                      src={img}
                      alt={g.title}
                      loading="lazy"
                      className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
                    />
                  ) : (
                    <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-[#161C2C] to-[#0E121B] p-3 text-center text-slate-500">
                      <Film className="h-7 w-7 opacity-40" />
                      <span className="line-clamp-3 text-[11px]">{g.title}</span>
                    </div>
                  )}
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/85 via-black/30 to-transparent" />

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
      )}

      <LibraryDetailModal
        group={selected}
        jellyfinUrl={portalUrls.jellyfin}
        onClose={() => setSelectedKey(null)}
      />
    </div>
  )
}
