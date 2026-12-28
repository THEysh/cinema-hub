import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Download,
  Edit3,
  ExternalLink,
  Film,
  Loader2,
  Pause,
  Play,
  RefreshCw,
  Sparkles,
  Tv,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, jfOpenUrl, posterUrl, type SubscriptionItem } from '@/lib/api'
import {
  copyTextSafe,
  launchExternalPlayer,
  playerDisplayName,
  useExternalPlayer,
  type ExternalPlayerId,
} from '@/lib/player'
import { useAppStore } from '@/store/app'
import { PlayerPicker } from '@/components/shared/PlayerPicker'
import { ModalShell } from '@/components/ui/ModalShell'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

interface SubDetailModalProps {
  sub: SubscriptionItem | null
  onClose: () => void
  onEdit: (sub: SubscriptionItem) => void
  onToggle: (sub: SubscriptionItem) => void
  onCheckNow: (sub: SubscriptionItem) => void
  onDryrun?: (sub: SubscriptionItem) => void
  checking?: boolean
}

const LOG_FILTERS = [
  { key: 'all', label: '全部' },
  { key: 'add', label: '命中/加种' },
  { key: 'check', label: '检查' },
  { key: 'filter', label: '过滤' },
  { key: 'error', label: '错误' },
] as const

function fmtTime(iso?: string) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return iso
    return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  } catch {
    return iso
  }
}

export function SubDetailModal({
  sub,
  onClose,
  onEdit,
  onToggle,
  onCheckNow,
  onDryrun,
  checking,
}: SubDetailModalProps) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const setDownloadsOpen = useAppStore((s) => s.setDownloadsOpen)
  const [extPlayer] = useExternalPlayer()
  const [logFilter, setLogFilter] = useState<string>('all')
  const [selectedEp, setSelectedEp] = useState<number | null>(null)
  const [playingKey, setPlayingKey] = useState<string | null>(null)
  const gridRef = useRef<HTMLDivElement | null>(null)

  const orgMut = useMutation({
    mutationFn: () => api.organizeNow(),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '触发整理失败')
      toast.success(res.msg || '已触发立即整理入库，稍候自动刷新')
      setTimeout(() => {
        qc.invalidateQueries({ queryKey: ['subs'] })
        qc.invalidateQueries({ queryKey: ['library'] })
      }, 2500)
    },
    onError: (e: Error) => toast.error(e.message),
  })

  // 切换不同订阅时重置选中的集号，并自动滚动分集网格到关注区域（避免长篇番剧每次从第 1 集手滚到底）
  useEffect(() => {
    setSelectedEp(null)
    setLogFilter('all')
    if (!sub || sub.target.type !== 'tv') return
    const timer = window.setTimeout(() => {
      const el = gridRef.current
      if (!el) return
      const targetEl = el.querySelector<HTMLElement>('[data-ep-focus="1"]')
      if (targetEl) {
        targetEl.scrollIntoView({ block: 'center', behavior: 'auto' })
      } else {
        el.scrollTop = el.scrollHeight
      }
    }, 60)
    return () => window.clearTimeout(timer)
  }, [sub?.id])

  const logsQ = useQuery({
    queryKey: ['sub-logs', sub?.id],
    queryFn: () => api.subLogs(sub!.id, 100),
    enabled: !!sub,
    staleTime: 10_000,
  })

  // 查询片库列表以获取 Jellyfin ID 与单集 ep_ids，供已入库集数直接唤起播放器
  const libQ = useQuery({
    queryKey: ['library'],
    queryFn: api.library,
    enabled: !!sub && (!!sub.local_owned || (sub.local_episodes?.length || 0) > 0),
    staleTime: 60_000,
  })

  if (!sub) return null

  const { target, rule, dest, state } = sub
  const posterSrc = target.poster ? posterUrl(target.poster, 'w342') : ''
  const logs = (logsQ.data?.items || []).filter((l) => {
    if (logFilter === 'all') return true
    if (logFilter === 'add') return l.kind === 'add' || l.kind === 'hit'
    return l.kind === logFilter
  })

  const localEpSet = new Set(sub.local_episodes || [])
  const downloadingEps = new Set(
    Object.keys(state.episodes || {})
      .map((k) => Number(k))
      .filter((n) => n > 0 && !localEpSet.has(n)),
  )
  const totalEps =
    target.type === 'tv'
      ? Math.max(
          target.total_episodes || 0,
          ...Object.keys(state.episodes || {}).map((k) => Number(k) || 0),
          ...(sub.local_episodes || []),
          rule.start_episode || 1,
        )
      : 0
  const todayStr = new Date().toISOString().slice(0, 10)
  const epDetail = selectedEp != null ? state.episodes?.[String(selectedEp)] : null

  const libGroup = (libQ.data?.groups || []).find((g) => {
    if (target.tmdb_id != null && g.tmdb_id && String(g.tmdb_id) === String(target.tmdb_id)) {
      return true
    }
    return g.title === target.title && (g.tmk || g.kind) === target.type
  })
  const libSeasons = libGroup?.seasons || []

  // 在片库季列表中反查某一集对应的 (season, epJfId)
  const findLibEpisode = (epNum: number) => {
    // 若订阅限定了季号，优先在该季中找
    if (target.season != null) {
      const sObj = libSeasons.find((s) => s.season === target.season)
      if (sObj && (sObj.eps?.includes(epNum) || sObj.ep_ids?.[String(epNum)])) {
        return { season: sObj.season, epJfId: sObj.ep_ids?.[String(epNum)] }
      }
    }
    for (const sObj of libSeasons) {
      if (sObj.ep_ids?.[String(epNum)] || sObj.eps?.includes(epNum)) {
        return { season: sObj.season, epJfId: sObj.ep_ids?.[String(epNum)] }
      }
    }
    return { season: target.season ?? 1, epJfId: undefined }
  }

  const playEpisodeOrMovie = async (epNum?: number, explicitPlayer?: ExternalPlayerId) => {
    const chosen = explicitPlayer || extPlayer
    const isMovie = target.type === 'movie'
    if (isMovie && !sub.local_owned) {
      toast.info('该电影尚未入库，入库后即可播放')
      return
    }
    if (!isMovie && (epNum == null || !localEpSet.has(epNum))) {
      toast.info('该集尚未入库，入库后即可播放')
      return
    }

    const epInfo = epNum != null ? findLibEpisode(epNum) : null
    const epLabel =
      epNum != null && epInfo
        ? `S${String(epInfo.season).padStart(2, '0')}E${String(epNum).padStart(2, '0')}`
        : ''

    // 网页 / Jellyfin 模式
    if (chosen === 'web') {
      const url = jfOpenUrl({
        jfId: epInfo?.epJfId || libGroup?.jf_id,
        title: target.title,
        year: target.year ? String(target.year) : undefined,
        tmdbId: target.tmdb_id ?? undefined,
        kind: target.type,
        path: libGroup?.items?.[0]?.target,
      })
      window.open(url, '_blank', 'noopener,noreferrer')
      return
    }

    // 外部播放器（VLC / Infuse / VidHub / Outplayer / nPlayer / SenPlayer 等）
    if (!libGroup?.jf_id) {
      toast.error('该影片尚未被 Jellyfin 索引，可先切换「网页 / Jellyfin」或稍候重试')
      return
    }
    const lockKey = epNum != null ? `ep-${epNum}` : 'movie'
    if (playingKey === lockKey) return
    setPlayingKey(lockKey)
    try {
      const playTarget =
        epNum != null && epInfo
          ? epInfo.epJfId
            ? { kind: 'jf' as const, id: epInfo.epJfId, title: `${target.title} ${epLabel}` }
            : {
                kind: 'jf' as const,
                id: libGroup.jf_id,
                season: epInfo.season,
                episode: epNum,
                title: `${target.title} ${epLabel}`,
              }
          : { kind: 'jf' as const, id: libGroup.jf_id, title: target.title }

      const res = await launchExternalPlayer(playTarget, chosen)
      if (!res.ok) {
        toast.error(res.error || '唤起外部播放器失败')
        return
      }
      if (res.player === 'copy_url') {
        toast.success(
          res.copied
            ? `已复制 ${epLabel || target.title} 原画直链，可粘贴至任意播放器打开`
            : '已生成原画直链，请点右侧按钮复制',
          {
            action: res.url
              ? {
                  label: '再次复制',
                  onClick: () => {
                    void copyTextSafe(res.url!).then((ok) => {
                      if (ok) toast.success('已复制播放直链')
                      else toast.error('复制失败')
                    })
                  },
                }
              : undefined,
          },
        )
        return
      }
      const subSuffix = res.hasSub ? '（已附带外挂字幕）' : ''
      toast.success(
        `正在唤起 ${playerDisplayName(res.player)} 播放 ${epLabel || target.title}${subSuffix}…`,
        {
          action: res.url
            ? {
                label: '复制直链',
                onClick: () => {
                  void copyTextSafe(res.url!).then((ok) => {
                    if (ok) toast.success('已复制播放直链')
                    else toast.error('复制失败')
                  })
                },
              }
            : undefined,
        },
      )
    } finally {
      setPlayingKey(null)
    }
  }

  const movieQb = sub.movie_qb
  const movieStatus: 'library' | 'pending_organize' | 'downloading' | 'pending' = sub.local_owned
    ? 'library'
    : movieQb?.status === 'pending_organize'
      ? 'pending_organize'
      : movieQb || state.grabbed?.some((g) => g.status === 'qb')
        ? 'downloading'
        : 'pending'

  return (
    <ModalShell open={!!sub} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-3xl">
      <div className="flex flex-col gap-3 border-b border-white/[0.07] px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4 sm:px-5 sm:py-4">
        <div className="flex items-start gap-3 min-w-0 flex-1">
          <div className="h-16 w-11 shrink-0 overflow-hidden rounded-lg border border-white/10 bg-[#151B2A]">
            {posterSrc ? (
              <img src={posterSrc} alt={target.title} className="h-full w-full object-cover" />
            ) : (
              <div className="flex h-full w-full items-center justify-center text-slate-600">
                {target.type === 'tv' ? <Tv className="h-5 w-5" /> : <Film className="h-5 w-5" />}
              </div>
            )}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-start justify-between gap-2">
              <DialogPrimitive.Title className="flex flex-wrap items-center gap-1.5 text-base font-semibold text-white min-w-0">
                <span className="truncate max-w-full">{target.title}</span>
                {target.type === 'tv' && (
                  <Badge variant="primary">
                    {target.season != null ? `S${String(target.season).padStart(2, '0')}` : '全季'}
                  </Badge>
                )}
                {target.year && <span className="text-xs font-normal text-slate-400">({target.year})</span>}
                {target.imdb_id && (
                  <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] font-mono text-slate-300">
                    {target.imdb_id}
                  </span>
                )}
              </DialogPrimitive.Title>
              <button
                type="button"
                onClick={onClose}
                className="sm:hidden shrink-0 rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
                aria-label="关闭"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <DialogPrimitive.Description className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-slate-400">
              <span>{rule.res.length ? rule.res.join(' / ') : '任意分辨率'}</span>
              <span>·</span>
              <span>{rule.subtitle === 'zh' ? '必须中字' : '字幕不限'}</span>
              <span>·</span>
              <span>{rule.policy === 'wait' ? `等待 ${rule.wait_hours}h` : '严格模式'}</span>
              <span>·</span>
              <span>
                {dest.disk || '默认盘'} / {dest.cat_path || dest.cat_key}
              </span>
            </DialogPrimitive.Description>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 shrink-0">
          {onDryrun && (
            <Button size="xs" variant="secondary" onClick={() => onDryrun(sub)}>
              <Sparkles className="h-3.5 w-3.5 text-amber-400" />
              试运行
            </Button>
          )}
          <Button size="xs" variant="secondary" onClick={() => onCheckNow(sub)} disabled={checking}>
            <RefreshCw className={`h-3.5 w-3.5 ${checking ? 'animate-spin' : ''}`} />
            检查
          </Button>
          <Button size="xs" variant="secondary" onClick={() => onToggle(sub)}>
            {sub.enabled ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            {sub.enabled ? '暂停' : '恢复'}
          </Button>
          <Button size="xs" variant="secondary" onClick={() => onEdit(sub)}>
            <Edit3 className="h-3.5 w-3.5" />
            编辑
          </Button>
          <button
            type="button"
            onClick={onClose}
            className="hidden sm:inline-flex rounded-lg p-1.5 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
            aria-label="关闭"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-6">
        {state.last_error && (
          <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200 flex items-start gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
            <div>{state.last_error}</div>
          </div>
        )}

        {/* Movie Status & Play Bar */}
        {target.type === 'movie' && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.07] bg-white/[0.02] px-4 py-3">
            <div className="flex items-center gap-2 text-xs">
              <span className="text-slate-400">当前状态：</span>
              {movieStatus === 'library' ? (
                <Badge variant="ok">已入库 · 可播放</Badge>
              ) : movieStatus === 'pending_organize' ? (
                <Badge variant="primary">已下完 · 待整理入库</Badge>
              ) : movieStatus === 'downloading' ? (
                <Badge variant={movieQb?.status === 'error' ? 'danger' : 'warn'}>
                  {movieQb?.label || '下载中'} · 入库后可播放
                </Badge>
              ) : (
                <Badge variant="default">未下载 · 等待匹配资源</Badge>
              )}
            </div>
            {movieStatus === 'library' ? (
              <div className="flex items-center">
                <Button
                  size="sm"
                  className="rounded-r-none"
                  disabled={playingKey === 'movie'}
                  onClick={() => void playEpisodeOrMovie()}
                >
                  {playingKey === 'movie' ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Play className="h-3.5 w-3.5 fill-current" />
                  )}
                  播放（{playerDisplayName(extPlayer)}）
                </Button>
                <PlayerPicker
                  variant="split"
                  align="right"
                  onSelect={(id) => void playEpisodeOrMovie(undefined, id)}
                />
              </div>
            ) : movieStatus === 'downloading' ? (
              <Button
                size="xs"
                variant="secondary"
                onClick={() => {
                  onClose()
                  setDownloadsOpen(true)
                }}
              >
                <Download className="h-3.5 w-3.5" />
                查看下载进度
              </Button>
            ) : null}
          </div>
        )}

        {/* TV Episode Grid with 3 distinct states + PlayerPicker */}
        {target.type === 'tv' && totalEps > 0 && (
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                分集进度（第 {rule.start_episode || 1} 集起 · 已入库 {localEpSet.size}
                {downloadingEps.size > 0 ? ` · 下载中 ${downloadingEps.size}` : ''} / 共 {totalEps}）
              </h3>
              <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
                <span className="inline-flex items-center gap-1">
                  <span className="h-2.5 w-2.5 rounded-sm bg-emerald-500/75" /> 已入库（可播）
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="h-2.5 w-2.5 rounded-sm bg-teal-400/80 border border-teal-300" /> 待入库
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="h-2.5 w-2.5 rounded-sm bg-amber-500/75" /> 下载中
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="h-2.5 w-2.5 rounded-sm bg-blue-500/35 border border-blue-400/50" /> 未下载
                </span>
                <PlayerPicker variant="inline" align="right" />
              </div>
            </div>

            <div ref={gridRef} className="grid grid-cols-6 sm:grid-cols-10 gap-1.5 max-h-60 overflow-y-auto pr-1">
              {(() => {
                // 计算打开弹窗时的自动滚动锚点：优先定位到最新下载中/待入库集，其次起始集
                const dlNums = Array.from(downloadingEps)
                const focusEp = dlNums.length > 0 ? Math.max(...dlNums) : Math.max(1, rule.start_episode || 1)
                return Array.from({ length: totalEps }, (_, i) => i + 1).map((ep) => {
                  const got = state.episodes?.[String(ep)]
                  const inLocal = localEpSet.has(ep)
                  const qinfo = !inLocal ? sub.ep_qb?.[String(ep)] : undefined
                  const isDownloading = !inLocal && (Boolean(got) || Boolean(qinfo))
                  const airDate = target.air_dates?.[String(ep)] || ''
                  const skipped = ep < (rule.start_episode || 1)
                  const unaired = airDate && airDate > todayStr
                  const active = selectedEp === ep

                  let cls = 'border-white/[0.07] bg-white/[0.03] text-slate-500'
                  if (inLocal) {
                    cls = 'border-emerald-500/45 bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30'
                  } else if (isDownloading) {
                    if (qinfo?.status === 'error') {
                      cls = 'border-rose-500/50 bg-rose-500/20 text-rose-200 hover:bg-rose-500/30'
                    } else if (qinfo?.status === 'pending_organize') {
                      cls = 'border-teal-400/70 bg-teal-500/25 text-teal-100 hover:bg-teal-500/35'
                    } else if (qinfo?.status === 'paused' || qinfo?.status === 'stalled') {
                      cls = 'border-orange-500/45 bg-orange-500/15 text-orange-200 hover:bg-orange-500/25'
                    } else {
                      cls = 'border-amber-500/45 bg-amber-500/18 text-amber-200 hover:bg-amber-500/28'
                    }
                  } else if (!skipped && !unaired) {
                    cls = 'border-blue-500/30 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20'
                  }

                  const subLabel = inLocal
                    ? '已入库'
                    : isDownloading
                      ? qinfo?.label || '下载中'
                      : ''

                  return (
                    <button
                      key={ep}
                      type="button"
                      data-ep-focus={ep === focusEp ? '1' : undefined}
                      onClick={() => setSelectedEp(active ? null : ep)}
                      title={
                        inLocal
                          ? `第 ${ep} 集：已入库，点击选择播放器播放`
                          : isDownloading
                            ? `第 ${ep} 集：${qinfo?.label || '下载中'}（${got?.got || ''}），入库后即可播放`
                            : airDate
                              ? `第 ${ep} 集 · 未下载（播出 ${airDate}）`
                              : `第 ${ep} 集 · 未下载`
                      }
                      className={`tnum rounded-lg border px-1.5 py-2 text-center text-xs font-medium transition-all cursor-pointer ${cls} ${
                        active ? 'ring-2 ring-blue-400' : ''
                      }`}
                    >
                      <div>{String(ep).padStart(2, '0')}</div>
                      {subLabel && (
                        <div className="mt-0.5 text-[9px] truncate opacity-90">{subLabel}</div>
                      )}
                    </button>
                  )
                })
              })()}
            </div>

            {/* Selected Episode Action / Play Bar */}
            {selectedEp != null && (
              <div className="mt-2.5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.09] bg-white/[0.035] px-4 py-3 text-xs text-slate-300">
                <div className="min-w-0 flex-1">
                  <span className="font-semibold text-white">第 {selectedEp} 集：</span>
                  {localEpSet.has(selectedEp) ? (
                    <span className="text-emerald-300">已入库，可立即选择播放器播放</span>
                  ) : epDetail || sub.ep_qb?.[String(selectedEp)] ? (
                    <span
                      className={
                        sub.ep_qb?.[String(selectedEp)]?.status === 'error'
                          ? 'text-rose-300'
                          : sub.ep_qb?.[String(selectedEp)]?.status === 'pending_organize'
                            ? 'text-cyan-300'
                            : 'text-amber-300'
                      }
                    >
                      {sub.ep_qb?.[String(selectedEp)]?.status === 'pending_organize'
                        ? '已下载完成（100%），等待自动整理入库后即可播放'
                        : `${sub.ep_qb?.[String(selectedEp)]?.label || '下载中'}（${epDetail?.got || ''}）· ${epDetail?.title || 'qB 任务'} · 入库完成后即可播放`}
                    </span>
                  ) : (
                    <span>
                      {selectedEp < (rule.start_episode || 1)
                        ? '未下载（早于起始集，已跳过）'
                        : target.air_dates?.[String(selectedEp)]
                          ? `未下载（播出日期 ${target.air_dates[String(selectedEp)]}，等待匹配资源）`
                          : '未下载（等待匹配资源）'}
                    </span>
                  )}
                </div>

                {localEpSet.has(selectedEp) ? (
                  <div className="flex items-center shrink-0">
                    <Button
                      size="xs"
                      className="rounded-r-none h-8 px-3"
                      disabled={playingKey === `ep-${selectedEp}`}
                      onClick={() => void playEpisodeOrMovie(selectedEp)}
                    >
                      {playingKey === `ep-${selectedEp}` ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Play className="h-3.5 w-3.5 fill-current" />
                      )}
                      播放（{playerDisplayName(extPlayer)}）
                    </Button>
                    <PlayerPicker
                      variant="split"
                      align="right"
                      onSelect={(id) => void playEpisodeOrMovie(selectedEp, id)}
                    />
                  </div>
                ) : epDetail || sub.ep_qb?.[String(selectedEp)] ? (
                  <div className="flex items-center gap-1.5 shrink-0">
                    {sub.ep_qb?.[String(selectedEp)]?.status === 'pending_organize' && (
                      <Button
                        size="xs"
                        variant="outline"
                        disabled={orgMut.isPending}
                        onClick={() => orgMut.mutate()}
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${orgMut.isPending ? 'animate-spin' : ''}`} />
                        立即整理入库
                      </Button>
                    )}
                    <Button
                      size="xs"
                      variant="secondary"
                      onClick={() => {
                        onClose()
                        setDownloadsOpen(true)
                      }}
                    >
                      <Download className="h-3.5 w-3.5" />
                      查看下载队列
                    </Button>
                  </div>
                ) : null}
              </div>
            )}
          </div>
        )}

        {/* Grabbed Torrents */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              已自动下载（{state.grabbed?.length || 0}）
            </h3>
            <Button
              size="xs"
              variant="ghost"
              onClick={() => {
                onClose()
                navigate('/admin')
              }}
            >
              前往管理页查看 qB 任务
              <ExternalLink className="h-3 w-3" />
            </Button>
          </div>
          {!state.grabbed?.length ? (
            <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-4 text-xs text-slate-500">
              尚未命中下载任何种子
            </div>
          ) : (
            <div className="space-y-1.5">
              {state.grabbed.slice(0, 20).map((g, idx) => (
                <div
                  key={`${g.hash || g.key}-${idx}`}
                  className={`flex items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5 text-xs ${
                    g.status === 'removed' ? 'opacity-65' : ''
                  }`}
                >
                  <div className="min-w-0 flex-1">
                    <div className={`text-slate-100 truncate ${g.status === 'removed' ? 'line-through text-slate-400' : ''}`}>
                      {g.name}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                      {g.status === 'library' && <Badge variant="ok">已入库</Badge>}
                      {g.status === 'qb' && (
                        <Badge
                          variant={
                            g.qb_status === 'error'
                              ? 'danger'
                              : g.qb_status === 'pending_organize'
                                ? 'primary'
                                : 'warn'
                          }
                        >
                          {g.qb_label || '下载中'}
                        </Badge>
                      )}
                      {g.status === 'removed' && <Badge variant="default">已删除/放弃</Badge>}
                      {g.source && <Badge variant="default">{g.source}</Badge>}
                      {g.res && <Badge variant="primary">{g.res}</Badge>}
                      {g.sub && <Badge variant="ok">{g.sub}</Badge>}
                      {g.ep && <span className="tnum text-blue-300">{g.ep}</span>}
                    </div>
                  </div>
                  <div className="shrink-0 tnum text-[11px] text-slate-500">{fmtTime(g.at)}</div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Logs Timeline */}
        <div>
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              运行日志
            </h3>
            <div className="flex items-center gap-1">
              {LOG_FILTERS.map((f) => (
                <button
                  key={f.key}
                  type="button"
                  onClick={() => setLogFilter(f.key)}
                  className={`rounded-lg px-2.5 py-1 text-[11px] transition-colors cursor-pointer ${
                    logFilter === f.key
                      ? 'bg-blue-500/20 text-blue-200 border border-blue-500/40'
                      : 'text-slate-400 hover:bg-white/[0.05] hover:text-slate-200'
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>

          {logs.length === 0 ? (
            <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-5 text-center text-xs text-slate-500">
              暂无日志记录
            </div>
          ) : (
            <div className="space-y-1.5 max-h-64 overflow-y-auto pr-1">
              {logs.map((l, idx) => (
                <div
                  key={`${l.at}-${idx}`}
                  className="flex items-start gap-2.5 rounded-lg border border-white/[0.05] bg-white/[0.015] px-3 py-2 text-xs"
                >
                  {l.kind === 'error' ? (
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400 mt-0.5" />
                  ) : l.kind === 'add' || l.kind === 'hit' ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400 mt-0.5" />
                  ) : (
                    <Clock className="h-3.5 w-3.5 shrink-0 text-slate-500 mt-0.5" />
                  )}
                  <div className="min-w-0 flex-1 text-slate-300 break-all">{l.message}</div>
                  <div className="shrink-0 tnum text-[11px] text-slate-500">{fmtTime(l.at)}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </ModalShell>
  )
}
