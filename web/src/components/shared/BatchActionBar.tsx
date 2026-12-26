import type { ReactNode } from 'react'
import { CheckSquare, Square, X } from 'lucide-react'
import { Button } from '@/components/ui/button'

interface BatchActionBarProps {
  selectedCount: number
  totalCount: number
  onSelectAll: () => void
  onClear: () => void
  onExit: () => void
  busy?: boolean
  children: ReactNode
}

/**
 * 底部悬浮批量操作栏（桌面居中浮条 + 移动端安全区适配）：
 * 用于片库主视图、番号影片墙与成人目录浏览的统一多选交互。
 */
export function BatchActionBar({
  selectedCount,
  totalCount,
  onSelectAll,
  onClear,
  onExit,
  busy = false,
  children,
}: BatchActionBarProps) {
  const allSelected = totalCount > 0 && selectedCount >= totalCount
  return (
    <div
      className="fixed inset-x-3 bottom-[72px] md:bottom-4 z-40 mx-auto max-w-3xl rounded-2xl border border-white/15 bg-[#111624]/95 px-3.5 py-2.5 shadow-2xl shadow-black/80 backdrop-blur-xl"
      style={{ marginBottom: 'var(--safe-bottom, 0px)' }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs">
          <span className="tnum font-semibold text-white">
            已选 <span className="text-blue-400">{selectedCount}</span> / {totalCount}
          </span>
          <Button
            size="xs"
            variant="ghost"
            disabled={busy || totalCount === 0}
            onClick={allSelected ? onClear : onSelectAll}
          >
            {allSelected ? <Square className="h-3.5 w-3.5" /> : <CheckSquare className="h-3.5 w-3.5" />}
            {allSelected ? '取消全选' : '全选'}
          </Button>
          {selectedCount > 0 && !allSelected && (
            <Button size="xs" variant="ghost" disabled={busy} onClick={onClear}>
              清空
            </Button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {children}
          <Button size="xs" variant="ghost" disabled={busy} onClick={onExit} title="退出批量管理">
            <X className="h-3.5 w-3.5" />
            退出
          </Button>
        </div>
      </div>
    </div>
  )
}
