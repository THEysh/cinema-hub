/**
 * 自动追更订阅（/api/subs*）类型与 API 请求方法。
 */

import { apiDelete, apiFetch, apiPatch, apiPost } from './core'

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

export const subsApi = {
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
}
