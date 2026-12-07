import type { ReactNode } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { AlertTriangle, Loader2, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { ModalShell } from '@/components/ui/ModalShell'
import { Button } from '@/components/ui/button'

type Tone = 'danger' | 'warn' | 'default'

const TONE_STYLE: Record<Tone, { ring: string; icon: string; bar: string }> = {
  danger: {
    ring: 'border-red-500/35 bg-red-500/12',
    icon: 'text-red-400',
    bar: 'from-red-500/70 via-red-400/30 to-transparent',
  },
  warn: {
    ring: 'border-amber-500/35 bg-amber-500/12',
    icon: 'text-amber-400',
    bar: 'from-amber-500/70 via-amber-400/30 to-transparent',
  },
  default: {
    ring: 'border-blue-500/35 bg-blue-500/12',
    icon: 'text-blue-400',
    bar: 'from-blue-500/70 via-blue-400/30 to-transparent',
  },
}

interface ConfirmDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description?: string
  tone?: Tone
  icon?: ReactNode
  confirmLabel?: string
  cancelLabel?: string
  /** 请求进行中：禁用按钮、转圈，且不允许点遮罩 / Esc 关闭 */
  pending?: boolean
  onConfirm: () => void
  children?: ReactNode
}

/**
 * 项目统一的确认弹窗（替代浏览器原生 `confirm()`）：
 * 与其它弹窗同一套 ModalShell 外壳 / 圆角 / 配色，桌面居中、手机底部抽屉。
 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  tone = 'danger',
  icon,
  confirmLabel = '确认',
  cancelLabel = '取消',
  pending = false,
  onConfirm,
  children,
}: ConfirmDialogProps) {
  const t = TONE_STYLE[tone]
  const guardedChange = (next: boolean) => {
    if (!next && pending) return
    onOpenChange(next)
  }

  return (
    <ModalShell open={open} onOpenChange={guardedChange} maxWidthClass="md:max-w-md">
      <DialogPrimitive.Title className="sr-only">{title}</DialogPrimitive.Title>
      <DialogPrimitive.Description className="sr-only">{description || title}</DialogPrimitive.Description>

      {/* 顶部色带：一眼区分危险 / 警告 / 普通确认 */}
      <div className={cn('h-1 w-full bg-gradient-to-r', t.bar)} />

      <div className="flex items-start gap-3.5 px-5 pt-5 pb-3">
        <div className={cn('flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border', t.ring)}>
          {icon ?? <AlertTriangle className={cn('h-5 w-5', t.icon)} />}
        </div>
        <div className="min-w-0 flex-1">
          <h2 className="text-base font-semibold text-white">{title}</h2>
          {description && <p className="mt-0.5 text-xs leading-relaxed text-slate-400">{description}</p>}
        </div>
        <button
          type="button"
          onClick={() => guardedChange(false)}
          aria-label="关闭"
          disabled={pending}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white/[0.06] text-slate-300 hover:bg-white/[0.12] hover:text-white disabled:opacity-40 cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {children && <div className="flex-1 space-y-3 overflow-y-auto px-5 pb-4">{children}</div>}

      <div className="flex flex-col-reverse gap-2 border-t border-white/[0.08] bg-black/20 px-5 py-3.5 sm:flex-row sm:justify-end">
        <Button variant="secondary" disabled={pending} onClick={() => guardedChange(false)}>
          {cancelLabel}
        </Button>
        <Button
          variant={tone === 'danger' ? 'danger' : 'default'}
          disabled={pending}
          onClick={onConfirm}
          className={cn(tone === 'danger' && 'border-red-500/50 bg-red-500/25 text-red-50 hover:bg-red-500/40')}
        >
          {pending && <Loader2 className="h-4 w-4 animate-spin" />}
          {pending ? '处理中…' : confirmLabel}
        </Button>
      </div>
    </ModalShell>
  )
}
