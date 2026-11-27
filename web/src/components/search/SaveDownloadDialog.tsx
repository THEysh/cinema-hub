import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, FolderOpen, HardDrive, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, splitCategoryPath, type MetaItem, type SearchRow } from '@/lib/api'
import { useAppStore } from '@/store/app'
import { Button } from '@/components/ui/button'
import { ModalShell } from '@/components/ui/ModalShell'
import { CategoryPicker } from '@/components/shared/CategoryPicker'

interface SaveDownloadDialogProps {
  rows: SearchRow[] | null
  metaMap?: Record<string, MetaItem>
  onClose: () => void
  onQueued?: (urls: string[]) => void
}

export function SaveDownloadDialog({ rows, metaMap, onClose, onQueued }: SaveDownloadDialogProps) {
  const qc = useQueryClient()
  const setDownloadsOpen = useAppStore((s) => s.setDownloadsOpen)
  const [catPath, setCatPath] = useState('__auto__')
  const [diskId, setDiskId] = useState('auto')

  const open = !!rows && rows.length > 0
  const first = rows?.[0]
  const isBatch = (rows?.length || 0) > 1

  const diskQ = useQuery({
    queryKey: ['disks'],
    queryFn: api.disks,
    enabled: open,
    staleTime: 30_000,
  })

  useEffect(() => {
    if (open) {
      setCatPath('__auto__')
      setDiskId('auto')
    }
  }, [open, first?.url])

  const addMut = useMutation({
    mutationFn: async () => {
      const list = rows || []
      const okUrls: string[] = []
      let lastMsg = ''
      let lastErr = ''
      for (const r of list) {
        const chosen = catPath === '__auto__' ? r.cat_path || r.cat_key || 'other' : catPath
        const { cat_key, cat_path } = splitCategoryPath(chosen)
        try {
          const res = await api.addDownload({
            url: r.url,
            cat_key,
            cat_path,
            name: r.title,
            meta: metaMap?.[r.title],
            disk: diskId === 'auto' ? undefined : diskId,
          })
          if (res.ok === false) {
            lastErr = res.error || 'qBittorrent 拒绝任务'
          } else {
            okUrls.push(r.url)
            lastMsg = res.message || res.msg || ''
          }
        } catch (e) {
          lastErr = e instanceof Error ? e.message : '推送失败'
        }
      }
      return { total: list.length, okUrls, lastMsg, lastErr }
    },
    onSuccess: ({ total, okUrls, lastMsg, lastErr }) => {
      if (okUrls.length === 0) {
        toast.error(lastErr || '推送下载失败')
        return
      }
      const msg =
        total === 1
          ? lastMsg || '已推送到 qBittorrent 开始下载'
          : `已成功推送 ${okUrls.length} / ${total} 个任务到下载队列`
      toast.success(msg, {
        action: { label: '查看进度', onClick: () => setDownloadsOpen(true) },
      })
      qc.invalidateQueries({ queryKey: ['jobs'] })
      onQueued?.(okUrls)
      onClose()
    },
    onError: (err: Error) => toast.error(err.message || '推送失败'),
  })

  const writableDisks = (diskQ.data?.disks || []).filter((d) => d.writable !== false && d.online)

  return (
    <ModalShell open={open} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-lg">
      <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
        <DialogPrimitive.Title className="text-base font-semibold text-white">
          {isBatch ? `批量下载（已选 ${rows?.length} 项）· 选择保存位置` : '下载 · 选择保存位置'}
        </DialogPrimitive.Title>
        <DialogPrimitive.Description className="sr-only">
          选择分类路径或新建自定义目录后开始下载
        </DialogPrimitive.Description>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="space-y-4 p-5 overflow-y-auto">
        {isBatch ? (
          <div className="max-h-28 overflow-y-auto rounded-xl border border-white/[0.06] bg-white/[0.03] p-3 text-xs text-slate-300 space-y-1">
            {(rows || []).slice(0, 10).map((r, i) => (
              <p key={i} className="truncate">
                · {r.title}
              </p>
            ))}
            {(rows?.length || 0) > 10 && (
              <p className="text-slate-500">… 还有 {(rows?.length || 0) - 10} 项</p>
            )}
          </div>
        ) : (
          <p className="rounded-xl border border-white/[0.06] bg-white/[0.03] p-3 text-xs leading-relaxed text-slate-300 break-all">
            {first?.title}
          </p>
        )}

        <div className="space-y-1.5">
          <label className="flex items-center gap-1.5 text-xs text-slate-400">
            <FolderOpen className="h-3.5 w-3.5 text-blue-400" />
            保存目录（可点右侧「新建路径」自定义子目录）
          </label>
          <CategoryPicker
            value={catPath}
            onChange={setCatPath}
            allowAuto
            autoLabel={
              isBatch
                ? '智能推荐（按每条资源分类自动入库）'
                : `智能推荐（${first?.cat_path || first?.cat_key || '自动识别'}）`
            }
          />
        </div>

        {writableDisks.length > 1 && (
          <div className="space-y-1.5">
            <label className="flex items-center gap-1.5 text-xs text-slate-400">
              <HardDrive className="h-3.5 w-3.5 text-emerald-400" />
              目标硬盘
            </label>
            <select
              value={diskId}
              onChange={(e) => setDiskId(e.target.value)}
              className="h-10 w-full rounded-xl border border-white/[0.1] bg-[#0B0F19] px-3 text-sm text-slate-100 focus:border-blue-500 focus:outline-none"
            >
              <option value="auto">跟随系统默认选盘策略</option>
              {writableDisks.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.label}（{d.drive ? `${d.drive}: · ` : ''}可用 {d.free_gb} GB）
                </option>
              ))}
            </select>
          </div>
        )}
      </div>

      <div className="flex items-center justify-end gap-2 border-t border-white/[0.08] px-5 py-3.5">
        <Button variant="ghost" onClick={onClose}>
          取消
        </Button>
        <Button disabled={addMut.isPending} onClick={() => addMut.mutate()}>
          <Download className="h-4 w-4" />
          {addMut.isPending ? '推送中…' : isBatch ? `开始下载 (${rows?.length})` : '开始下载'}
        </Button>
      </div>
    </ModalShell>
  )
}
