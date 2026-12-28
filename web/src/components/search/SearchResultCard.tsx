import { Check, Download, Film, ListChecks, Star } from 'lucide-react'
import { posterUrl, type MetaItem, type SearchRow } from '@/lib/api'
import { parseTorrentTags } from '@/lib/torrentTags'
import { parseTitleSeasonRange } from '@/lib/episodeIntent'
import type { OwnedBadgeInfo } from '@/lib/ownedStatus'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'

export interface SearchIntentInfo {
  wantSeason: number | null
  wantRng: [number, number] | null
}

export interface SearchResultCardProps {
  row: SearchRow
  meta?: MetaItem
  owned?: OwnedBadgeInfo | null
  queued: boolean
  checked: boolean
  batchMode: boolean
  showCheckbox: boolean
  hidePoster?: boolean
  fallbackLabel?: string
  searchIntent: SearchIntentInfo
  seasonWarn?: boolean
  onToggleCheck: (url: string, next: boolean) => void
  onOpenTmdbDetail: (meta: MetaItem) => void
  onOpenJavDetail: (code: string) => void
  onParseFiles: (target: {
    url: string
    title: string
    cat_key?: string
    cat_path?: string
    meta?: MetaItem
  }) => void
  onDownload: (row: SearchRow) => void
}

export function SearchResultCard({
  row: r,
  meta,
  owned,
  queued,
  checked,
  batchMode,
  showCheckbox,
  hidePoster,
  fallbackLabel,
  searchIntent,
  seasonWarn,
  onToggleCheck,
  onOpenTmdbDetail,
  onOpenJavDetail,
  onParseFiles,
  onDownload,
}: SearchResultCardProps) {
  const tags = parseTorrentTags(r.title)
  const seed = r.seeders || 0
  const isOwnedDone = owned?.kind === 'seeding' || owned?.kind === 'in_lib'

  const renderSeasonBadge = () => {
    const sr = parseTitleSeasonRange(r.title, r.season)
    if (!sr) return null
    const txt =
      sr.sLo === sr.sHi
        ? `S${sr.sLo}`
        : `S${String(sr.sLo).padStart(2, '0')}–S${String(sr.sHi).padStart(2, '0')}`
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

  const renderEpRangeBadge = () => {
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

  const renderHitBadge = () => {
    const rng = searchIntent.wantRng
    if (!rng) return null
    const a = r.hit_lo ?? r.ep_start
    const b = r.hit_hi ?? r.ep_end ?? a
    if (a == null || b == null) return null
    const lo = Math.max(rng[0], a)
    const hi = Math.min(rng[1], b)
    if (lo > hi) return null
    const n = hi - lo + 1
    if (seasonWarn && r.season != null && r.season > 1 && searchIntent.wantSeason == null) {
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

  return (
    <div
      onClick={
        batchMode
          ? (e) => {
              if ((e.target as HTMLElement).closest('button, a, input, select')) return
              onToggleCheck(r.url, !checked)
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
            onChange={(e) => onToggleCheck(r.url, e.target.checked)}
            className="mt-1 h-4 w-4 rounded accent-blue-500 cursor-pointer shrink-0"
          />
        )}

        {/* TMDB Poster Thumbnail */}
        {!hidePoster && meta?.poster && (
          <button
            type="button"
            onClick={() => onOpenTmdbDetail(meta)}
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
            {renderSeasonBadge()}
            {renderEpRangeBadge()}
            {renderHitBadge()}
            {fallbackLabel && checked && (
              <span
                className="inline-flex items-center rounded-md border border-sky-400/45 bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200"
                title="目标规格缺集时，由系统放宽规格自动补齐"
              >
                {fallbackLabel}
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
          {!hidePoster && meta?.jav_code && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <button
                type="button"
                onClick={() => onOpenJavDetail(meta.jav_code!)}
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
          {!hidePoster && meta?.title && !meta?.jav_code && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <button
                type="button"
                onClick={() => onOpenTmdbDetail(meta)}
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
            onParseFiles({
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
          onClick={() => onDownload(r)}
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
          {queued ? <Check className="h-3.5 w-3.5" /> : <Download className="h-3.5 w-3.5" />}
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
