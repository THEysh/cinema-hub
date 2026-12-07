import type { QueryClient } from '@tanstack/react-query'
import { create } from 'zustand'
import { toast } from 'sonner'
import { jobIdOf, waitAsyncJob, type AsyncJobRef } from '@/lib/api'

interface AdminTasksState {
  resourcesProgress: string
  resourcesStatus: string
  resourcesSite: string
  resourcesQ: string
  setResourcesProgress: (p: string) => void
  setResourcesStatus: (v: string) => void
  setResourcesSite: (v: string) => void
  setResourcesQ: (v: string) => void
}

/**
 * 全局持久化的管理页后台任务与筛选状态（切换 Tab 或跳转其他路由再切回来不会重置）。
 */
export const useAdminTasksStore = create<AdminTasksState>((set) => ({
  resourcesProgress: '',
  resourcesStatus: 'issues',
  resourcesSite: 'all',
  resourcesQ: '',
  setResourcesProgress: (resourcesProgress) => set({ resourcesProgress }),
  setResourcesStatus: (resourcesStatus) => set({ resourcesStatus }),
  setResourcesSite: (resourcesSite) => set({ resourcesSite }),
  setResourcesQ: (resourcesQ) => set({ resourcesQ }),
}))

export async function runPersistentResourcesJob(
  label: string,
  fn: () => Promise<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>,
  qc: QueryClient,
) {
  const { setResourcesProgress } = useAdminTasksStore.getState()
  setResourcesProgress(`${label}…`)
  try {
    const r = await fn()
    if (!r.ok) {
      toast.error(r.error || `${label}失败`)
      return
    }
    const jid = jobIdOf(r.job)
    if (r.async && jid) {
      const done = await waitAsyncJob(jid, (p) => setResourcesProgress(`${label}：${p}`))
      if (done.ok) toast.success(done.msg || `${label}完成`)
      else toast.error(done.error || `${label}失败`)
    } else {
      toast.success(r.msg || `${label}完成`)
    }
    qc.invalidateQueries({ queryKey: ['resources'] })
    qc.invalidateQueries({ queryKey: ['resource-files'] })
    qc.invalidateQueries({ queryKey: ['trash'] })
  } catch (e) {
    toast.error(e instanceof Error ? e.message : `${label}失败`)
  } finally {
    setResourcesProgress('')
  }
}
