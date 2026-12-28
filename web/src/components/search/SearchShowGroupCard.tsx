import { type ReactNode } from 'react'
import { Check, ChevronDown, ChevronRight, Download, Search, Sparkles, Star, X } from 'lucide-react'
import { posterUrl, type MetaItem, type SearchRow } from '@/lib/api'
import {
  computeSelectionCoverage,
  extractGroupFacets,
  facetLabelOf,
  filterGroupRows,
  rowMatchesAllFacets,
} from '@/lib/episodeIntent'
import type { GroupOwnedInfo } from '@/lib/ownedStatus'
import { cn, fmtBytes } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import type { SearchIntentInfo } from './SearchResultCard'

export interface ShowGroup {
  t: 'grp'
  key: string
  show: string
  season: number | null
  rows: SearchRow[]
  maxSeed: number
  coveredEps: Set<number>
}

export interface SearchShowGroupCardProps {
  group: ShowGroup
  isOpen: boolean
  repMeta?: MetaItem
  grpOwned: GroupOwnedInfo
  filterVal: string
  activeFacets: string[]
  fbMap: Record<string, string>
  checkedUrls: Record<string, boolean>
  autoHint?: { count: number; coveredEps: number; dupSkipped: number }
  isGridOpen: boolean
  hasIntent: boolean
  searchIntent: SearchIntentInfo
  onToggleGroup: (g: ShowGroup) => void
  onOpenTmdbDetail: (meta: MetaItem) => void
  onToggleAllGroupRows: (rows: SearchRow[], on: boolean) => void
  onUpdateGroupFilter: (g: ShowGroup, val: string) => void
  onApplyGroupIntentPick: (g: ShowGroup, filterVal: string, facetsOverride?: string[]) => void
  onDownloadSelected: (rows: SearchRow[]) => void
  onToggleGroupFacet: (g: ShowGroup, facetId: string) => void
  onClearGroupFacets: (g: ShowGroup, filterVal: string) => void
  onFallbackFill: (g: ShowGroup) => void
  onClearFallback: (g: ShowGroup) => void
  onToggleGridOpen: (key: string) => void
  renderRow: (
    r: SearchRow,
    ri: number,
    opts: { checkbox: boolean; hidePoster: boolean; groupMeta?: MetaItem; fallbackLabel?: string },
  ) => ReactNode
}

export function SearchShowGroupCard({
  group: g,
  isOpen,
  repMeta,
  grpOwned,
  filterVal,
  activeFacets,
  fbMap,
  checkedUrls,
  autoHint,
  isGridOpen,
  hasIntent,
  searchIntent,
  onToggleGroup,
  onOpenTmdbDetail,
  onToggleAllGroupRows,
  onUpdateGroupFilter,
  onApplyGroupIntentPick,
  onDownloadSelected,
  onToggleGroupFacet,
  onClearGroupFacets,
  onFallbackFill,
  onClearFallback,
  onToggleGridOpen,
  renderRow,
}: SearchShowGroupCardProps) {
  const groupRows = filterGroupRows(g.rows, filterVal).filter(
    (r) => activeFacets.length === 0 || rowMatchesAllFacets(r, activeFacets) || Boolean(fbMap[r.url]),
  )
  const visiblePicked = groupRows.filter((r) => checkedUrls[r.url])
  const facetChips = isOpen ? extractGroupFacets(g.rows) : []
  const selCov = isOpen ? computeSelectionCoverage(g.rows, checkedUrls, fbMap, searchIntent.wantRng) : null
  const activeFacetLabel = activeFacets.length > 0 ? activeFacets.map(facetLabelOf).join(' · ') : ''

  return (
    <div className="overflow-hidden rounded-2xl border border-white/[0.09] bg-[#111520]/90 transition-colors hover:border-white/[0.15]">
      {/* Show Group Header (with TMDB mini poster) */}
      <div
        onClick={() => onToggleGroup(g)}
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
              <span className="text-sm font-semibold text-white">{repMeta?.title || g.show}</span>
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
              {g.maxSeed > 0 && <span className="tnum text-emerald-400">最高做种 {g.maxSeed}</span>}
              {g.coveredEps.size > 0 && (
                <Badge variant="ok" className="tnum">本组合计覆盖 {g.coveredEps.size} 集</Badge>
              )}
            </div>
          </div>
        </div>
        <span className="shrink-0 text-xs font-medium text-blue-400">{isOpen ? '收起' : '展开资源'}</span>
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
                      onClick={() => onOpenTmdbDetail(repMeta)}
                      className="text-[11px] text-blue-400 hover:text-blue-300 cursor-pointer"
                    >
                      查看完整分集与详情 →
                    </button>
                  )}
                </div>
                {repMeta.overview && (
                  <p className="line-clamp-2 text-xs leading-relaxed text-slate-400">{repMeta.overview}</p>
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
                  onChange={(e) => onToggleAllGroupRows(groupRows, e.target.checked)}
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
                  onChange={(e) => onUpdateGroupFilter(g, e.target.value)}
                  placeholder="组内过滤：关键词（如 friDay WEB-DL）或集号（如 2 / 1-9）"
                  className="h-7 w-full pl-8 pr-7 text-xs rounded-lg bg-[#0A0D14]/80"
                />
                {filterVal && (
                  <button
                    type="button"
                    onClick={() => onUpdateGroupFilter(g, '')}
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
                  onClick={() => onApplyGroupIntentPick(g, filterVal)}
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
                  onClick={() => onDownloadSelected(visiblePicked)}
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
                      onClick={() => onToggleGroupFacet(g, chip.id)}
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
                    onClick={() => onClearGroupFacets(g, filterVal)}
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
                          onClick={() => onUpdateGroupFilter(g, String(selCov.missingEps[0]))}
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
                        onClick={() => onFallbackFill(g)}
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
                        onClick={() => onClearFallback(g)}
                        className="h-6 text-[11px] text-sky-300 hover:text-white"
                      >
                        仅保留{activeFacetLabel ? ` ${activeFacetLabel}` : '主规格'}
                      </Button>
                    )}
                    <button
                      type="button"
                      onClick={() => onToggleGridOpen(g.key)}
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
                            onClick={() => clickable && onUpdateGroupFilter(g, String(ep))}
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
              <p className="py-4 text-center text-xs text-slate-500">本组内没有匹配当前筛选条件的资源</p>
            ) : (
              groupRows.map((r, ri) =>
                renderRow(r, ri, {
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
}
