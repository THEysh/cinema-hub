import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  CloudDownload,
  CornerDownRight,
  Database,
  Download,
  ExternalLink,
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
  type CatalogCategory,
  type CatalogItem,
  type SearchRow,
} from '@/lib/api'
import { cn } from '@/lib/utils'
import { useTier } from '@/components/shared/TierProvider'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { SaveDownloadDialog } from '@/components/search/SaveDownloadDialog'
import { TorrentFilesModal } from '@/components/search/TorrentFilesModal'

const PAGE_LIMIT = 60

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

export function MteamCatalogView() {
  const qc = useQueryClient()
  const { adultAllowed } = useTier()

  // 一级选中大类（默认 100 = 电影）与二级选中子分类（空字符串表示当前大类的「全部」）
  const [parentCatId, setParentCatId] = useState<string>('100')
  const [subCatId, setSubCatId] = useState<string>('')
  const activeCatId = subCatId || parentCatId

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

  // L1 纯净模式切回时，若当前停留在成人分类则自动切回电影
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

  // 首次进入某个尚未缓存的分类/子分类/收藏时自动拉取第 1 页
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

  const items = itemsQ.data?.items || []
  const totalMatched = itemsQ.data?.total || 0
  const progress = itemsQ.data?.progress
  const curPageIdx = Math.floor(offset / PAGE_LIMIT) + 1
  const totalLocalPages = Math.max(1, Math.ceil(totalMatched / PAGE_LIMIT))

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
                  按需翻页 · 每页 200 条
                </Badge>
              </div>
              <p className="text-xs text-slate-400 mt-0.5">
                动态同步官网大类、子分类与我的收藏；已拉数据持久保存在本地，免费促销按到期时间实时校验。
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

        {/* Local Filter Bar */}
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

          <div className="relative flex-1 min-w-[180px] max-w-xs ml-auto">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="本地关键词过滤（标题/副标题/番号）…"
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
      ) : (
        <div className="space-y-2">
          {items.map((it) => {
            const downloaded = it.in_qb || !!queuedUrls[it.url]
            const refreshing = refreshingTid === it.tid
            const starring = starringTid === it.tid
            return (
              <div
                key={it.tid}
                className="group rounded-xl border border-white/[0.07] bg-[#111520]/85 hover:border-white/[0.15] hover:bg-[#141A28] px-4 py-3 transition-colors"
              >
                <div className="flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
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

                    {/* Title */}
                    <div className="flex items-start gap-1.5">
                      <a
                        href={it.page}
                        target="_blank"
                        rel="noreferrer"
                        className="text-sm font-medium text-slate-100 hover:text-blue-300 transition-colors break-all leading-snug"
                      >
                        {it.title}
                      </a>
                      <ExternalLink className="h-3 w-3 shrink-0 mt-1 text-slate-600 opacity-0 group-hover:opacity-100 transition-opacity" />
                    </div>

                    {/* Small description */}
                    {it.small_descr && (
                      <p className="text-xs text-slate-400 line-clamp-2 break-all">{it.small_descr}</p>
                    )}
                  </div>

                  {/* Actions */}
                  <div className="flex items-center gap-1.5 shrink-0">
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
          })}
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

      {/* Reuse standard download & torrent-files modals */}
      <SaveDownloadDialog
        rows={dlRows}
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
    </div>
  )
}
