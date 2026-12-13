import { useEffect, useState, type CSSProperties, type RefObject } from 'react'
import { AlertTriangle, Loader2, Sparkles } from 'lucide-react'
import { api, apiUrl } from '@/lib/api'
import { cn } from '@/lib/utils'

function supportsNativeHls(): boolean {
  if (typeof document === 'undefined') return false
  try {
    const v = document.createElement('video')
    return Boolean(v.canPlayType('application/vnd.apple.mpegurl'))
  } catch {
    return false
  }
}

export interface AdultVideoPlayerProps {
  rel: string
  fileUrl: string
  playableNative: boolean
  posterUrl?: string
  ext?: string
  playbackRate?: number
  initialTime?: number
  videoRef?: RefObject<HTMLVideoElement | null>
  style?: CSSProperties
  className?: string
}

/**
 * 统一成人视频网页播放器：
 * - 原生兼容格式（MP4/MOV/WebM）优先原画直出，解码失败（如 HEVC/AC3）自动切实时转码；
 * - 非原生格式（WMV/MKV/AVI/TS 等）自动走实时转码：
 *   · Safari / iOS：POST /api/adult/hls → 原生 HLS (.m3u8)，零黑屏且支持原生进度条；
 *   · Chrome / Edge / Firefox：GET /api/adult/stream → 实时 fMP4 (H.264+AAC)，秒开无临时文件。
 */
export function AdultVideoPlayer({
  rel,
  fileUrl,
  playableNative,
  posterUrl,
  ext,
  playbackRate = 1,
  initialTime = 0,
  videoRef,
  style,
  className,
}: AdultVideoPlayerProps) {
  const [forceTranscode, setForceTranscode] = useState(!playableNative)
  const [hlsUrl, setHlsUrl] = useState<string | null>(null)
  const [hlsLoading, setHlsLoading] = useState(false)
  const [errMsg, setErrMsg] = useState<string | null>(null)

  useEffect(() => {
    setForceTranscode(!playableNative)
    setHlsUrl(null)
    setErrMsg(null)
  }, [rel, playableNative])

  const useNativeHls = forceTranscode && supportsNativeHls()

  useEffect(() => {
    if (!useNativeHls) return
    let cancelled = false
    let activeSid = ''
    setHlsLoading(true)
    setHlsUrl(null)
    setErrMsg(null)

    api
      .adultHlsStart(rel, Math.max(0, Math.floor(initialTime || 0)))
      .then((res) => {
        if (cancelled) {
          if (res.sid) api.adultHlsStop(res.sid).catch(() => {})
          return
        }
        if (!res.ok || !res.url) {
          setErrMsg(res.error || '转码启动失败')
        } else {
          activeSid = res.sid || ''
          setHlsUrl(res.url)
        }
      })
      .catch((e: Error) => {
        if (!cancelled) setErrMsg(e.message || '转码启动失败')
      })
      .finally(() => {
        if (!cancelled) setHlsLoading(false)
      })

    return () => {
      cancelled = true
      if (activeSid) {
        api.adultHlsStop(activeSid).catch(() => {})
      }
    }
  }, [rel, useNativeHls, initialTime])

  const seekQuery = initialTime && initialTime > 0 ? `&t=${Math.floor(initialTime)}` : ''
  const src = !forceTranscode
    ? apiUrl(fileUrl)
    : useNativeHls
      ? hlsUrl
        ? apiUrl(hlsUrl)
        : ''
      : apiUrl(`/api/adult/stream?rel=${encodeURIComponent(rel)}${seekQuery}`)

  return (
    <div className="relative flex w-full flex-col items-center justify-center bg-black">
      {hlsLoading && (
        <div className="flex min-h-[260px] w-full flex-col items-center justify-center gap-2.5 text-xs text-slate-300">
          <Loader2 className="h-6 w-6 animate-spin text-rose-400" />
          <span>正在启动实时转码（{ext || '视频'} → H.264）…</span>
        </div>
      )}

      {!hlsLoading && errMsg && (
        <div className="flex min-h-[240px] w-full flex-col items-center justify-center gap-2 p-6 text-center text-xs text-rose-300">
          <AlertTriangle className="h-6 w-6" />
          <p>{errMsg}</p>
          <p className="text-[11px] text-slate-500">
            可使用「外部播放器（Infuse / VLC）」或 Jellyfin 播放原画
          </p>
        </div>
      )}

      {!hlsLoading && !errMsg && src && (
        <>
          <video
            key={`${src}#${Math.floor(initialTime || 0)}`}
            ref={videoRef}
            src={src}
            poster={posterUrl ? apiUrl(posterUrl) : undefined}
            controls
            autoPlay
            playsInline
            preload={forceTranscode ? 'auto' : 'metadata'}
            onLoadedMetadata={(e) => {
              e.currentTarget.muted = false
              e.currentTarget.volume = 1
              e.currentTarget.playbackRate = playbackRate
              if (!forceTranscode && initialTime && initialTime > 0) {
                try {
                  e.currentTarget.currentTime = initialTime
                } catch {
                  // ignore seek before ready
                }
              }
            }}
            onError={() => {
              if (!forceTranscode) {
                // 原生 MP4 可能是 HEVC/AC3 导致浏览器解码失败，自动切转码
                setForceTranscode(true)
              } else {
                setErrMsg('视频转码播放失败，请尝试使用外部播放器或 Jellyfin 打开')
              }
            }}
            style={style}
            className={cn('max-h-[68vh] w-full bg-black object-contain', className)}
          />
          <div className="flex w-full items-center justify-between bg-[#0B0E16]/95 px-3 py-1.5 text-[11px] text-slate-400 border-t border-white/[0.06]">
            <span className="inline-flex items-center gap-1.5">
              {forceTranscode ? (
                <>
                  <Sparkles className="h-3 w-3 text-rose-400" />
                  <span className="text-rose-200">
                    实时转码播放中（{ext || '非原生格式'} → H.264{useNativeHls ? ' · HLS' : ''}）
                  </span>
                </>
              ) : (
                <span>原画直出（{ext || 'MP4'}）</span>
              )}
            </span>
            {!forceTranscode && (
              <button
                type="button"
                onClick={() => setForceTranscode(true)}
                className="rounded-md border border-white/15 px-2 py-0.5 text-[10px] text-slate-300 hover:bg-white/10 hover:text-white cursor-pointer"
              >
                黑屏/无声？切换转码
              </button>
            )}
          </div>
        </>
      )}
    </div>
  )
}
