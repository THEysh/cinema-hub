import { apiFetch, apiPost } from './core'

export interface StreamItem {
  hash: string
  name: string
  display_title: string
  progress: number
  downloading: boolean
  state: string
  size: number
  dlspeed: number
  eta: number
  seq_dl?: boolean
  f_l_piece_prio?: boolean
  group: 'downloading' | 'brush' | 'adult' | string
  source_label: string
  is_adult: boolean
  res: string
  hdr: boolean
  poster: string
  year: string
  rating?: number | null
  overview: string
  tmdb_id?: string
  media_kind?: string
  jf_id?: string
  jav_code: string
  play_url: string
}

export interface StreamResumeItem {
  hash: string
  index: number
  display_title: string
  poster: string
  res: string
  source_label: string
  t: number
  dur: number
  pct: number
  ts: number
  play_url: string
}

export interface StreamOverviewResp {
  ok: boolean
  adult_allowed: boolean
  counts: {
    all: number
    downloading: number
    brush: number
    adult: number
    library_total?: number
  }
  items: StreamItem[]
  resumes: StreamResumeItem[]
  error?: string
}

export interface StreamFileItem {
  index: number
  name: string
  full_name: string
  size: number
  progress: number
  ready: boolean
  resume_t: number
  resume_dur: number
  play_url: string
}

export interface StreamFilesResp {
  ok: boolean
  hash: string
  total_files: number
  files: StreamFileItem[]
  error?: string
}

export interface StreamPlayableResp {
  ok?: boolean
  status?: 'direct' | 'transcode' | 'waiting' | 'bdmv_ts' | 'no_media' | string
  index?: number
  ext?: string
  v?: string
  a?: string
  h?: number
  dur?: number
  progress?: number
  nmedia?: number
  head_bytes?: number
  head_sec?: number
  error?: string
}

export interface StreamSequentialResp {
  ok: boolean
  hash?: string
  seq_dl?: boolean
  f_l_piece_prio?: boolean
  msg?: string
  error?: string
}

export const streamApi = {
  streamOverview: () => apiFetch<StreamOverviewResp>('/api/stream/overview'),
  streamFiles: (hash: string) =>
    apiFetch<StreamFilesResp>(`/api/stream/files?hash=${encodeURIComponent(hash)}`),
  streamPlayable: (hash: string) =>
    apiFetch<StreamPlayableResp>(`/api/stream/playable?hash=${encodeURIComponent(hash)}`),
  streamSequential: (hash: string, enable: boolean) =>
    apiPost<StreamSequentialResp>('/api/stream/sequential', { hash, enable }),
}
