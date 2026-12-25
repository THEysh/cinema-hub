/**
 * 刷流中心与 M-Team 账号保活 API 类型与请求方法。
 */

import { apiFetch, apiPost } from './core'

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

export const brushApi = {
  brushStatus: () => apiFetch<BrushStatusResp>('/api/brush/status'),
  brushNetcheck: () => apiPost<BrushNetCheck>('/api/brush/netcheck', {}),
  fixQbIface: () =>
    apiPost<{ ok: boolean; iface?: string; name?: string; msg?: string; error?: string }>(
      '/api/qb/fix_iface',
      {},
    ),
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
}
