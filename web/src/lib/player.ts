import { useEffect, useState } from 'react'
import { api, getApiBase } from '@/lib/api'

export type ExternalPlayerId =
  | 'web'
  | 'vlc'
  | 'vidhub'
  | 'copy_url'
  | 'outplayer'
  | 'nplayer'
  | 'fileball'
  | 'infuse'
  | 'senplayer'
  | 'mpvkt'
  | 'nextplayer'
  | 'nova'
  | 'justplayer'
  | 'reex'
  | 'mpv'
  | 'mxplayer'
  | 'android_chooser'

export type PlayerPlatform = 'all' | 'ios' | 'android' | 'mobile'

export interface ExternalPlayerOption {
  id: ExternalPlayerId
  name: string
  badge: string
  platform: PlayerPlatform
  supportsSub?: boolean
  desc: string
}

export const EXTERNAL_PLAYERS: ExternalPlayerOption[] = [
  {
    id: 'web',
    name: '网页 / Jellyfin 默认',
    badge: '全平台',
    platform: 'all',
    desc: '浏览器默认行为，支持网页播放与 Jellyfin 详情页/单集直达',
  },
  {
    id: 'vlc',
    name: 'VLC',
    badge: '全平台',
    platform: 'all',
    supportsSub: true,
    desc: '唤起 iOS / Android / 鸿蒙 / 桌面 VLC 播放任意封装格式，移动端支持外挂字幕',
  },
  {
    id: 'vidhub',
    name: 'VidHub',
    badge: '全平台 / 鸿蒙',
    platform: 'all',
    supportsSub: true,
    desc: '唤起 iOS / Mac / Android / 鸿蒙 VidHub 播放原画直链，支持杜比视界与外挂字幕',
  },
  {
    id: 'copy_url',
    name: '复制原画直链',
    badge: '全平台 / 鸿蒙',
    platform: 'all',
    desc: '复制短期签名 HTTP 原画直链，可粘贴至纯血鸿蒙（爆米花/恒星/华为视频）或任意网络串流播放器',
  },
  {
    id: 'outplayer',
    name: 'Outplayer',
    badge: 'iOS',
    platform: 'ios',
    desc: '基于 mpv 内核，MKV / ASS / SRT 中文字幕渲染完整不缺字',
  },
  {
    id: 'nplayer',
    name: 'nPlayer',
    badge: 'iOS / Android',
    platform: 'mobile',
    desc: '唤起 iOS / Android nPlayer 硬解直放，完整支持内封中文字幕',
  },
  {
    id: 'fileball',
    name: 'Fileball',
    badge: 'iOS / Mac',
    platform: 'ios',
    desc: '唤起 Fileball 直放原画视频，中文字幕支持完整',
  },
  {
    id: 'infuse',
    name: 'Infuse',
    badge: 'iOS / Mac',
    platform: 'ios',
    supportsSub: true,
    desc: '唤起 iPhone / iPad / Mac 的 Infuse 直放 4K / MKV / WMV 原画',
  },
  {
    id: 'senplayer',
    name: 'SenPlayer',
    badge: 'iOS',
    platform: 'ios',
    supportsSub: true,
    desc: '唤起 SenPlayer 硬解直放，轻量流畅并支持外挂字幕',
  },
  {
    id: 'mpvkt',
    name: 'mpvKt',
    badge: 'Android',
    platform: 'android',
    desc: '新一代开源 mpv 播放器，现代界面，4K HDR 与 ASS 特效中文字幕表现极佳',
  },
  {
    id: 'nextplayer',
    name: 'Next Player',
    badge: 'Android',
    platform: 'android',
    desc: '轻量无广告开源播放器（Media3/ExoPlayer 内核），手势与倍速切换流畅',
  },
  {
    id: 'nova',
    name: 'Nova Video Player',
    badge: 'Android / TV',
    platform: 'android',
    desc: '安卓手机 / 平板 / TV 经典开源播放器，硬件解码兼容性强',
  },
  {
    id: 'justplayer',
    name: 'Just Player',
    badge: 'Android',
    platform: 'android',
    desc: '极简开源 ExoPlayer 播放器，杜比视界与 HDR10+ 直出口碑极佳',
  },
  {
    id: 'reex',
    name: 'Reex',
    badge: 'Android',
    platform: 'android',
    desc: '热门 libmpv 播放器，高码率 4K 原画与 ASS 特效字幕友好',
  },
  {
    id: 'mpv',
    name: 'mpv-android',
    badge: 'Android',
    platform: 'android',
    desc: '经典 mpv 内核安卓版，对 4K MKV 与 ASS 特效中文字幕支持极佳',
  },
  {
    id: 'mxplayer',
    name: 'MX Player',
    badge: 'Android',
    platform: 'android',
    desc: '唤起安卓 MX Player（兼容免费版/Pro）硬解直放',
  },
  {
    id: 'android_chooser',
    name: '安卓系统选择',
    badge: 'Android',
    platform: 'android',
    desc: '调用安卓系统弹窗，从手机已安装的任意播放器中任选开播',
  },
]

const LS_PLAYER = 'finder.v2.player'
const PLAYER_EVT = 'finder:player-change'

export function getExternalPlayer(): ExternalPlayerId {
  try {
    const v = localStorage.getItem(LS_PLAYER) as ExternalPlayerId | null
    if (v && EXTERNAL_PLAYERS.some((p) => p.id === v)) return v
  } catch {
    // ignore
  }
  return 'web'
}

export function setExternalPlayer(id: ExternalPlayerId) {
  try {
    localStorage.setItem(LS_PLAYER, id)
    window.dispatchEvent(new CustomEvent(PLAYER_EVT, { detail: id }))
  } catch {
    // ignore
  }
}

export function useExternalPlayer(): [ExternalPlayerId, (id: ExternalPlayerId) => void] {
  const [player, setPlayer] = useState<ExternalPlayerId>(() => getExternalPlayer())

  useEffect(() => {
    const onChange = () => setPlayer(getExternalPlayer())
    window.addEventListener(PLAYER_EVT, onChange)
    window.addEventListener('storage', onChange)
    return () => {
      window.removeEventListener(PLAYER_EVT, onChange)
      window.removeEventListener('storage', onChange)
    }
  }, [])

  return [
    player,
    (id: ExternalPlayerId) => {
      setExternalPlayer(id)
      setPlayer(id)
    },
  ]
}

export function playerDisplayName(id: ExternalPlayerId): string {
  return EXTERNAL_PLAYERS.find((p) => p.id === id)?.name || '外部播放器'
}

export function isIosDevice(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  return /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
}

export function isAndroidDevice(): boolean {
  if (typeof navigator === 'undefined') return false
  return /Android/i.test(navigator.userAgent || '')
}

/**
 * Detect HarmonyOS NEXT (5.x+ OpenHarmony) where Android intent:// is removed.
 * Note: HarmonyOS 4.x includes "Android" in UA and continues to support Android intent://.
 */
export function isHarmonyDevice(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  return /OpenHarmony/i.test(ua) && !/Android/i.test(ua)
}

export function isStandalonePwa(): boolean {
  if (typeof window === 'undefined') return false
  const nav = window.navigator as Navigator & { standalone?: boolean }
  return Boolean(nav.standalone) || window.matchMedia?.('(display-mode: standalone)')?.matches
}

/**
 * Group players by device relevance so mobile pickers stay focused while still exposing all options.
 */
export function getGroupedPlayers(includeWeb = true): {
  primaryLabel: string
  primary: ExternalPlayerOption[]
  secondaryLabel: string
  secondary: ExternalPlayerOption[]
} {
  const list = includeWeb ? EXTERNAL_PLAYERS : EXTERNAL_PLAYERS.filter((p) => p.id !== 'web')
  if (isHarmonyDevice()) {
    return {
      primaryLabel: '当前设备可用（纯血鸿蒙 / 全平台）',
      primary: list.filter((p) => p.platform === 'all'),
      secondaryLabel: 'Android / iOS 播放器',
      secondary: list.filter((p) => p.platform !== 'all'),
    }
  }
  if (isIosDevice()) {
    return {
      primaryLabel: '当前设备可用（全平台 / iOS）',
      primary: list.filter((p) => p.platform === 'all' || p.platform === 'ios' || p.platform === 'mobile'),
      secondaryLabel: '安卓端播放器',
      secondary: list.filter((p) => p.platform === 'android'),
    }
  }
  if (isAndroidDevice()) {
    return {
      primaryLabel: '当前设备可用（全平台 / Android）',
      primary: list.filter((p) => p.platform === 'all' || p.platform === 'android' || p.platform === 'mobile'),
      secondaryLabel: 'iOS / Mac 播放器',
      secondary: list.filter((p) => p.platform === 'ios'),
    }
  }
  return {
    primaryLabel: '全平台 / iOS / Mac',
    primary: list.filter((p) => p.platform === 'all' || p.platform === 'ios' || p.platform === 'mobile'),
    secondaryLabel: 'Android 播放器',
    secondary: list.filter((p) => p.platform === 'android'),
  }
}

export function buildExternalPlayerUrl(
  player: ExternalPlayerId,
  absoluteMediaUrl: string,
  absoluteSubUrl?: string,
): { url: string; passedSub: boolean } {
  const enc = encodeURIComponent(absoluteMediaUrl)
  const subEnc = absoluteSubUrl ? encodeURIComponent(absoluteSubUrl) : ''
  const scheme = absoluteMediaUrl.startsWith('https://') ? 'https' : 'http'
  const stripped = absoluteMediaUrl.replace(/^https?:\/\//i, '')

  switch (player) {
    case 'outplayer':
      return { url: `outplayer://${absoluteMediaUrl}`, passedSub: false }
    case 'nplayer':
      return { url: `nplayer-${absoluteMediaUrl}`, passedSub: false }
    case 'fileball':
      return { url: `filebox://play?url=${enc}`, passedSub: false }
    case 'infuse':
      return {
        url: `infuse://x-callback-url/play?url=${enc}${subEnc ? `&sub=${subEnc}` : ''}`,
        passedSub: Boolean(subEnc),
      }
    case 'vidhub':
      return {
        url: `open-vidhub://x-callback-url/open?url=${enc}${subEnc ? `&sub=${subEnc}` : ''}`,
        passedSub: Boolean(subEnc),
      }
    case 'senplayer':
      return {
        url: `SenPlayer://x-callback-url/play?url=${enc}${subEnc ? `&sub=${subEnc}` : ''}`,
        passedSub: Boolean(subEnc),
      }
    case 'vlc': {
      if (isIosDevice()) {
        return {
          url: `vlc-x-callback://x-callback-url/stream?url=${enc}${subEnc ? `&sub=${subEnc}` : ''}`,
          passedSub: Boolean(subEnc),
        }
      }
      if (isAndroidDevice()) {
        const subExtra = subEnc ? `S.subtitles_location=${subEnc};` : ''
        return {
          url: `intent://${stripped}#Intent;scheme=${scheme};package=org.videolan.vlc;type=video/*;${subExtra}end`,
          passedSub: Boolean(subEnc),
        }
      }
      return { url: `vlc://${absoluteMediaUrl}`, passedSub: false }
    }
    case 'mpvkt':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};package=com.github.abdallahmehiz.mpvkt;type=video/*;end`,
        passedSub: false,
      }
    case 'nextplayer':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};package=dev.anilbeesetti.nextplayer;type=video/*;end`,
        passedSub: false,
      }
    case 'nova':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};package=org.courville.nova;type=video/*;end`,
        passedSub: false,
      }
    case 'justplayer':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};package=com.brouken.player;type=video/*;end`,
        passedSub: false,
      }
    case 'reex':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};package=xyz.re.player.ex;type=video/*;end`,
        passedSub: false,
      }
    case 'mpv':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};package=is.xyz.mpv;type=video/*;end`,
        passedSub: false,
      }
    case 'mxplayer': {
      // Chrome intent:// 无法序列化 Android Parcelable[] (Uri[] subs)，故不再误传 VLC 专属 S.subtitles_location，
      // 且不写死免费版包名以同时兼容 MX Player Free 与 Pro。
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};type=video/*;end`,
        passedSub: false,
      }
    }
    case 'android_chooser':
      return {
        url: `intent://${stripped}#Intent;scheme=${scheme};type=video/*;end`,
        passedSub: false,
      }
    case 'copy_url':
    default:
      return { url: absoluteMediaUrl, passedSub: false }
  }
}

let _lanBaseOrigin = ''

export function setLanBaseOrigin(lanUrl?: string) {
  const s = (lanUrl || '').trim().replace(/\/+$/, '')
  if (/^https?:\/\//i.test(s)) {
    _lanBaseOrigin = s
  }
}

function resolveShareableOrigin(): string {
  const raw = (getApiBase() || window.location.origin).trim().replace(/\/+$/, '')
  try {
    const u = new URL(raw)
    const h = u.hostname.toLowerCase()
    if ((h === 'localhost' || h === '127.0.0.1' || h === '[::1]') && _lanBaseOrigin) {
      return _lanBaseOrigin
    }
  } catch {
    // ignore
  }
  return raw
}

/**
 * Synchronous clipboard copy that works inside Radix UI Dialog focus traps,
 * on non-HTTPS LAN HTTP origins, and on iOS Safari / PWA.
 */
export function copyTextSync(text: string): boolean {
  if (!text) return false
  try {
    // Mount inside active Radix Dialog ([role="dialog"]) so FocusScope never steals focus away
    const active = document.activeElement as HTMLElement | null
    const container = (active?.closest?.('[role="dialog"]') as HTMLElement | null) || document.body

    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('aria-hidden', 'true')
    ta.style.position = 'fixed'
    ta.style.top = '0'
    ta.style.left = '0'
    ta.style.width = '1px'
    ta.style.height = '1px'
    ta.style.padding = '0'
    ta.style.border = 'none'
    ta.style.outline = 'none'
    ta.style.boxShadow = 'none'
    ta.style.background = 'transparent'
    ta.style.fontSize = '16px'
    ta.style.opacity = '0.01'
    container.appendChild(ta)

    ta.focus({ preventScroll: true })
    ta.select()
    try {
      ta.setSelectionRange(0, text.length)
    } catch {
      // ignore
    }
    const ok = document.execCommand('copy')
    container.removeChild(ta)
    // Restore focus to previously focused trigger button
    active?.focus?.({ preventScroll: true })
    return ok
  } catch {
    return false
  }
}

export async function copyTextSafe(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (window.isSecureContext && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fallback for non-HTTPS LAN origins or iOS Safari
  }
  return copyTextSync(text)
}

export type ExternalPlayTarget =
  | { kind: 'adult'; rel: string; title?: string }
  | { kind: 'jf'; id: string; season?: number; episode?: number; title?: string }

const _ticketCache = new Map<string, { url: string; subUrl?: string; ts: number }>()
const TICKET_CACHE_TTL_MS = 90_000

function targetCacheKey(target: ExternalPlayTarget): string {
  if (target.kind === 'adult') return `adult:${target.rel}`
  return `jf:${target.id}:${target.season ?? ''}:${target.episode ?? ''}`
}

export function getCachedPlayUrl(target: ExternalPlayTarget): string | null {
  const hit = _ticketCache.get(targetCacheKey(target))
  if (!hit) return null
  if (Date.now() - hit.ts > TICKET_CACHE_TTL_MS) {
    _ticketCache.delete(targetCacheKey(target))
    return null
  }
  return hit.url
}

/**
 * Background prefetch of a short-lived signed play URL so clicking "Copy URL" on iOS
 * can execute synchronously inside the user tap handler without losing gesture activation.
 */
export async function prefetchPlayUrl(target: ExternalPlayTarget): Promise<string | null> {
  const existing = getCachedPlayUrl(target)
  if (existing) return existing
  try {
    const res = await api.createPlayTicket(
      target.kind === 'adult'
        ? { kind: 'adult', rel: target.rel }
        : { kind: 'jf', id: target.id, season: target.season, episode: target.episode },
    )
    if (!res.ok || !res.url) return null
    const baseOrigin = resolveShareableOrigin() + '/'
    const absUrl = new URL(res.url, baseOrigin).toString()
    const absSubUrl = res.sub_url ? new URL(res.sub_url, baseOrigin).toString() : undefined
    _ticketCache.set(targetCacheKey(target), { url: absUrl, subUrl: absSubUrl, ts: Date.now() })
    return absUrl
  } catch {
    return null
  }
}

/**
 * Request a short-lived signed stream URL (no browser cookie required for external apps)
 * and invoke the selected iOS / Android / HarmonyOS / desktop native player via URL Scheme.
 */
export async function launchExternalPlayer(
  target: ExternalPlayTarget,
  explicitPlayer?: ExternalPlayerId,
): Promise<{
  ok: boolean
  error?: string
  player: ExternalPlayerId
  url?: string
  hasSub?: boolean
  copied?: boolean
}> {
  const chosen = explicitPlayer || getExternalPlayer()
  const player: ExternalPlayerId = chosen === 'web' ? 'vlc' : chosen

  // Fast synchronous path for copy_url when ticket was prefetched (critical for iOS Safari!)
  if (player === 'copy_url') {
    const cached = getCachedPlayUrl(target)
    if (cached) {
      const copied = copyTextSync(cached)
      return { ok: true, player, url: cached, hasSub: false, copied }
    }
  }

  const res = await api.createPlayTicket(
    target.kind === 'adult'
      ? { kind: 'adult', rel: target.rel }
      : { kind: 'jf', id: target.id, season: target.season, episode: target.episode },
  )
  if (!res.ok || !res.url) {
    return { ok: false, error: res.error || '无法生成播放直链', player }
  }
  const baseOrigin = resolveShareableOrigin() + '/'
  const absUrl = new URL(res.url, baseOrigin).toString()
  const absSubUrl = res.sub_url ? new URL(res.sub_url, baseOrigin).toString() : undefined
  _ticketCache.set(targetCacheKey(target), { url: absUrl, subUrl: absSubUrl, ts: Date.now() })

  if (player === 'copy_url') {
    const copied = await copyTextSafe(absUrl)
    return { ok: true, player, url: absUrl, hasSub: false, copied }
  }

  const { url: schemeUrl, passedSub } = buildExternalPlayerUrl(player, absUrl, absSubUrl)
  // Safari / Chrome handle location.href for custom URL schemes cleanly without opening a blank tab
  window.location.href = schemeUrl
  return { ok: true, player, url: absUrl, hasSub: passedSub }
}
