/**
 * 多通道消息推送通知 API 类型与请求方法。
 */

import { apiFetch, apiPost } from './core'

export interface NotifyChannelResult {
  channel: string
  ok: boolean
  error?: string
  latency_ms?: number
}

export interface NotifyHistoryItem {
  ts: number
  event: string
  title: string
  ok: boolean
  all_ok: boolean
  results: NotifyChannelResult[]
}

export interface NotifyStatusResp {
  ok: boolean
  channels: string[]
  events: Record<string, boolean>
  history: NotifyHistoryItem[]
}

export interface NotifyTestResp {
  ok: boolean
  all_ok?: boolean
  results?: NotifyChannelResult[]
  error?: string
}

export const notifyApi = {
  notifyStatus: () => apiFetch<NotifyStatusResp>('/api/notify/status'),
  notifyTest: (override?: Record<string, string>) =>
    apiPost<NotifyTestResp>('/api/notify/test', override || {}),
}
