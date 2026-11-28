import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { ArrowUp, Check, Folder, HardDrive, Loader2, X } from 'lucide-react'
import { api, type FsBrowseResp } from '@/lib/api'
import { cn, fmtBytes } from '@/lib/utils'
import { ModalShell } from '@/components/ui/ModalShell'
import { Button } from '@/components/ui/button'

interface DirPickerModalProps {
  open: boolean
  title?: string
  initialPath?: string
  onOpenChange: (open: boolean) => void
  onSelect: (path: string) => void
}

export function DirPickerModal({
  open,
  title = '选择容器目录',
  initialPath = '',
  onOpenChange,
  onSelect,
}: DirPickerModalProps) {
  const [data, setData] = useState<FsBrowseResp | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')

  const load = async (targetPath: string) => {
    setLoading(true)
    setErr('')
    try {
      const res = await api.browseFs(targetPath)
      setData(res)
    } catch (e) {
      setErr((e as Error).message || '读取目录失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (open) {
      void load(initialPath || '')
    }
  }, [open, initialPath])

  const currentPath = data?.path || initialPath || ''

  return (
    <ModalShell open={open} onOpenChange={onOpenChange} maxWidthClass="md:max-w-xl">
      <DialogPrimitive.Title className="sr-only">{title}</DialogPrimitive.Title>
      <DialogPrimitive.Description className="sr-only">
        在服务端已挂载的存储卷中选择目标目录路径
      </DialogPrimitive.Description>

      <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-3.5">
        <div>
          <h3 className="text-sm font-semibold text-white">{title}</h3>
          <p className="mt-0.5 font-mono text-[11px] text-slate-400 truncate max-w-[360px]">
            {currentPath || '正在读取已挂载数据盘…'}
          </p>
        </div>
        <button
          type="button"
          onClick={() => onOpenChange(false)}
          aria-label="关闭"
          className="flex h-7 w-7 items-center justify-center rounded-full bg-white/[0.06] text-slate-300 hover:bg-white/[0.12] hover:text-white cursor-pointer"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-4 space-y-4 max-h-[60vh]">
        {/* Mounted roots */}
        {(data?.roots || []).length > 0 && (
          <div className="space-y-1.5">
            <div className="text-[11px] font-medium text-slate-400">已挂载数据卷</div>
            <div className="flex flex-wrap gap-2">
              {data!.roots.map((r) => {
                const active = currentPath === r.path || currentPath.startsWith(`${r.path}/`)
                return (
                  <button
                    key={r.path}
                    type="button"
                    onClick={() => void load(r.path)}
                    className={cn(
                      'inline-flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs transition-all cursor-pointer',
                      active
                        ? 'border-blue-500/50 bg-blue-500/15 text-blue-200'
                        : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:bg-white/[0.07]',
                    )}
                  >
                    <HardDrive className="h-3.5 w-3.5 text-blue-400" />
                    <span className="font-mono">{r.path}</span>
                    {r.total_bytes > 0 && (
                      <span className="text-[10px] text-slate-400">
                        余 {fmtBytes(r.free_bytes)}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          </div>
        )}

        {/* Directory list */}
        <div className="rounded-xl border border-white/[0.08] bg-[#0B0E15] overflow-hidden">
          {data?.parent && (
            <button
              type="button"
              onClick={() => void load(data.parent)}
              className="flex w-full items-center gap-2.5 border-b border-white/[0.06] px-3.5 py-2.5 text-left text-xs text-slate-300 hover:bg-white/[0.05] cursor-pointer"
            >
              <ArrowUp className="h-3.5 w-3.5 text-slate-400" />
              <span>返回上一级</span>
              <span className="ml-auto font-mono text-[10px] text-slate-500">{data.parent}</span>
            </button>
          )}

          {loading ? (
            <div className="flex items-center justify-center gap-2 py-10 text-xs text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
              读取目录中…
            </div>
          ) : err ? (
            <div className="px-4 py-8 text-center text-xs text-red-400">{err}</div>
          ) : (data?.dirs || []).length === 0 ? (
            <div className="px-4 py-8 text-center text-xs text-slate-500">
              当前目录下没有子文件夹，可直接选用当前目录
            </div>
          ) : (
            <div className="divide-y divide-white/[0.05]">
              {data!.dirs.map((d) => (
                <button
                  key={d.path}
                  type="button"
                  onClick={() => void load(d.path)}
                  className="flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left text-xs text-slate-200 hover:bg-white/[0.06] cursor-pointer"
                >
                  <Folder className="h-4 w-4 shrink-0 text-amber-400/90" />
                  <span className="truncate">{d.name}</span>
                  {!d.writable && (
                    <span className="ml-auto rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                      只读
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-white/[0.08] px-5 py-3">
        <span className="text-[11px] text-slate-500 truncate">
          已选：<code className="text-slate-300">{currentPath || '无'}</code>
        </span>
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            size="sm"
            disabled={!currentPath}
            onClick={() => {
              onSelect(currentPath)
              onOpenChange(false)
            }}
          >
            <Check className="h-3.5 w-3.5" />
            选择当前目录
          </Button>
        </div>
      </div>
    </ModalShell>
  )
}
