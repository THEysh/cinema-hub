/**
 * qBittorrent 存量资源导入向导 API 类型与请求方法。
 */

import { apiFetch, apiPost } from './core'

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

export const qbImportApi = {
  qbImportPreview: () => apiFetch<QbImportPreviewResp>('/api/qb/import/preview'),
  qbImportStatus: () => apiFetch<QbImportStatusResp>('/api/qb/import/status'),
  qbImportRun: (items: Array<{ hash: string; cat: string }>, allow_relocate = true) =>
    apiPost<{ ok: boolean; job_id?: string; total?: number; error?: string }>('/api/qb/import/run', {
      items,
      allow_relocate,
    }),
}
