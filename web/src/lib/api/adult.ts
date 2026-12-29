/**
 * 成人片库、目录浏览、HLS 转码与 JAV 刮削（/api/adult/*、/api/jav/*）类型与 API 请求方法。
 */

import { apiFetch, apiPost } from './core'
import type { AsyncJobRef } from './media'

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
  generating?: boolean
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

export const adultApi = {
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
}
