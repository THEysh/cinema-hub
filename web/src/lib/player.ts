import { useEffect, useState } from 'react'
import { api, getApiBase } from '@/lib/api'

export type ExternalPlayerId =
  | 'web'
  | 'vlc'
  | 'outplayer'
  | 'nplayer'
  | 'fileball'
  | 'infuse'
  | 'vidhub'
  | 'senplayer'
  | 'mpv'
  | 'mxplayer'
  | 'android_chooser'

export type PlayerPlatform = 'all' | 'ios' | 'android'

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
    desc: '唤起 iOS / Android / 桌面 VLC 播放任意封装格式，移动端支持外挂字幕',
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
    badge: 'iOS',
    platform: 'ios',
    desc: '唤起 iOS nPlayer 硬解直放，完整支持内封中文字幕',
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
    id: 'vidhub',
    name: 'VidHub',
    badge: 'iOS / Mac',
    platform: 'ios',
    supportsSub: true,
    desc: '唤起 VidHub 播放原画直链，支持杜比视界与外挂字幕',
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
    id: 'mpv',
    name: 'mpv-android',
    badge: 'Android',
    platform: 'android',
    desc: '基于 mpv 内核，对 4K MKV 与 ASS 特效中文字幕支持极佳',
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
  if (isIosDevice()) {
    return {
      primaryLabel: '当前设备可用（全平台 / iOS）',
      primary: list.filter((p) => p.platform === 'all' || p.platform === 'ios'),
      secondaryLabel: '安卓端播放器',
      secondary: list.filter((p) => p.platform === 'android'),
    }
  }
  if (isAndroidDevice()) {
    return {
      primaryLabel: '当前设备可用（全平台 / Android）',
      primary: list.filter((p) => p.platform === 'all' || p.platform === 'android'),
      secondaryLabel: 'iOS / Mac 播放器',
      secondary: list.filter((p) => p.platform === 'ios'),
    }
  }
  return {
    primaryLabel: '全平台 / iOS / Mac',
    primary: list.filter((p) => p.platform === 'all' || p.platform === 'ios'),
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
    default:
      return { url: absoluteMediaUrl, passedSub: false }
  }
}

export type ExternalPlayTarget =
  | { kind: 'adult'; rel: string; title?: string }
  | { kind: 'jf'; id: string; season?: number; episode?: number; title?: string }

/**
 * Request a short-lived signed stream URL (no browser cookie required for external apps)
 * and invoke the selected iOS / Android / desktop native player via URL Scheme.
 */
export async function launchExternalPlayer(
  target: ExternalPlayTarget,
  explicitPlayer?: ExternalPlayerId,
): Promise<{ ok: boolean; error?: string; player: ExternalPlayerId; url?: string; hasSub?: boolean }> {
  const chosen = explicitPlayer || getExternalPlayer()
  const player: ExternalPlayerId = chosen === 'web' ? 'vlc' : chosen
  const res = await api.createPlayTicket(
    target.kind === 'adult'
      ? { kind: 'adult', rel: target.rel }
      : { kind: 'jf', id: target.id, season: target.season, episode: target.episode },
  )
  if (!res.ok || !res.url) {
    return { ok: false, error: res.error || '无法生成播放直链', player }
  }
  const origin = getApiBase() || window.location.origin
  const baseOrigin = origin.endsWith('/') ? origin : origin + '/'
  const absUrl = new URL(res.url, baseOrigin).toString()
  const absSubUrl = res.sub_url ? new URL(res.sub_url, baseOrigin).toString() : undefined
  const { url: schemeUrl, passedSub } = buildExternalPlayerUrl(player, absUrl, absSubUrl)
  // Safari / Chrome handle location.href for custom URL schemes cleanly without opening a blank tab
  window.location.href = schemeUrl
  return { ok: true, player, url: absUrl, hasSub: passedSub }
}
