import { apiFetch, apiPost } from './core'

export interface CatalogCategory {
  id: string
  label: string
  mode: 'normal' | 'adult' | string
  adult: boolean
  only_fav?: boolean
  categories: string[]
  children?: CatalogCategory[]
  cached_count: number
  loaded_pages: number
  total_pages: number
  total_count: number
  last_sync_at: number
}

export interface CatalogCategoriesResp {
  ok: boolean
  configured: boolean
  adult_allowed: boolean
  tree_synced?: boolean
  categories: CatalogCategory[]
  error?: string
}

export interface CatalogItem {
  tid: string
  mode: 'normal' | 'adult' | string
  adult: boolean
  category_id: string
  cat_key: string
  cat_label: string
  cat_path: string
  adult_tag: string
  title: string
  small_descr: string
  size_bytes: number
  size: string
  seeders: number
  leechers: number
  created_ts: number
  discount: string
  discount_code: string
  discount_end_ts: number
  mall_free_end_ts: number
  free: boolean
  topping_level: number
  sub_zh: boolean
  sub_label: string
  labels: string[]
  res: string
  fetched_at: number
  stale: boolean
  stale_sec: number
  in_qb: boolean
  is_fav?: boolean
  imdb?: string
  url: string
  page: string
  source: string
}

export interface CatalogProgress {
  cached_count: number
  loaded_pages: number
  total_pages: number
  total_count: number
  has_more: boolean
  last_sync_at: number
  stale: boolean
  stale_sec: number
}

export interface CatalogItemsResp {
  ok: boolean
  configured?: boolean
  cat_id: string
  parent_id?: string | null
  only_fav?: boolean
  label: string
  mode: string
  adult: boolean
  items: CatalogItem[]
  total: number
  limit: number
  offset: number
  progress: CatalogProgress
  error?: string
}

export interface CatalogSyncResp {
  ok: boolean
  cat_id?: string
  action?: string
  page?: number
  fetched?: number
  upserted?: number
  cached_count?: number
  loaded_pages?: number
  total_pages?: number
  total_count?: number
  has_more?: boolean
  last_sync_at?: number
  throttled?: boolean
  error?: string
}

export interface CatalogFavoriteResp {
  ok: boolean
  tid?: string
  is_fav?: boolean
  msg?: string
  throttled?: boolean
  error?: string
}

export interface CatalogRefreshItemResp {
  ok: boolean
  deleted?: boolean
  tid?: string
  msg?: string
  item?: CatalogItem
  throttled?: boolean
  error?: string
}

export interface CatalogQueryParams {
  cat: string
  free?: boolean
  res4k?: boolean
  res1080p?: boolean
  sub?: boolean
  undl?: boolean
  q?: string
  sort?: 'newest' | 'seeders' | 'size'
  limit?: number
  offset?: number
}

export const catalogApi = {
  catalogCategories: (refreshTree = false) =>
    apiFetch<CatalogCategoriesResp>(
      `/api/mteam/catalog/categories${refreshTree ? '?refresh_tree=1' : ''}`,
    ),

  catalogItems: (p: CatalogQueryParams) => {
    const sp = new URLSearchParams({ cat: p.cat })
    if (p.free) sp.set('free', '1')
    if (p.res4k) sp.set('4k', '1')
    if (p.res1080p) sp.set('1080p', '1')
    if (p.sub) sp.set('sub', '1')
    if (p.undl) sp.set('undl', '1')
    if (p.q && p.q.trim()) sp.set('q', p.q.trim())
    if (p.sort) sp.set('sort', p.sort)
    if (p.limit != null) sp.set('limit', String(p.limit))
    if (p.offset != null) sp.set('offset', String(p.offset))
    return apiFetch<CatalogItemsResp>(`/api/mteam/catalog/items?${sp.toString()}`)
  },

  catalogSync: (cat: string, action: 'latest' | 'next' = 'latest') =>
    apiPost<CatalogSyncResp>('/api/mteam/catalog/sync', { cat, action }),

  catalogFavorite: (tid: string, make: boolean) =>
    apiPost<CatalogFavoriteResp>('/api/mteam/catalog/favorite', { tid, make }),

  catalogRefreshItem: (tid: string) =>
    apiPost<CatalogRefreshItemResp>('/api/mteam/catalog/refresh-item', { tid }),
}
