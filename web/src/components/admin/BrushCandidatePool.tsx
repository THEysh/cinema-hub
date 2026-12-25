import { memo } from 'react'
import {
  CheckCircle2,
  Download,
  Film,
  ListChecks,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Star,
  X,
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'
import { parseTorrentTags } from '@/lib/torrentTags'
import { posterUrl, type BrushCandidate, type MetaItem, type SearchRow } from '@/lib/api'
import { useTier } from '@/components/shared/TierProvider'

export type BrushCandidateRow = BrushCandidate & { _inBrush?: boolean }

export interface BrushCandidatePoolProps {
  visibleRows: BrushCandidateRow[]
  displayedCandidates: BrushCandidateRow[]
  rawCount: number
  strictCount: number
  hiddenInBrushCount: number
  showInBrush: boolean
  onToggleShowInBrush: () => void
  metaLoading: boolean
  metaMap: Record<string, MetaItem>
  poolScope: 'all' | 'strict'
  onPoolScopeChange: (v: 'all' | 'strict') => void
  modeFilter: 'all' | 'normal' | 'adult'
  onModeFilterChange: (v: 'all' | 'normal' | 'adult') => void
  onlyFit: boolean
  onToggleOnlyFit: () => void
  candOnlySub: boolean
  onToggleCandOnlySub: () => void
  candOnly4k: boolean
  onToggleCandOnly4k: () => void
  candSubCat: string
  onCandSubCatChange: (v: string) => void
  candSort: 'score' | 'newest' | 'seeders' | 'size'
  onCandSortChange: (v: 'score' | 'newest' | 'seeders' | 'size') => void
  candSearch: string
  onCandSearchChange: (v: string) => void
  candLimit: number
  onExpandMore: () => void
  setCandSentinelEl: (el: HTMLDivElement | null) => void
  isLoading: boolean
  isFetching: boolean
  isError: boolean
  errorMessage?: string
  pages?: Record<string, number>
  addingTid: string | null
  activeHashByTid: Map<string, string>
  loadMorePending: boolean
  loadMoreMode?: 'normal' | 'adult'
  onRefresh: () => void
  onLoadMore: (mode: 'normal' | 'adult') => void
  onOpenTmdbDetail: (meta: MetaItem) => void
  onDownloadToLib: (row: SearchRow) => void
  onParseFiles: (target: {
    url: string
    title: string
    cat_key?: string
    meta?: MetaItem
    isExistingQb: boolean
  }) => void
  onAddBrush: (tid: string, mode?: string) => void
}

export const BrushCandidatePool = memo(function BrushCandidatePool({
  visibleRows,
  displayedCandidates,
  rawCount,
  strictCount,
  hiddenInBrushCount,
  showInBrush,
  onToggleShowInBrush,
  metaLoading,
  metaMap,
  poolScope,
  onPoolScopeChange,
  modeFilter,
  onModeFilterChange,
  onlyFit,
  onToggleOnlyFit,
  candOnlySub,
  onToggleCandOnlySub,
  candOnly4k,
  onToggleCandOnly4k,
  candSubCat,
  onCandSubCatChange,
  candSort,
  onCandSortChange,
  candSearch,
  onCandSearchChange,
  candLimit,
  onExpandMore,
  setCandSentinelEl,
  isLoading,
  isFetching,
  isError,
  errorMessage,
  pages,
  addingTid,
  activeHashByTid,
  loadMorePending,
  loadMoreMode,
  onRefresh,
  onLoadMore,
  onOpenTmdbDetail,
  onDownloadToLib,
  onParseFiles,
  onAddBrush,
}: BrushCandidatePoolProps) {
  const { adultAllowed } = useTier()
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-white">免费候选池 ({visibleRows.length})</h3>
            {metaLoading && (
              <span className="inline-flex items-center gap-1 text-[11px] text-indigo-300">
                <Loader2 className="h-3 w-3 animate-spin" />
                TMDB 识别中…
              </span>
            )}
            {hiddenInBrushCount > 0 && (
              <button
                type="button"
                onClick={onToggleShowInBrush}
                className="text-[11px] text-slate-400 hover:text-slate-200 underline decoration-dotted cursor-pointer"
              >
                {showInBrush ? `隐藏 ${hiddenInBrushCount} 个刷流中` : `已隐藏 ${hiddenInBrushCount} 个刷流中`}
              </button>
            )}
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            {adultAllowed
              ? '综合区自动识别 TMDB 海报与评分，成人区仅识别番号（JavBus），无番号资源原样展示'
              : '自动识别 TMDB 海报与评分，优先展示高性价比免费候选种'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16]/80 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => onPoolScopeChange('all')}
              className={cn(
                'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                poolScope === 'all' ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-slate-200',
              )}
            >
              全部免费 ({rawCount})
            </button>
            <button
              type="button"
              onClick={() => onPoolScopeChange('strict')}
              className={cn(
                'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                poolScope === 'strict' ? 'bg-amber-500/80 text-white' : 'text-slate-400 hover:text-slate-200',
              )}
            >
              刷流优选 ({strictCount})
            </button>
          </div>

          {adultAllowed &&
            (
              [
                { id: 'all', label: '全部分区' },
                { id: 'normal', label: '综合' },
                { id: 'adult', label: '成人' },
              ] as const
            ).map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => onModeFilterChange(f.id)}
                className={cn(
                  'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                  modeFilter === f.id
                    ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                    : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                )}
              >
                {f.label}
              </button>
            ))}

          <button
            type="button"
            onClick={onToggleOnlyFit}
            className={cn(
              'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              onlyFit
                ? 'border-emerald-400/40 bg-emerald-500/20 text-emerald-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            仅看放得下
          </button>

          <button
            type="button"
            onClick={onToggleCandOnlySub}
            className={cn(
              'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              candOnlySub
                ? 'border-emerald-400/40 bg-emerald-500/20 text-emerald-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            仅中字
          </button>

          <button
            type="button"
            onClick={onToggleCandOnly4k}
            className={cn(
              'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              candOnly4k
                ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            仅 4K
          </button>

          {adultAllowed && modeFilter === 'adult' &&
            (['all', '有码', '无码', 'H-动漫', '写真'] as const).map((sc) => (
              <button
                key={`ac-${sc}`}
                type="button"
                onClick={() => onCandSubCatChange(sc)}
                className={cn(
                  'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
                  candSubCat === sc
                    ? 'border-pink-400/45 bg-pink-500/20 text-pink-200'
                    : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                )}
              >
                {sc === 'all' ? '全成人' : sc}
              </button>
            ))}

          {modeFilter === 'normal' &&
            (['all', '电影', '剧集', '动漫'] as const).map((sc) => (
              <button
                key={`nc-${sc}`}
                type="button"
                onClick={() => onCandSubCatChange(sc)}
                className={cn(
                  'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
                  candSubCat === sc
                    ? 'border-indigo-400/45 bg-indigo-500/20 text-indigo-200'
                    : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                )}
              >
                {sc === 'all' ? '全综合' : sc}
              </button>
            ))}

          <select
            value={candSort}
            onChange={(e) => onCandSortChange(e.target.value as 'score' | 'newest' | 'seeders' | 'size')}
            className="h-7 rounded-lg border border-white/[0.08] bg-[#111520] px-2 text-xs text-slate-200 outline-none focus:border-blue-500/60"
          >
            <option value="score">刷流优选</option>
            <option value="newest">最新发布</option>
            <option value="seeders">做种最多</option>
            <option value="size">体积最大</option>
          </select>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
            <Input
              value={candSearch}
              onChange={(e) => onCandSearchChange(e.target.value)}
              placeholder="筛选免费片名…"
              className="h-7 w-32 sm:w-40 pl-7 pr-6 text-xs rounded-lg"
            />
            {candSearch && (
              <button
                type="button"
                onClick={() => onCandSearchChange('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-white cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          <Button size="xs" variant="secondary" disabled={isFetching} onClick={onRefresh}>
            <RefreshCw className={cn('h-3.5 w-3.5', isFetching && 'animate-spin')} />
            刷新候选
          </Button>
        </div>
      </div>

      {isLoading ? (
        <div className="space-y-2">
          <Skeleton className="h-16" />
          <Skeleton className="h-16" />
        </div>
      ) : isError ? (
        <div className="rounded-2xl border border-amber-500/30 bg-amber-500/[0.07] py-6 px-4 text-center text-xs text-amber-200">
          {errorMessage || '候选池加载失败，请稍后刷新'}
        </div>
      ) : visibleRows.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
          {rawCount > 0 ? '没有符合当前筛选条件的免费候选种' : '暂无符合策略条件的免费候选种'}
        </div>
      ) : (
        <div className="space-y-2">
          {displayedCandidates.map((c) => {
            const isAdding = addingTid === c.tid
            const already = c._inBrush
            const noRoom = !already && c.fit === false
            const meta = metaMap[c.name]
            const parsed = parseTorrentTags(c.name)
            const resLabel =
              c.res === '2160p'
                ? '4K'
                : c.res === '1080p'
                  ? '1080P'
                  : c.res === '720p'
                    ? '720P'
                    : parsed.res
                      ? parsed.res.toUpperCase()
                      : undefined
            const videoSpecs = [parsed.hdr, parsed.source, parsed.codec, parsed.audio]
              .filter((v): v is NonNullable<typeof v> => Boolean(v))
              .slice(0, 3)
            return (
              <div
                key={c.tid}
                className={cn(
                  'flex flex-col gap-3 rounded-2xl border p-4 sm:flex-row sm:items-center sm:justify-between transition-colors',
                  already
                    ? 'border-emerald-500/20 bg-emerald-500/[0.04] opacity-75'
                    : noRoom
                      ? 'border-white/[0.05] bg-[#111520]/60'
                      : 'border-white/[0.07] bg-[#111520]/85 hover:border-white/[0.14]',
                )}
              >
                <div className="flex min-w-0 flex-1 items-start gap-3">
                  {meta?.poster && (
                    <button
                      type="button"
                      onClick={() => onOpenTmdbDetail(meta)}
                      className="h-20 w-14 shrink-0 overflow-hidden rounded-lg border border-white/15 bg-[#0B0E16] shadow cursor-pointer"
                      title="查看 TMDB 详情"
                    >
                      <img
                        src={posterUrl(meta.poster, 'w185')}
                        alt={meta.title}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                    </button>
                  )}

                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {c.strict !== false ? (
                        <Badge variant={c.score >= 2 ? 'ok' : 'primary'} className="tnum">
                          刷流优选 {c.score.toFixed(1)}
                        </Badge>
                      ) : (
                        <Badge variant="muted" className="tnum">
                          评分 {c.score.toFixed(1)}
                        </Badge>
                      )}
                      {c.discount && <Badge variant="warn">{c.discount}</Badge>}
                      {c.mode === 'adult' ? (
                        <span className="rounded-md border border-pink-500/35 bg-pink-500/15 px-1.5 py-0.5 text-[11px] font-medium text-pink-200">
                          {c.adult_tag ? `成人 · ${c.adult_tag}` : '成人'}
                        </span>
                      ) : (
                        <Badge variant="muted">{c.cat_label || '综合'}</Badge>
                      )}
                      {resLabel && (
                        <span
                          className={cn(
                            'rounded-md border px-1.5 py-0.5 text-[11px] font-semibold',
                            resLabel === '4K'
                              ? 'border-blue-400/45 bg-blue-500/20 text-blue-200'
                              : 'border-white/10 bg-white/[0.06] text-slate-200',
                          )}
                        >
                          {resLabel}
                        </span>
                      )}
                      {videoSpecs.map((spec) => (
                        <span
                          key={spec}
                          className="rounded-md border border-violet-400/30 bg-violet-500/12 px-1.5 py-0.5 text-[10px] font-medium text-violet-200"
                        >
                          {spec}
                        </span>
                      ))}
                      {(c.sub_label || c.sub_zh) && <Badge variant="ok">{c.sub_label || '中字'}</Badge>}
                      {(c.labels || []).slice(0, 3).map((lb) => (
                        <span
                          key={lb}
                          className="rounded-md border border-amber-400/30 bg-amber-500/12 px-1.5 py-0.5 text-[10px] font-medium text-amber-200"
                        >
                          {lb}
                        </span>
                      ))}
                      {meta?.jav_code && <Badge variant="primary">JAV · {meta.jav_code}</Badge>}
                      <Badge variant="muted" className="tnum">
                        {c.size_gb.toFixed(1)} GB
                      </Badge>
                      <span className="tnum text-xs text-emerald-400">做种 {c.seeders}</span>
                      <span className="tnum text-xs text-blue-300">下载 {c.leechers}</span>
                      {c.age_h != null && <span className="tnum text-xs text-slate-400">发布 {c.age_h.toFixed(1)}h</span>}
                      {c.free_left_h != null && (
                        <span className="tnum text-xs text-amber-300">免费剩 {c.free_left_h.toFixed(1)}h</span>
                      )}
                      {c.why && c.why !== '常规' && c.why !== '免费影视' && <Badge variant="primary">{c.why}</Badge>}
                    </div>

                    {meta?.title && (
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                        <button
                          type="button"
                          onClick={() => onOpenTmdbDetail(meta)}
                          className="inline-flex items-center gap-1 rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-indigo-200 hover:bg-indigo-500/20 cursor-pointer"
                        >
                          <Film className="h-3 w-3 text-indigo-400" />
                          <span className="font-medium">
                            {meta.title}
                            {meta.year ? ` (${meta.year})` : ''}
                          </span>
                        </button>
                        {meta.vote ? (
                          <span className="tnum inline-flex items-center gap-0.5 font-semibold text-amber-300">
                            <Star className="h-3 w-3 fill-amber-400" />
                            {Number(meta.vote).toFixed(1)}
                          </span>
                        ) : null}
                        {meta.in_lib && <Badge variant="ok">已在片库</Badge>}
                      </div>
                    )}

                    <p className="text-sm font-medium text-slate-100 break-all">{c.name}</p>
                    {(meta?.overview || c.small_descr) && (
                      <p className="line-clamp-1 text-xs text-slate-400">{meta?.overview || c.small_descr}</p>
                    )}
                    {noRoom && c.quota_left_gb != null && (
                      <p className="tnum text-[11px] text-amber-300/90">
                        配额不足：当前仅剩约 {c.quota_left_gb.toFixed(1)} GB（可在顶部「策略」调大配额占比，或先放弃旧种）
                      </p>
                    )}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <Button
                    size="sm"
                    variant="outline"
                    className="border-emerald-500/35 text-emerald-200 hover:bg-emerald-500/15"
                    title="下载并整理入片库（选盘与分类，不走刷流隔离目录）"
                    onClick={() => {
                      const row: SearchRow = {
                        title: c.name,
                        url: `mteam:${c.tid}`,
                        source: c.mode === 'adult' ? '馒头·成人' : '馒头',
                        size: `${c.size_gb.toFixed(1)} GB`,
                        size_bytes: c.size,
                        seeders: c.seeders,
                        leechers: c.leechers,
                        free: true,
                        discount: c.discount,
                        cat_key:
                          c.cat_key ||
                          (c.mode === 'adult'
                            ? 'adult'
                            : meta?.kind === 'tv'
                              ? 'tv'
                              : meta?.kind === 'movie'
                                ? 'movies'
                                : 'other'),
                        cat_path: c.cat_path,
                        adult: c.mode === 'adult',
                        adult_tag: c.adult_tag,
                        small_descr: c.small_descr,
                        sub_zh: Boolean(c.sub_zh),
                        sub_label: c.sub_label,
                        labels: c.labels,
                      }
                      onDownloadToLib(row)
                    }}
                  >
                    <Download className="h-3.5 w-3.5" />
                    下载入库
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    title="解析种子内文件列表，可预览图片或选集直接下载入库"
                    onClick={() => {
                      const existingHash = activeHashByTid.get(String(c.tid))
                      onParseFiles({
                        url: existingHash ? `qbtorrent:${existingHash}` : `mteam:${c.tid}`,
                        title: c.name,
                        cat_key:
                          c.mode === 'adult'
                            ? 'adult'
                            : meta?.kind === 'tv'
                              ? 'tv'
                              : meta?.kind === 'movie'
                                ? 'movies'
                                : undefined,
                        meta,
                        isExistingQb: Boolean(existingHash),
                      })
                    }}
                  >
                    <ListChecks className="h-3.5 w-3.5" />
                    解析文件
                  </Button>
                  {already ? (
                    <Button size="sm" variant="ghost" disabled className="shrink-0 text-emerald-400">
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      已在刷流
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant={noRoom ? 'secondary' : 'default'}
                      disabled={Boolean(addingTid) || noRoom}
                      title={noRoom ? '当前磁盘刷流配额放不下，请先调大配额或放弃旧种' : '立即加入刷流队列'}
                      className="shrink-0"
                      onClick={() => onAddBrush(c.tid, c.mode)}
                    >
                      {isAdding ? (
                        <>
                          <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                          加入中…
                        </>
                      ) : noRoom ? (
                        '配额不足'
                      ) : (
                        <>
                          <Plus className="h-3.5 w-3.5" />
                          加入刷流
                        </>
                      )}
                    </Button>
                  )}
                </div>
              </div>
            )
          })}

          <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
            {candLimit < visibleRows.length && (
              <div ref={setCandSentinelEl}>
                <Button size="sm" variant="secondary" onClick={onExpandMore}>
                  展开更多免费候选（已显示 {displayedCandidates.length} / {visibleRows.length}）
                </Button>
              </div>
            )}
            {(modeFilter === 'all' || modeFilter === 'normal') && (
              <Button
                size="sm"
                variant="outline"
                disabled={loadMorePending}
                onClick={() => onLoadMore('normal')}
                title="向馒头多拉 1 页更早的综合区免费种（单次 1 请求）"
              >
                <RefreshCw
                  className={cn('h-3.5 w-3.5', loadMorePending && loadMoreMode === 'normal' && 'animate-spin')}
                />
                加载综合区更早一页（已加载 {pages?.normal || 1} 页）
              </Button>
            )}
            {adultAllowed && (modeFilter === 'all' || modeFilter === 'adult') && (
              <Button
                size="sm"
                variant="outline"
                disabled={loadMorePending}
                onClick={() => onLoadMore('adult')}
                title="向馒头多拉 1 页更早的成人区免费种（单次 1 请求）"
              >
                <RefreshCw
                  className={cn('h-3.5 w-3.5', loadMorePending && loadMoreMode === 'adult' && 'animate-spin')}
                />
                加载成人区更早一页（已加载 {pages?.adult || 1} 页）
              </Button>
            )}
          </div>
        </div>
      )}
    </section>
  )
})
