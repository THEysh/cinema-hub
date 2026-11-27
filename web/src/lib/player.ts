import { useEffect, useState } from 'react'
import { api, getApiBase } from '@/lib/api'

export type ExternalPlayerId = 'web' | 'infuse' | 'vidhub' | 'senplayer' | 'vlc' | 'streamyfin'

export interface ExternalPlayerOption {
  id: ExternalPlayerId
  name: string
  badge: string
  desc: string
}

export const EXTERNAL_PLAYERS: ExternalPlayerOption[] = [
  {
    id: 'web',
    name: '网页 / Jellyfin 默认',
    badge: '通用',
    desc: '桌面与手机浏览器默认行为，支持网页直放与 Jellyfin 详情页直达',
  },
  {
    id: 'streamyfin',
    name: 'Streamyfin',
    badge: 'iOS Jellyfin',
    desc: '一键唤起 Streamyfin App 并自动复制当前片名（注：Streamyfin 为 Jellyfin 专属客户端，暂不支持直接传入外部直链播放）',
  },
  {
    id: 'infuse',
    name: 'Infuse',
    badge: 'iOS 推荐',
    desc: '一键唤起 iPhone / iPad / Mac 的 Infuse 直放 4K / MKV / WMV 原画',
  },
  {
    id: 'vidhub',
    name: 'VidHub',
    badge: 'iOS / Mac',
    desc: '一键唤起 VidHub 播放原画直链，支持杜比视界与字幕',
  },
  {
    id: 'senplayer',
    name: 'SenPlayer',
    badge: 'iOS',
    desc: '一键唤起 SenPlayer 硬解直放，轻量流畅',
  },
  {
    id: 'vlc',
    name: 'VLC',
    badge: '全平台',
    desc: '一键唤起 iOS / Android / 桌面 VLC 播放任意封装格式',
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

export function isStandalonePwa(): boolean {
  if (typeof window === 'undefined') return false
  const nav = window.navigator as Navigator & { standalone?: boolean }
  return Boolean(nav.standalone) || window.matchMedia?.('(display-mode: standalone)')?.matches
}

export function buildExternalPlayerUrl(player: ExternalPlayerId, absoluteMediaUrl: string): string {
  const enc = encodeURIComponent(absoluteMediaUrl)
  switch (player) {
    case 'streamyfin':
      return 'streamyfin://'
    case 'infuse':
      return `infuse://x-callback-url/play?url=${enc}`
    case 'vidhub':
      return `open-vidhub://x-callback-url/open?url=${enc}`
    case 'senplayer':
      return `SenPlayer://x-callback-url/play?url=${enc}`
    case 'vlc':
      return `vlc-x-callback://x-callback-url/stream?url=${enc}`
    default:
      return absoluteMediaUrl
  }
}

/**
 * Request a short-lived signed stream URL (no browser cookie required for external apps)
 * and invoke the selected iOS / desktop native player via URL Scheme.
 */
export async function launchExternalPlayer(
  target: { kind: 'adult'; rel: string; title?: string } | { kind: 'jf'; id: string; title?: string },
  explicitPlayer?: ExternalPlayerId,
): Promise<{ ok: boolean; error?: string; player: ExternalPlayerId; copiedTitle?: boolean }> {
  const chosen = explicitPlayer || getExternalPlayer()
  const player: ExternalPlayerId = chosen === 'web' ? 'infuse' : chosen
  // Streamyfin 是 Jellyfin 专属客户端，不支持外部任意视频直链：拉起 App 并把片名复制到剪贴板方便直搜
  if (player === 'streamyfin') {
    let copiedTitle = false
    if (target.title) {
      try {
        await navigator.clipboard.writeText(target.title)
        copiedTitle = true
      } catch {
        // ignore clipboard denial on insecure HTTP
      }
    }
    window.location.href = 'streamyfin://'
    return { ok: true, player, copiedTitle }
  }
  const res = await api.createPlayTicket(
    target.kind === 'adult' ? { kind: 'adult', rel: target.rel } : { kind: 'jf', id: target.id },
  )
  if (!res.ok || !res.url) {
    return { ok: false, error: res.error || '无法生成播放直链', player }
  }
  const origin = getApiBase() || window.location.origin
  const absUrl = new URL(res.url, origin.endsWith('/') ? origin : origin + '/').toString()
  const schemeUrl = buildExternalPlayerUrl(player, absUrl)
  // iOS Safari handles location.href for custom URL schemes cleanly without opening a blank tab
  window.location.href = schemeUrl
  return { ok: true, player }
}
