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
  let data: unknown
  if (res.status === 204) {
    data = null
  } else if (ct.includes('application/json')) {
    const raw = await res.text()
    try {
      data = raw ? JSON.parse(raw) : null
    } catch {
      throw new ApiError(`响应 JSON 解析失败 (${res.status})`, res.status, raw)
    }
  } else {
    data = await res.text()
  }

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

export async function apiPatch<T = unknown>(
  path: string,
  body?: unknown,
): Promise<T> {
  return apiFetch<T>(path, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? '{}' : JSON.stringify(body),
  })
}

export async function apiDelete<T = unknown>(path: string): Promise<T> {
  return apiFetch<T>(path, { method: 'DELETE' })
}

/* -------------------- Typed Backend DTOs -------------------- */

export interface PingResp {
  ok: boolean
  save_path?: string
  scope?: 'lan' | 'wan' | string
  ip?: string
  lan_ip?: string
  lan_url?: string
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
 * Build a clickable Jellyfin Dashboard API Keys page URL for the user's browser.
 * Respects custom JELLYFIN_PORT from /api/portal when jellyfin_url uses the internal Docker hostname.
 */
export function buildJellyfinApiKeysUrl(
  jellyfinUrl?: string,
  jellyfinPublicUrl?: string,
  portal?: PortalResp | null,
): string {
  const suffix = '/web/index.html#!/apikeys.html'
  const pub = (jellyfinPublicUrl || '').trim().replace(/\/+$/, '')
  if (pub && /^https?:\/\//i.test(pub)) {
    return `${pub}${suffix}`
  }
  const raw = (jellyfinUrl || '').trim()
  const browserHost = typeof window !== 'undefined' ? window.location.hostname : '127.0.0.1'
  try {
    if (raw) {
      const u = new URL(raw)
      if (u.hostname === 'jellyfin') {
        const resolved = resolvePortalUrls(portal).jellyfin
        if (resolved) return `${resolved}${suffix}`
      }
      const host =
        u.hostname === 'jellyfin' || u.hostname === 'host.docker.internal'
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
  size_bytes?: number
  sub_names?: string[]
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
  // 根相对本地端点（如 /api/jav/poster?code=...）直连本服务，不走 /api/poster 代理
  // （那个代理只转发远程 URL，会把本地路径当远程地址请求）。
  if (u.startsWith('/') && !u.startsWith('//')) {
    return apiUrl(u)
  }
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
  adult?: boolean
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
  key?: string
  info_hash?: string
  adult?: boolean
  adult_tag?: string
  labels?: string[]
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
  jav_code?: string
  actresses?: string[]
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
  ep_ids?: Record<string, string>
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

export interface SubtitleStatusResp {
  ok?: boolean
  has_creds?: boolean
  sidecar_zh?: boolean
  embedded_zh?: boolean
  has_zh?: boolean
  /** 四态：has_zh | partial_zh | no_zh | pending_scan | no_files */
  state?: 'has_zh' | 'partial_zh' | 'no_zh' | 'pending_scan' | 'no_files'
  files?: number
  zh_files?: number
  probed_files?: number
  probe_source?: 'ffprobe' | 'jellyfin' | 'mixed'
  native_zh?: string
  missing_eps?: string[]
  missing_count?: number
  jf_configured?: boolean
  jf_matched?: number
  error?: string
}

export interface SubtitleFileItem {
  path: string
  name: string
  ep?: string
  has_sidecar?: boolean
}

export interface SubtitleCandidate {
  id?: string
  file_id?: number
  source?: 'shooter' | 'stremio' | 'opensubtitles' | string
  source_label?: string
  url?: string
  ext?: string
  release: string
  file_name: string
  lang: string
  downloads: number
  uploader?: string
  from_trusted?: boolean
  ai_translated?: boolean
  machine_translated?: boolean
  hearing_impaired?: boolean
  fps?: string | number
}

export interface TmdbSearchCandidate {
  tmdb_id: string
  kind: 'movie' | 'tv'
  title: string
  original?: string
  year?: string
  poster?: string
  vote?: number
  overview?: string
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
  seeders?: number
  age_days?: number
  bonus_a?: number
  bonus_per_gb?: number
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
  auto_archive?: boolean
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
  /** 站方实时每小时魔力产出（/api/tracker/mybonus → formulaParams.finalBs） */
  bonus_per_hour?: number | null
  bonus_a?: number | null
  created?: string
  status?: string
  warned?: boolean
  leech_warn?: boolean
  donor?: boolean
  vip?: boolean
  /** 后端读取站方数据的时刻（epoch 秒），用来在页面显示「这份数字是什么时候读的」 */
  ts?: number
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
  daily_ul?: {
    limit_gb?: number
    today_bytes?: number
    today_gb?: number
    day?: string
    capped?: boolean
    capped_at?: number
    prev_up_limit?: number
  }
  bonus_summary?: {
    goal?: 'upload' | 'balanced' | 'bonus' | string
    total_a?: number
    brush_a?: number
    hourly?: number
    daily?: number
    seeding_count?: number
    cold_count?: number
  }
  upload_prio?: {
    enabled?: boolean
    mode?: 'off' | 'idle' | 'yielding' | string
    summary?: string
    brush_active?: number
    throttled_count?: number
    t1_count?: number
    t2_count?: number
    cap_mbps?: number
    updated?: number
  }
  dl_yield?: {
    enabled?: boolean
    mode?: 'off' | 'idle' | 'yielding' | string
    summary?: string
    user_dl_count?: number
    throttled_count?: number
    limit_mbps?: number
    updated?: number
  }
  up_protect_dl?: {
    enabled?: boolean
    mode?: 'off' | 'idle' | 'protecting' | string
    limit_mbps?: number
    throttled_count?: number
    summary?: string
    updated?: number
  }
  qb_iface?: {
    bound?: string
    dead?: boolean
    suggest_name?: string
    suggest_value?: string
    checked_at?: number
    last_healed_at?: number
    last_healed_msg?: string
  }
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
    brush_mode?: 'recycle' | 'archive' | string
    recycle_goal?: 'upload' | 'balanced' | 'bonus' | string
    bonus_min_seeders?: number
    bonus_max_seeders?: number
    bonus_min_age_days?: number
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
    daily_upload_limit_gb?: number
    min_share_ratio?: number
    default_disk?: string
    min_score?: number
    proxy_guard?: boolean
    expect_loc?: string
    upload_prio_enabled?: boolean
    upload_cap_mbps?: number
    dl_yield_enabled?: boolean
    dl_yield_mbps?: number
    auto_reannounce?: boolean
    up_protect_dl?: boolean
    fast_evict_stale?: boolean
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

export interface BrushQbTuneItem {
  key: string
  label: string
  current: number | string
  current_text: string
  recommended: number | string
  recommended_text: string
  ok: boolean
  reason: string
}

export interface BrushQbTuneResp {
  ok: boolean
  items?: BrushQbTuneItem[]
  ok_count?: number
  total?: number
  need_tune?: number
  error?: string
}

export interface MteamCardOverviewResp {
  ok: boolean
  balance?: number
  stats?: {
    open_orders: number
    active_variants: number
    vol_24h: number
    vol_24h_amount: number
    fee_burned_24h: number
  }
  batch?: MteamCardBatchJob
  error?: string
}

export interface MteamCardMarketRow {
  filmId: string
  rarity: string
  provenance: string
  filmName: string
  title: string
  year: string
  poster: string
  lowestAsk: number | null
  highestBid: number | null
  last: number | null
  chg24h: number
  vol24h: number
  spark7d?: number[]
}

export interface MteamCardMarketResp {
  ok: boolean
  page: number
  size: number
  total: number
  totalPages: number
  summary?: {
    minAsk: number | null
    maxAsk: number | null
    avgAsk: number | null
    pricedCount: number
  }
  rows: MteamCardMarketRow[]
  error?: string
}

export interface MteamCardInventoryRow {
  cardId: number
  filmId: string
  filmName: string
  title: string
  year: string
  rarity: string
  provenance: string
  serial: string
  poster: string
  torrentId: string
  currentSeeders: number
  createdDate: string
  tradeLockUntil: string
  locked: boolean
}

export interface MteamCardInventoryResp {
  ok: boolean
  page: number
  size: number
  total: number
  totalPages: number
  rows: MteamCardInventoryRow[]
  error?: string
}

export interface MteamCardOrderbookResp {
  ok: boolean
  filmId: string
  rarity: string
  provenance: string
  lowestAsk: number | null
  highestBid: number | null
  asks: Array<{ price: number; qty: number; orderCount: number }>
  bids: Array<{ price: number; qty: number; orderCount: number }>
  recentTrades: Array<{ price: number; qty: number; time: string }>
  error?: string
}

export interface MteamCardOrderRow {
  orderId: number
  cardId: number
  filmId: string
  filmName: string
  title: string
  year: string
  rarity: string
  provenance: string
  price: number
  qty: number
  side: string
  status: string
  poster: string
  createdDate: string
  filledAt: string
  cancelledAt: string
}

export interface MteamCardMyOrdersResp {
  ok: boolean
  page: number
  size: number
  total: number
  totalPages: number
  rows: MteamCardOrderRow[]
  error?: string
}

export interface MteamCardRarityFloorItem {
  rarity: string
  floorAsk?: number | null
  floorFilm?: string
  error?: string
}

export interface MteamCardRarityFloorResp {
  ok: boolean
  rarities: Record<string, MteamCardRarityFloorItem>
  error?: string
}

export interface MteamCardBatchJob {
  state: 'idle' | 'running' | 'done' | 'stopped' | 'error' | string
  job_type?: 'sell' | 'reprice' | string
  total: number
  done: number
  ok_count: number
  fail_count: number
  current: string
  results: Array<{ cardId: number; name: string; netPrice: number; ok: boolean; error: string }>
  stop_requested?: boolean
  error?: string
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
  age_days?: number
  bonus_a?: number
  bonus_per_gb?: number
  free_left_h?: number | null
  discount?: string
  mode?: string
  score: number
  strict?: boolean
  why?: string
  fit?: boolean
  in_brush?: boolean
  quota_left_gb?: number | null
  cat_key?: string
  cat_label?: string
  cat_path?: string
  kind?: string
  adult_tag?: string
  sub_zh?: string
  sub_label?: string
  labels?: string[]
  res?: string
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

export interface QbImportItem {
  hash: string
  name: string
  size: number
  save_path: string
  content_path: string
  host_path: string
  group_dir: string
  status: 'ready' | 'same_drive_relocate' | 'cross_disk'
  disk_id: string
  disk_label: string
  relocate_target_host: string
  suggested_cat: 'movies' | 'tv' | 'adult'
  qb_category: string
  tags: string
}

export interface QbImportGroup {
  dir: string
  status: 'ready' | 'same_drive_relocate' | 'cross_disk'
  count: number
  size: number
  disk_id: string
  disk_label: string
}

export interface QbImportPreviewResp {
  ok: boolean
  error?: string
  total_completed?: number
  already_imported?: number
  skipped_brush?: number
  skipped_non_video?: number
  items?: QbImportItem[]
  summary?: {
    ready: number
    same_drive_relocate: number
    cross_disk: number
  }
  groups?: QbImportGroup[]
}

export interface QbImportStatusResp {
  running: boolean
  job_id: string
  started_at: number
  finished_at: number
  total: number
  done: number
  ok_count: number
  skip_count: number
  fail_count: number
  current_name: string
  results: Array<{
    hash: string
    name: string
    cat: string
    status: 'ok' | 'skip' | 'fail'
    msg: string
  }>
  error: string
}

export const api = {
  ping: () => apiFetch<PingResp>('/api/ping'),
  portal: () => apiFetch<PortalResp>('/api/portal'),
  jobs: () => apiFetch<JobsResp>('/api/jobs'),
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
  trash: () => apiFetch<TrashResp>('/api/trash'),
  trashRestore: (dir: string) => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/trash/restore', { dir }),
  jfPurgePreview: () => apiFetch<JfPurgeResp>('/api/jf/purge'),
  jfPurgeRun: () => apiPost<{ ok: boolean; msg?: string; deleted?: number; error?: string }>('/api/jf/purge', { confirm: true }),

  ownedMap: () =>
    apiFetch<{
      ok: boolean
      map: Record<string, string>
      seeding?: Array<{
        hash: string
        name: string
        display_name?: string
        size_bytes: number
        state?: string
      }>
    }>('/api/owned/map'),
  javCheckExists: (titles: string[]) =>
    apiPost<{
      ok: boolean
      matches?: Record<
        string,
        {
          code: string
          in_library: boolean
          in_qb: boolean
          actor?: string
          files: { name: string; size?: number }[]
          qb_names: string[]
        }
      >
    }>('/api/jav/check-exists', { titles }),
  createPlayTicket: (
    payload:
      | { kind: 'adult'; rel: string }
      | { kind: 'jf'; id: string; season?: number; episode?: number },
  ) =>
    apiPost<{ ok: boolean; ticket?: string; url?: string; sub_url?: string; ep_id?: string; error?: string }>('/api/media/play-ticket', payload),
  seedBankSync: () => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/seed/bank', {}),
  resources: (params: { status?: string; site?: string; q?: string; limit?: number }) => {
    const sp = new URLSearchParams()
    if (params.status) sp.set('status', params.status)
    if (params.site && params.site !== 'all') sp.set('site', params.site)
    if (params.q) sp.set('q', params.q)
    sp.set('limit', String(params.limit || 200))
    return apiFetch<ResourcesResp>(`/api/resources?${sp.toString()}`)
  },
  resourceDeletePreview: (id: string) =>
    apiFetch<{
      ok: boolean
      name?: string
      qb_exists?: boolean
      qb_name?: string
      total_size?: number
      save_path?: string
      save_exists?: boolean
      vault_path?: string
      vault_exists?: boolean
      media_dirs?: string[]
      media_count?: number
      media_files?: { path: string; name: string; size: number; exists: boolean }[]
      error?: string
    }>(`/api/resources/delete-preview?id=${encodeURIComponent(id)}`),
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
    delete_qb?: boolean
    delete_files?: boolean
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
  fixQbIface: () =>
    apiPost<{ ok: boolean; iface?: string; name?: string; msg?: string; error?: string }>(
      '/api/qb/fix_iface',
      {},
    ),
  qbImportPreview: () => apiFetch<QbImportPreviewResp>('/api/qb/import/preview'),
  qbImportStatus: () => apiFetch<QbImportStatusResp>('/api/qb/import/status'),
  qbImportRun: (items: Array<{ hash: string; cat: string }>, allow_relocate = true) =>
    apiPost<{ ok: boolean; job_id?: string; total?: number; error?: string }>('/api/qb/import/run', {
      items,
      allow_relocate,
    }),
  brushCandidates: (force = false, includeAll = true) => {
    const sp = new URLSearchParams()
    if (force) sp.set('force', '1')
    if (includeAll) sp.set('all', '1')
    const qs = sp.toString()
    return apiFetch<{
      rows?: BrushCandidate[]
      count?: number
      strict_count?: number
      pages?: Record<string, number>
      error?: string
      retry_after?: number
    }>(`/api/brush/candidates${qs ? `?${qs}` : ''}`)
  },
  brushCandidatesMore: (mode: 'normal' | 'adult' = 'normal') =>
    apiPost<{
      ok: boolean
      mode?: string
      page?: number
      added?: number
      pages?: Record<string, number>
      rows?: BrushCandidate[]
      count?: number
      strict_count?: number
      error?: string
    }>('/api/brush/candidates/more', { mode }),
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
  brushQbTune: () => apiFetch<BrushQbTuneResp>('/api/brush/qb-tune'),
  brushQbTuneApply: (keys?: string[]) =>
    apiPost<{ ok: boolean; applied?: number; msg?: string; error?: string; report?: BrushQbTuneResp }>(
      '/api/brush/qb-tune',
      keys ? { keys } : {},
    ),
  mteamAccount: () => apiFetch<MteamAccountResp>('/api/mteam/account'),
  mteamLoginNow: () => apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/login', {}),
  mteamSubmitCode: (code: string) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/login/code', { code }),
  mteamCardsOverview: (force = false) =>
    apiFetch<MteamCardOverviewResp>(`/api/mteam/cards/overview${force ? '?force=1' : ''}`),
  mteamCardsMarket: (p: {
    page?: number
    size?: number
    rarity?: string
    keyword?: string
    sort?: string
    force?: boolean
  }) => {
    const q = new URLSearchParams()
    if (p.page) q.set('page', String(p.page))
    if (p.size) q.set('size', String(p.size))
    if (p.rarity) q.set('rarity', p.rarity)
    if (p.keyword) q.set('keyword', p.keyword)
    if (p.sort) q.set('sort', p.sort)
    if (p.force) q.set('force', '1')
    return apiFetch<MteamCardMarketResp>(`/api/mteam/cards/market?${q.toString()}`)
  },
  mteamCardsInventory: (p: {
    page?: number
    size?: number
    rarity?: string
    keyword?: string
    only_tradeable?: boolean
    force?: boolean
  }) => {
    const q = new URLSearchParams()
    if (p.page) q.set('page', String(p.page))
    if (p.size) q.set('size', String(p.size))
    if (p.rarity) q.set('rarity', p.rarity)
    if (p.keyword) q.set('keyword', p.keyword)
    if (p.only_tradeable) q.set('only_tradeable', '1')
    if (p.force) q.set('force', '1')
    return apiFetch<MteamCardInventoryResp>(`/api/mteam/cards/inventory?${q.toString()}`)
  },
  mteamCardsOrderbook: (filmId: string, rarity: string, provenance = 'real', force = false) => {
    const q = new URLSearchParams({ filmId, rarity, provenance })
    if (force) q.set('force', '1')
    return apiFetch<MteamCardOrderbookResp>(`/api/mteam/cards/orderbook?${q.toString()}`)
  },
  mteamCardsMyOrders: (page = 1, size = 50, force = false) => {
    const q = new URLSearchParams({ page: String(page), size: String(size) })
    if (force) q.set('force', '1')
    return apiFetch<MteamCardMyOrdersResp>(`/api/mteam/cards/myorders?${q.toString()}`)
  },
  mteamCardsSell: (cardId: number, netPrice: number) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/cards/sell', { cardId, netPrice }),
  mteamCardsSellBatch: (
    items: Array<{
      cardId: number
      netPrice?: number
      pricingMode?: 'fixed' | 'rarity_floor'
      undercut?: number
      filmId?: string
      rarity?: string
      provenance?: string
      name?: string
    }>,
    undercut = 0,
  ) =>
    apiPost<{ ok: boolean; msg?: string; error?: string; batch?: MteamCardBatchJob }>('/api/mteam/cards/sell-batch', {
      items,
      undercut,
    }),
  mteamCardsRepriceBatch: (
    orders: Array<{
      orderId: number
      cardId?: number
      filmId?: string
      rarity?: string
      price?: number
      targetPrice?: number
      name?: string
    }>,
    undercut = 0,
  ) =>
    apiPost<{ ok: boolean; msg?: string; error?: string; batch?: MteamCardBatchJob }>('/api/mteam/cards/reprice-batch', {
      orders,
      undercut,
    }),
  mteamCardsRarityFloors: (force = false) =>
    apiFetch<MteamCardRarityFloorResp>(`/api/mteam/cards/rarity-avg${force ? '?force=1' : ''}`),
  mteamCardsBatchStatus: () => apiFetch<{ ok: boolean; batch: MteamCardBatchJob }>('/api/mteam/cards/batch-status'),
  mteamCardsBatchStop: () => apiPost<{ ok: boolean; msg?: string }>('/api/mteam/cards/batch-stop', {}),
  mteamCardsBuy: (body: { filmId: string; rarity: string; provenance?: string; price: number; orderId?: number }) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/cards/buy', body),
  mteamCardsCancel: (orderId: number) =>
    apiPost<{ ok: boolean; msg?: string; error?: string }>('/api/mteam/cards/cancel', { orderId }),
  sources: () => apiFetch<SourcesResp>('/api/sources'),
  categories: () => apiFetch<CategoriesResp>('/api/categories'),
  library: () => apiFetch<LibraryResp>('/api/library'),
  libraryDetail: (k: 'movie' | 'tv', id: string) =>
    apiFetch<LibraryDetailResp>(`/api/library/detail?k=${encodeURIComponent(k)}&id=${encodeURIComponent(id)}`),
  organizeNow: () => apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/organize', {}),
  reidentify: (src: string) => apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/reidentify', { src }),
  reidentifyBatch: (srcs: string[]) =>
    apiPost<{ ok?: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>('/api/reidentify', {
      srcs,
      async: true,
    }),
  tmdbSearch: (q: string, kind: 'movie' | 'tv') =>
    apiFetch<{ ok?: boolean; items?: TmdbSearchCandidate[]; error?: string }>(
      `/api/tmdb/search?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(kind)}`,
    ),
  subs: () => apiFetch<SubsListResp>('/api/subs'),
  subStatus: () => apiFetch<SubStatusResp>('/api/subs/status'),
  subCreate: (payload: SubCreatePayload) =>
    apiPost<{ ok: boolean; item?: SubscriptionItem; error?: string }>('/api/subs', payload),
  subUpdate: (id: string, patch: Partial<SubCreatePayload> & { enabled?: boolean; mark_read?: boolean; reset_done?: boolean }) =>
    apiPatch<{ ok: boolean; item?: SubscriptionItem; error?: string }>(`/api/subs/${encodeURIComponent(id)}`, patch),
  subDelete: (id: string) =>
    apiDelete<{ ok: boolean; id?: string; error?: string }>(`/api/subs/${encodeURIComponent(id)}`),
  subCheck: (id: string) =>
    apiPost<SubCheckResp>(`/api/subs/${encodeURIComponent(id)}/check`, {}),
  subDryrun: (id: string) =>
    apiPost<SubDryrunResp>(`/api/subs/${encodeURIComponent(id)}/dryrun`, {}),
  subDryrunPreview: (payload: SubCreatePayload) =>
    apiPost<SubDryrunResp>('/api/subs/dryrun', payload),
  subLogs: (id: string, limit = 80) =>
    apiFetch<{ ok: boolean; items: SubLogEntry[]; error?: string }>(`/api/subs/${encodeURIComponent(id)}/log?limit=${limit}`),
  subMarkAllRead: () => apiPost<{ ok: boolean }>('/api/subs/read', {}),
  subLocal: (params: { tmdb_id?: number | string | null; type?: 'movie' | 'tv'; season?: number | null; title?: string }) => {
    const sp = new URLSearchParams()
    if (params.tmdb_id != null && String(params.tmdb_id).trim()) sp.set('tmdb_id', String(params.tmdb_id))
    if (params.type) sp.set('type', params.type)
    if (params.season != null) sp.set('season', String(params.season))
    if (params.title) sp.set('title', params.title)
    return apiFetch<SubLocalOwnedResp>(`/api/subs/local?${sp.toString()}`)
  },
  manualMatch: (src: string, tmdb_id: string, kind: 'movie' | 'tv') =>
    apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/library/match', { src, tmdb_id, kind }),
  deleteLibraryEntry: (src: string) => apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/delete', { src }),
  deleteLibraryEntries: (srcs: string[]) =>
    apiPost<{ ok?: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>('/api/delete', {
      srcs,
      async: true,
    }),
  librarySubtitleSearch: (src: string) =>
    apiPost<{ ok?: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/library/subtitle',
      { src, action: 'search', async: true },
    ),
  librarySubtitleStatus: (src: string) =>
    apiPost<SubtitleStatusResp>('/api/library/subtitle', { src, action: 'status' }),
  librarySubtitleRefresh: (src: string) =>
    apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/library/subtitle', { src, action: 'refresh' }),
  librarySubtitleFiles: (src: string) =>
    apiPost<{ ok?: boolean; files?: SubtitleFileItem[]; error?: string }>('/api/library/subtitle', {
      src,
      action: 'files',
    }),
  librarySubtitleCandidates: (src: string, file: string, query?: string, force = false) =>
    apiPost<{ ok?: boolean; cached?: boolean; candidates?: SubtitleCandidate[]; error?: string }>('/api/library/subtitle', {
      src,
      action: 'candidates',
      file,
      query: query || '',
      force,
    }),
  librarySubtitleDownload: (
    src: string,
    file: string,
    opts: { file_id?: number; url?: string; ext?: string; lang?: string },
  ) =>
    apiPost<{ ok?: boolean; msg?: string; error?: string }>('/api/library/subtitle', {
      src,
      action: 'download',
      file,
      file_id: opts.file_id,
      url: opts.url || '',
      ext: opts.ext || 'srt',
      lang: opts.lang || 'zh',
    }),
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
    free?: boolean
  }) =>
    apiPost<{
      ok: boolean
      code?: string
      ratio?: number
      min_ratio?: number
      message?: string
      msg?: string
      cat_key?: string
      error?: string
    }>('/api/add', payload),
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
  adultJavScrape: (rel: string, code?: string) =>
    apiPost<{ ok: boolean; jav?: AdultJavMeta; msg?: string; error?: string }>('/api/adult/jav_scrape', {
      rel,
      code: code || '',
    }),
  adultJavScrapeBatch: (rels: string[]) =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/adult/jav_scrape_batch',
      { rels, async: true },
    ),
  adultDelete: (rels: string[]) =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/adult/delete',
      { rels, async: true },
    ),
  adultMovies: () => apiFetch<AdultMoviesResp>('/api/adult/movies'),
  adultPreviewGrid: (rel: string, generate = true) =>
    apiFetch<AdultPreviewGridResp>(
      `/api/adult/preview_grid?rel=${encodeURIComponent(rel)}&generate=${generate ? '1' : '0'}`,
    ),
  adultMoviesScan: () =>
    apiPost<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>(
      '/api/adult/movies/scan',
      { async: true },
    ),
  adultHlsStart: (rel: string, t = 0) =>
    apiPost<{ ok: boolean; sid?: string; url?: string; error?: string }>('/api/adult/hls', { rel, t }),
  adultHlsStop: (sid: string) =>
    apiPost<{ ok: boolean }>('/api/adult/hls/stop', { sid }),
  javDetail: (code: string) =>
    apiFetch<JavDetailResp>(`/api/jav/detail?code=${encodeURIComponent(code)}`),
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

export interface AdultJavMeta {
  code: string
  title: string
  date?: string
  studio?: string
  actresses: string[]
  genres: string[]
  poster_url?: string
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
  jav?: AdultJavMeta | null
  orig_names?: string[]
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
  orig_names?: string[]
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

export interface JavDetailResp {
  ok: boolean
  code: string
  title: string
  title_full?: string
  date?: string
  length?: string
  director?: string
  maker?: string
  label?: string
  series?: string
  actresses: string[]
  genres: string[]
  poster_url: string
  fanart_url: string
  samples: string[]
  in_lib?: boolean
  lib_actress?: string
  lib_rel?: string
  error?: string
}

export interface AdultMovieItem {
  code: string
  title: string
  date?: string
  studio?: string
  actresses: string[]
  genres: string[]
  rel: string
  name: string
  host_path?: string
  mtime: number
  poster_url: string
  fanart_url?: string
  has_sub_file?: boolean
  orig_names?: string[]
  video_count: number
  total_size: number
  videos: Array<{
    name: string
    rel: string
    size: number
    ext: string
    file_url: string
    playable_native: boolean
    orig_names?: string[]
  }>
}

export interface AdultMoviesResp {
  ok: boolean
  items: AdultMovieItem[]
  total: number
  unscraped: number
  error?: string
}

export interface AdultPreviewGridResp {
  ok: boolean
  ready: boolean
  image_url?: string
  duration?: number
  cols?: number
  rows?: number
  cell_w?: number
  cell_h?: number
  timestamps?: number[]
  error?: string
}

export interface AdultFsResp {
  ok: boolean
  error?: string
  rel: string
  host_path?: string
  jav?: AdultJavMeta | null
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
  signal?: AbortSignal,
): Promise<{ ok: boolean; msg?: string; error?: string }> {
  const jobId = jobIdOf(jobRef)
  if (!jobId) return { ok: true }
  // 心跳续期机制：只要后端持续汇报新进度就重置空闲计数，彻底避免大库巡检「假超时」
  let lastProg = ''
  let idleTicks = 0
  let consecutiveNetErrs = 0
  const MAX_IDLE_TICKS = 220 // 连续 ~154 秒无任何新进展才判定卡死
  const MAX_TOTAL_TICKS = 900 // 最长 10.5 分钟硬上限
  for (let i = 0; i < MAX_TOTAL_TICKS; i++) {
    if (signal?.aborted) return { ok: false, error: '已取消等待' }
    await new Promise((r) => setTimeout(r, 700))
    if (signal?.aborted) return { ok: false, error: '已取消等待' }
    let resp: Awaited<ReturnType<typeof api.taskPoll>>
    try {
      resp = await api.taskPoll(jobId)
      consecutiveNetErrs = 0
    } catch (e) {
      consecutiveNetErrs++
      if (consecutiveNetErrs >= 4) {
        return { ok: false, error: (e as Error).message || '查询任务状态失败，请稍后刷新查看' }
      }
      continue
    }
    const j = resp.job
    if (!j) {
      idleTicks++
      if (idleTicks >= MAX_IDLE_TICKS) break
      continue
    }
    const prog = String(j.msg || j.progress || '')
    if (prog && prog !== lastProg) {
      lastProg = prog
      idleTicks = 0
    } else {
      idleTicks++
    }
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
    if (idleTicks >= MAX_IDLE_TICKS) break
  }
  return { ok: false, error: '后台任务长时间无响应，请稍后刷新查看' }
}

/**
 * Stream TMDB recognition results via /api/meta/batch NDJSON.
 */
export async function streamMetaBatch(
  titles: string[],
  onItem: (title: string, meta: MetaItem) => void,
  signal?: AbortSignal,
  opts?: { jav?: boolean },
) {
  if (!titles.length) return
  const sp = new URLSearchParams()
  for (const t of titles.slice(0, 20)) sp.append('t', t)
  if (opts?.jav === false) sp.set('jav', '0')
  else if (opts?.jav === true) sp.set('jav', '1')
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
    if (value) {
      buf += decoder.decode(value, { stream: !done })
    } else if (done) {
      buf += decoder.decode()
    }
    let nl = buf.indexOf('\n')
    while (nl >= 0 || (done && buf.trim().length > 0)) {
      const line = (nl >= 0 ? buf.slice(0, nl) : buf).trim()
      buf = nl >= 0 ? buf.slice(nl + 1) : ''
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
                jav_code?: string
                actresses?: string[]
                genres?: string[]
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
              jav_code: m.jav_code,
              actresses: m.actresses,
            })
          }
        } catch {
          // ignore bad line
        }
      }
      nl = buf.indexOf('\n')
    }
    if (done) break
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

/* -------------------- Subscription DTOs -------------------- */

export interface SubTarget {
  tmdb_id?: number | null
  imdb_id?: string
  type: 'movie' | 'tv'
  title: string
  original_title?: string
  year?: number | null
  season?: number | null
  aliases: string[]
  poster?: string
  total_episodes?: number
  aired_episodes?: number
  air_dates?: Record<string, string>
  tv_status?: string
}

export interface SubDest {
  disk: string
  cat_key: string
  cat_path: string
}

export interface SubRule {
  res: string[]
  subtitle: 'any' | 'zh'
  subtitle_loose: boolean
  include: string[]
  exclude: string[]
  min_gb: number
  max_gb: number
  free_only: boolean
  policy: 'strict' | 'wait'
  wait_hours: number
  backfill: boolean
  start_episode: number
}

export interface SubQbProgress {
  status: 'downloading' | 'paused' | 'stalled' | 'error' | 'pending_organize' | string
  label: string
  progress: number
  state?: string
}

export interface SubGrabbedItem {
  hash: string
  key?: string
  name: string
  source?: string
  res?: string
  sub?: string
  ep?: string
  at: string
  status?: 'qb' | 'library' | 'removed' | string
  qb_status?: string
  qb_label?: string
  progress?: number
}

export interface SubEpisodeState {
  got: string
  hash?: string
  title?: string
  at?: string
}

export interface SubState {
  tier: 'hot' | 'warm' | 'cold'
  next_check_at: string
  last_check_at: string
  last_hit_at: string
  last_error: string
  disk_paused: boolean
  alias_cursor: number
  episodes: Record<string, SubEpisodeState>
  grabbed: SubGrabbedItem[]
  done: boolean
  unread_hits: number
}

export interface SubscriptionItem {
  id: string
  enabled: boolean
  created_at: string
  target: SubTarget
  dest: SubDest
  sources: string[]
  rule: SubRule
  schedule: { hot_interval_min: number }
  state: SubState
  local_owned?: boolean
  local_episodes?: number[]
  ep_qb?: Record<string, SubQbProgress>
  movie_qb?: SubQbProgress | null
}

export interface SubLocalOwnedResp {
  ok: boolean
  owned: boolean
  episodes: number[]
  count: number
  max_ep: number
  next_ep: number
}

export interface SubCreatePayload {
  enabled?: boolean
  target: Partial<SubTarget> & { title: string; type: 'movie' | 'tv' }
  dest: Partial<SubDest>
  sources: string[]
  rule: Partial<SubRule>
  schedule?: { hot_interval_min?: number }
}

export interface SubStatusSummary {
  running: boolean
  total: number
  max_subs: number
  active: number
  paused: number
  done: number
  errored: number
  unread_hits: number
  tiers: { hot: number; warm: number; cold: number }
  next_check_at: string
  mteam_req_10m: number
  mteam_per_min: number
  throttle: { active: boolean; left_sec: number; level: number }
  token_bucket: {
    total_limit: number
    total_used: number
    channels: Record<string, { used: number; limit: number }>
  }
  feed: {
    last_run_at: string
    next_run_at: string
    last_rows_normal: number
    last_rows_adult: number
    last_hits: number
    last_error: string
  }
}

export interface SubStatusResp extends SubStatusSummary {
  ok: boolean
}

export interface SubsListResp {
  ok: boolean
  items: SubscriptionItem[]
  max_subs: number
  summary: SubStatusSummary
}

export interface SubCheckResp {
  ok: boolean
  query?: string
  scanned?: number
  grabbed?: string[]
  errors?: string[]
  error?: string
}

export interface SubDryrunItem {
  title: string
  small_descr?: string
  source: string
  url: string
  size: string
  size_bytes: number
  seeders: number
  free: boolean
  discount?: string
  res: string
  sub_zh: boolean
  sub_certain: string
  sub_label: string
  season?: number | null
  ep_start?: number | null
  ep_end?: number | null
  is_pack: boolean
  matched: boolean
  match_reason: string
  decision: 'download' | 'skip'
  reason: string
  score: number
}

export interface SubDryrunResp {
  ok: boolean
  query?: string
  total?: number
  would_download?: number
  errors?: string[]
  items?: SubDryrunItem[]
  error?: string
}

export interface SubLogEntry {
  at: string
  kind: 'check' | 'hit' | 'filter' | 'add' | 'error' | 'info' | string
  message: string
  detail?: Record<string, unknown>
}
