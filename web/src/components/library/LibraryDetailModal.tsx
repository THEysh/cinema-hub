import { useEffect, useMemo, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  BellRing,
  Captions,
  Check,
  Copy,
  ExternalLink,
  Film,
  HardDrive,
  Link2,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Search,
  Star,
  Trash2,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, apiUrl, jfOpenUrl, mediaServerDisplayName, type LibraryGroup, type SubtitleStatusResp } from '@/lib/api'
import {
  copyTextSafe,
  copyTextSync,
  getCachedPlayUrl,
  launchExternalPlayer,
  playerDisplayName,
  prefetchPlayUrl,
  useExternalPlayer,
} from '@/lib/player'
import { useAppStore } from '@/store/app'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ModalShell } from '@/components/ui/ModalShell'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'
import { PlayerPicker } from '@/components/shared/PlayerPicker'
import {
  CopyStreamLinkButton,
  applyQualityToPlayUrl,
  getAvailableQualities,
  inferSourceHeight,
  qualityLabelOf,
  type StreamQualityId,
} from '@/components/shared/CopyStreamLinkButton'
import { ManualMatchModal } from '@/components/library/ManualMatchModal'
import { SubtitlePickerModal } from '@/components/library/SubtitlePickerModal'
import { SubFormDrawer } from '@/components/subscriptions/SubFormDrawer'

const KIND_NAME: Record<string, string> = {
  movies: '电影',
  tv: '剧集',
  adult: '成人',
  music: '音乐',
  books: '图书',
  other: '其他',
}

interface LibraryDetailModalProps {
  group: LibraryGroup | null
  jellyfinUrl?: string
  onClose: () => void
}

export function LibraryDetailModal({ group, jellyfinUrl, onClose }: LibraryDetailModalProps) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const setDownloadsOpen = useAppStore((s) => s.setDownloadsOpen)
  const [extPlayer] = useExternalPlayer()
  const [delSrcTarget, setDelSrcTarget] = useState<string | null>(null)
  const [matchSrc, setMatchSrc] = useState<string | null>(null)
  const [subSrc, setSubSrc] = useState<string | null>(null)
  const [subDrawerOpen, setSubDrawerOpen] = useState(false)
  const [playingKey, setPlayingKey] = useState<string | null>(null)

  const portalQ = useQuery({
    queryKey: ['portal'],
    queryFn: api.portal,
    staleTime: 60_000,
  })
  const mediaName = mediaServerDisplayName(portalQ.data)

  const subsQ = useQuery({
    queryKey: ['subs'],
    queryFn: api.subs,
    enabled: !!group && group.kind !== 'adult',
    staleTime: 15_000,
  })

  const detailQ = useQuery({
    queryKey: ['lib-detail', group?.tmk, group?.tmdb_id],
    queryFn: () => api.libraryDetail(group!.tmk || 'movie', group!.tmdb_id!),
    enabled: !!group && !!group.tmdb_id && /^\d+$/.test(group.tmdb_id),
    staleTime: 300_000,
  })

  const [deletingSrcs, setDeletingSrcs] = useState<Record<string, boolean>>({})
  const [epClickMode, setEpClickMode] = useState<'play' | 'copy'>('play')
  const [epCopyQuality, setEpCopyQuality] = useState<StreamQualityId>('original')
  const [copiedUrlOk, setCopiedUrlOk] = useState(false)

  const startBackgroundDelete = (src: string) => {
    const label = group?.title || src
    const isLast = (group?.items?.length || 0) <= 1
    setDeletingSrcs((prev) => ({ ...prev, [src]: true }))
    // 立即关闭确认框（若只剩一条入库项，同时关闭详情弹窗），绝不阻塞用户继续浏览
    setDelSrcTarget(null)
    if (isLast) {
      onClose()
    }
    const tid = toast.loading(`正在后台删除「${label}」…`, {
      description: '您可以继续浏览片库，完成后会在右下角提醒',
    })
    void api
      .deleteLibraryEntry(src)
      .then((res) => {
        if (res.ok === false) {
          toast.error(`删除「${label}」失败`, {
            id: tid,
            description: res.error || '服务端返回失败，请稍后重试',
          })
          return
        }
        toast.success(`已删除「${label}」`, {
          id: tid,
          description: res.msg || '媒体库与关联下载源已清理',
        })
        qc.invalidateQueries({ queryKey: ['library'] })
        qc.invalidateQueries({ queryKey: ['subs'] })
        qc.invalidateQueries({ queryKey: ['sub-status'] })
        qc.invalidateQueries({ queryKey: ['sub-local'] })
      })
      .catch((err: Error) => {
        toast.error(`删除「${label}」失败`, {
          id: tid,
          description: err.message || '网络异常，请稍后重试',
        })
      })
      .finally(() => {
        setDeletingSrcs((prev) => {
          const next = { ...prev }
          delete next[src]
          return next
        })
      })
  }

  const subStatusQ = useQuery({
    queryKey: ['lib-sub', group?.key],
    queryFn: async () => {
      const items = (group?.items || []).filter((it) => !it.manual)
      if (!items.length) return {}
      const settled = await Promise.allSettled(items.map((it) => api.librarySubtitleStatus(it.src)))
      const map: Record<string, SubtitleStatusResp> = {}
      items.forEach((it, i) => {
        const r = settled[i]
        map[it.src] = r.status === 'fulfilled' ? r.value || {} : {}
      })
      return map
    },
    enabled: !!group && (group?.items?.length || 0) > 0,
    staleTime: 300_000,
    placeholderData: (prev) => prev,
  })

  const refreshMut = useMutation({
    mutationFn: async (src: string) => {
      const res = await api.librarySubtitleRefresh(src)
      if (res.ok === false) throw new Error(res.error || '刷新失败')
      return res.msg || '已触发刷新'
    },
    onSuccess: (msg: string) => {
      toast.success(msg)
      // 刷新后延迟 3 秒重新查询状态（Jellyfin 扫描是异步的）
      setTimeout(() => qc.invalidateQueries({ queryKey: ['lib-sub'] }), 3000)
    },
    onError: (err: Error) => toast.error(err.message || '刷新失败'),
  })

  const imgSrc = group?.poster
    ? apiUrl(group.poster)
    : group?.cover
      ? apiUrl(group.cover)
      : ''

  const eps = group?.eps || []
  const seasons = group?.seasons || []
  const totalEps = group?.n_eps || (seasons.length > 0 ? seasons.reduce((s, x) => s + x.count, 0) : eps.length)
  const items = group?.items || []
  const det = detailQ.data

  const [activeSeason, setActiveSeason] = useState<number | null>(null)
  useEffect(() => {
    setActiveSeason(seasons.length > 0 ? seasons[0].season : null)
  }, [group?.key, seasons.length])

  const currentSeasonObj = useMemo(() => {
    if (seasons.length === 0) return null
    return seasons.find((s) => s.season === activeSeason) || seasons[0]
  }, [seasons, activeSeason])

  const matchedSub = useMemo(() => {
    if (!group) return null
    const gKind = group.tmk || (group.kind === 'tv' ? 'tv' : 'movie')
    return (
      (subsQ.data?.items || []).find((s) => {
        if (s.target.type !== gKind) return false
        if (group.tmdb_id && s.target.tmdb_id != null && String(s.target.tmdb_id) === String(group.tmdb_id)) {
          return true
        }
        return s.target.title === group.title
      }) || null
    )
  }, [group, subsQ.data?.items])

  const seasonGridEps = useMemo(() => {
    if (!currentSeasonObj) return []
    const have = currentSeasonObj.eps || []
    if (!have.length) return []
    const lo = have[0]
    let hi = have[have.length - 1]
    const sortedSeasons = [...seasons].sort((a, b) => a.season - b.season)
    const curIdx = sortedSeasons.findIndex((s) => s.season === currentSeasonObj.season)
    const isLastSeason = curIdx === sortedSeasons.length - 1
    // 下一季的起始集号（若为绝对集号连续编号，本季绝不可越界到下一季）
    const nextSeason = curIdx >= 0 && curIdx + 1 < sortedSeasons.length ? sortedSeasons[curIdx + 1] : null
    const nextSeasonLo = nextSeason && nextSeason.eps.length > 0 && nextSeason.eps[0] > hi ? nextSeason.eps[0] : null
    const maxAllowedHi = nextSeasonLo != null ? nextSeasonLo - 1 : Infinity

    const epQb = matchedSub?.ep_qb || {}
    const subSeasonOk =
      matchedSub && (matchedSub.target.season == null || matchedSub.target.season === currentSeasonObj.season)

    const extraEps: number[] = []
    if (subSeasonOk) {
      for (const k of Object.keys(epQb)) {
        const n = Number(k)
        if (n <= 0 || n < lo || n > maxAllowedHi) continue
        // 非末季只显示落在 [lo..hi] 内的补缺集；末季才向后延伸显示最新追更集
        if (n <= hi || (isLastSeason && n <= hi + 50)) {
          extraEps.push(n)
          if (n > hi) hi = n
        }
      }
      if (isLastSeason && matchedSub.target.total_episodes && matchedSub.target.total_episodes > hi) {
        const tot = Math.min(matchedSub.target.total_episodes, maxAllowedHi)
        if (tot - lo <= 300 && tot > hi) hi = tot
      }
    }

    if (hi - lo > 600) {
      return Array.from(new Set([...have, ...extraEps])).sort((a, b) => a - b)
    }
    const out: number[] = []
    for (let e = lo; e <= hi; e++) out.push(e)
    return out
  }, [currentSeasonObj, seasons, matchedSub])

  const missingInSeason = useMemo(() => {
    if (!currentSeasonObj || seasonGridEps.length === 0) return []
    const have = new Set(currentSeasonObj.eps)
    return seasonGridEps.filter((e) => !have.has(e))
  }, [currentSeasonObj, seasonGridEps])

  const seasonLabel = (s: number) => (s === 0 ? '特别篇 S00' : `第 ${s} 季`)

  const copyPath = async (p: string) => {
    const ok = await copyTextSafe(p)
    if (ok) toast.success('已复制到剪贴板')
    else toast.info(p)
  }

  const defaultTvEp = useMemo(() => {
    if (group?.kind !== 'tv') return null
    if (currentSeasonObj && currentSeasonObj.eps.length > 0) {
      return { season: currentSeasonObj.season, episode: currentSeasonObj.eps[0] }
    }
    if (eps.length > 0) {
      return { season: 1, episode: eps[0] }
    }
    return null
  }, [group?.kind, currentSeasonObj, eps])

  // 打开详情弹窗或切季时后台预取当前默认直链，保证 iOS Safari 点「复制直链」可在同步点击栈内一次成功
  useEffect(() => {
    if (!group?.jf_id) return
    if (group.kind === 'tv' && defaultTvEp) {
      const defEpId = seasons.find((s) => s.season === defaultTvEp.season)?.ep_ids?.[String(defaultTvEp.episode)]
      void prefetchPlayUrl(
        defEpId
          ? { kind: 'jf', id: defEpId }
          : { kind: 'jf', id: group.jf_id, season: defaultTvEp.season, episode: defaultTvEp.episode },
      )
    } else {
      void prefetchPlayUrl({ kind: 'jf', id: group.jf_id })
    }
  }, [group?.jf_id, group?.kind, defaultTvEp, seasons])

  const formatEpLabel = (s: number, e: number) =>
    `S${String(s).padStart(2, '0')}E${String(e).padStart(2, '0')}`

  const playTarget = async (opts?: {
    season?: number
    episode?: number
    forceCopy?: boolean
    quality?: StreamQualityId
  }) => {
    if (!group) return
    const quality: StreamQualityId = opts?.quality || 'original'
    const qLabel = qualityLabelOf(quality)
    const hasEp = opts?.season != null && opts?.episode != null
    const season = opts?.season
    const episode = opts?.episode
    const epLabel = hasEp ? formatEpLabel(season!, episode!) : ''
    const epJfId = hasEp
      ? seasons.find((s) => s.season === season)?.ep_ids?.[String(episode)]
      : undefined

    // 网页 / Jellyfin / Emby 模式：直接打开媒体服务器对应影片或具体单集页面（强制复制直链时不拦截）
    if (!opts?.forceCopy && extPlayer === 'web') {
      const url = jfOpenUrl({
        jfId: epJfId || group.jf_id,
        title: group.title,
        year: group.year,
        tmdbId: group.tmdb_id,
        kind: group.tmk || group.kind,
        path: items[0]?.target,
      })
      window.open(url, '_blank', 'noopener,noreferrer')
      return
    }

    // 外部播放器模式 / 复制直链
    if (!group.jf_id) {
      toast.error(`该影片尚未被 ${mediaName} 索引，暂无法生成直链`)
      return
    }
    const buildTarget = (): { kind: 'jf'; id: string; season?: number; episode?: number; title?: string } => {
      if (hasEp) {
        return epJfId
          ? { kind: 'jf', id: epJfId, title: `${group.title} ${epLabel}` }
          : { kind: 'jf', id: group.jf_id!, season, episode, title: `${group.title} ${epLabel}` }
      }
      if (group.kind === 'tv' && defaultTvEp) {
        const defEpId = seasons.find((s) => s.season === defaultTvEp.season)?.ep_ids?.[String(defaultTvEp.episode)]
        const defLbl = formatEpLabel(defaultTvEp.season, defaultTvEp.episode)
        return defEpId
          ? { kind: 'jf', id: defEpId, title: `${group.title} ${defLbl}` }
          : { kind: 'jf', id: group.jf_id!, season: defaultTvEp.season, episode: defaultTvEp.episode, title: `${group.title} ${defLbl}` }
      }
      return { kind: 'jf', id: group.jf_id!, title: group.title }
    }

    const playHint = hasEp
      ? `${epLabel}${quality !== 'original' ? ` · ${qLabel}` : ''}`
      : group.kind === 'tv' && defaultTvEp
        ? `${formatEpLabel(defaultTvEp.season, defaultTvEp.episode)} · ${qLabel}`
        : qLabel

    // iOS Safari 同步快速路径：若直链已预取，直接在点击事件同步栈内按清晰度重写并复制（零 await）
    const target = buildTarget()
    if (opts?.forceCopy || extPlayer === 'copy_url') {
      const cachedUrl = getCachedPlayUrl(target)
      if (cachedUrl) {
        const finalUrl = applyQualityToPlayUrl(cachedUrl, quality)
        const ok = copyTextSync(finalUrl)
        if (!hasEp && ok) {
          setCopiedUrlOk(true)
          window.setTimeout(() => setCopiedUrlOk(false), 2000)
        }
        toast.success(
          ok
            ? `已复制 ${playHint} 视频直链，可粘贴至任意播放器打开`
            : `已生成 ${playHint} 视频直链，请点右侧按钮复制`,
          {
            duration: ok ? 4000 : 10000,
            action: {
              label: ok ? '再次复制' : '点此复制',
              onClick: () => {
                const ok2 = copyTextSync(finalUrl)
                if (ok2) toast.success(`已复制 ${qLabel} 视频直链`)
              },
            },
          },
        )
        return
      }
    }

    const lockKey = hasEp ? `${season}-${episode}` : 'main'
    if (playingKey === lockKey) return
    setPlayingKey(lockKey)
    try {
      const res = await launchExternalPlayer(target, opts?.forceCopy ? 'copy_url' : extPlayer)
      if (!res.ok) return toast.error(res.error || '唤起外部播放器失败')
      if (res.player === 'copy_url') {
        const finalUrl = res.url ? applyQualityToPlayUrl(res.url, quality) : ''
        const copiedFinal = finalUrl && quality !== 'original' ? copyTextSync(finalUrl) : Boolean(res.copied)
        if (!hasEp && copiedFinal) {
          setCopiedUrlOk(true)
          window.setTimeout(() => setCopiedUrlOk(false), 2000)
        }
        toast.success(
          copiedFinal
            ? `已复制 ${playHint} 视频直链，可粘贴至任意播放器打开`
            : `已生成 ${playHint} 视频直链（iOS 需点右侧按钮完成复制）`,
          {
            duration: copiedFinal ? 4000 : 12000,
            action: finalUrl
              ? {
                  label: copiedFinal ? '再次复制' : '点此复制',
                  onClick: () => {
                    const ok2 = copyTextSync(finalUrl)
                    if (ok2) toast.success(`已复制 ${qLabel} 视频直链`)
                    else copyPath(finalUrl)
                  },
                }
              : undefined,
          },
        )
        return
      }
      const subSuffix = res.hasSub ? '（已附带外挂字幕）' : ''
      toast.success(`正在唤起 ${playerDisplayName(res.player)} 播放 ${playHint}${subSuffix}…`, {
        action: res.url
          ? {
              label: '复制直链',
              onClick: () => copyPath(res.url!),
            }
          : undefined,
      })
    } catch (e) {
      toast.error((e as Error).message || '唤起外部播放器失败')
    } finally {
      setPlayingKey(null)
    }
  }

  return (
    <>
    <ModalShell open={!!group} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-3xl">
          <DialogPrimitive.Title className="sr-only">
            {group?.title || '片库详情'}
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">
            已入库影片的剧集、路径与管理操作
          </DialogPrimitive.Description>

          <button
            type="button"
            onClick={onClose}
            aria-label="关闭"
            className="absolute right-4 top-4 z-20 flex h-9 w-9 items-center justify-center rounded-full bg-black/55 text-slate-200 backdrop-blur-md border border-white/15 hover:bg-black/80 hover:text-white cursor-pointer"
          >
            <X className="h-4.5 w-4.5" />
          </button>

          <div className="flex-1 overflow-y-auto p-5 sm:p-7 space-y-6">
            {/* Header with Poster + Metadata */}
            <div className="flex flex-col gap-5 sm:flex-row">
              <div className="h-52 w-36 shrink-0 overflow-hidden rounded-2xl border border-white/15 bg-[#151B2A] shadow-xl">
                {imgSrc ? (
                  <img src={imgSrc} alt={group?.title} className="h-full w-full object-cover" />
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-slate-600">
                    <Film className="h-9 w-9" />
                  </div>
                )}
              </div>

              <div className="min-w-0 flex-1 space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="primary">{KIND_NAME[group?.kind || 'other'] || group?.kind}</Badge>
                  {group?.year && <Badge variant="muted">{group.year}</Badge>}
                  {group?.source === 'jellyfin' && <Badge variant="ok">Jellyfin 实时</Badge>}
                  {(det?.vote ?? group?.vote) != null && Number(det?.vote ?? group?.vote) > 0 && (
                    <span className="tnum inline-flex items-center gap-1 text-xs font-semibold text-amber-300">
                      <Star className="h-3.5 w-3.5 fill-amber-400 text-amber-400" />
                      {Number(det?.vote ?? group?.vote).toFixed(1)}
                    </span>
                  )}
                  {(group?.disks || []).map((dk) => (
                    <Badge key={dk} variant="default">
                      <HardDrive className="h-3 w-3 text-slate-400" />
                      {dk.toUpperCase()}
                    </Badge>
                  ))}
                  {group?.failed ? <Badge variant="danger">{group.failed} 处异常</Badge> : null}
                </div>

                <h2 className="text-xl font-bold tracking-tight text-white sm:text-2xl break-words">
                  {group?.title}
                </h2>

                <div className="tnum flex flex-wrap items-center gap-3 text-xs text-slate-400">
                  <span>共 {group?.files || 0} 个媒体文件</span>
                  <span>·</span>
                  <span>{group?.count || items.length} 条入库源</span>
                  {seasons.length > 0 ? (
                    <>
                      <span>·</span>
                      <span className="text-blue-300">
                        共 {seasons.length} 季 · 已收录 {totalEps} 集
                      </span>
                    </>
                  ) : eps.length > 0 ? (
                    <>
                      <span>·</span>
                      <span className="text-blue-300">已收录 {eps.length} 集（E{eps[0]}–E{eps[eps.length - 1]}）</span>
                    </>
                  ) : null}
                </div>

                {(det?.overview || group?.overview) && (
                  <p className="line-clamp-3 text-xs leading-relaxed text-slate-300">
                    {det?.overview || group?.overview}
                  </p>
                )}

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  {group?.jf_id && extPlayer !== 'web' ? (
                    <div className="inline-flex items-center">
                      <Button
                        size="default"
                        disabled={playingKey === 'main'}
                        onClick={() => void playTarget()}
                        className="rounded-r-none"
                      >
                        {playingKey === 'main' ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Play className="h-4 w-4 fill-current" />
                        )}
                        {group.kind === 'tv' && defaultTvEp
                          ? `用 ${playerDisplayName(extPlayer)} 播放 ${formatEpLabel(defaultTvEp.season, defaultTvEp.episode)}`
                          : `用 ${playerDisplayName(extPlayer)} 播放`}
                      </Button>
                      <PlayerPicker variant="split" />
                    </div>
                  ) : jellyfinUrl && group ? (
                    <div className="inline-flex items-center">
                      <Button asChild size="default" className="rounded-r-none">
                        <a
                          href={jfOpenUrl({
                            jfId: group.jf_id,
                            title: group.title,
                            year: group.year,
                            tmdbId: group.tmdb_id,
                            kind: group.tmk || group.kind,
                            path: items[0]?.target,
                          })}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          <ExternalLink className="h-4 w-4" />
                          在 {mediaName} 中播放
                        </a>
                      </Button>
                      <PlayerPicker variant="split" />
                    </div>
                  ) : (
                    <PlayerPicker variant="button" />
                  )}
                  {group?.jf_id && (
                    <CopyStreamLinkButton
                      sourceHints={[...items.flatMap((it) => [it.src, it.target]), group.title]}
                      loading={playingKey === 'main'}
                      copied={copiedUrlOk}
                      title={
                        group.kind === 'tv' && defaultTvEp
                          ? `复制 ${formatEpLabel(defaultTvEp.season, defaultTvEp.episode)} 原画直链，或点右侧箭头选择清晰度`
                          : '复制原画直链，或点右侧箭头选择清晰度'
                      }
                      onCopy={(q) => void playTarget({ forceCopy: true, quality: q })}
                    />
                  )}
                  <Button
                    variant="secondary"
                    size="default"
                    onClick={() => {
                      onClose()
                      const sp = new URLSearchParams({ q: group?.title || '' })
                      if (group?.tmdb_id) {
                        sp.set('tmdb_id', String(group.tmdb_id))
                        sp.set('kind', group.kind === 'tv' || group.tmk === 'tv' ? 'tv' : 'movie')
                      }
                      navigate(`/search?${sp.toString()}`)
                    }}
                  >
                    <Search className="h-4 w-4" />
                    搜新集 / 洗版
                  </Button>
                  {group && group.kind !== 'adult' && (
                    <Button
                      variant={matchedSub ? 'secondary' : 'outline'}
                      size="default"
                      className={
                        matchedSub
                          ? 'text-emerald-300 border-emerald-500/35'
                          : 'border-blue-500/40 text-blue-200 hover:bg-blue-500/15'
                      }
                      onClick={() => setSubDrawerOpen(true)}
                    >
                      {matchedSub ? (
                        <>
                          <Check className="h-4 w-4" />
                          已订阅 ✓
                        </>
                      ) : (
                        <>
                          <BellRing className="h-4 w-4" />
                          <Plus className="h-3.5 w-3.5 -ml-1" />
                          订阅
                        </>
                      )}
                    </Button>
                  )}
                </div>
              </div>
            </div>

            {/* Season & Episode Pills Preview */}
            {seasons.length > 0 && currentSeasonObj ? (
              <div className="space-y-3 border-t border-white/[0.07] pt-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                      分季剧集清单（共 {seasons.length} 季 · {totalEps} 集）
                    </h3>
                    <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16] p-0.5 text-[11px]">
                      <button
                        type="button"
                        onClick={() => setEpClickMode('play')}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium transition-colors cursor-pointer ${
                          epClickMode === 'play' ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        <Play className="h-2.5 w-2.5" />
                        点集播放
                      </button>
                      <button
                        type="button"
                        onClick={() => setEpClickMode('copy')}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium transition-colors cursor-pointer ${
                          epClickMode === 'copy' ? 'bg-sky-600 text-white' : 'text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        <Link2 className="h-2.5 w-2.5" />
                        点集复制直链
                      </button>
                    </div>
                    {epClickMode === 'play' ? (
                      <PlayerPicker variant="inline" />
                    ) : (
                      <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16] p-0.5 text-[11px]">
                        {getAvailableQualities(
                          inferSourceHeight([...items.flatMap((it) => [it.src, it.target]), group?.title]),
                        ).map((opt) => (
                          <button
                            key={opt.id}
                            type="button"
                            onClick={() => setEpCopyQuality(opt.id)}
                            className={`rounded-md px-2 py-0.5 font-medium transition-colors cursor-pointer ${
                              epCopyQuality === opt.id
                                ? 'bg-sky-600/80 text-white'
                                : 'text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            {opt.shortLabel}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  {missingInSeason.length > 0 && (
                    <span className="tnum rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-300">
                      本季缺 {missingInSeason.length} 集：
                      {missingInSeason
                        .slice(0, 6)
                        .map((e) => `E${String(e).padStart(2, '0')}`)
                        .join('、')}
                      {missingInSeason.length > 6 ? '…' : ''}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {seasons.map((s) => {
                    const active = s.season === currentSeasonObj.season
                    return (
                      <button
                        key={s.season}
                        type="button"
                        onClick={() => setActiveSeason(s.season)}
                        className={`tnum rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                          active
                            ? 'border-blue-400/50 bg-blue-500/20 text-blue-200'
                            : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:bg-white/[0.08] hover:text-slate-200'
                        }`}
                      >
                        {seasonLabel(s.season)} <span className="opacity-75">({s.count})</span>
                      </button>
                    )
                  })}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                  <div className="flex flex-wrap items-center gap-3">
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2.5 w-2.5 rounded-sm bg-emerald-500/75" /> 已入库（点播）
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2.5 w-2.5 rounded-sm bg-amber-500/75" /> 下载中 / 待入库
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2.5 w-2.5 rounded-sm border border-dashed border-blue-400/60 bg-blue-500/10" /> 缺集（点击搜种）
                    </span>
                  </div>
                </div>

                <div className="grid max-h-52 grid-cols-6 gap-1.5 overflow-y-auto pr-1 sm:grid-cols-10">
                  {(() => {
                    const haveSet = new Set(currentSeasonObj.eps)
                    const subSeasonOk =
                      matchedSub &&
                      (matchedSub.target.season == null || matchedSub.target.season === currentSeasonObj.season)
                    return seasonGridEps.map((e) => {
                      const epKey = `${currentSeasonObj.season}-${e}`
                      const epLbl = formatEpLabel(currentSeasonObj.season, e)
                      const busy = playingKey === epKey
                      const inLib = haveSet.has(e)
                      const qinfo = !inLib && subSeasonOk ? matchedSub?.ep_qb?.[String(e)] : undefined

                      if (inLib) {
                        return (
                          <button
                            key={epKey}
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              void playTarget({
                                season: currentSeasonObj.season,
                                episode: e,
                                forceCopy: epClickMode === 'copy',
                                quality: epClickMode === 'copy' ? epCopyQuality : 'original',
                              })
                            }
                            title={
                              epClickMode === 'copy'
                                ? `已入库 · 点击复制 ${epLbl} ${qualityLabelOf(epCopyQuality)}视频直链`
                                : `已入库 · 用 ${extPlayer === 'web' ? mediaName : playerDisplayName(extPlayer)} 播放 ${epLbl}`
                            }
                            className="tnum group rounded-lg border border-emerald-500/40 bg-emerald-500/18 px-1.5 py-1.5 text-center text-xs font-medium text-emerald-200 transition-all hover:border-emerald-400/70 hover:bg-emerald-500/30 active:scale-95 cursor-pointer disabled:opacity-60"
                          >
                            <div className="flex items-center justify-center gap-0.5">
                              {busy ? (
                                <Loader2 className="h-2.5 w-2.5 animate-spin text-emerald-300" />
                              ) : (
                                <Play className="h-2.5 w-2.5 opacity-60 group-hover:opacity-100 group-hover:fill-current" />
                              )}
                              <span>{String(e).padStart(2, '0')}</span>
                            </div>
                            <div className="mt-0.5 text-[9px] opacity-80">已入库</div>
                          </button>
                        )
                      }

                      if (qinfo) {
                        const cls =
                          qinfo.status === 'error'
                            ? 'border-rose-500/50 bg-rose-500/20 text-rose-200 hover:bg-rose-500/30'
                            : qinfo.status === 'pending_organize'
                              ? 'border-cyan-500/45 bg-cyan-500/18 text-cyan-200 hover:bg-cyan-500/28'
                              : qinfo.status === 'paused' || qinfo.status === 'stalled'
                                ? 'border-orange-500/45 bg-orange-500/15 text-orange-200 hover:bg-orange-500/25'
                                : 'border-amber-500/45 bg-amber-500/18 text-amber-200 hover:bg-amber-500/28'
                        return (
                          <button
                            key={epKey}
                            type="button"
                            onClick={() => {
                              toast.info(`${epLbl} ${qinfo.label}，入库后即可播放`)
                              onClose()
                              setDownloadsOpen(true)
                            }}
                            title={`${epLbl} · ${qinfo.label}（点击查看下载队列）`}
                            className={`tnum rounded-lg border px-1.5 py-1.5 text-center text-xs font-medium transition-all cursor-pointer ${cls}`}
                          >
                            <div>{String(e).padStart(2, '0')}</div>
                            <div className="mt-0.5 text-[9px] truncate opacity-90">{qinfo.label}</div>
                          </button>
                        )
                      }

                      return (
                        <button
                          key={epKey}
                          type="button"
                          onClick={() => {
                            onClose()
                            const sp = new URLSearchParams({ q: `${group?.title || ''} ${e}` })
                            if (group?.tmdb_id) {
                              sp.set('tmdb_id', String(group.tmdb_id))
                              sp.set('kind', 'tv')
                            }
                            navigate(`/search?${sp.toString()}`)
                          }}
                          title={`${epLbl} 缺集 · 点击前往搜片页搜这一集`}
                          className="tnum rounded-lg border border-dashed border-blue-500/35 bg-blue-500/[0.06] px-1.5 py-1.5 text-center text-xs font-medium text-blue-300/80 transition-all hover:border-blue-400/70 hover:bg-blue-500/20 hover:text-white cursor-pointer"
                        >
                          <div>{String(e).padStart(2, '0')}</div>
                          <div className="mt-0.5 text-[9px] opacity-75">缺集</div>
                        </button>
                      )
                    })
                  })()}
                </div>
              </div>
            ) : eps.length > 0 ? (
              <div className="space-y-2 border-t border-white/[0.07] pt-4">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                    已入库集号 ({eps.length})
                  </h3>
                  <span className="text-[11px] text-slate-500">· 点击集数播放</span>
                  <PlayerPicker variant="inline" />
                </div>
                <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto pr-1">
                  {eps.map((e) => {
                    const epKey = `1-${e}`
                    const busy = playingKey === epKey
                    return (
                      <button
                        key={e}
                        type="button"
                        disabled={busy}
                        onClick={() => void playTarget({ season: 1, episode: e })}
                        title={`用 ${extPlayer === 'web' ? 'Jellyfin' : playerDisplayName(extPlayer)} 播放 E${String(e).padStart(2, '0')}`}
                        className="tnum group inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-300 transition-colors hover:border-blue-400/60 hover:bg-blue-500/20 hover:text-white active:scale-95 cursor-pointer disabled:opacity-60"
                      >
                        {busy ? (
                          <Loader2 className="h-2.5 w-2.5 animate-spin text-blue-300" />
                        ) : (
                          <Play className="h-2.5 w-2.5 text-slate-500 group-hover:text-blue-300 group-hover:fill-blue-300" />
                        )}
                        E{String(e).padStart(2, '0')}
                      </button>
                    )
                  })}
                </div>
              </div>
            ) : null}

            {/* Underlying Entries */}
            <div className="space-y-2.5 border-t border-white/[0.07] pt-4">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                入库源记录 ({items.length})
              </h3>
              <div className="space-y-2">
                {items.map((it, idx) => {
                  const isThisRefresh = refreshMut.isPending && refreshMut.variables === it.src
                  const isThisDel = Boolean(deletingSrcs[it.src])
                  return (
                  <div
                    key={`${it.src}-${idx}`}
                    className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3.5 space-y-2"
                  >
                    <p className="text-xs font-medium text-slate-100 break-all">
                      {it.src}
                      {(() => {
                        const st = subStatusQ.data?.[it.src]
                        if (!st) return null
                        const state = st.state || (st.has_zh ? 'has_zh' : 'no_zh')
                        const zhFiles = st.zh_files || 0
                        const totalFiles = st.files || 0
                        if (state === 'has_zh')
                          return <Badge variant="ok" className="ml-2">已有中字{totalFiles > 1 ? ` (${zhFiles}/${totalFiles})` : ''}</Badge>
                        if (st.native_zh)
                          return (
                            <Badge variant="ok" className="ml-2" title="已识别为内嵌硬字幕或国语原声，无需外挂字幕">
                              {st.native_zh}
                            </Badge>
                          )
                        if (state === 'partial_zh') {
                          const miss = st.missing_eps || []
                          const missHint =
                            miss.length > 0
                              ? `缺 ${miss.slice(0, 4).join('、')}${miss.length > 4 ? ` 等 ${st.missing_count || miss.length} 集` : ''}`
                              : ''
                          return (
                            <span className="ml-2 inline-flex flex-wrap items-center gap-1.5" title={miss.length ? `缺字幕：${miss.join('、')}` : undefined}>
                              <Badge variant="warn">部分中字 ({zhFiles}/{totalFiles})</Badge>
                              {missHint && <span className="text-[10px] font-normal text-amber-300/85">{missHint}</span>}
                            </span>
                          )
                        }
                        if (state === 'pending_scan')
                          return (
                            <span className="ml-2 inline-flex items-center gap-1">
                              <Badge variant="muted">待扫描 ({(st.probed_files || 0)}/{totalFiles})</Badge>
                              <button
                                type="button"
                                className="inline-flex items-center gap-0.5 rounded-md border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-slate-400 hover:bg-white/10 hover:text-slate-200 cursor-pointer"
                                disabled={isThisRefresh}
                                onClick={(e) => { e.stopPropagation(); refreshMut.mutate(it.src) }}
                              >
                                <RefreshCw className={`h-2.5 w-2.5 ${isThisRefresh ? 'animate-spin' : ''}`} />
                                刷新
                              </button>
                            </span>
                          )
                        // no_zh: 确认无中字（已全部探测完）
                        return null
                      })()}
                    </p>
                    {(it.host || it.target) && (
                      <p className="font-mono text-[11px] text-slate-500 break-all">
                        {it.host || it.target}
                      </p>
                    )}
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      {(it.host || it.target) && (
                        <Button
                          size="xs"
                          variant="secondary"
                          onClick={() => copyPath(it.host || it.target || '')}
                        >
                          <Copy className="h-3 w-3" />
                          复制路径
                        </Button>
                      )}
                      {!it.manual && group?.kind !== 'adult' && (
                        <Button
                          size="xs"
                          variant="secondary"
                          onClick={() => setMatchSrc(it.src)}
                        >
                          <RefreshCw className="h-3 w-3" />
                          手动识别
                        </Button>
                      )}
                      {!it.manual && group?.kind !== 'adult' && (
                        <Button
                          size="xs"
                          variant="secondary"
                          onClick={() => setSubSrc(it.src)}
                        >
                          <Captions className="h-3 w-3" />
                          字幕管理
                        </Button>
                      )}
                      {!it.manual ? (
                        <Button
                          size="xs"
                          variant="danger"
                          disabled={isThisDel}
                          onClick={() => setDelSrcTarget(it.src)}
                        >
                          <Trash2 className="h-3 w-3" />
                          删除
                        </Button>
                      ) : (
                        <Badge variant="muted">磁盘直扫 / 手动放入</Badge>
                      )}
                    </div>
                  </div>
                  )
                })}
              </div>
            </div>
          </div>
    </ModalShell>

    <ConfirmDialog
      open={!!delSrcTarget}
      onOpenChange={(o) => {
        if (!o) setDelSrcTarget(null)
      }}
      title="删除入库项"
      description={
        delSrcTarget
          ? `确认删除「${delSrcTarget}」？将同步删除媒体库硬链接及关联下载源（不可撤销）。`
          : ''
      }
      tone="danger"
      icon={<Trash2 className="h-5 w-5 text-red-400" />}
      confirmLabel="后台删除"
      pending={false}
      onConfirm={() => {
        if (!delSrcTarget) return
        startBackgroundDelete(delSrcTarget)
      }}
    />
    <ManualMatchModal
      src={matchSrc}
      defaultTitle={group?.title || ''}
      defaultKind={group?.kind === 'tv' || group?.tmk === 'tv' ? 'tv' : 'movie'}
      onClose={() => setMatchSrc(null)}
    />

    <SubtitlePickerModal
      src={subSrc}
      defaultTitle={group?.title || ''}
      onClose={() => setSubSrc(null)}
    />

    <SubFormDrawer
      open={subDrawerOpen}
      onClose={() => setSubDrawerOpen(false)}
      editing={matchedSub}
      prefill={
        group
          ? {
              tmdb_id: group.tmdb_id,
              type: group.kind === 'tv' || group.tmk === 'tv' ? 'tv' : 'movie',
              title: group.title || '',
              year: group.year || det?.year || '',
              season: null,
              poster: group.poster || group.cover || '',
            }
          : null
      }
      onSaved={() => {
        qc.invalidateQueries({ queryKey: ['subs'] })
        qc.invalidateQueries({ queryKey: ['sub-status'] })
      }}
    />
    </>
  )
}
