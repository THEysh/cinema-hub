/**
 * Unified API client for Finder backend.
 * Designed for same-origin Web/PWA AND future Capacitor mobile apps
 * (supports configurable server Base URL + optional Bearer token).
 */

const LS_BASE = 'finder.v2.baseUrl'
const LS_TOKEN = 'finder.v2.token'

export function getApiBase(): string {
  try {
    return (localStorage.getItem(LS_BASE) || '').replace(/\/+$/, '')
  } catch {
    return ''
  }
}

export function setApiBase(url: string) {
  try {
    const clean = url.trim().replace(/\/+$/, '')
    if (clean) localStorage.setItem(LS_BASE, clean)
    else localStorage.removeItem(LS_BASE)
  } catch {
    // ignore
  }
}

export function getAuthToken(): string {
  try {
    return localStorage.getItem(LS_TOKEN) || ''
  } catch {
    return ''
  }
}

export function apiUrl(path: string): string {
  const base = getApiBase()
  const p = path.startsWith('/') ? path : `/${path}`
  return `${base}${p}`
}

export class ApiError extends Error {
  status: number
  data: unknown
  constructor(message: string, status: number, data?: unknown) {
    super(message)
    this.status = status
    this.data = data
  }
}

export async function apiFetch<T = unknown>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  const tok = getAuthToken()
  if (tok && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${tok}`)
  }

  const res = await fetch(apiUrl(path), {
    credentials: 'same-origin',
    ...init,
    headers,
  })

  if (res.status === 401) {
    // Redirect to existing server login page on Web
    if (!getApiBase() && typeof window !== 'undefined') {
      window.location.href = '/login'
    }
    throw new ApiError('未登录或登录已过期', 401)
  }

  const ct = res.headers.get('content-type') || ''
  const data = ct.includes('application/json') ? await res.json() : await res.text()

  if (!res.ok) {
    let msg = `请求失败 (${res.status})`
    if (typeof data === 'object' && data) {
      const obj = data as { error?: unknown; msg?: unknown; message?: unknown }
      const raw = obj.error || obj.msg || obj.message
      if (raw) msg = String(raw)
    }
    throw new ApiError(msg, res.status, data)
  }

  return data as T
}

export async function apiPost<T = unknown>(
  path: string,
  body?: unknown,
): Promise<T> {
  return apiFetch<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? '{}' : JSON.stringify(body),
  })
}

/* -------------------- Typed Backend DTOs -------------------- */

export interface PingResp {
  ok: boolean
  save_path?: string
  scope?: 'lan' | 'wan' | string
  ip?: string
}

export interface PortalResp {
  ok?: boolean
  jellyfin?: number | string
  qbittorrent?: number | string
  streamer?: number | string
  jellyfin_url?: string
  qb_url?: string
  scope?: 'lan' | 'wan' | string
  stream_same?: boolean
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
 * Split a category path like "tv/日番" into server's { cat_key: "tv", cat_path: "tv/日番" }.
 */
export function splitCategoryPath(cat?: string): { cat_key: string; cat_path?: string } {
  const clean = (cat || 'other').trim().replace(/^\/+|\/+$/g, '')
  if (!clean) return { cat_key: 'other' }
  const idx = clean.indexOf('/')
  if (idx > 0) {
    return { cat_key: clean.slice(0, idx), cat_path: clean }
  }
  return { cat_key: clean }
}

export interface JobItem {
  hash: string
  name: string
  size: string | number
  progress: number // 0..100 from backend jobs_payload()
  dlspeed: string | number
  upspeed?: string | number
  eta: number
  state: string // Chinese label from backend
  raw_state?: string // qB raw state e.g. downloading, stoppedDL, error, missingFiles, stalledUP
  paused?: boolean
  done?: boolean
  category?: string
  cat_key?: string
  kind?: string
  save_path?: string
  content_path?: string
  seeders?: number
  topup?: boolean
  want?: number
  want_done?: number
  total?: number
  want_pct?: number
  src?: string
  is_brush?: boolean
}

export interface TorrentFileItem {
  index: number
  name: string
  size: number
  progress?: number
  priority?: number
  selected?: boolean
  in_lib?: boolean
}

export interface TorrentFilesResp {
  ok: boolean
  name?: string
  files?: TorrentFileItem[]
  infohash?: string
  in_qb?: boolean
  pending?: boolean
  hint?: string
  error?: string
  biz?: boolean
}

export interface JobsResp {
  ok?: boolean
  jobs?: JobItem[]
  items?: JobItem[]
  dl_speed?: number
  up_speed?: number
  error?: string
}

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
  level: 'ok' | 'warn' | 'crit'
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
  level: 'ok' | 'warn' | 'crit'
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

export interface CategoryGroup {
  key: string
  label: string
  subs?: Array<{ key: string; label: string }>
}

export interface CategoriesResp {
  ok?: boolean
  dl_dir?: string
  kinds?: string[]
  groups?: CategoryGroup[]
  items?: Array<{ cat: string; kind: string; dir?: string; user?: boolean; qb?: boolean }>
  tree?: Record<string, string[]>
}

export interface TmdbItem {
  id: number | string
  kind: 'movie' | 'tv'
  title: string
  original?: string
  year?: string
  date?: string
  vote?: number
  votes?: number
  poster?: string
  backdrop?: string
  overview?: string
  lang?: string
  in_lib?: boolean
  lib_eps?: number[]
}

export interface TmdbDetail extends TmdbItem {
  runtime?: number
  genres?: string[]
  directors?: string[]
  writers?: string[]
  cast?: Array<{ name: string; role?: string; photo?: string }>
  studios?: string[]
  countries?: string[]
  seasons?: Array<{ n: number; name?: string; eps?: number; year?: string; poster?: string }>
  tagline?: string
  status?: string
}

export interface TmdbSeasonResp {
  season?: {
    n: number
    name?: string
    overview?: string
    episodes?: Array<{ n: number; t?: string; d?: string; o?: string; s?: string; r?: number }>
  }
  error?: string
}

export interface HotBoardResp {
  items?: TmdbItem[]
  cached?: boolean
  warming?: boolean
  error?: string
}

export interface DiscoverResp {
  items?: TmdbItem[]
  page?: number
  total_pages?: number
  total_results?: number
  cached?: boolean
  warming?: boolean
  error?: string
}

export function posterUrl(u?: string | null, size?: 'w185' | 'w342' | 'w500' | 'w780' | 'w1280'): string {
  if (!u) return ''
  let target = u
  if (size) {
    target = target.replace(/\/t\/p\/[^/]+\//, `/t/p/${size}/`)
  }
  return apiUrl(`/api/poster?u=${encodeURIComponent(target)}`)
}

export interface SourceItem {
  id: string
  name: string
  private?: boolean
}

export interface SourcesResp {
  sources?: string[]
  items?: SourceItem[]
  mteam?: boolean
  guard?: { proxy_ok?: boolean; detail?: string; paused?: string[] }
}

export interface SearchRow {
  title: string
  url: string
  source: string
  adult?: boolean
  category?: string
  cat_key?: string
  cat_path?: string
  sub_zh?: boolean
  sub_label?: string
  discount?: string
  free?: boolean
  size?: string
  size_bytes?: number
  seeders?: number
  leechers?: number
  score?: number
  small_descr?: string
  pubDate?: string
  show?: string
  season?: number | null
  ep_start?: number | null
  ep_end?: number | null
  hit_ep?: boolean
  hit_lo?: number | null
  hit_hi?: number | null
}

export interface MetaItem {
  t?: string
  title?: string
  year?: string
  tmdb_id?: number | string
  kind?: 'movie' | 'tv'
  poster?: string
  vote?: number
  season?: number | null
  episode?: number | null
  overview?: string
  in_lib?: boolean
}

export interface LibraryEntry {
  src: string
  target?: string
  host?: string
  rel?: string
  cat?: string
  files?: number
  failed?: boolean
  disk?: string
  ts?: number
  manual?: boolean
}

export interface LibrarySeason {
  season: number
  eps: number[]
  count: number
}

export interface LibraryGroup {
  key: string
  kind: string
  title: string
  year?: string
  tmdb_id?: string
  tmk?: 'movie' | 'tv'
  jf_id?: string
  source?: 'jellyfin' | 'record'
  overview?: string
  vote?: number
  poster?: string
  cover?: string
  eps?: number[]
  n_eps?: number
  seasons?: LibrarySeason[]
  n_seasons?: number
  files?: number
  count?: number
  ts?: number
  failed?: number
  disks?: string[]
  items?: LibraryEntry[]
}

export interface LibraryResp {
  ok?: boolean
  total?: number
  records?: number
  pending?: number
  groups?: LibraryGroup[]
  adult?: boolean
  jellyfin_ok?: boolean
}

export interface LibraryDetailResp {
  overview?: string
  vote?: number
  genres?: string[]
  year?: string
  runtime?: number
  tagline?: string
}

export type AsyncJobRef = string | { id: string }

export function jobIdOf(ref?: AsyncJobRef): string {
  if (!ref) return ''
  return typeof ref === 'string' ? ref : ref.id || ''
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

export interface ResourceRow {
  resource_id: string
  name: string
  display_name?: string
  info_hash?: string
  site?: string
  save_path?: string
  status: string
  status_reason?: string
  qb_exists?: number
  qb_state?: string
  qb_progress?: number
  tracker_status?: string
  pt_seeding_ok?: number
  seed_state?: string
  pt_check_msg?: string
  copy_files?: number
  copy_bytes?: number
  missing_files?: number | string[]
  total_size?: number
  is_local_only?: number
  ignored_until?: number
  in_seedbank?: number
  vault_path?: string
  moved_count?: number
  deleted_count?: number
  ignored_file_count?: number
}

export interface ResourceFileTrack {
  resource_id: string
  file_index: number
  orig_rel: string
  size: number
  st_dev?: number
  st_ino?: number
  fast_hash?: string
  vault_path?: string
  media_path?: string
  state: 'ok' | 'moved' | 'deleted_media' | 'missing' | 'ignored' | 'cross_disk' | 'restoring' | string
  trash_path?: string
  ignored?: number
  note?: string
  updated_at?: number
}

export interface ResourcesResp {
  ok: boolean
  items: ResourceRow[]
  counts?: Record<string, number>
  seed_counts?: Record<string, number>
  check_runs?: Record<string, { at?: number; ok?: boolean; duration_ms?: number }>
}

export interface DoctorResp {
  ok: boolean
  verdict?: string
  fails?: number
  warns?: number
  at?: number
  rows?: Array<{ level: string; label: string; detail: string }>
}

export interface TrashResp {
  ok: boolean
  files?: number
  bytes?: number
  keep_days?: number
  batches?: Array<{ root: string; batch: string; dir: string; files: number; bytes: number; days: number }>
}

export interface JfPurgeResp {
  ok: boolean
  total?: number
  ours?: number
  error?: string
}

export interface BrushItem {
  hash: string
  tid?: string
  name: string
  size: number
  /** Backend returns percentage 0..100 (e.g. 100.0 means 100%) */
  progress?: number
  upspeed?: number
  dlspeed?: number
  uploaded?: number
  ratio?: number
  seeding_h?: number
  keep_hours?: number
  state?: string
  paused?: boolean
  hold?: string
  free_end?: number | null
  free_left_h?: number | null
  added?: number
  mode?: string
  by?: string
  disk?: string
  keep?: string
  keep_cat?: string
}

export interface BrushKeepRow {
  hash: string
  name: string
  cat: string
  state: 'claiming' | 'downloading' | 'ingesting' | 'done' | 'failed' | 'gone' | string
  error?: string
  size?: number
  /** Backend returns percentage 0..100 */
  progress?: number
  dest?: string
  at?: number
  in_qb?: boolean
}

export interface BrushGcResp {
  ok?: boolean
  dry?: boolean
  synced?: number
  synced_names?: string[]
  dropped?: Array<{ name: string; path?: string }>
  orphans?: Array<{ path: string; size: number; disk?: string }>
  kept?: number
  skipped?: number
  freed?: number
  freed_h?: number
  offline?: number
  disks?: Array<{ id: string; online: boolean; orphans: number; error?: string }>
  error?: string
  msg?: string
}

export interface MteamAccountResp {
  username?: string
  uploaded?: number
  downloaded?: number
  ratio?: number
  bonus?: number
  created?: string
  status?: string
  warned?: boolean
  leech_warn?: boolean
  donor?: boolean
  vip?: boolean
  error?: string
}

export interface BrushNetCheck {
  ok: boolean
  checked_at?: number
  ip?: string
  loc?: string
  colo?: string
  target?: string
  edge_ips?: string[]
  expect_loc?: string
  proxy_guard?: boolean
  proxy_suspect?: boolean
  guard_active?: boolean
  qb_conn?: string
  error?: string
}

export interface BrushStatusResp {
  enabled?: boolean
  frozen?: boolean
  qb_ok?: boolean
  net?: BrushNetCheck
  active?: number
  paused_count?: number
  holds?: number
  uploaded_total?: number
  pool?: number
  error?: string
  error_kind?: '' | 'throttle' | 'error' | string
  throttle?: { left?: number; level?: number }
  blocked?: string
  log?: string[]
  stats?: { added?: number; deleted?: number; uploaded?: number }
  config?: {
    enabled?: boolean
    modes?: string[]
    max_active?: number
    quota_ratio?: number
    quota_cap_gb?: number
    min_free_after_gb?: number
    size_min_gb?: number
    size_max_gb?: number
    size_max_adult_gb?: number
    keep_hours?: number
    dl_limit_mbps?: number
    default_disk?: string
    min_score?: number
    proxy_guard?: boolean
    expect_loc?: string
  }
  disks?: Array<{ id: string; free: number; quota: number; used: number }>
  items?: BrushItem[]
  keeps?: BrushKeepRow[]
  keep_count?: number
  keep_waiting?: number
  keep_failed?: number
  qb?: {
    ok?: boolean
    alltime_ul?: number
    alltime_dl?: number
    session_ul?: number
    session_dl?: number
    seeding?: number
    seeding_brush?: number
    downloading?: number
    downloading_brush?: number
    paused?: number
    up_speed?: number
    dl_speed?: number
    brush_up_speed?: number
    brush_dl_speed?: number
    other_up_speed?: number
    other_dl_speed?: number
    up_limit?: number
    dl_limit?: number
    conns?: number
    total?: number
  }
  speed_hist?: Array<[number, number, number]>
  mteam_login?: {
    enabled?: boolean
    configured?: boolean
    user?: string
    last_ok_ts?: number
    last_ok?: string
    last_error?: string
    next?: string
    need_code?: boolean
    code_left?: number
    email?: string
    busy?: boolean
    auto_paused?: boolean
  }
}

export interface BrushCandidate {
  tid: string
  name: string
  small_descr?: string
  size: number
  size_gb: number
  seeders: number
  leechers: number
  age_h?: number
  free_left_h?: number | null
  discount?: string
  mode?: string
  score: number
  strict?: boolean
  why?: string
  fit?: boolean
  in_brush?: boolean
  quota_left_gb?: number | null
}

export const api = {
  ping: () => apiFetch<PingResp>('/api/ping'),
  portal: () => apiFetch<PortalResp>('/api/portal'),
  jobs: () => apiFetch<JobsResp>('/api/jobs'),
  smart: () => apiFetch<SmartResp>('/api/health/smart'),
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
  trash: () => apiFetch<TrashResp>('/api/trash'),
  trashRestore: (dir: string) => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/trash/restore', { dir }),
  jfPurgePreview: () => apiFetch<JfPurgeResp>('/api/jf/purge'),
  jfPurgeRun: () => apiPost<{ ok: boolean; msg?: string; deleted?: number; error?: string }>('/api/jf/purge', { confirm: true }),

  createPlayTicket: (payload: { kind: 'adult'; rel: string } | { kind: 'jf'; id: string }) =>
    apiPost<{ ok: boolean; ticket?: string; url?: string; error?: string }>('/api/media/play-ticket', payload),
  seedBankSync: () => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/seed/bank', {}),
  resources: (params: { status?: string; site?: string; q?: string; limit?: number }) => {
    const sp = new URLSearchParams()
    if (params.status) sp.set('status', params.status)
    if (params.site && params.site !== 'all') sp.set('site', params.site)
    if (params.q) sp.set('q', params.q)
    sp.set('limit', String(params.limit || 200))
    return apiFetch<ResourcesResp>(`/api/resources?${sp.toString()}`)
  },
  resourceSync: (layer: 'qb' | 'disk' | 'pt', force = true) => {
    const endpoint =
      layer === 'qb'
        ? '/api/resources/sync-qb'
        : layer === 'disk'
          ? '/api/resources/scan-disk'
          : '/api/resources/check-pt'
    return apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      endpoint,
      { force, async: true },
    )
  },
  resourceSyncAll: () =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/resources/sync-all',
      { force: true, async: true },
    ),
  resourceRelinkAll: () =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/resources/relink-all',
      { async: true },
    ),
  resourceVaultMigrateAll: () =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/resources/vault-migrate-all',
      { async: true },
    ),
  resourceFiles: (resourceId: string) =>
    apiFetch<{ ok: boolean; item?: ResourceRow; files: ResourceFileTrack[]; error?: string }>(
      `/api/resources/files?id=${encodeURIComponent(resourceId)}`,
    ),
  resourceAct: (payload: {
    resource_id: string
    op: string
    days?: number
    files?: string[]
    ignored?: boolean
    async?: boolean
  }) =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/resources/act',
      payload,
    ),
  taskPoll: (id: string) =>
    apiFetch<{
      ok?: boolean
      job?: {
        id: string
        state?: 'running' | 'done' | 'error' | string
        status?: 'running' | 'done' | 'error' | string
        msg?: string
        progress?: string
        error?: string | null
        result?: { ok?: boolean; msg?: string; error?: string }
      }
    }>(`/api/tasks?id=${encodeURIComponent(id)}`),
  setSpeedLimit: (payload: { dl_mbps?: number; up_mbps?: number }) =>
    apiPost<{ ok: boolean; dl_limit?: number; up_limit?: number; error?: string }>('/api/speedlimit', payload),
  createCategory: (cat: string) =>
    apiPost<{ ok: boolean; cat?: string; kind?: string; message?: string; error?: string }>('/api/categories', { cat }),
  brushStatus: () => apiFetch<BrushStatusResp>('/api/brush/status'),
  brushNetcheck: () => apiPost<BrushNetCheck>('/api/brush/netcheck', {}),
  brushCandidates: (force = false, includeAll = true) => {
    const sp = new URLSearchParams()
    if (force) sp.set('force', '1')
    if (includeAll) sp.set('all', '1')
    const qs = sp.toString()
    return apiFetch<{ rows?: BrushCandidate[]; count?: number; strict_count?: number; error?: string; retry_after?: number }>(
      `/api/brush/candidates${qs ? `?${qs}` : ''}`,
    )
  },
  brushConfig: (patch: Record<string, unknown>) =>
    apiPost<{ ok: boolean; changed?: string[]; config?: BrushStatusResp['config']; msg?: string; error?: string }>(
      '/api/brush/config',
      patch,
    ),
  brushAdd: (tid: string, mode = 'normal', disk?: string) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/brush/add', { tid, mode, disk }),
  brushKeep: (hash: string, cat: string) =>
    apiPost<{ ok: boolean; keep?: BrushKeepRow; note?: string; msg?: string; error?: string }>('/api/brush/keep', {
      hash,
      cat,
    }),
  brushUnkeep: (hash: string) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/brush/keep', { hash, off: true }),
  brushDrop: (hash: string) => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/brush/drop', { hash }),
  brushClean: () => apiPost<{ ok: boolean; acted?: number; msg?: string; error?: string }>('/api/brush/clean', {}),
  brushGc: (dry = true) => apiPost<BrushGcResp>('/api/brush/gc', { dry }),
  mteamAccount: () => apiFetch<MteamAccountResp>('/api/mteam/account'),
  mteamLoginNow: () => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/login', {}),
  mteamSubmitCode: (code: string) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/login/code', { code }),
  sources: () => apiFetch<SourcesResp>('/api/sources'),
  categories: () => apiFetch<CategoriesResp>('/api/categories'),
  library: () => apiFetch<LibraryResp>('/api/library'),
  libraryDetail: (k: 'movie' | 'tv', id: string) =>
    apiFetch<LibraryDetailResp>(`/api/library/detail?k=${encodeURIComponent(k)}&id=${encodeURIComponent(id)}`),
  organizeNow: () => apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/organize', {}),
  reidentify: (src: string) => apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/reidentify', { src }),
  deleteLibraryEntry: (src: string) => apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/delete', { src }),
  hotBoard: (board: string, page = 1) =>
    apiFetch<HotBoardResp>(`/api/hot?board=${encodeURIComponent(board)}&page=${page}`),
  discover: (params: {
    kind?: string
    mode?: string
    sort?: string
    genre?: string
    lang?: string
    vote?: number
    q?: string
    page?: number
  }) => {
    const sp = new URLSearchParams()
    if (params.kind) sp.set('kind', params.kind)
    if (params.mode) sp.set('mode', params.mode)
    if (params.sort) sp.set('sort', params.sort)
    if (params.genre) sp.set('genre', params.genre)
    if (params.lang) sp.set('lang', params.lang)
    if (params.vote && params.vote > 0) sp.set('vote', String(params.vote))
    if (params.q) sp.set('q', params.q)
    sp.set('page', String(params.page || 1))
    return apiFetch<DiscoverResp>(`/api/discover?${sp.toString()}`)
  },
  tmdbDetail: (id: string | number, kind: 'movie' | 'tv') =>
    apiFetch<{ detail?: TmdbDetail; error?: string }>(
      `/api/tmdb/detail?id=${encodeURIComponent(String(id))}&kind=${encodeURIComponent(kind)}`,
    ),
  tmdbSeason: (id: string | number, n: number) =>
    apiFetch<TmdbSeasonResp>(`/api/tmdb/season?id=${encodeURIComponent(String(id))}&n=${n}`),
  addDownload: (payload: {
    url?: string
    cat_key?: string
    cat_path?: string
    disk?: string
    name?: string
    meta?: MetaItem
    torrent_b64?: string
    filename?: string
  }) =>
    apiPost<{ ok: boolean; message?: string; msg?: string; cat_key?: string; error?: string }>('/api/add', payload),
  torrentFilesList: (url: string) =>
    apiPost<TorrentFilesResp>('/api/files', { mode: 'list', url }),
  torrentFilesPick: (payload: {
    url: string
    indices: number[]
    cat_key?: string
    cat_path?: string
    name?: string
    meta?: MetaItem
  }) =>
    apiPost<{ ok: boolean; message?: string; msg?: string; error?: string }>('/api/files', {
      mode: 'pick',
      ...payload,
    }),
  previewStart: (url: string, index: number) =>
    apiPost<{ ok: boolean; task?: string; hash?: string; index?: number; error?: string; biz?: boolean }>(
      '/api/preview',
      { url, index },
    ),
  previewStatus: (task: string) =>
    apiFetch<{ ok: boolean; state?: 'queued' | 'downloading' | 'done' | 'error' | string; pct?: number; msg?: string; error?: string }>(
      `/api/preview/status?task=${encodeURIComponent(task)}`,
    ),
  previewImgUrl: (task: string) => apiUrl(`/api/preview/img?task=${encodeURIComponent(task)}`),
  taskAction: (hash: string, action: 'pause' | 'resume' | 'delete' | 'force' | 'top') =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/task', { hash, action }),
  adultFs: (rel = '', q = '', showAll = false) => {
    const sp = new URLSearchParams()
    if (rel) sp.set('rel', rel)
    if (q) sp.set('q', q)
    if (showAll) sp.set('show_all', '1')
    const qs = sp.toString()
    return apiFetch<AdultFsResp>(`/api/adult/fs${qs ? `?${qs}` : ''}`)
  },
  settings: () => apiFetch<RuntimeSettingsResp>('/api/settings'),
  saveSettings: (payload: {
    values?: Record<string, string>
    clear_secrets?: string[]
    complete_setup?: boolean
    skip_setup?: boolean
  }) => apiPost<RuntimeSettingsResp>('/api/settings', payload),
  testSettings: (target: 'qb' | 'jellyfin' | 'tmdb' | 'mteam' | 'prowlarr', config?: Record<string, string>) =>
    apiPost<SettingsTestResp>('/api/settings/test', { target, config: config || {} }),
  browseFs: (path = '') =>
    apiFetch<FsBrowseResp>(`/api/fs/browse${path ? `?path=${encodeURIComponent(path)}` : ''}`),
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

export interface AdultFsFolder {
  name: string
  rel: string
  host_path?: string
  mtime?: number
  subfolder_count: number
  video_count: number
  image_count: number
  cover_url?: string
}

export interface AdultFsVideo {
  name: string
  stem: string
  rel: string
  host_path?: string
  size: number
  mtime?: number
  ext: string
  cover_url: string
  cover_type: 'sidecar' | 'frame'
  cover_rel?: string
  file_url: string
  playable_native: boolean
}

export interface AdultFsImage {
  name: string
  rel: string
  host_path?: string
  size: number
  mtime?: number
  ext: string
  is_gif: boolean
  is_sidecar?: boolean
  url: string
}

export interface AdultFsOther {
  name: string
  rel: string
  host_path?: string
  size: number
  mtime?: number
  ext: string
}

export interface AdultFsResp {
  ok: boolean
  error?: string
  rel: string
  host_path?: string
  breadcrumbs: Array<{ name: string; rel: string }>
  folders: AdultFsFolder[]
  videos: AdultFsVideo[]
  images: AdultFsImage[]
  others: AdultFsOther[]
  hidden_sidecars: number
  counts: {
    folders: number
    videos: number
    images: number
    others: number
  }
}

/**
 * Poll a backend async job (/api/tasks?id=...) until finished.
 */
export async function waitAsyncJob(
  jobRef: AsyncJobRef,
  onProgress?: (msg: string) => void,
): Promise<{ ok: boolean; msg?: string; error?: string }> {
  const jobId = jobIdOf(jobRef)
  if (!jobId) return { ok: true }
  for (let i = 0; i < 180; i++) {
    await new Promise((r) => setTimeout(r, 700))
    const resp = await api.taskPoll(jobId)
    const j = resp.job
    if (!j) continue
    const prog = j.msg || j.progress || ''
    if (prog && onProgress) onProgress(prog)
    const st = j.state || j.status || ''
    if (st === 'done' || st === 'error' || st === 'failed') {
      const res = j.result || {}
      const isOk = st === 'done' && res.ok !== false && !j.error
      return {
        ok: isOk,
        msg: res.msg,
        error: res.error || j.error || (!isOk ? '后台任务执行失败' : undefined),
      }
    }
  }
  return { ok: false, error: '后台任务等待超时，请稍后刷新查看' }
}

/**
 * Stream TMDB recognition results via /api/meta/batch NDJSON.
 */
export async function streamMetaBatch(
  titles: string[],
  onItem: (title: string, meta: MetaItem) => void,
  signal?: AbortSignal,
) {
  if (!titles.length) return
  const sp = new URLSearchParams()
  for (const t of titles.slice(0, 20)) sp.append('t', t)
  const res = await fetch(apiUrl(`/api/meta/batch?${sp.toString()}`), {
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
  })
  if (!res.ok || !res.body) return
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let nl = buf.indexOf('\n')
    while (nl >= 0) {
      const line = buf.slice(0, nl).trim()
      buf = buf.slice(nl + 1)
      if (line) {
        try {
          const obj = JSON.parse(line) as {
            t?: string
            meta?: {
              parsed?: { title?: string; year?: string; season?: number | null; episode?: number | null }
              match?: {
                zh?: string
                en?: string
                ja?: string
                year?: string
                overview?: string
                vote_average?: number
                vote?: number
                kind?: 'movie' | 'tv'
                tmdb_id?: number | string
                poster?: string
                in_lib?: boolean
              }
            }
          }
          const key = obj.t || ''
          const m = obj.meta?.match
          const p = obj.meta?.parsed
          if (key && m && (m.zh || m.en || m.tmdb_id)) {
            onItem(key, {
              t: key,
              title: m.zh || m.en || p?.title || '',
              year: m.year || p?.year || '',
              tmdb_id: m.tmdb_id,
              kind: m.kind || 'movie',
              poster: m.poster || '',
              vote: m.vote_average ?? m.vote,
              season: p?.season ?? null,
              episode: p?.episode ?? null,
              overview: m.overview || '',
              in_lib: m.in_lib,
            })
          }
        } catch {
          // ignore bad line
        }
      }
      nl = buf.indexOf('\n')
    }
  }
}

/**
 * Abstracted media playback opener:
 * - Web/PWA: opens same-origin /play/<hash> or Jellyfin URL
 * - Future Capacitor App: can intercept and invoke Infuse / VidHub / VLC URL schemes
 */
export function openStreamPlayer(hash: string) {
  const url = apiUrl(`/play/${encodeURIComponent(hash)}`)
  window.open(url, '_blank', 'noopener,noreferrer')
}

/**
 * Build a server-resolved Jellyfin deep-link (/jf?... -> 302 to exact Jellyfin item page).
 * Supports TMDB ID (movies/tv), container media path (adult videos/files), and title/year fallback.
 */
export function jfOpenUrl(params: {
  jfId?: string
  title?: string
  year?: string
  tmdbId?: string | number
  kind?: string
  path?: string
}): string {
  const sp = new URLSearchParams()
  if (params.jfId) sp.set('id', params.jfId)
  if (params.title) sp.set('t', params.title)
  if (params.year) sp.set('y', String(params.year))
  if (params.tmdbId != null && String(params.tmdbId).trim()) sp.set('tmdb', String(params.tmdbId).trim())
  if (params.kind) sp.set('kind', params.kind)
  if (params.path) sp.set('path', params.path)
  const qs = sp.toString()
  return apiUrl(qs ? `/jf?${qs}` : '/jf')
}
