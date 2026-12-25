/**
 * 两级内容分级锁（L1 纯净模式 ↔ L2 完整模式）API 类型与请求方法。
 */

import { apiFetch, apiPost } from './core'

export interface TierStatusResp {
  ok: boolean
  tier: 'L1' | 'L2' | string
  pin_enabled: boolean
  adult_allowed: boolean
  unlock_left: number
  unlock_minutes: number
  error?: string
  retry_after?: number
  attempts_left?: number
}

export const tierApi = {
  tierStatus: () => apiFetch<TierStatusResp>('/api/tier/status'),
  tierUnlock: (pin: string) => apiPost<TierStatusResp>('/api/tier/unlock', { pin }),
  tierLock: () => apiPost<TierStatusResp>('/api/tier/lock', {}),
}
