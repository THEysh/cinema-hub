import type { QueryClient } from '@tanstack/react-query'
import { create } from 'zustand'
import { toast } from 'sonner'
import { api, splitCategoryPath, type MetaItem, type SearchRow } from '@/lib/api'
import { useAppStore } from '@/store/app'

export interface PushTask {
  row: SearchRow
  chosenPath: string
  disk?: string
  meta?: MetaItem
}

export interface PushQueueOptions {
  qc: QueryClient
  setDownloadsOpen: (open: boolean) => void
  onQueued?: (urls: string[]) => void
}

export type PushItemStatus = 'queued' | 'pushing' | 'ok' | 'error' | 'cancelled'

export interface PushQueueItem {
  id: string
  task: PushTask
  status: PushItemStatus
  error?: string
  message?: string
}

interface PushQueueState {
  items: PushQueueItem[]
  expanded: boolean
  setExpanded: (v: boolean) => void
  cancelItem: (id: string) => void
  retryItem: (id: string) => void
  retryAllFailed: () => void
  dismissItem: (id: string) => void
  clearFinished: () => void
}

let _seq = 0
let _running = false
let _lastOpts: PushQueueOptions | null = null
let _lastMteamTs = 0

/**
 * 计算单条搜索资源的智能推荐保存路径（如 adult/movies、adult/里番、tv/日番、movies 等）。
 */
export function resolveAutoSavePath(row?: SearchRow | null): string {
  if (!row) return 'other'
  const cp = (row.cat_path || '').trim().replace(/^\/+|\/+$/g, '')
  const ck = (row.cat_key || '').trim().replace(/^\/+|\/+$/g, '')
  if (cp.includes('/')) return cp
  if (ck && cp && cp !== '未分类' && cp !== '其他') return `${ck}/${cp}`
  return ck || 'other'
}

export const usePushQueueStore = create<PushQueueState>((set) => ({
  items: [],
  expanded: true,
  setExpanded: (v) => set({ expanded: v }),
  cancelItem: (id) =>
    set((s) => ({
      items: s.items.map((it) =>
        it.id === id && it.status === 'queued'
          ? { ...it, status: 'cancelled', error: '已取消下载' }
          : it,
      ),
    })),
  retryItem: (id) => {
    set((s) => ({
      expanded: true,
      items: s.items.map((it) =>
        it.id === id && (it.status === 'error' || it.status === 'cancelled')
          ? { ...it, status: 'queued', error: undefined, message: undefined }
          : it,
      ),
    }))
    void _drainQueue()
  },
  retryAllFailed: () => {
    set((s) => ({
      expanded: true,
      items: s.items.map((it) =>
        it.status === 'error'
          ? { ...it, status: 'queued', error: undefined, message: undefined }
          : it,
      ),
    }))
    void _drainQueue()
  },
  dismissItem: (id) =>
    set((s) => ({
      items: s.items.filter((it) => it.id !== id),
    })),
  clearFinished: () =>
    set((s) => ({
      items: s.items.filter((it) => it.status === 'queued' || it.status === 'pushing'),
    })),
}))

async function _drainQueue() {
  if (_running) return
  _running = true
  const batchOkUrls: string[] = []
  let batchFail = 0
  let batchTotal = 0

  try {
    while (true) {
      const next = usePushQueueStore.getState().items.find((it) => it.status === 'queued')
      if (!next) break
      batchTotal += 1

      // 馒头接口按 1 req/s 限速：批量连续推送多个 mteam: 种子时自动节流 1.5s
      if (next.task.row.url.startsWith('mteam:')) {
        const waitMs = 1500 - (Date.now() - _lastMteamTs)
        if (waitMs > 0) {
          await new Promise((r) => setTimeout(r, waitMs))
        }
        // 等待期间用户可能取消了该项，再次检查
        const stillQueued = usePushQueueStore
          .getState()
          .items.find((it) => it.id === next.id && it.status === 'queued')
        if (!stillQueued) continue
      }

      usePushQueueStore.setState((s) => ({
        items: s.items.map((it) => (it.id === next.id ? { ...it, status: 'pushing' } : it)),
      }))

      const { cat_key, cat_path } = splitCategoryPath(next.task.chosenPath)
      try {
        if (next.task.row.url.startsWith('mteam:')) {
          _lastMteamTs = Date.now()
        }
        const res = await api.addDownload({
          url: next.task.row.url,
          cat_key,
          cat_path,
          name: next.task.row.title,
          meta: next.task.meta,
          disk: next.task.disk,
          free: Boolean(next.task.row.free),
        })
        if (res.ok === false) {
          batchFail += 1
          const err = res.error || res.message || 'qBittorrent 拒绝任务'
          if (res.code === 'ratio_guard_blocked') {
            useAppStore.getState().setRatioGuardBlock({
              ratio: Number(res.ratio ?? 0),
              minRatio: Number(res.min_ratio ?? 0.3),
              title: next.task.row.title,
              error: err,
            })
          }
          usePushQueueStore.setState((s) => ({
            expanded: true,
            items: s.items.map((it) =>
              it.id === next.id ? { ...it, status: 'error', error: err } : it,
            ),
          }))
        } else {
          batchOkUrls.push(next.task.row.url)
          const msg = res.message || res.msg || `已加入 → ${next.task.chosenPath}/`
          usePushQueueStore.setState((s) => ({
            items: s.items.map((it) =>
              it.id === next.id ? { ...it, status: 'ok', message: msg } : it,
            ),
          }))
          _lastOpts?.qc.invalidateQueries({ queryKey: ['jobs'] })
          _lastOpts?.qc.invalidateQueries({ queryKey: ['owned-map'] })
          _lastOpts?.onQueued?.([next.task.row.url])
        }
      } catch (e) {
        batchFail += 1
        const err = e instanceof Error ? e.message : '网络超时或推送失败'
        usePushQueueStore.setState((s) => ({
          expanded: true,
          items: s.items.map((it) =>
            it.id === next.id ? { ...it, status: 'error', error: err } : it,
          ),
        }))
      }
    }
  } finally {
    _running = false
    if (batchTotal > 0 && batchFail === 0 && batchOkUrls.length > 0) {
      const opts = _lastOpts
      toast.success(
        batchOkUrls.length === 1
          ? '已加入下载队列'
          : `后台推送完成：全部 ${batchOkUrls.length} 个任务已入队`,
        {
          duration: 4500,
          action: opts
            ? { label: '查看进度', onClick: () => opts.setDownloadsOpen(true) }
            : undefined,
        },
      )
      // 全部成功时 4 秒后若没有新任务/失败项，自动清空浮窗不占屏幕
      window.setTimeout(() => {
        const st = usePushQueueStore.getState()
        const hasPendingOrErr = st.items.some(
          (it) => it.status === 'queued' || it.status === 'pushing' || it.status === 'error',
        )
        if (!hasPendingOrErr && st.items.length > 0) {
          st.clearFinished()
        }
      }, 4000)
    }
  }
}

/**
 * 将 1 个或多个下载任务投入后台推送队列：
 * - 立即返回，弹窗秒关，不阻塞继续搜片；
 * - 底部浮窗展示每条的推送状态，支持单条取消、单条重试、一键重试全部失败。
 */
export function enqueueDownloads(tasks: PushTask[], opts: PushQueueOptions): void {
  if (!tasks.length) return
  _lastOpts = opts
  const newItems: PushQueueItem[] = tasks.map((task) => ({
    id: `push-${Date.now()}-${++_seq}`,
    task,
    status: 'queued',
  }))
  usePushQueueStore.setState((s) => ({
    expanded: true,
    items: [
      ...s.items.filter((it) => it.status === 'queued' || it.status === 'pushing' || it.status === 'error'),
      ...newItems,
    ],
  }))
  void _drainQueue()
}
