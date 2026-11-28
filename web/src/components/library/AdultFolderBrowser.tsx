import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  File,
  FileVideo,
  Film,
  Folder,
  Image as ImageIcon,
  Loader2,
  Maximize2,
  Minimize2,
  Play,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Smartphone,
  Sparkles,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  apiUrl,
  jfOpenUrl,
  type AdultFsFolder,
  type AdultFsImage,
  type AdultFsVideo,
} from '@/lib/api'
import { launchExternalPlayer, playerDisplayName, useExternalPlayer } from '@/lib/player'
import { cn, fmtBytes } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { ModalShell } from '@/components/ui/ModalShell'

interface AdultFolderBrowserProps {
  searchQuery: string
  jellyfinUrl?: string
}

const IMAGE_PAGE_SIZE = 60

function MediaCover({
  src,
  alt,
  isFrame,
  fallback,
  className,
}: {
  src?: string
  alt: string
  isFrame?: boolean
  fallback: React.ReactNode
  className?: string
}) {
  const [status, setStatus] = useState<'loading' | 'ok' | 'err'>(src ? 'loading' : 'err')

  useEffect(() => {
    setStatus(src ? 'loading' : 'err')
  }, [src])

  if (!src || status === 'err') {
    return (
      <div className={cn('flex h-full w-full items-center justify-center bg-[#0B0E16]', className)}>
        {fallback}
      </div>
    )
  }

  return (
    <div className={cn('relative h-full w-full overflow-hidden bg-[#0B0E16]', className)}>
      {status === 'loading' && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-[#0E1320] text-[10px] text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin text-rose-400/70" />
          {isFrame && <span>截帧中…</span>}
        </div>
      )}
      <img
        src={apiUrl(src)}
        alt={alt}
        loading="lazy"
        decoding="async"
        onLoad={() => setStatus('ok')}
        onError={() => setStatus('err')}
        className={cn(
          'h-full w-full object-cover transition-all duration-300',
          status === 'ok' ? 'opacity-100' : 'opacity-0',
        )}
      />
    </div>
  )
}

export function AdultFolderBrowser({ searchQuery, jellyfinUrl }: AdultFolderBrowserProps) {
  const [rel, setRel] = useState('')
  const [showAllImages, setShowAllImages] = useState(false)
  const [imgLimit, setImgLimit] = useState(IMAGE_PAGE_SIZE)
  const [extPlayer] = useExternalPlayer()
  const touchStartX = useRef<number | null>(null)
  const touchStartY = useRef<number | null>(null)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const videoWrapRef = useRef<HTMLDivElement | null>(null)

  // Viewers & Video Fullscreen / Rotation state
  const [activeVideoIdx, setActiveVideoIdx] = useState<number | null>(null)
  const [activeImageIdx, setActiveImageIdx] = useState<number | null>(null)
  const [rotation, setRotation] = useState<0 | 90 | 180 | 270>(0)
  const [immersive, setImmersive] = useState(false)
  const [playbackRate, setPlaybackRate] = useState<number>(1)

  const openInExternalPlayer = async (videoRel: string, title?: string) => {
    try {
      const targetPlayer = extPlayer === 'web' ? 'infuse' : extPlayer
      const res = await launchExternalPlayer({ kind: 'adult', rel: videoRel, title }, targetPlayer)
      if (!res.ok) {
        toast.error(res.error || '唤起外部播放器失败')
        return
      }
      if (res.player === 'streamyfin') {
        toast.success(
          res.copiedTitle
            ? `正在唤起 Streamyfin（已复制「${title}」便于搜索）`
            : '正在唤起 Streamyfin…',
        )
      } else {
        toast.success(`正在唤起 ${playerDisplayName(res.player)} 播放…`)
      }
    } catch (e) {
      toast.error((e as Error).message || '唤起外部播放器失败')
    }
  }

  const seekVideoBy = (deltaSec: number) => {
    const v = videoRef.current
    if (!v || !Number.isFinite(v.duration)) return
    v.currentTime = Math.max(0, Math.min(v.duration, v.currentTime + deltaSec))
  }

  const cyclePlaybackRate = () => {
    const steps = [1, 1.25, 1.5, 2]
    const next = steps[(steps.indexOf(playbackRate) + 1) % steps.length]
    setPlaybackRate(next)
    if (videoRef.current) videoRef.current.playbackRate = next
  }

  const rotateVideo = () => {
    setRotation((prev) => {
      const next = ((prev + 90) % 360) as 0 | 90 | 180 | 270
      // 横屏旋转（90° / 270°）时自动进入全视口影院态，即使 iPhone 开着竖屏锁定也能直接横屏铺满！
      if (next === 90 || next === 270) {
        setImmersive(true)
      }
      return next
    })
  }

  const enterNativeFullscreen = async () => {
    const v = videoRef.current as (HTMLVideoElement & {
      webkitEnterFullscreen?: () => void
      webkitRequestFullscreen?: () => void
    }) | null
    const wrap = videoWrapRef.current as (HTMLDivElement & {
      webkitRequestFullscreen?: () => Promise<void>
    }) | null
    try {
      // iPhone Safari 必须调用 video.webkitEnterFullscreen() 才能唤起系统原生全屏（支持自动/手动旋屏 + 画中画 + AirPlay）
      if (v && typeof v.webkitEnterFullscreen === 'function') {
        v.webkitEnterFullscreen()
        return
      }
      if (document.fullscreenElement) {
        await document.exitFullscreen()
        return
      }
      if (wrap && typeof wrap.requestFullscreen === 'function') {
        await wrap.requestFullscreen()
        return
      }
      if (v && typeof v.requestFullscreen === 'function') {
        await v.requestFullscreen()
        return
      }
    } catch {
      // fall back to full-viewport theater mode
    }
    setImmersive((x) => !x)
  }

  // Explicit iOS WebKit / AVFoundation teardown:
  // Removing a <video> node without pause + removeAttribute('src') + load() leaks native
  // AVPlayer/AudioQueue pipelines on iOS until hitting the ~16-context ceiling (all videos go silent).
  const releaseVideo = () => {
    const v = videoRef.current
    if (!v) return
    try {
      v.pause()
      v.removeAttribute('src')
      v.load()
    } catch {
      // ignore
    }
  }

  const closeVideoModal = () => {
    // Tear down synchronously BEFORE React unmounts the <video> node so iOS releases AudioQueue immediately
    releaseVideo()
    setImmersive(false)
    setRotation(0)
    setActiveVideoIdx(null)
  }

  // Reset rotation / immersive / playbackRate when closing or switching video
  useEffect(() => {
    setRotation(0)
    setPlaybackRate(1)
    if (activeVideoIdx === null) {
      setImmersive(false)
    }
  }, [activeVideoIdx])

  // Cleanup on component unmount (e.g. route navigation while modal open)
  useEffect(() => {
    return () => {
      releaseVideo()
    }
  }, [])

  const onSwipeStart = (e: React.TouchEvent) => {
    if (e.touches.length !== 1) return
    touchStartX.current = e.touches[0].clientX
    touchStartY.current = e.touches[0].clientY
  }

  const onSwipeEnd = (e: React.TouchEvent, onPrev: () => void, onNext: () => void) => {
    if (touchStartX.current === null || touchStartY.current === null || !e.changedTouches.length) return
    const dx = e.changedTouches[0].clientX - touchStartX.current
    const dy = e.changedTouches[0].clientY - touchStartY.current
    touchStartX.current = null
    touchStartY.current = null
    if (Math.abs(dx) > 52 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      if (dx > 0) onPrev()
      else onNext()
    }
  }

  const fsQ = useQuery({
    queryKey: ['adult-fs', rel, searchQuery.trim(), showAllImages],
    queryFn: () => api.adultFs(rel, searchQuery.trim(), showAllImages),
    staleTime: 20_000,
    placeholderData: (prev) => prev,
  })

  const data = fsQ.data
  const folders: AdultFsFolder[] = data?.folders || []
  const videos: AdultFsVideo[] = data?.videos || []
  const images: AdultFsImage[] = data?.images || []
  const others = data?.others || []
  const breadcrumbs = data?.breadcrumbs || []
  const hiddenSidecars = data?.hidden_sidecars || 0

  // Reset pagination & viewers when changing directory
  useEffect(() => {
    releaseVideo()
    setImgLimit(IMAGE_PAGE_SIZE)
    setActiveVideoIdx(null)
    setActiveImageIdx(null)
  }, [rel])

  // Keyboard navigation for image Lightbox
  useEffect(() => {
    if (activeImageIdx === null) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setActiveImageIdx(null)
      else if (e.key === 'ArrowLeft') setActiveImageIdx((i) => (i !== null && i > 0 ? i - 1 : i))
      else if (e.key === 'ArrowRight')
        setActiveImageIdx((i) => (i !== null && i < images.length - 1 ? i + 1 : i))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [activeImageIdx, images.length])

  const copyText = async (txt: string) => {
    try {
      await navigator.clipboard.writeText(txt)
      toast.success('已复制路径')
    } catch {
      toast.info(txt)
    }
  }

  const goParent = () => {
    if (!rel) return
    const segs = rel.split('/').filter(Boolean)
    segs.pop()
    setRel(segs.join('/'))
  }

  const activeVideo = activeVideoIdx !== null ? videos[activeVideoIdx] || null : null
  const activeImage = activeImageIdx !== null ? images[activeImageIdx] || null : null
  const visibleImages = images.slice(0, imgLimit)

  // Reuse ONE <video> element across video switches (no key remount) and explicitly
  // flush/reload audio pipeline on iOS WebKit so continuous watching never exhausts AVPlayer/AudioQueue.
  useEffect(() => {
    const v = videoRef.current
    if (!v || !activeVideo?.playable_native) {
      return
    }
    const targetSrc = apiUrl(activeVideo.file_url)
    const onEndFs = () => {
      try {
        v.muted = false
        v.volume = 1
      } catch {
        // ignore
      }
    }
    v.addEventListener('webkitendfullscreen', onEndFs)

    try {
      v.pause()
      v.muted = false
      v.volume = 1
      if (v.getAttribute('src') !== targetSrc) {
        v.setAttribute('src', targetSrc)
      }
      v.load()
      const p = v.play()
      if (p && typeof p.catch === 'function') p.catch(() => {})
    } catch {
      // ignore
    }

    return () => {
      v.removeEventListener('webkitendfullscreen', onEndFs)
      try {
        v.pause()
      } catch {
        // ignore
      }
    }
  }, [activeVideo?.file_url, activeVideo?.playable_native])

  return (
    <div className="space-y-5">
      {/* Breadcrumb & Toolbar */}
      <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-white/[0.08] bg-[#111520]/90 px-3.5 py-2.5 text-xs">
        {rel && (
          <Button size="xs" variant="ghost" onClick={goParent} className="mr-0.5">
            <ArrowLeft className="h-3.5 w-3.5" />
            返回上级
          </Button>
        )}

        <button
          type="button"
          onClick={() => setRel('')}
          className={cn(
            'font-medium transition-colors cursor-pointer',
            rel ? 'text-rose-300 hover:text-rose-200' : 'text-white',
          )}
        >
          /media/adult
        </button>

        {breadcrumbs.map((b, i) => (
          <span key={b.rel} className="inline-flex items-center gap-1">
            <ChevronRight className="h-3.5 w-3.5 text-slate-600" />
            <button
              type="button"
              onClick={() => setRel(b.rel)}
              className={cn(
                'max-w-[240px] truncate transition-colors cursor-pointer',
                i === breadcrumbs.length - 1 ? 'font-medium text-white' : 'text-slate-300 hover:text-white',
              )}
              title={b.name}
            >
              {b.name}
            </button>
          </span>
        ))}

        <div className="ml-auto flex flex-wrap items-center gap-2">
          {hiddenSidecars > 0 || showAllImages ? (
            <button
              type="button"
              onClick={() => setShowAllImages((v) => !v)}
              className={cn(
                'inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] transition-colors cursor-pointer',
                showAllImages
                  ? 'border-rose-400/40 bg-rose-500/15 text-rose-200'
                  : 'border-white/[0.08] bg-white/[0.04] text-slate-400 hover:text-slate-200',
              )}
              title="同名封面图已自动配对到视频卡片上，点击可切换是否单独列出"
            >
              {showAllImages ? <EyeOff className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
              {showAllImages ? '隐藏已配对封面图' : `显示同名封面图 (+${hiddenSidecars})`}
            </button>
          ) : null}

          {data?.host_path && (
            <button
              type="button"
              onClick={() => copyText(data.host_path || '')}
              className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2 py-1 text-[11px] text-slate-400 hover:text-slate-200 cursor-pointer"
              title={`复制当前宿主机目录：${data.host_path}`}
            >
              <Copy className="h-3 w-3" />
              复制目录
            </button>
          )}

          <button
            type="button"
            onClick={() => fsQ.refetch()}
            className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2 py-1 text-[11px] text-slate-400 hover:text-slate-200 cursor-pointer"
            title="刷新目录"
          >
            <RefreshCw className={cn('h-3 w-3', fsQ.isFetching && 'animate-spin')} />
          </button>

          <span className="tnum text-[11px] text-slate-500">
            {folders.length} 文件夹 · {videos.length} 视频 · {images.length} 图片
          </span>
        </div>
      </div>

      {/* Loading State */}
      {fsQ.isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => (
            <div key={i} className="space-y-2">
              <Skeleton className="aspect-video w-full rounded-2xl" />
              <Skeleton className="h-3.5 w-3/4" />
            </div>
          ))}
        </div>
      ) : fsQ.isError ? (
        <div className="rounded-2xl border border-red-500/20 bg-red-500/5 py-12 text-center text-sm text-red-300">
          读取目录失败：{(fsQ.error as Error)?.message || '未知错误'}
        </div>
      ) : (
        <>
          {/* 1. Subfolders */}
          {folders.length > 0 && (
            <section className="space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                <Folder className="h-3.5 w-3.5 text-rose-400" />
                文件夹 ({folders.length})
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {folders.map((f) => (
                  <button
                    key={f.rel}
                    type="button"
                    onClick={() => setRel(f.rel)}
                    className="group flex items-center gap-3.5 rounded-2xl border border-white/[0.08] bg-[#111520]/85 p-3 text-left transition-all hover:-translate-y-0.5 hover:border-rose-400/40 hover:bg-[#161B29] cursor-pointer"
                  >
                    <div className="h-16 w-24 shrink-0 overflow-hidden rounded-xl border border-white/10 bg-[#0B0E16]">
                      <MediaCover
                        src={f.cover_url}
                        alt={f.name}
                        isFrame={f.cover_url?.includes('/api/adult/thumb')}
                        fallback={
                          <Folder className="h-7 w-7 text-rose-400/75 transition-transform group-hover:scale-110" />
                        }
                      />
                    </div>
                    <div className="min-w-0 flex-1">
                      <p
                        className="line-clamp-2 text-[13px] font-medium text-slate-100 group-hover:text-white break-all"
                        title={f.name}
                      >
                        {f.name}
                      </p>
                      <div className="tnum mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-slate-400">
                        {f.subfolder_count > 0 && <span>{f.subfolder_count} 目录</span>}
                        {f.video_count > 0 && <span className="text-rose-300/90">{f.video_count} 视频</span>}
                        {f.image_count > 0 && <span>{f.image_count} 图</span>}
                        {f.subfolder_count === 0 && f.video_count === 0 && f.image_count === 0 && (
                          <span className="text-slate-600">空目录</span>
                        )}
                      </div>
                    </div>
                    <ChevronRight className="h-4 w-4 shrink-0 text-slate-600 group-hover:text-rose-300" />
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* 2. Videos (with Matched Same-Name Cover or Auto-Extracted Frame Thumbnail) */}
          {videos.length > 0 && (
            <section className="space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                <Film className="h-3.5 w-3.5 text-rose-400" />
                视频 ({videos.length})
              </div>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {videos.map((v, idx) => (
                  <div
                    key={v.rel}
                    className="group flex flex-col overflow-hidden rounded-2xl border border-white/[0.08] bg-[#111520]/90 shadow-lg shadow-black/30 transition-all hover:-translate-y-0.5 hover:border-rose-400/40"
                  >
                    {/* Cover / Frame Thumbnail */}
                    <button
                      type="button"
                      onClick={() => setActiveVideoIdx(idx)}
                      className="relative aspect-[16/10] w-full overflow-hidden bg-[#0A0D14] text-left cursor-pointer focus:outline-none"
                    >
                      <MediaCover
                        src={v.cover_url}
                        alt={v.name}
                        isFrame={v.cover_type === 'frame'}
                        fallback={<FileVideo className="h-9 w-9 text-slate-600" />}
                        className="transition-transform duration-500 group-hover:scale-105"
                      />
                      <div className="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-black/80 via-black/30 to-transparent" />

                      {/* Top Badges */}
                      <div className="absolute left-2 top-2 flex items-center gap-1">
                        <span className="rounded-md bg-black/70 px-1.5 py-0.5 text-[10px] font-semibold text-slate-200 backdrop-blur-sm border border-white/10">
                          {v.ext}
                        </span>
                        <span
                          className={cn(
                            'rounded-md px-1.5 py-0.5 text-[10px] font-medium backdrop-blur-sm border',
                            v.cover_type === 'sidecar'
                              ? 'bg-emerald-500/20 text-emerald-200 border-emerald-400/30'
                              : 'bg-sky-500/20 text-sky-200 border-sky-400/30',
                          )}
                        >
                          {v.cover_type === 'sidecar' ? '同名封面' : '视频截帧'}
                        </span>
                      </div>

                      {/* Size Badge */}
                      <span className="tnum absolute bottom-2 right-2 rounded-md bg-black/75 px-1.5 py-0.5 text-[10px] font-medium text-slate-200 backdrop-blur-sm">
                        {fmtBytes(v.size)}
                      </span>

                      {/* Center Play Overlay */}
                      <div className="absolute inset-0 flex items-center justify-center bg-black/0 transition-colors group-hover:bg-black/30">
                        <div className="flex h-11 w-11 items-center justify-center rounded-full bg-rose-600/90 text-white opacity-0 shadow-lg transition-all duration-200 scale-90 group-hover:opacity-100 group-hover:scale-100">
                          <Play className="h-5 w-5 fill-current pl-0.5" />
                        </div>
                      </div>
                    </button>

                    {/* Info Footer */}
                    <div className="flex flex-1 flex-col justify-between gap-2 p-3">
                      <button
                        type="button"
                        onClick={() => setActiveVideoIdx(idx)}
                        className="line-clamp-2 text-left text-[13px] font-medium text-slate-100 hover:text-rose-300 break-all cursor-pointer"
                        title={v.name}
                      >
                        {v.name}
                      </button>
                      <div className="flex items-center justify-between gap-1.5 pt-0.5">
                        <span className="truncate font-mono text-[10px] text-slate-500" title={v.host_path}>
                          {v.playable_native ? '支持网页直放' : '本地 / Jellyfin 播放'}
                        </span>
                        <div className="flex shrink-0 items-center gap-1">
                          {(extPlayer !== 'web' || !v.playable_native) && (
                            <button
                              type="button"
                              onClick={() => openInExternalPlayer(v.rel, v.stem)}
                              className="rounded-md p-1 text-sky-400 hover:bg-sky-500/15 hover:text-sky-200 cursor-pointer"
                              title={`用 ${playerDisplayName(extPlayer === 'web' ? 'infuse' : extPlayer)} 打开`}
                            >
                              <Smartphone className="h-3.5 w-3.5" />
                            </button>
                          )}
                          {v.host_path && (
                            <button
                              type="button"
                              onClick={() => copyText(v.host_path || '')}
                              className="rounded-md p-1 text-slate-400 hover:bg-white/10 hover:text-white cursor-pointer"
                              title="复制视频路径"
                            >
                              <Copy className="h-3.5 w-3.5" />
                            </button>
                          )}
                          {jellyfinUrl && (
                            <a
                              href={jfOpenUrl({
                                title: v.stem,
                                kind: 'adult',
                                path: `/media/adult/${v.rel}`,
                              })}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="rounded-md p-1 text-slate-400 hover:bg-white/10 hover:text-white"
                              title="在 Jellyfin 中直达该视频"
                            >
                              <ExternalLink className="h-3.5 w-3.5" />
                            </a>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* 3. Images & GIFs Gallery */}
          {images.length > 0 && (
            <section className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                  <ImageIcon className="h-3.5 w-3.5 text-amber-400" />
                  图片与动图 ({images.length})
                </div>
                {images.length > visibleImages.length && (
                  <span className="tnum text-[11px] text-slate-500">
                    已显示 {visibleImages.length} / {images.length}
                  </span>
                )}
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
                {visibleImages.map((img, idx) => (
                  <button
                    key={img.rel}
                    type="button"
                    onClick={() => setActiveImageIdx(idx)}
                    className="group relative flex flex-col overflow-hidden rounded-xl border border-white/[0.08] bg-[#111520]/85 text-left transition-all hover:-translate-y-0.5 hover:border-amber-400/40 cursor-pointer"
                  >
                    <div className="relative aspect-square w-full overflow-hidden bg-[#0A0D14]">
                      <img
                        src={apiUrl(img.url)}
                        alt={img.name}
                        loading="lazy"
                        decoding="async"
                        className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-105"
                      />
                      {img.is_gif && (
                        <span className="absolute left-2 top-2 inline-flex items-center gap-0.5 rounded-md bg-amber-500/90 px-1.5 py-0.5 text-[10px] font-bold text-black shadow">
                          <Sparkles className="h-2.5 w-2.5" />
                          GIF
                        </span>
                      )}
                      {img.is_sidecar && (
                        <span className="absolute right-2 top-2 rounded-md bg-black/70 px-1.5 py-0.5 text-[10px] text-emerald-300 border border-emerald-400/30">
                          封面图
                        </span>
                      )}
                      <span className="tnum absolute bottom-1.5 right-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-slate-300 opacity-0 transition-opacity group-hover:opacity-100">
                        {fmtBytes(img.size)}
                      </span>
                    </div>
                    <div className="px-2 py-1.5">
                      <p className="truncate text-[11px] text-slate-300 group-hover:text-white" title={img.name}>
                        {img.name}
                      </p>
                    </div>
                  </button>
                ))}
              </div>
              {images.length > visibleImages.length && (
                <div className="flex justify-center pt-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => setImgLimit((n) => n + IMAGE_PAGE_SIZE)}
                  >
                    加载更多图片（剩余 {images.length - visibleImages.length} 张）
                  </Button>
                </div>
              )}
            </section>
          )}

          {/* 4. Other Files */}
          {others.length > 0 && (
            <section className="space-y-2">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                <File className="h-3.5 w-3.5" />
                其他文件 ({others.length})
              </div>
              <div className="flex flex-wrap gap-2">
                {others.map((o) => (
                  <button
                    key={o.rel}
                    type="button"
                    onClick={() => o.host_path && copyText(o.host_path)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-white/[0.07] bg-[#111520]/80 px-3 py-1.5 text-xs text-slate-400 hover:border-white/20 hover:text-slate-200 cursor-pointer"
                    title={o.host_path || o.name}
                  >
                    <Badge variant="muted" className="text-[10px]">
                      {o.ext}
                    </Badge>
                    <span className="max-w-[260px] truncate">{o.name}</span>
                    <span className="tnum text-[10px] text-slate-600">{fmtBytes(o.size)}</span>
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Empty State */}
          {folders.length === 0 && videos.length === 0 && images.length === 0 && others.length === 0 && (
            <div className="rounded-2xl border border-dashed border-white/[0.1] py-16 text-center text-sm text-slate-400">
              {searchQuery.trim() ? '当前目录下没有匹配该关键词的文件或文件夹' : '当前目录为空'}
            </div>
          )}
        </>
      )}

      {/* Video Player / Preview Modal */}
      <ModalShell
        open={Boolean(activeVideo)}
        fullScreen={immersive}
        onOpenChange={(v) => {
          if (!v) {
            closeVideoModal()
          }
        }}
        maxWidthClass="md:max-w-4xl"
      >
        {activeVideo && (
          <div className={cn('flex flex-col overflow-hidden', immersive ? 'h-full w-full bg-black' : 'bg-[#0F131F]')}>
            {/* Header (floating translucent bar in immersive theater mode) */}
            <div
              className={cn(
                'flex items-center justify-between gap-2 px-4 py-2.5',
                immersive
                  ? 'absolute inset-x-0 top-0 z-20 bg-gradient-to-b from-black/85 via-black/45 to-transparent'
                  : 'border-b border-white/[0.08] py-3',
              )}
              style={immersive ? { paddingTop: 'calc(10px + var(--safe-top))' } : undefined}
            >
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-semibold text-white" title={activeVideo.name}>
                  {activeVideo.name}
                </p>
                {!immersive && (
                  <p className="tnum truncate font-mono text-[11px] text-slate-400">
                    {activeVideo.ext} · {fmtBytes(activeVideo.size)}
                    {activeVideo.host_path ? ` · ${activeVideo.host_path}` : ''}
                  </p>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                {immersive && activeVideo.playable_native && (
                  <>
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={rotateVideo}
                      title={`旋转屏幕（当前 ${rotation}°）`}
                      className="text-slate-100 hover:bg-white/15"
                    >
                      <RotateCw className="h-4 w-4" />
                      {rotation > 0 && <span className="tnum text-[10px]">{rotation}°</span>}
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={cyclePlaybackRate}
                      title="切换倍速"
                      className="tnum text-slate-100 hover:bg-white/15"
                    >
                      {playbackRate}x
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={() => {
                        setImmersive(false)
                        setRotation(0)
                      }}
                      title="退出网页全屏"
                      className="text-slate-100 hover:bg-white/15"
                    >
                      <Minimize2 className="h-4 w-4" />
                    </Button>
                  </>
                )}
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={activeVideoIdx === 0}
                  onClick={() => setActiveVideoIdx((i) => (i !== null && i > 0 ? i - 1 : i))}
                >
                  <ChevronLeft className="h-4 w-4" />
                </Button>
                <span className="tnum px-1 text-xs text-slate-300">
                  {(activeVideoIdx ?? 0) + 1} / {videos.length}
                </span>
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={activeVideoIdx === videos.length - 1}
                  onClick={() =>
                    setActiveVideoIdx((i) => (i !== null && i < videos.length - 1 ? i + 1 : i))
                  }
                >
                  <ChevronRight className="h-4 w-4" />
                </Button>
                <Button
                  size="xs"
                  variant="ghost"
                  onClick={closeVideoModal}
                >
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>

            <div
              ref={videoWrapRef}
              className={cn(
                'relative flex items-center justify-center bg-black overflow-hidden',
                immersive ? 'flex-1 h-full w-full' : 'min-h-[280px] max-h-[68vh]',
              )}
              onTouchStart={onSwipeStart}
              onTouchEnd={(e) => {
                if (rotation !== 0) return
                onSwipeEnd(
                  e,
                  () => setActiveVideoIdx((i) => (i !== null && i > 0 ? i - 1 : i)),
                  () => setActiveVideoIdx((i) => (i !== null && i < videos.length - 1 ? i + 1 : i)),
                )
              }}
            >
              {activeVideo.playable_native ? (
                <video
                  ref={videoRef}
                  src={apiUrl(activeVideo.file_url)}
                  poster={apiUrl(activeVideo.cover_url)}
                  controls
                  autoPlay
                  playsInline
                  preload="metadata"
                  onLoadedMetadata={(e) => {
                    e.currentTarget.muted = false
                    e.currentTarget.volume = 1
                    e.currentTarget.playbackRate = playbackRate
                  }}
                  style={
                    rotation === 90 || rotation === 270
                      ? {
                          transform: `rotate(${rotation}deg)`,
                          width: immersive ? '100dvh' : '62vh',
                          height: immersive ? '100dvw' : '100%',
                          maxWidth: 'none',
                          maxHeight: 'none',
                        }
                      : rotation === 180
                        ? { transform: 'rotate(180deg)' }
                        : undefined
                  }
                  className={cn(
                    'object-contain transition-transform duration-200',
                    rotation === 90 || rotation === 270
                      ? 'shrink-0'
                      : immersive
                        ? 'h-full w-full max-h-dvh max-w-dvw'
                        : 'max-h-[68vh] w-full',
                  )}
                />
              ) : (
                <div className="relative flex w-full flex-col items-center justify-center p-6 text-center">
                  <div className="max-h-[48vh] max-w-full overflow-hidden rounded-xl border border-white/10 bg-[#0B0E16]">
                    <img
                      src={apiUrl(activeVideo.cover_url)}
                      alt={activeVideo.name}
                      className="max-h-[48vh] w-auto object-contain"
                    />
                  </div>
                  <p className="mt-4 text-xs text-slate-400">
                    浏览器原生播放器暂不支持直接解码 <span className="font-semibold text-slate-200">{activeVideo.ext}</span>，请使用外部播放器（Infuse / VidHub / VLC）或 Jellyfin 打开。
                  </p>
                </div>
              )}
            </div>

            {!immersive && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] px-4 py-3">
                {/* Native video quick controls: -10s / +10s / Speed / Rotate 90° / Fullscreen */}
                {activeVideo.playable_native ? (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Button size="xs" variant="ghost" onClick={() => seekVideoBy(-10)} title="快退 10 秒">
                      <RotateCcw className="h-3.5 w-3.5" />
                      10s
                    </Button>
                    <Button size="xs" variant="ghost" onClick={() => seekVideoBy(10)} title="快进 10 秒">
                      10s
                      <RotateCw className="h-3.5 w-3.5" />
                    </Button>
                    <Button size="xs" variant="ghost" onClick={cyclePlaybackRate} className="tnum" title="切换播放倍速">
                      {playbackRate}x
                    </Button>
                    <Button
                      size="xs"
                      variant={rotation > 0 ? 'default' : 'secondary'}
                      onClick={rotateVideo}
                      title="顺时针旋转 90°（横屏时自动全屏铺满，无视竖屏锁定）"
                    >
                      <RotateCw className="h-3.5 w-3.5" />
                      旋转{rotation > 0 ? ` ${rotation}°` : ''}
                    </Button>
                    <Button
                      size="xs"
                      variant="secondary"
                      onClick={() => setImmersive(true)}
                      title="进入网页沉浸全屏（支持旋屏与倍速）"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                      网页全屏
                    </Button>
                    <Button
                      size="xs"
                      variant="default"
                      onClick={enterNativeFullscreen}
                      title="系统原生全屏（iPhone 支持自动旋屏、画中画与隔空播放）"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                      原生全屏
                    </Button>
                  </div>
                ) : (
                  <Badge variant={activeVideo.cover_type === 'sidecar' ? 'ok' : 'default'}>
                    {activeVideo.cover_type === 'sidecar' ? '已自动匹配同名封面' : '已自动截取视频帧封面'}
                  </Badge>
                )}

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="xs"
                    variant="secondary"
                    onClick={() => openInExternalPlayer(activeVideo.rel, activeVideo.stem)}
                  >
                    <Smartphone className="h-3.5 w-3.5 text-sky-400" />
                    {extPlayer === 'streamyfin'
                      ? '打开 Streamyfin'
                      : `用 ${playerDisplayName(extPlayer === 'web' ? 'infuse' : extPlayer)} 直放`}
                  </Button>
                  {activeVideo.host_path && (
                    <Button size="xs" variant="ghost" onClick={() => copyText(activeVideo.host_path || '')}>
                      <Copy className="h-3.5 w-3.5" />
                      复制路径
                    </Button>
                  )}
                  {jellyfinUrl && (
                    <Button asChild size="xs" variant="ghost">
                      <a
                        href={jfOpenUrl({
                          title: activeVideo.stem,
                          kind: 'adult',
                          path: `/media/adult/${activeVideo.rel}`,
                        })}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                        Jellyfin
                      </a>
                    </Button>
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </ModalShell>

      {/* Image / GIF Lightbox Modal */}
      <ModalShell
        open={Boolean(activeImage)}
        onOpenChange={(v) => {
          if (!v) setActiveImageIdx(null)
        }}
        maxWidthClass="md:max-w-5xl"
      >
        {activeImage && (
          <div className="flex flex-col overflow-hidden bg-[#0B0E16]">
            <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-4 py-2.5">
              <div className="flex min-w-0 items-center gap-2">
                {activeImage.is_gif && (
                  <Badge variant="warn" className="shrink-0">
                    GIF 动图
                  </Badge>
                )}
                <p className="truncate text-sm font-medium text-white" title={activeImage.name}>
                  {activeImage.name}
                </p>
                <span className="tnum shrink-0 text-xs text-slate-500">
                  {fmtBytes(activeImage.size)}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={activeImageIdx === 0}
                  onClick={() => setActiveImageIdx((i) => (i !== null && i > 0 ? i - 1 : i))}
                >
                  <ChevronLeft className="h-4 w-4" />
                </Button>
                <span className="tnum px-1 text-xs text-slate-400">
                  {(activeImageIdx ?? 0) + 1} / {images.length}
                </span>
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={activeImageIdx === images.length - 1}
                  onClick={() =>
                    setActiveImageIdx((i) => (i !== null && i < images.length - 1 ? i + 1 : i))
                  }
                >
                  <ChevronRight className="h-4 w-4" />
                </Button>
                <Button size="xs" variant="ghost" onClick={() => setActiveImageIdx(null)}>
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>

            <div
              className="relative flex min-h-[320px] max-h-[75vh] items-center justify-center bg-black/90 p-3 select-none"
              onTouchStart={onSwipeStart}
              onTouchEnd={(e) =>
                onSwipeEnd(
                  e,
                  () => setActiveImageIdx((i) => (i !== null && i > 0 ? i - 1 : i)),
                  () => setActiveImageIdx((i) => (i !== null && i < images.length - 1 ? i + 1 : i)),
                )
              }
            >
              <img
                key={activeImage.rel}
                src={apiUrl(activeImage.url)}
                alt={activeImage.name}
                className="max-h-[72vh] max-w-full object-contain"
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] px-4 py-2.5 text-xs">
              <span className="truncate font-mono text-[11px] text-slate-500" title={activeImage.host_path}>
                {activeImage.host_path || activeImage.rel}
              </span>
              <div className="flex items-center gap-2">
                {activeImage.host_path && (
                  <Button size="xs" variant="ghost" onClick={() => copyText(activeImage.host_path || '')}>
                    <Copy className="h-3 w-3" />
                    复制路径
                  </Button>
                )}
                <Button asChild size="xs" variant="secondary">
                  <a href={apiUrl(activeImage.url)} target="_blank" rel="noopener noreferrer">
                    <ExternalLink className="h-3 w-3" />
                    新标签看原图
                  </a>
                </Button>
              </div>
            </div>
          </div>
        )}
      </ModalShell>
    </div>
  )
}
