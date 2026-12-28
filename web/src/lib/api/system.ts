/**
 * 系统设置、在线更新、多盘管理、SMART 健康与 qB 配置（/api/ping、/api/portal、/api/settings*、/api/system/*、/api/disks*、/api/health/smart*、/api/doctor、/api/qb/prefs）类型与 API 请求方法。
 */

import { apiFetch, apiPost } from './core'

export interface PingResp {
  ok: boolean
  save_path?: string
  scope?: 'lan' | 'wan' | string
  ip?: string
  lan_ip?: string
  lan_url?: string
}

export interface PortalMediaServerMeta {
  type?: 'jellyfin' | 'emby' | string
  configured_type?: 'auto' | 'jellyfin' | 'emby' | string
  display_name?: string
  server_name?: string
  version?: string
}

export interface PortalResp {
  ok?: boolean
  jellyfin?: number | string
  qbittorrent?: number | string
  streamer?: number | string
  jellyfin_url?: string
  media_server?: PortalMediaServerMeta
  qb_url?: string
  scope?: 'lan' | 'wan' | string
  stream_same?: boolean
}

export function isEmbyServer(portal?: PortalResp | null, explicitType?: string): boolean {
  const t = (explicitType || '').trim().toLowerCase()
  if (t === 'emby') return true
  if (t === 'jellyfin') return false
  return (portal?.media_server?.type || '').toLowerCase() === 'emby'
}

export function mediaServerDisplayName(portal?: PortalResp | null, explicitType?: string): 'Emby' | 'Jellyfin' {
  return isEmbyServer(portal, explicitType) ? 'Emby' : 'Jellyfin'
}

/**
 * Resolve clickable Jellyfin & qBittorrent URLs from /api/portal.
 * If backend returns http://127.0.0.1:<port> while browser is opened via LAN IP,
 * swap hostname to current window.location.hostname so phones & LAN PCs connect cleanly.
 */
export function resolvePortalUrls(portal?: PortalResp | null): { jellyfin: string; qb: string } {
  if (!portal) return { jellyfin: '', qb: '' }
  const host = typeof window !== 'undefined' ? window.location.hostname : '127.0.0.1'
  const proto = typeof window !== 'undefined' ? window.location.protocol : 'http:'

  const fixUrl = (rawUrl: string | undefined, hasField: boolean, port?: number | string) => {
    if (rawUrl && /^https?:\/\//i.test(rawUrl)) {
      try {
        const u = new URL(rawUrl)
        if ((u.hostname === '127.0.0.1' || u.hostname === 'localhost') && host !== '127.0.0.1' && host !== 'localhost') {
          u.hostname = host
          return u.toString().replace(/\/$/, '')
        }
        return rawUrl.replace(/\/$/, '')
      } catch {
        return rawUrl
      }
    }
    // Explicit empty string from backend (e.g. WAN hides qBittorrent) -> keep hidden
    if (hasField) return ''
    const p = Number(port)
    if (p > 0) return `${proto}//${host}:${p}`
    return ''
  }

  return {
    jellyfin: fixUrl(portal.jellyfin_url, Object.prototype.hasOwnProperty.call(portal, 'jellyfin_url'), portal.jellyfin),
    qb: fixUrl(portal.qb_url, Object.prototype.hasOwnProperty.call(portal, 'qb_url'), portal.qbittorrent),
  }
}

/**
 * Build a clickable Jellyfin Dashboard API Keys page URL for the user's browser.
 * Respects custom JELLYFIN_PORT from /api/portal when jellyfin_url uses the internal Docker hostname.
 */
export function buildJellyfinApiKeysUrl(
  jellyfinUrl?: string,
  jellyfinPublicUrl?: string,
  portal?: PortalResp | null,
  serverType?: string,
): string {
  const suffix = isEmbyServer(portal, serverType)
    ? '/web/index.html#!/apikeys'
    : '/web/index.html#!/apikeys.html'
  const pub = (jellyfinPublicUrl || '').trim().replace(/\/+$/, '')
  if (pub && /^https?:\/\//i.test(pub)) {
    return `${pub}${suffix}`
  }
  const raw = (jellyfinUrl || '').trim()
  const browserHost = typeof window !== 'undefined' ? window.location.hostname : '127.0.0.1'
  try {
    if (raw) {
      const u = new URL(raw)
      if (u.hostname === 'jellyfin' || u.hostname === 'emby') {
        const resolved = resolvePortalUrls(portal).jellyfin
        if (resolved) return `${resolved}${suffix}`
      }
      const host =
        u.hostname === 'jellyfin' || u.hostname === 'emby' || u.hostname === 'host.docker.internal'
          ? browserHost
          : u.hostname
      const port = u.port || (u.protocol === 'https:' ? '' : '8096')
      return `${u.protocol}//${host}${port ? `:${port}` : ''}${suffix}`
    }
  } catch {
    // fallback below
  }
  const resolved = resolvePortalUrls(portal).jellyfin
  if (resolved) return `${resolved}${suffix}`
  return `http://${browserHost}:8096${suffix}`
}

/**
 * Split a category path like "tv/日番" into server's { cat_key: "tv", cat_path: "tv/日番" }.
 */

export interface SmartDisk {
  device_id: string
  drive: string
  name: string
  bus: string
  size_gb: number
  health: string
  temp: number | null
  read_err_total: number
  read_err_unc: number
  err_delta: number
  power_on_hours: number
  level: 'ok' | 'warn' | 'crit' | 'alert' | 'handled'
}

export interface HostVolume {
  drive: string
  letter: string
  label: string
  fs: string
  total_gb: number
  free_gb: number
  bus: string
  health: string
  temp: number | null
  read_err_unc: number
  level: 'ok' | 'warn' | 'crit' | 'alert' | 'handled'
  is_system: boolean
}

export interface SmartResp {
  ok: boolean
  available: boolean
  at?: number
  iso?: string
  disks: SmartDisk[]
  volumes?: HostVolume[]
}

export interface DiskItem {
  id: string
  label: string
  root: string
  host_root?: string
  drive?: string
  free: number
  free_gb: number
  online: boolean
  mode?: 'rw' | 'ro'
  writable?: boolean
  primary?: boolean
  pending_action?: string
  pending_host_path?: string
}

export interface DisksResp {
  ok: boolean
  disks: DiskItem[]
  pending_disks?: Array<{ id: string; mount: string; host_path: string; label?: string }>
  pending_restart?: boolean
  pending_changes?: string[]
  apply_cmd?: string
  media_default?: string
}


export interface DiskImpactResp {
  ok: boolean
  id: string
  mount: string
  media_records: number
  qb_torrents: number
  ledger_rows: number
  is_media_default: boolean
}


export interface DoctorResp {
  ok: boolean
  verdict?: string
  fails?: number
  warns?: number
  at?: number
  rows?: Array<{ level: string; label: string; detail: string }>
}


export interface QbPrefs {
  dl_limit_mbps: number
  up_limit_mbps: number
  alt_dl_limit_mbps: number
  alt_up_limit_mbps: number
  alt_speed_on: boolean
  queueing_enabled: boolean
  max_active_downloads: number
  max_active_uploads: number
  max_active_torrents: number
  max_connec: number
  max_connec_per_torrent: number
  dht: boolean
  pex: boolean
  lsd: boolean
  incomplete_files_ext: boolean
}

export interface SystemUpdateJob {
  state: 'idle' | 'pulling' | 'recreating' | 'done' | 'error' | 'cancelled' | string
  stage?: string
  target_version: string
  progress?: number
  downloaded_bytes?: number
  total_bytes?: number
  layers_done?: number
  layers_total?: number
  elapsed_sec?: number
  message: string
  error: string
  started_at: number
  updated_at: number
}

export interface SystemVersionResp {
  ok: boolean
  current_version: string
  latest_version: string
  latest_tag: string
  has_update: boolean
  release_name: string
  release_notes: string
  release_url: string
  published_at: string
  source: string
  checked_at: number
  repo: string
  image_repo: string
  can_self_update: boolean
  update_cmd: string
  job?: SystemUpdateJob
  error?: string
}

export interface SystemUpdateResp {
  ok: boolean
  mode: 'self_update' | 'manual' | string
  target_version?: string
  already_running?: boolean
  update_cmd?: string
  job?: SystemUpdateJob
  error?: string
}

export interface DetectQbResp {
  ok: boolean
  found: Array<{
    url: string
    version?: string
    needs_auth?: boolean
    latency_ms?: number
  }>
  scanned: number
  elapsed_ms: number
  error?: string
}

export interface DetectJellyfinResp {
  ok: boolean
  found: Array<{
    url: string
    server_type?: 'jellyfin' | 'emby' | string
    server_name?: string
    version?: string
    is_builtin?: boolean
    latency_ms?: number
  }>
  has_builtin_jellyfin?: boolean
  scanned: number
  elapsed_ms: number
  error?: string
}

export interface DetectProxyResp {
  ok: boolean
  found: Array<{
    url: string
    host: string
    port: number
    label: string
    latency_ms?: number
  }>
  scanned: number
  elapsed_ms: number
  error?: string
}

export interface SecretFieldMeta {
  is_set: boolean
  masked: string
  source: 'file' | 'env' | 'default' | 'unset' | string
}

export interface RuntimeSettingsResp {
  ok: boolean
  needs_setup: boolean
  setup_completed: boolean
  updated_at: number
  auth_mode?: '' | 'account' | 'broken' | string
  auth_changed?: boolean
  d1_root?: string
  values: Record<string, string>
  sources: Record<string, 'file' | 'env' | 'default' | 'unset' | string>
  secrets: Record<string, SecretFieldMeta>
  disks?: Array<{ id?: string; label?: string; root?: string }>
  error?: string
}

export interface SettingsTestResp {
  ok: boolean
  target: string
  message?: string
  error?: string
  latency_ms?: number
  version?: string
  qb_save_path?: string
  expected_save_path?: string
  save_path_match?: boolean
  server_name?: string
  username?: string
  indexer_count?: number
  enabled_count?: number
  suggested_url?: string
  suggested_field?: string
  suggested_message?: string
}

export interface FsBrowseResp {
  ok: boolean
  error?: string
  path: string
  parent: string
  roots: Array<{
    path: string
    name: string
    free_bytes: number
    total_bytes: number
    writable: boolean
  }>
  dirs: Array<{
    name: string
    path: string
    writable: boolean
  }>
}


export const systemApi = {
  ping: () => apiFetch<PingResp>('/api/ping'),
  portal: () => apiFetch<PortalResp>('/api/portal'),
  smart: () => apiFetch<SmartResp>('/api/health/smart'),
  smartAck: (device_id: string) =>
    apiPost<{ ok: boolean; acked_unc?: number; error?: string }>('/api/health/smart/ack', { device_id }),
  disks: () => apiFetch<DisksResp>('/api/disks'),
  diskDefault: (disk: string) => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/disks/default', { disk }),
  diskAdd: (payload: { host_path: string; label?: string }) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/disks/add', payload),
  diskUpdate: (payload: { id: string; label?: string; mode?: 'rw' | 'ro'; host_path?: string }) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/disks/update', payload),
  diskImpact: (id: string) => apiFetch<DiskImpactResp>(`/api/disks/impact?id=${encodeURIComponent(id)}`),
  diskRemove: (payload: { id: string; purge_records?: boolean; delete_qb?: boolean }) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/disks/remove', payload),
  diskRevert: () => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/disks/revert', {}),
  doctor: (force = false) => apiFetch<DoctorResp>(`/api/doctor${force ? '?force=1' : ''}`),
  qbPrefs: () => apiFetch<{ ok: boolean; prefs?: QbPrefs; error?: string }>('/api/qb/prefs'),
  saveQbPrefs: (patch: Partial<QbPrefs>) =>
    apiFetch<{ ok: boolean; msg?: string; error?: string }>('/api/qb/prefs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  settings: () => apiFetch<RuntimeSettingsResp>('/api/settings'),
  saveSettings: (payload: {
    values?: Record<string, string>
    clear_secrets?: string[]
    complete_setup?: boolean
    skip_setup?: boolean
  }) => apiPost<RuntimeSettingsResp>('/api/settings', payload),
  testSettings: (target: 'qb' | 'jellyfin' | 'tmdb' | 'mteam' | 'mteam_login', config?: Record<string, string>) =>
    apiPost<SettingsTestResp>('/api/settings/test', { target, config: config || {} }),
  detectQb: (hint_url?: string) =>
    apiPost<DetectQbResp>('/api/settings/detect-qb', hint_url ? { hint_url } : {}),
  detectJellyfin: (hint_url?: string) =>
    apiPost<DetectJellyfinResp>('/api/settings/detect-jellyfin', hint_url ? { hint_url } : {}),
  detectProxy: () =>
    apiPost<DetectProxyResp>('/api/settings/detect-proxy', {}),
  detectDeployMode: () =>
    apiFetch<{ ok: boolean; mode: 'fullstack' | 'existing'; has_builtin_jellyfin: boolean }>('/api/settings/detect-mode'),
  syncQbPath: (config?: Record<string, string>) =>
    apiPost<{ ok: boolean; save_path?: string; message?: string; error?: string }>('/api/settings/sync-qb-path', { config: config || {} }),
  browseFs: (path = '') =>
    apiFetch<FsBrowseResp>(`/api/fs/browse${path ? `?path=${encodeURIComponent(path)}` : ''}`),
  systemVersion: (check = false) =>
    apiFetch<SystemVersionResp>(`/api/system/version${check ? '?check=1' : ''}`),
  checkSystemUpdate: () =>
    apiPost<SystemVersionResp>('/api/system/check-update', { force: true }),
  triggerSystemUpdate: (version?: string) =>
    apiPost<SystemUpdateResp>('/api/system/update', version ? { version } : {}),
  cancelSystemUpdate: () =>
    apiPost<{ ok: boolean; message?: string; error?: string; job?: SystemUpdateJob }>('/api/system/update/cancel', {}),
  systemUpdateStatus: () =>
    apiFetch<{ ok: boolean; current_version: string; job: SystemUpdateJob }>('/api/system/update/status'),
}
