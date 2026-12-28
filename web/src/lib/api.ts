/**
 * Unified API client for Finder backend (barrel module).
 * Core HTTP transport & domain modules live in `./api/*` so all features stay modular
 * while every existing `@/lib/api` import remains 100% backwards compatible.
 */

import { brushApi } from './api/brush'
import { mteamCardsApi } from './api/cards'
import { notifyApi } from './api/notify'
import { qbImportApi } from './api/qbImport'
import { tierApi } from './api/tier'
import { catalogApi } from './api/catalog'
import { streamApi } from './api/stream'
import { systemApi } from './api/system'
import { mediaApi } from './api/media'
import { adultApi } from './api/adult'
import { subsApi } from './api/subs'

export {
  getApiBase,
  setApiBase,
  getAuthToken,
  apiUrl,
  ApiError,
  apiFetch,
  apiPost,
  apiPatch,
  apiDelete,
} from './api/core'

export type {
  BrushItem,
  BrushKeepRow,
  BrushGcResp,
  MteamAccountResp,
  BrushNetCheck,
  BrushStatusResp,
  BrushQbTuneItem,
  BrushQbTuneResp,
  BrushCandidate,
} from './api/brush'

export type {
  MteamCardOverviewResp,
  MteamCardMarketRow,
  MteamCardMarketResp,
  MteamCardInventoryRow,
  MteamCardInventoryResp,
  MteamCardOrderbookResp,
  MteamCardOrderRow,
  MteamCardMyOrdersResp,
  MteamCardRarityFloorItem,
  MteamCardRarityFloorResp,
  MteamCardBatchJob,
} from './api/cards'

export type {
  NotifyChannelResult,
  NotifyHistoryItem,
  NotifyStatusResp,
  NotifyTestResp,
} from './api/notify'

export type { TierStatusResp } from './api/tier'
export type {
  CatalogCategory,
  CatalogCategoriesResp,
  CatalogItem,
  CatalogProgress,
  CatalogItemsResp,
  CatalogSyncResp,
  CatalogFavoriteResp,
  CatalogRefreshItemResp,
  CatalogQueryParams,
} from './api/catalog'
export type {
  StreamItem,
  StreamResumeItem,
  StreamOverviewResp,
  StreamFileItem,
  StreamFilesResp,
  StreamPlayableResp,
} from './api/stream'

export type {
  QbImportItem,
  QbImportGroup,
  QbImportPreviewResp,
  QbImportStatusResp,
} from './api/qbImport'

export * from './api/system'
export * from './api/media'
export * from './api/adult'
export * from './api/subs'

export const api = {
  ...systemApi,
  ...mediaApi,
  ...adultApi,
  ...subsApi,
  ...brushApi,
  ...qbImportApi,
  ...mteamCardsApi,
  ...notifyApi,
  ...tierApi,
  ...catalogApi,
  ...streamApi,
}
