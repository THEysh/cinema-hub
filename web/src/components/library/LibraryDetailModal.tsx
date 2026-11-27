import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  Copy,
  ExternalLink,
  Film,
  HardDrive,
  RefreshCw,
  Search,
  Smartphone,
  Star,
  Trash2,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, apiUrl, jfOpenUrl, type LibraryGroup } from '@/lib/api'
import { launchExternalPlayer, playerDisplayName, useExternalPlayer } from '@/lib/player'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ModalShell } from '@/components/ui/ModalShell'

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
  const [extPlayer] = useExternalPlayer()

  const detailQ = useQuery({
    queryKey: ['lib-detail', group?.tmk, group?.tmdb_id],
    queryFn: () => api.libraryDetail(group!.tmk || 'movie', group!.tmdb_id!),
    enabled: !!group && !!group.tmdb_id && /^\d+$/.test(group.tmdb_id),
    staleTime: 300_000,
  })

  const reidMut = useMutation({
    mutationFn: (src: string) => api.reidentify(src),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '重新识别失败')
      toast.success(res.msg || '已重新识别并更新元数据')
      qc.invalidateQueries({ queryKey: ['library'] })
    },
    onError: (err: Error) => toast.error(err.message || '重新识别失败'),
  })

  const delMut = useMutation({
    mutationFn: (src: string) => api.deleteLibraryEntry(src),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '删除失败')
      toast.success(res.msg || '已删除入库项')
      qc.invalidateQueries({ queryKey: ['library'] })
      onClose()
    },
    onError: (err: Error) => toast.error(err.message || '删除失败'),
  })

  const imgSrc = group?.poster
    ? apiUrl(group.poster)
    : group?.cover
      ? apiUrl(group.cover)
      : ''

  const eps = group?.eps || []
  const items = group?.items || []
  const det = detailQ.data

  const copyPath = async (p: string) => {
    try {
      await navigator.clipboard.writeText(p)
      toast.success('已复制路径')
    } catch {
      toast.info(p)
    }
  }

  return (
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
                  {eps.length > 0 && (
                    <>
                      <span>·</span>
                      <span className="text-blue-300">已收录 {eps.length} 集（E{eps[0]}–E{eps[eps.length - 1]}）</span>
                    </>
                  )}
                </div>

                {(det?.overview || group?.overview) && (
                  <p className="line-clamp-3 text-xs leading-relaxed text-slate-300">
                    {det?.overview || group?.overview}
                  </p>
                )}

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  {jellyfinUrl && group && (
                    <Button asChild size="default">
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
                        在 Jellyfin 中播放
                      </a>
                    </Button>
                  )}
                  {group?.jf_id && extPlayer !== 'web' && (group.kind === 'movies' || extPlayer === 'streamyfin') && (
                    <Button
                      variant="secondary"
                      size="default"
                      onClick={async () => {
                        try {
                          const res = await launchExternalPlayer(
                            { kind: 'jf', id: group.jf_id!, title: group.title },
                            extPlayer,
                          )
                          if (!res.ok) return toast.error(res.error || '唤起外部播放器失败')
                          if (res.player === 'streamyfin') {
                            toast.success(
                              res.copiedTitle
                                ? `正在唤起 Streamyfin（已复制片名「${group.title}」便于直搜）`
                                : '正在唤起 Streamyfin…',
                            )
                          } else {
                            toast.success(`正在唤起 ${playerDisplayName(res.player)} 播原画…`)
                          }
                        } catch (e) {
                          toast.error((e as Error).message || '唤起外部播放器失败')
                        }
                      }}
                    >
                      <Smartphone className="h-4 w-4 text-sky-400" />
                      {extPlayer === 'streamyfin' ? '在 Streamyfin 中打开' : `用 ${playerDisplayName(extPlayer)} 播原画`}
                    </Button>
                  )}
                  <Button
                    variant="secondary"
                    size="default"
                    onClick={() => {
                      onClose()
                      navigate(`/search?q=${encodeURIComponent(group?.title || '')}`)
                    }}
                  >
                    <Search className="h-4 w-4" />
                    搜新集 / 洗版
                  </Button>
                </div>
              </div>
            </div>

            {/* Episode Pills Preview */}
            {eps.length > 0 && (
              <div className="space-y-2 border-t border-white/[0.07] pt-4">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                  已入库集号 ({eps.length})
                </h3>
                <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto pr-1">
                  {eps.map((e) => (
                    <span
                      key={e}
                      className="tnum rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-300"
                    >
                      E{String(e).padStart(2, '0')}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* Underlying Entries */}
            <div className="space-y-2.5 border-t border-white/[0.07] pt-4">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                入库源记录 ({items.length})
              </h3>
              <div className="space-y-2">
                {items.map((it, idx) => (
                  <div
                    key={`${it.src}-${idx}`}
                    className="rounded-xl border border-white/[0.07] bg-white/[0.025] p-3.5 space-y-2"
                  >
                    <p className="text-xs font-medium text-slate-100 break-all">{it.src}</p>
                    {(it.host || it.target) && (
                      <p className="font-mono text-[11px] text-slate-500 break-all">
                        {it.host || it.target}
                      </p>
                    )}
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      {(it.host || it.target) && (
                        <Button
                          size="xs"
                          variant="ghost"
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
                          disabled={reidMut.isPending}
                          onClick={() => reidMut.mutate(it.src)}
                        >
                          <RefreshCw className="h-3 w-3" />
                          重新识别
                        </Button>
                      )}
                      {!it.manual ? (
                        <Button
                          size="xs"
                          variant="danger"
                          disabled={delMut.isPending}
                          onClick={() => {
                            if (confirm(`确认删除「${it.src}」？（会同步删除媒体库硬链接及关联下载源）`)) {
                              delMut.mutate(it.src)
                            }
                          }}
                        >
                          <Trash2 className="h-3 w-3" />
                          删除
                        </Button>
                      ) : (
                        <Badge variant="muted">磁盘直扫 / 手动放入</Badge>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
    </ModalShell>
  )
}
