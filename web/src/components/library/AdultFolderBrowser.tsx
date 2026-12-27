import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  Check,
  CheckSquare,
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
  Trash2,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  apiUrl,
  jfOpenUrl,
  waitAsyncJob,
  type AdultFsFolder,
  type AdultFsImage,
  type AdultFsVideo,
  type AdultJavMeta,
} from '@/lib/api'
import { launchExternalPlayer, playerDisplayName, useExternalPlayer } from '@/lib/player'
import { cn, fmtBytes } from '@/lib/utils'
import { parseAdultVideoTags } from '@/lib/adultTags'
import { restoreScrollWhenReady } from '@/lib/scrollMemory'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { ModalShell } from '@/components/ui/ModalShell'
import { AdultVideoPlayer } from '@/components/library/AdultVideoPlayer'
import { BatchActionBar } from '@/components/shared/BatchActionBar'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'
import { PlayerPicker } from '@/components/shared/PlayerPicker'

interface AdultFolderBrowserProps {
  searchQuery: string
  jellyfinUrl?: string
  rel?: string
  onChangeRel?: (nextRel: string) => void
  initialRel?: string
}

const IMAGE_PAGE_SIZE = 60

interface DirViewMemo {
  imgLimit: number
  scrollY: number
  lastImageIdx: number | null
}

const DIR_MEMO_KEY = 'mpj_adult_dir_memo_v1'
const dirMemoCache = new Map<string, DirViewMemo>()

function loadDirMemo(rel: string): DirViewMemo | null {
  const hit = dirMemoCache.get(rel)
  if (hit) return hit
  try {
    const raw = sessionStorage.getItem(DIR_MEMO_KEY)
    if (raw) {
      const obj = JSON.parse(raw) as Record<string, DirViewMemo>
      if (obj && obj[rel]) {
        dirMemoCache.set(rel, obj[rel])
        return obj[rel]
      }
    }
  } catch {
    // ignore
  }
  return null
}

function saveDirMemo(rel: string, patch: Partial<DirViewMemo>) {
  const prev = loadDirMemo(rel) || { imgLimit: IMAGE_PAGE_SIZE, scrollY: 0, lastImageIdx: null }
  const next: DirViewMemo = { ...prev, ...patch }
  dirMemoCache.set(rel, next)
  try {
    const raw = sessionStorage.getItem(DIR_MEMO_KEY)
    const obj = raw ? (JSON.parse(raw) as Record<string, DirViewMemo>) : {}
    obj[rel] = next
    const keys = Object.keys(obj)
    if (keys.length > 60) {
      delete obj[keys[0]]
    }
    sessionStorage.setItem(DIR_MEMO_KEY, JSON.stringify(obj))
  } catch {
    // ignore
  }
}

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

export function AdultFolderBrowser({
  searchQuery,
  jellyfinUrl,
  rel: controlledRel,
  onChangeRel,
  initialRel,
}: AdultFolderBrowserProps) {
  const [localRel, setLocalRel] = useState(initialRel || '')
  useEffect(() => {
    if (initialRel !== undefined) setLocalRel(initialRel)
  }, [initialRel])
  const rel = controlledRel !== undefined ? controlledRel : localRel
  const setRel = (nextRel: string) => {
    // 切换目录前记住当前目录滚动位置与已加载图片数
    saveDirMemo(rel, { scrollY: window.scrollY, imgLimit })
    if (onChangeRel) onChangeRel(nextRel)
    else setLocalRel(nextRel)
  }
  const [showAllImages, setShowAllImages] = useState(false)
  const [imgLimit, setImgLimit] = useState(() => loadDirMemo(rel)?.imgLimit || IMAGE_PAGE_SIZE)
  const [highlightImgIdx, setHighlightImgIdx] = useState<number | null>(null)
  const [jumpOpen, setJumpOpen] = useState(false)
  const [jumpVal, setJumpVal] = useState('')
  const imgCardRefs = useRef<Record<number, HTMLButtonElement | null>>({})
  const lightboxHistPushedRef = useRef(false)
  const lastViewedImgIdxRef = useRef<number | null>(null)
  const pendingScrollRestoreRef = useRef<number | null>(null)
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

  const openInExternalPlayer = async (videoRel: string, title?: string, forcePlayer?: 'copy_url') => {
    try {
      const targetPlayer = forcePlayer || (extPlayer === 'web' ? 'vlc' : extPlayer)
      const res = await launchExternalPlayer({ kind: 'adult', rel: videoRel, title }, targetPlayer)
      if (!res.ok) {
        toast.error(res.error || '唤起外部播放器失败')
        return
      }
      if (res.player === 'copy_url') {
        toast.success(
          res.copied
            ? '已复制原画播放直链，可粘贴至任意播放器打开'
            : '已生成原画播放直链，请点右侧按钮复制',
          { action: res.url ? { label: '再次复制', onClick: () => copyText(res.url!) } : undefined },
        )
        return
      }
      toast.success(`正在唤起 ${playerDisplayName(res.player)} 播放${res.hasSub ? '（已附带外挂字幕）' : ''}…`, {
        action: res.url
          ? {
              label: '复制直链',
              onClick: () => copyText(res.url!),
            }
          : undefined,
      })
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

  const qc = useQueryClient()
  const fsQ = useQuery({
    queryKey: ['adult-fs', rel, searchQuery.trim(), showAllImages],
    queryFn: () => api.adultFs(rel, searchQuery.trim(), showAllImages),
    staleTime: 20_000,
    placeholderData: (prev) => prev,
  })

  const [scrapeOpen, setScrapeOpen] = useState(false)
  const [scrapeCode, setScrapeCode] = useState('')
  const [batchMode, setBatchMode] = useState(false)
  const [selectedRels, setSelectedRels] = useState<Set<string>>(new Set())
  const [batchConfirm, setBatchConfirm] = useState<'scrape' | 'delete' | null>(null)
  const [batchBusy, setBatchBusy] = useState(false)

  const exitBatch = () => {
    setBatchMode(false)
    setSelectedRels(new Set())
    setBatchConfirm(null)
  }

  const toggleSelectRel = (targetRel: string) => {
    setSelectedRels((prev) => {
      const next = new Set(prev)
      if (next.has(targetRel)) next.delete(targetRel)
      else next.add(targetRel)
      return next
    })
  }

  const javScrapeMut = useMutation({
    mutationFn: ({ targetRel, code }: { targetRel: string; code?: string }) =>
      api.adultJavScrape(targetRel, code),
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '刮削失败')
      toast.success(res.msg || '已更新番号元数据与封面')
      setScrapeOpen(false)
      qc.invalidateQueries({ queryKey: ['adult-fs'] })
    },
    onError: (err: Error) => toast.error(err.message || '刮削失败'),
  })

  const openScrapeBar = (defaultCode?: string) => {
    setScrapeCode(defaultCode || '')
    setScrapeOpen(true)
  }

  const data = fsQ.data
  const curJav: AdultJavMeta | null = data?.jav || null
  const folders: AdultFsFolder[] = data?.folders || []
  const videos: AdultFsVideo[] = data?.videos || []
  const images: AdultFsImage[] = data?.images || []
  const others = data?.others || []
  const breadcrumbs = data?.breadcrumbs || []
  const hiddenSidecars = data?.hidden_sidecars || 0

  // Restore saved imgLimit & scroll position when changing directory (instead of resetting to image #1!)
  useEffect(() => {
    releaseVideo()
    const memo = loadDirMemo(rel)
    setImgLimit(memo?.imgLimit || IMAGE_PAGE_SIZE)
    pendingScrollRestoreRef.current = memo?.scrollY ?? 0
    setActiveVideoIdx(null)
    setActiveImageIdx(null)
    setJumpOpen(false)
    setScrapeOpen(false)
    setBatchMode(false)
    setSelectedRels(new Set())
    setBatchConfirm(null)
    lightboxHistPushedRef.current = false
  }, [rel])

  // Continuously remember scrollY for current directory (covers browser back & iOS swipe-back!)
  useEffect(() => {
    let timer = 0
    const onScroll = () => {
      if (pendingScrollRestoreRef.current !== null) return
      if (timer) return
      timer = window.setTimeout(() => {
        timer = 0
        if (pendingScrollRestoreRef.current === null) {
          saveDirMemo(rel, { scrollY: window.scrollY })
        }
      }, 120)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      if (timer) window.clearTimeout(timer)
      window.removeEventListener('scroll', onScroll)
    }
  }, [rel])

  // Apply saved scrollY ONLY after the target directory's real data (not placeholderData!) finishes rendering
  useEffect(() => {
    if (fsQ.isLoading || fsQ.isPlaceholderData || pendingScrollRestoreRef.current === null) return
    if ((data?.rel ?? '') !== rel) return
    const targetY = pendingScrollRestoreRef.current
    pendingScrollRestoreRef.current = null
    return restoreScrollWhenReady(targetY, 700)
  }, [fsQ.isLoading, fsQ.isPlaceholderData, data?.rel, rel, folders.length, videos.length, images.length])

  // Keep imgLimit expanded to cover the currently viewed lightbox image (e.g. image #78)
  useEffect(() => {
    if (activeImageIdx === null) return
    lastViewedImgIdxRef.current = activeImageIdx
    const need = Math.ceil((activeImageIdx + 1) / IMAGE_PAGE_SIZE) * IMAGE_PAGE_SIZE
    if (need > imgLimit) {
      setImgLimit(need)
      saveDirMemo(rel, { imgLimit: need, lastImageIdx: activeImageIdx })
    } else {
      saveDirMemo(rel, { lastImageIdx: activeImageIdx })
    }
  }, [activeImageIdx, imgLimit, rel])

  const openImageLightbox = (idx: number) => {
    lastViewedImgIdxRef.current = idx
    if (!lightboxHistPushedRef.current) {
      try {
        window.history.pushState({ adultLightbox: idx }, '')
        lightboxHistPushedRef.current = true
      } catch {
        // ignore
      }
    }
    setJumpOpen(false)
    setActiveImageIdx(idx)
  }

  const scrollToViewedImage = (idx: number | null) => {
    if (idx === null) return
    requestAnimationFrame(() => {
      const el = imgCardRefs.current[idx]
      if (el) {
        el.scrollIntoView({ block: 'center', behavior: 'instant' as ScrollBehavior })
        setHighlightImgIdx(idx)
        window.setTimeout(() => {
          setHighlightImgIdx((cur) => (cur === idx ? null : cur))
        }, 1800)
      }
    })
  }

  const closeImageLightbox = (fromPopState = false) => {
    const idx = lastViewedImgIdxRef.current
    setActiveImageIdx(null)
    setJumpOpen(false)
    if (!fromPopState && lightboxHistPushedRef.current) {
      lightboxHistPushedRef.current = false
      try {
        window.history.back()
      } catch {
        // ignore
      }
    } else {
      lightboxHistPushedRef.current = false
    }
    scrollToViewedImage(idx)
  }

  // Support iOS left-edge swipe back to close image lightbox without leaving the folder
  useEffect(() => {
    const onPop = () => {
      if (lightboxHistPushedRef.current) {
        closeImageLightbox(true)
      }
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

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

  const allSelectableItems = useMemo(() => {
    const list: { rel: string; name: string; kind: 'folder' | 'video' | 'image' }[] = []
    for (const f of folders) list.push({ rel: f.rel, name: f.jav ? `${f.jav.code} ${f.jav.title}` : f.name, kind: 'folder' })
    for (const v of videos) list.push({ rel: v.rel, name: v.name, kind: 'video' })
    for (const img of images.slice(0, imgLimit)) list.push({ rel: img.rel, name: img.name, kind: 'image' })
    return list
  }, [folders, videos, images, imgLimit])

  const selectedItems = useMemo(
    () => allSelectableItems.filter((it) => selectedRels.has(it.rel)),
    [allSelectableItems, selectedRels],
  )
  const selectedFolders = useMemo(
    () => selectedItems.filter((it) => it.kind === 'folder'),
    [selectedItems],
  )
  const protectedCount = useMemo(
    () => selectedItems.filter((it) => it.rel === 'movies' || it.rel === '里番').length,
    [selectedItems],
  )

  const runBatchAction = async (action: 'scrape' | 'delete') => {
    const targetRels =
      action === 'scrape'
        ? selectedFolders.map((f) => f.rel)
        : selectedItems.map((it) => it.rel)
    if (targetRels.length === 0) {
      setBatchConfirm(null)
      return
    }
    // 删除改为立即关闭确认框并在后台异步执行，进度与结果在右下角卡片提示
    if (action === 'delete') {
      setBatchConfirm(null)
      setSelectedRels(new Set())
      setBatchMode(false)
      const tid = toast.loading(`正在后台删除 ${targetRels.length} 项…`, {
        description: '您可以继续浏览，完成后会在右下角卡片提醒',
      })
      void (async () => {
        try {
          const res = await api.adultDelete(targetRels)
          let ok = Boolean(res.ok)
          let finalMsg = res.msg || res.error
          if (res.async && res.job) {
            const done = await waitAsyncJob(res.job, (progressText) => {
              if (progressText) toast.loading(progressText, { id: tid })
            })
            ok = done.ok
            finalMsg = done.msg || done.error
          }
          if (ok) {
            toast.success('后台批量删除完成', {
              id: tid,
              description: finalMsg || `已删除 ${targetRels.length} 项`,
            })
            qc.invalidateQueries({ queryKey: ['adult-fs'] })
            qc.invalidateQueries({ queryKey: ['adult-movies'] })
          } else {
            toast.error('后台批量删除失败', {
              id: tid,
              description: finalMsg || '请稍后重试',
            })
          }
        } catch (err) {
          toast.error('后台批量删除失败', {
            id: tid,
            description: err instanceof Error ? err.message : '网络异常',
          })
        }
      })()
      return
    }

    setBatchBusy(true)
    const tid = toast.loading(`正在批量识别 ${targetRels.length} 个目录…`)
    try {
      const res = await api.adultJavScrapeBatch(targetRels)
      let ok = Boolean(res.ok)
      let finalMsg = res.msg || res.error
      if (res.async && res.job) {
        const done = await waitAsyncJob(res.job, (progressText) => {
          if (progressText) toast.loading(progressText, { id: tid })
        })
        ok = done.ok
        finalMsg = done.msg || done.error
      }
      if (ok) {
        toast.success(finalMsg || '批量识别完成', { id: tid })
        setSelectedRels(new Set())
        setBatchConfirm(null)
        qc.invalidateQueries({ queryKey: ['adult-fs'] })
        qc.invalidateQueries({ queryKey: ['adult-movies'] })
      } else {
        toast.error(finalMsg || '批量操作失败', { id: tid })
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '批量操作异常', { id: tid })
    } finally {
      setBatchBusy(false)
    }
  }

  return (
    <div className={cn('space-y-5', batchMode && 'pb-24')}>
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

          {rel && (
            <button
              type="button"
              disabled={javScrapeMut.isPending}
              onClick={() => (scrapeOpen ? setScrapeOpen(false) : openScrapeBar(curJav?.code))}
              className="inline-flex items-center gap-1 rounded-lg border border-rose-400/30 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-200 hover:bg-rose-500/20 disabled:opacity-50 cursor-pointer"
              title="按番号刮削或重新生成 movie.nfo 与竖版封面"
            >
              {javScrapeMut.isPending ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Sparkles className="h-3 w-3" />
              )}
              {curJav ? '重刮番号' : '识别番号'}
            </button>
          )}

          {allSelectableItems.length > 0 && (
            <button
              type="button"
              onClick={() => (batchMode ? exitBatch() : setBatchMode(true))}
              className={cn(
                'inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors cursor-pointer',
                batchMode
                  ? 'border-rose-400 bg-rose-600 text-white shadow'
                  : 'border-white/[0.1] bg-white/[0.04] text-slate-200 hover:bg-white/[0.1]',
              )}
            >
              <CheckSquare className="h-3 w-3" />
              {batchMode ? '完成' : '批量管理'}
            </button>
          )}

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

      {/* Inline JAV Scrape Input Bar (works across desktop, mobile & PWA) */}
      {rel && scrapeOpen && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            javScrapeMut.mutate({ targetRel: rel, code: scrapeCode.trim() })
          }}
          className="flex flex-wrap items-center gap-2 rounded-2xl border border-rose-400/30 bg-rose-500/[0.08] px-3.5 py-2.5 text-xs"
        >
          <Sparkles className="h-3.5 w-3.5 shrink-0 text-rose-300" />
          <input
            type="text"
            value={scrapeCode}
            onChange={(e) => setScrapeCode(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') setScrapeOpen(false)
            }}
            placeholder="输入番号（如 SSIS-001），留空则自动从目录/文件名提取"
            autoFocus
            className="min-w-[200px] flex-1 rounded-lg border border-white/15 bg-[#0B0E16] px-2.5 py-1.5 text-xs text-white placeholder:text-slate-500 focus:border-rose-400/60 focus:outline-none"
          />
          <Button size="xs" type="submit" disabled={javScrapeMut.isPending}>
            {javScrapeMut.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
            开始刮削
          </Button>
          <Button size="xs" type="button" variant="ghost" onClick={() => setScrapeOpen(false)}>
            取消
          </Button>
        </form>
      )}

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
          {/* 0. Current Folder JAV Metadata Banner (when inside a scraped folder) */}
          {curJav && (
            <div className="flex flex-col gap-4 rounded-2xl border border-rose-400/25 bg-rose-500/[0.06] p-4 sm:flex-row sm:items-start">
              {curJav.poster_url && (
                <div className="h-36 w-24 shrink-0 overflow-hidden rounded-xl border border-white/15 bg-[#0B0E16] shadow-md">
                  <MediaCover
                    src={curJav.poster_url}
                    alt={curJav.title}
                    fallback={<Film className="h-7 w-7 text-rose-400/75" />}
                  />
                </div>
              )}
              <div className="flex-1 min-w-0 space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="primary">JAV · {curJav.code}</Badge>
                  {curJav.date && <Badge variant="muted">{curJav.date}</Badge>}
                  {curJav.studio && <Badge variant="muted">{curJav.studio}</Badge>}
                </div>
                <h3 className="text-sm font-semibold text-white break-words">{curJav.title}</h3>
                {curJav.actresses.length > 0 && (
                  <p className="text-xs text-rose-200/90">
                    出演：{curJav.actresses.join(' / ')}
                  </p>
                )}
                {curJav.genres.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {curJav.genres.slice(0, 10).map((g) => (
                      <span
                        key={g}
                        className="rounded-md border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-slate-300"
                      >
                        {g}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 1A. Scraped JAV Folders (2:3 Vertical Poster Wall) */}
          {folders.some((f) => !!f.jav) && (
            <section className="space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                <Film className="h-3.5 w-3.5 text-rose-400" />
                番号影片 ({folders.filter((f) => !!f.jav).length})
              </div>
              <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-5 lg:grid-cols-6">
                {folders
                  .filter((f) => !!f.jav)
                  .map((f) => {
                    const jv = f.jav!
                    const checked = batchMode && selectedRels.has(f.rel)
                    return (
                      <button
                        key={f.rel}
                        type="button"
                        onClick={() => (batchMode ? toggleSelectRel(f.rel) : setRel(f.rel))}
                        className="group flex flex-col text-left focus:outline-none cursor-pointer"
                      >
                        <div
                          className={cn(
                            'relative aspect-[2/3] w-full overflow-hidden rounded-xl border bg-[#131826] shadow-lg shadow-black/40 transition-all duration-300',
                            checked
                              ? 'border-rose-400 ring-2 ring-rose-500/80'
                              : 'border-white/[0.08] group-hover:-translate-y-1 group-hover:border-rose-400/50',
                          )}
                        >
                          <MediaCover
                            src={f.cover_url}
                            alt={jv.title || f.name}
                            isFrame={f.cover_url?.includes('/api/adult/thumb')}
                            fallback={<Film className="h-7 w-7 text-rose-400/60" />}
                            className="transition-transform duration-500 group-hover:scale-105"
                          />
                          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/85 via-black/30 to-transparent" />
                          {batchMode && (
                            <span
                              className={cn(
                                'absolute left-2 top-2 z-10 flex h-6 w-6 items-center justify-center rounded-lg border transition-all',
                                checked
                                  ? 'border-rose-400 bg-rose-600 text-white shadow'
                                  : 'border-white/40 bg-black/55 text-transparent backdrop-blur-sm',
                              )}
                            >
                              <Check className="h-3.5 w-3.5" />
                            </span>
                          )}
                          <div className="absolute inset-x-2 bottom-2 flex items-center justify-between gap-1 text-[10px]">
                            <span className="rounded bg-rose-500/85 px-1.5 py-0.5 font-semibold text-white backdrop-blur-sm">
                              {jv.code}
                            </span>
                            {jv.date && (
                              <span className="tnum rounded bg-black/65 px-1.5 py-0.5 text-slate-200 backdrop-blur-sm border border-white/10">
                                {jv.date.slice(0, 4)}
                              </span>
                            )}
                          </div>
                        </div>
                        <div className="mt-2 px-0.5">
                          <p
                            className="truncate text-[13px] font-medium text-slate-100 group-hover:text-rose-300"
                            title={jv.title}
                          >
                            {jv.title}
                          </p>
                          <p className="mt-0.5 truncate text-[11px] text-slate-400">
                            {jv.actresses.length > 0 ? jv.actresses.slice(0, 3).join(' / ') : jv.studio || '—'}
                          </p>
                        </div>
                      </button>
                    )
                  })}
              </div>
            </section>
          )}

          {/* 1B. Plain Subfolders (Non-JAV / Collections / Unscraped) */}
          {folders.some((f) => !f.jav) && (
            <section className="space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                <Folder className="h-3.5 w-3.5 text-rose-400" />
                {folders.some((f) => !!f.jav) ? '其他文件夹' : '文件夹'} ({folders.filter((f) => !f.jav).length})
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {folders
                  .filter((f) => !f.jav)
                  .map((f) => {
                    const checked = batchMode && selectedRels.has(f.rel)
                    return (
                      <button
                        key={f.rel}
                        type="button"
                        onClick={() => (batchMode ? toggleSelectRel(f.rel) : setRel(f.rel))}
                        className={cn(
                          'group flex items-center gap-3.5 rounded-2xl border bg-[#111520]/85 p-3 text-left transition-all cursor-pointer',
                          checked
                            ? 'border-rose-400 ring-2 ring-rose-500/80 bg-[#181E2E]'
                            : 'border-white/[0.08] hover:-translate-y-0.5 hover:border-rose-400/40 hover:bg-[#161B29]',
                        )}
                      >
                        {batchMode && (
                          <span
                            className={cn(
                              'flex h-5 w-5 shrink-0 items-center justify-center rounded-md border transition-all',
                              checked
                                ? 'border-rose-400 bg-rose-600 text-white shadow'
                                : 'border-white/35 bg-black/45 text-transparent',
                            )}
                          >
                            <Check className="h-3 w-3" />
                          </span>
                        )}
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
                    )
                  })}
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
                {videos.map((v, idx) => {
                  const checked = batchMode && selectedRels.has(v.rel)
                  const vtags = parseAdultVideoTags(v.name, v.rel, v.orig_names)
                  return (
                  <div
                    key={v.rel}
                    className={cn(
                      'group flex flex-col overflow-hidden rounded-2xl border bg-[#111520]/90 shadow-lg shadow-black/30 transition-all',
                      checked
                        ? 'border-rose-400 ring-2 ring-rose-500/80'
                        : 'border-white/[0.08] hover:-translate-y-0.5 hover:border-rose-400/40',
                    )}
                  >
                    {/* Cover / Frame Thumbnail */}
                    <button
                      type="button"
                      onClick={() => (batchMode ? toggleSelectRel(v.rel) : setActiveVideoIdx(idx))}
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

                      {batchMode && (
                        <span
                          className={cn(
                            'absolute right-2 top-2 z-10 flex h-6 w-6 items-center justify-center rounded-lg border transition-all',
                            checked
                              ? 'border-rose-400 bg-rose-600 text-white shadow'
                              : 'border-white/40 bg-black/55 text-transparent backdrop-blur-sm',
                          )}
                        >
                          <Check className="h-3.5 w-3.5" />
                        </span>
                      )}

                      {/* Top Badges */}
                      <div className="absolute left-2 top-2 flex flex-wrap items-center gap-1 max-w-[calc(100%-36px)]">
                        {vtags.isUncensored && (
                          <span className="rounded-md bg-fuchsia-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                            {vtags.mosaic}
                          </span>
                        )}
                        {vtags.hasSub && (
                          <span className="rounded-md bg-emerald-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                            中字
                          </span>
                        )}
                        {vtags.res === '4K' && (
                          <span className="rounded-md bg-blue-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow backdrop-blur-sm">
                            4K
                          </span>
                        )}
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
                        onClick={() => (batchMode ? toggleSelectRel(v.rel) : setActiveVideoIdx(idx))}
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
                          <button
                            type="button"
                            onClick={() => openInExternalPlayer(v.rel, v.stem, 'copy_url')}
                            className="rounded-md p-1 text-sky-300/80 hover:bg-sky-500/15 hover:text-sky-200 cursor-pointer"
                            title="复制原画播放直链（可粘贴至任意播放器）"
                          >
                            <ExternalLink className="h-3.5 w-3.5" />
                          </button>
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
                  )
                })}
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
                {visibleImages.map((img, idx) => {
                  const checked = batchMode && selectedRels.has(img.rel)
                  return (
                  <button
                    key={img.rel}
                    ref={(el) => {
                      imgCardRefs.current[idx] = el
                    }}
                    type="button"
                    onClick={() => (batchMode ? toggleSelectRel(img.rel) : openImageLightbox(idx))}
                    className={cn(
                      'group relative flex flex-col overflow-hidden rounded-xl border bg-[#111520]/85 text-left transition-all cursor-pointer',
                      checked
                        ? 'border-rose-400 ring-2 ring-rose-500/80'
                        : highlightImgIdx === idx
                          ? 'border-amber-400 ring-2 ring-amber-400/60'
                          : 'border-white/[0.08] hover:-translate-y-0.5 hover:border-amber-400/40',
                    )}
                  >
                    <div className="relative aspect-square w-full overflow-hidden bg-[#0A0D14]">
                      <img
                        src={apiUrl(img.url)}
                        alt={img.name}
                        loading="lazy"
                        decoding="async"
                        className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-105"
                      />
                      {batchMode && (
                        <span
                          className={cn(
                            'absolute left-2 top-2 z-10 flex h-5 w-5 items-center justify-center rounded-md border transition-all',
                            checked
                              ? 'border-rose-400 bg-rose-600 text-white shadow'
                              : 'border-white/40 bg-black/55 text-transparent backdrop-blur-sm',
                          )}
                        >
                          <Check className="h-3 w-3" />
                        </span>
                      )}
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
                  )
                })}
              </div>
              {images.length > visibleImages.length && (
                <div className="flex justify-center pt-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setImgLimit((n) => {
                        const next = n + IMAGE_PAGE_SIZE
                        saveDirMemo(rel, { imgLimit: next })
                        return next
                      })
                    }}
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
              <AdultVideoPlayer
                rel={activeVideo.rel}
                fileUrl={activeVideo.file_url}
                playableNative={activeVideo.playable_native}
                posterUrl={activeVideo.cover_url}
                ext={activeVideo.ext}
                playbackRate={playbackRate}
                videoRef={videoRef}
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
                    {`用 ${playerDisplayName(extPlayer === 'web' ? 'vlc' : extPlayer)} 直放`}
                  </Button>
                  <PlayerPicker variant="inline" includeWeb={false} />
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
        preventCloseAutoFocus
        onOpenChange={(v) => {
          if (!v) closeImageLightbox(false)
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
                {jumpOpen ? (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault()
                      const n = parseInt(jumpVal, 10)
                      if (Number.isFinite(n) && n >= 1 && n <= images.length) {
                        setActiveImageIdx(n - 1)
                      }
                      setJumpOpen(false)
                    }}
                    className="inline-flex items-center gap-1"
                  >
                    <input
                      type="number"
                      min={1}
                      max={images.length}
                      value={jumpVal}
                      onChange={(e) => setJumpVal(e.target.value)}
                      onBlur={() => setJumpOpen(false)}
                      autoFocus
                      className="tnum w-14 rounded border border-amber-400/50 bg-[#0B0E16] px-1.5 py-0.5 text-center text-xs text-white focus:outline-none"
                    />
                    <span className="tnum text-xs text-slate-500">/ {images.length}</span>
                  </form>
                ) : (
                  <button
                    type="button"
                    onClick={() => {
                      setJumpVal(String((activeImageIdx ?? 0) + 1))
                      setJumpOpen(true)
                    }}
                    className="tnum rounded px-1.5 py-0.5 text-xs text-slate-300 hover:bg-white/10 hover:text-white cursor-pointer"
                    title="点击输入页码快速跳转"
                  >
                    {(activeImageIdx ?? 0) + 1} / {images.length}
                  </button>
                )}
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
                <Button size="xs" variant="ghost" onClick={() => closeImageLightbox(false)}>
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

      {batchMode && (
        <BatchActionBar
          selectedCount={selectedItems.length}
          totalCount={allSelectableItems.length}
          onSelectAll={() => setSelectedRels(new Set(allSelectableItems.map((it) => it.rel)))}
          onClear={() => setSelectedRels(new Set())}
          onExit={exitBatch}
          busy={batchBusy}
        >
          {selectedFolders.length > 0 && (
            <Button
              size="xs"
              variant="secondary"
              disabled={batchBusy}
              onClick={() => setBatchConfirm('scrape')}
            >
              <Sparkles className="h-3.5 w-3.5" />
              批量识别番号 ({selectedFolders.length})
            </Button>
          )}
          <Button
            size="xs"
            variant="danger"
            disabled={batchBusy || selectedItems.length === 0}
            onClick={() => setBatchConfirm('delete')}
          >
            <Trash2 className="h-3.5 w-3.5" />
            批量删除
          </Button>
        </BatchActionBar>
      )}

      <ConfirmDialog
        open={batchConfirm !== null}
        onOpenChange={(open) => {
          if (!open && !batchBusy) setBatchConfirm(null)
        }}
        tone={batchConfirm === 'delete' ? 'danger' : 'default'}
        title={
          batchConfirm === 'delete'
            ? `永久删除已选 ${selectedItems.length} 项？`
            : `批量识别 ${selectedFolders.length} 个文件夹的番号？`
        }
        description={
          batchConfirm === 'delete'
            ? '将从磁盘永久删除所选文件及文件夹内全部内容，并通知 Jellyfin 刷新，操作不可恢复。'
            : '将自动从目录名/视频文件名提取番号并拉取元数据与封面（无番号的目录会自动跳过）。'
        }
        confirmLabel={batchConfirm === 'delete' ? '确认删除' : '开始识别'}
        pending={batchBusy}
        onConfirm={() => {
          if (batchConfirm) void runBatchAction(batchConfirm)
        }}
      >
        <div className="space-y-2 text-xs text-slate-300">
          <ul className="max-h-36 space-y-1 overflow-y-auto rounded-xl border border-white/[0.08] bg-white/[0.02] p-2.5">
            {(batchConfirm === 'scrape' ? selectedFolders : selectedItems).slice(0, 6).map((it) => (
              <li key={it.rel} className="truncate">
                · {it.kind === 'folder' ? '📁 ' : it.kind === 'video' ? '🎬 ' : '🖼️ '}
                {it.name}
              </li>
            ))}
            {(batchConfirm === 'scrape' ? selectedFolders : selectedItems).length > 6 && (
              <li className="text-slate-500">
                …及其他 {(batchConfirm === 'scrape' ? selectedFolders : selectedItems).length - 6} 项
              </li>
            )}
          </ul>
          {batchConfirm === 'delete' && protectedCount > 0 && (
            <p className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
              保护提示：顶层分类目录（movies / 里番）受保护不会被删除，将自动跳过 {protectedCount} 项。
            </p>
          )}
        </div>
      </ConfirmDialog>
    </div>
  )
}
