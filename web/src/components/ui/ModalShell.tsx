import * as React from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { cn } from '@/lib/utils'

interface ModalShellProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  maxWidthClass?: string
  fullScreen?: boolean
  preventCloseAutoFocus?: boolean
  className?: string
  children: React.ReactNode
}

/**
 * Bulletproof centered modal wrapper:
 * - Mobile: smooth Bottom Sheet anchored to bottom
 * - Desktop (md+): true flexbox center (avoids CSS inset/translate override bugs!)
 * - fullScreen: true full-viewport black theater mode (no remounting children on toggle!)
 */
export function ModalShell({
  open,
  onOpenChange,
  maxWidthClass = 'md:max-w-lg',
  fullScreen = false,
  preventCloseAutoFocus = false,
  className,
  children,
}: ModalShellProps) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay
          className={cn(
            'fixed inset-0 z-50 animate-fade-in',
            fullScreen ? 'bg-black' : 'bg-black/75 backdrop-blur-md',
          )}
        />
        <div
          className={cn(
            'fixed inset-0 z-50 flex pointer-events-none',
            fullScreen ? 'items-stretch justify-stretch p-0' : 'items-end justify-center md:items-center md:p-4',
          )}
        >
          <DialogPrimitive.Content
            onCloseAutoFocus={preventCloseAutoFocus ? (e) => e.preventDefault() : undefined}
            className={cn(
              'pointer-events-auto relative flex w-full flex-col overflow-hidden focus:outline-none',
              fullScreen
                ? 'h-dvh w-dvw max-h-none max-w-none rounded-none border-0 bg-black shadow-none'
                : cn(
                    'border border-white/[0.1] bg-[#0E121C] shadow-2xl shadow-black/80',
                    'max-h-[92dvh] rounded-t-3xl animate-slide-bottom pb-[var(--safe-bottom)]',
                    'md:max-h-[88dvh] md:rounded-3xl md:animate-fade-in md:pb-0',
                    maxWidthClass,
                  ),
              className,
            )}
          >
            {children}
          </DialogPrimitive.Content>
        </div>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}
