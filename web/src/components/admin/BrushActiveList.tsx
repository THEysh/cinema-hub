import {
  BookmarkCheck,
  Film,
  FolderInput,
  ListChecks,
  ShieldCheck,
  Star,
  Trash2,
} from 'lucide-react'
import {
  posterUrl,
  type BrushGcResp,
  type BrushItem,
  type BrushKeepRow,
  type MetaItem,
} from '@/lib/api'
import { parseTorrentTags } from '@/lib/torrentTags'
import { parseAdultTags } from '@/lib/adultTags'
import { cn, fmtBytes, fmtSpeed, qbStateLabel } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'
import { clampPct, KEEP_STATE_META } from './BrushSpeedChart'

export interface BrushActiveListProps {
  items: BrushItem[]
  keeps: BrushKeepRow[]
  uploadedTotal?: number
  brushMode?: string
  metaMap: Record<string, MetaItem>
  cats: string[]
  keepTargetHash: string | null
  onSelectKeepTarget: (hash: string | null) => void
  onKeep: (hash: string, cat: string) => void
  keepPending: boolean
  onUnkeep: (hash: string) => void
  unkeepPending: boolean
  dropHash: string | null
  dropItem?: BrushItem
  dropMeta?: MetaItem
  onRequestDrop: (hash: string | null) => void
  onConfirmDrop: (hash: string) => void
  dropPending: boolean
  gcPreview: BrushGcResp | null
  gcPreviewPending: boolean
  gcRunPending: boolean
  cleanPending: boolean
  onGcPreview: () => void
  onGcRun: () => void
  onDismissGcPreview: () => void
  onClean: () => void
  onOpenTmdbDetail: (meta: MetaItem) => void
  onParseFiles: (target: {
    url: string
    title: string
    cat_key?: string
    cat_path?: string
    meta?: MetaItem
    isExistingQb?: boolean
  }) => void
}

function renderActiveBadge(it: BrushItem) {
  const pct = clampPct(it.progress)
  if (it.hold === 'free_over') return <Badge variant="danger">免费已过·已扣停</Badge>
  if (it.keep) return <Badge variant="warn">保留转正中</Badge>
  if (it.paused) return <Badge variant="warn">已暂停</Badge>
  if (pct >= 99.9) return <Badge variant="ok">做种上传中</Badge>
  return <Badge variant="primary">{qbStateLabel(it.state)}</Badge>
}

export function BrushActiveList({
  items,
  keeps,
  uploadedTotal,
  brushMode,
  metaMap,
  cats,
  keepTargetHash,
  onSelectKeepTarget,
  onKeep,
  keepPending,
  onUnkeep,
  unkeepPending,
  dropHash,
  dropItem,
  dropMeta,
  onRequestDrop,
  onConfirmDrop,
  dropPending,
  gcPreview,
  gcPreviewPending,
  gcRunPending,
  cleanPending,
  onGcPreview,
  onGcRun,
  onDismissGcPreview,
  onClean,
  onOpenTmdbDetail,
  onParseFiles,
}: BrushActiveListProps) {
  return (
    <>
      {/* Active Brush Tasks */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-white">正在刷流 ({items.length})</h3>
            {items.length > 0 && (
              <span className="tnum text-xs text-emerald-400">
                刷流累计 ↑ {fmtBytes(uploadedTotal)}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button size="xs" variant="ghost" disabled={gcPreviewPending} onClick={onGcPreview}>
              <ShieldCheck className="h-3.5 w-3.5" />
              {gcPreviewPending ? '检查中…' : '对账/清残留'}
            </Button>
            <Button size="xs" variant="secondary" disabled={cleanPending} onClick={onClean}>
              {cleanPending ? '清理中…' : '清理到期'}
            </Button>
          </div>
        </div>

        {/* GC Preview Bar */}
        {gcPreview && (
          <div className="rounded-xl border border-amber-500/30 bg-amber-500/[0.06] p-3.5 text-xs space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="font-semibold text-amber-200">
                对账预览：失控待回纳 {gcPreview.synced || 0} 条 · 失效记录 {gcPreview.dropped?.length || 0} 条 · 磁盘孤儿残留{' '}
                {gcPreview.orphans?.length || 0} 项
                {gcPreview.orphans && gcPreview.orphans.length > 0
                  ? `（可释放 ${fmtBytes(gcPreview.orphans.reduce((s, o) => s + (o.size || 0), 0))}）`
                  : ''}
              </div>
              <div className="flex items-center gap-1.5">
                {((gcPreview.orphans?.length || 0) > 0 ||
                  (gcPreview.dropped?.length || 0) > 0 ||
                  (gcPreview.synced || 0) > 0) && (
                  <Button size="xs" variant="danger" disabled={gcRunPending} onClick={onGcRun}>
                    {gcRunPending ? '清理中…' : '确认执行清理'}
                  </Button>
                )}
                <Button size="xs" variant="ghost" onClick={onDismissGcPreview}>
                  关闭
                </Button>
              </div>
            </div>
            {gcPreview.offline ? (
              <p className="text-amber-300">注意：有 {gcPreview.offline} 块盘当前离线未扫描。</p>
            ) : null}
          </div>
        )}

        {items.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            当前没有刷流任务 — 开启顶部「自动刷流」，或直接从下方免费候选池点选加入
          </div>
        ) : (
          <div className="space-y-2.5">
            {items.map((it) => {
              const pct = clampPct(it.progress)
              const pickingKeep = keepTargetHash === it.hash
              const freeLeft = it.free_left_h
              const meta = metaMap[it.name]
              const parsed = parseTorrentTags(it.name)
              const adultParsed =
                it.mode === 'adult' ? parseAdultTags({ name: it.name, code: meta?.jav_code }) : null
              const resLabel = parsed.res
                ? parsed.res.toUpperCase()
                : adultParsed?.res
                  ? adultParsed.res.toUpperCase()
                  : undefined
              const videoSpecs = [parsed.hdr, parsed.source, parsed.codec, parsed.audio]
                .filter((v): v is NonNullable<typeof v> => Boolean(v))
                .slice(0, 3)
              const hasSub = adultParsed
                ? adultParsed.hasSub
                : /(?:中字|中文|国语|國語|简中|繁中|双语|雙語|字幕|\bchs\b|\bcht\b|\bzh\b)/i.test(
                    it.name || '',
                  )
              return (
                <div
                  key={it.hash}
                  className="rounded-2xl border border-white/[0.07] bg-[#111520]/85 p-4 space-y-2.5"
                >
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                    <div className="flex min-w-0 flex-1 items-start gap-3">
                      {meta?.poster && (
                        <button
                          type="button"
                          onClick={() => onOpenTmdbDetail(meta)}
                          className="h-20 w-14 shrink-0 overflow-hidden rounded-lg border border-white/15 bg-[#0B0E16] shadow cursor-pointer"
                          title="查看 TMDB 详情，判断是否值得保留入库"
                        >
                          <img
                            src={posterUrl(meta.poster, 'w185')}
                            alt={meta.title}
                            className="h-full w-full object-cover"
                          />
                        </button>
                      )}
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {renderActiveBadge(it)}
                          {it.mode === 'adult' ? (
                            <span className="rounded-md border border-pink-500/35 bg-pink-500/15 px-1.5 py-0.5 text-[11px] font-medium text-pink-200">
                              {adultParsed?.isUncensored ? `成人 · ${adultParsed.mosaic}` : '成人区'}
                            </span>
                          ) : (
                            <Badge variant="muted">综合区</Badge>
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
                          {hasSub && <Badge variant="ok">中字</Badge>}
                          {meta?.jav_code && <Badge variant="primary">JAV · {meta.jav_code}</Badge>}
                          <Badge variant="muted">{it.by === 'auto' ? '自动' : '手动'}</Badge>
                          {it.disk && <Badge variant="muted">{it.disk.toUpperCase()}</Badge>}
                          {freeLeft != null && (
                            <span
                              className={cn(
                                'tnum text-[11px] font-medium',
                                freeLeft <= 0 ? 'text-red-400' : freeLeft < 2 ? 'text-amber-300' : 'text-amber-200/80',
                              )}
                            >
                              {freeLeft <= 0 ? '免费期已结束' : `免费剩 ${freeLeft.toFixed(1)}h`}
                            </span>
                          )}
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

                        <p className="text-sm font-medium text-slate-100 break-all">{it.name}</p>
                        {meta?.overview && (
                          <p className="line-clamp-1 text-xs text-slate-400">{meta.overview}</p>
                        )}

                        {/* Visual progress bar */}
                        <div className="flex items-center gap-2.5">
                          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/[0.07]">
                            <div
                              className={cn(
                                'h-full rounded-full transition-all',
                                it.hold === 'free_over'
                                  ? 'bg-red-400'
                                  : it.paused
                                    ? 'bg-amber-400'
                                    : pct >= 99.9
                                      ? 'bg-emerald-400'
                                      : 'bg-blue-400',
                              )}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="tnum w-12 text-right text-xs font-semibold text-slate-200">
                            {pct.toFixed(1)}%
                          </span>
                        </div>

                        <div className="tnum flex flex-wrap items-center gap-x-3.5 gap-y-1 text-xs text-slate-400">
                          <span>{fmtBytes(it.size)}</span>
                          <span className="text-emerald-400">
                            ↑ {fmtBytes(it.uploaded)}
                            {it.upspeed ? ` (${fmtSpeed(it.upspeed)})` : ''}
                          </span>
                          <span>分享率 {Number(it.ratio || 0).toFixed(2)}</span>
                          {it.dlspeed ? <span className="text-blue-300">↓ {fmtSpeed(it.dlspeed)}</span> : null}
                          {pct >= 99.9 && (
                            <span className="text-slate-400">
                              {brushMode === 'archive'
                                ? '已下完 · 等待自动入库'
                                : `已做种 ${Number(it.seeding_h || 0).toFixed(1)}h / ${it.keep_hours ?? 24}h`}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 shrink-0">
                      <Button
                        size="xs"
                        variant="secondary"
                        title="解析种子内文件列表、预览图片或调整下载文件"
                        onClick={() =>
                          onParseFiles({
                            url: `qbtorrent:${it.hash}`,
                            title: it.name,
                            cat_key:
                              it.mode === 'adult'
                                ? 'adult'
                                : meta?.kind === 'tv'
                                  ? 'tv'
                                  : meta?.kind === 'movie'
                                    ? 'movies'
                                    : undefined,
                            meta,
                            isExistingQb: true,
                          })
                        }
                      >
                        <ListChecks className="h-3.5 w-3.5" />
                        解析文件
                      </Button>
                      <Button
                        size="xs"
                        variant={pickingKeep ? 'default' : 'secondary'}
                        disabled={keepPending}
                        onClick={() => onSelectKeepTarget(pickingKeep ? null : it.hash)}
                      >
                        <BookmarkCheck className="h-3.5 w-3.5 text-emerald-400" />
                        保留入库
                      </Button>
                      <Button
                        size="xs"
                        variant="danger"
                        disabled={dropPending}
                        onClick={() => onRequestDrop(it.hash)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        放弃
                      </Button>
                    </div>
                  </div>

                  {/* Inline Category Picker for Keep-to-Library */}
                  {pickingKeep && (
                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/[0.07] px-3 py-2 text-xs">
                      <span className="inline-flex items-center gap-1 text-emerald-200">
                        <FolderInput className="h-3.5 w-3.5" />
                        选择入库分类（同盘秒级移出刷流区，下完自动入库）：
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {cats.map((cat) => (
                          <Button
                            key={cat}
                            size="xs"
                            variant="secondary"
                            disabled={keepPending}
                            onClick={() => onKeep(it.hash, cat)}
                          >
                            {cat}
                          </Button>
                        ))}
                        <Button size="xs" variant="ghost" onClick={() => onSelectKeepTarget(null)}>
                          取消
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </section>

      {/* Kept / Promoted-to-Library Queue */}
      {keeps.length > 0 && (
        <section className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-white">已保留 · 转正入库队列 ({keeps.length})</h3>
            <span className="text-[11px] text-slate-500">已脱离刷流规则，下完后自动整理入片库</span>
          </div>
          <div className="space-y-2">
            {keeps.map((kp) => {
              const meta = KEEP_STATE_META[kp.state] || { label: kp.state, variant: 'muted' as const }
              const pct = clampPct(kp.progress)
              return (
                <div
                  key={kp.hash}
                  className="flex flex-col gap-2 rounded-2xl border border-emerald-500/20 bg-[#111520]/80 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={meta.variant}>{meta.label}</Badge>
                      {kp.auto_archive && <Badge variant="primary">自动入库</Badge>}
                      <Badge variant="muted">分类：{kp.cat}</Badge>
                      {kp.size ? <span className="tnum text-[11px] text-slate-400">{fmtBytes(kp.size)}</span> : null}
                      {kp.state === 'downloading' && (
                        <span className="tnum text-[11px] text-blue-300">下载 {pct.toFixed(1)}%</span>
                      )}
                    </div>
                    <p className="text-xs font-medium text-slate-200 break-all">{kp.name || kp.hash}</p>
                    {kp.error && <p className="text-[11px] text-red-300">{kp.error}</p>}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {kp.state === 'failed' && (
                      <Button
                        size="xs"
                        variant="secondary"
                        disabled={keepPending}
                        onClick={() => onKeep(kp.hash, kp.cat)}
                      >
                        重试移出
                      </Button>
                    )}
                    <Button
                      size="xs"
                      variant="ghost"
                      disabled={unkeepPending}
                      onClick={() => onUnkeep(kp.hash)}
                    >
                      移出记录
                    </Button>
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      )}

      {/* Abandon / Drop Confirmation Dialog */}
      <ConfirmDialog
        open={dropHash !== null}
        onOpenChange={(open) => {
          if (!open) onRequestDrop(null)
        }}
        title="放弃刷流并删除文件？"
        description="将从 qBittorrent 删除该种子及其已下载文件，无法撤销；已产生的上传流量不会回滚。"
        tone="danger"
        confirmLabel="确认放弃并删除"
        cancelLabel="再想想"
        pending={dropPending}
        onConfirm={() => {
          if (dropHash) onConfirmDrop(dropHash)
        }}
      >
        {dropItem ? (
          <div className="flex items-start gap-3 rounded-xl border border-white/[0.08] bg-[#0B0E16]/70 p-3">
            {dropMeta?.poster && (
              <img
                src={posterUrl(dropMeta.poster, 'w185')}
                alt={dropMeta.title}
                className="h-16 w-11 shrink-0 rounded-md border border-white/15 bg-[#0B0E16] object-cover"
              />
            )}
            <div className="min-w-0 flex-1 space-y-1.5">
              {dropMeta?.title && (
                <p className="text-xs font-medium text-indigo-200">
                  {dropMeta.title}
                  {dropMeta.year ? ` (${dropMeta.year})` : ''}
                </p>
              )}
              <p className="break-all text-xs font-medium text-slate-100">{dropItem.name}</p>
              <div className="tnum flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-400">
                <span>{fmtBytes(dropItem.size)}</span>
                <span className="text-emerald-400">↑ {fmtBytes(dropItem.uploaded)}</span>
                <span>分享率 {Number(dropItem.ratio || 0).toFixed(2)}</span>
                {dropItem.free_left_h != null && (
                  <span className={dropItem.free_left_h <= 0 ? 'text-red-400' : 'text-amber-300'}>
                    {dropItem.free_left_h <= 0 ? '免费期已结束' : `免费剩 ${dropItem.free_left_h.toFixed(1)}h`}
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <div className="h-1 flex-1 overflow-hidden rounded-full bg-white/[0.08]">
                  <div
                    className="h-full rounded-full bg-red-400"
                    style={{ width: `${clampPct(dropItem.progress)}%` }}
                  />
                </div>
                <span className="tnum text-[11px] font-medium text-slate-300">
                  {clampPct(dropItem.progress).toFixed(1)}%
                </span>
              </div>
            </div>
          </div>
        ) : (
          <p className="rounded-xl border border-amber-500/30 bg-amber-500/[0.07] px-3 py-2 text-xs text-amber-200">
            该刷流任务已不在实时列表（可能已被服务端清理），确认后仍会按 hash 尝试删除。
          </p>
        )}
      </ConfirmDialog>
    </>
  )
}
