/**
 * 搜片、发现、TMDB 元数据、片库、字幕、下载任务与资源账本 API 类型与请求方法。
 */

import { apiFetch, apiPost, apiUrl } from './core'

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


export const mediaApi = {
  jobs: () => apiFetch<JobsResp>('/api/jobs'),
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
}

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
    let resp: Awaited<ReturnType<typeof mediaApi.taskPoll>>
    try {
      resp = await mediaApi.taskPoll(jobId)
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

