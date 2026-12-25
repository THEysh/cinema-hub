/**
 * M-Team 电影卡牌市场 API 类型与请求方法。
 */

import { apiFetch, apiPost } from './core'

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

export const mteamCardsApi = {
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
}
