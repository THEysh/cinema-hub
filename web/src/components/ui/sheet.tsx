import * as React from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { cn } from '@/lib/utils'

export const Sheet = DialogPrimitive.Root
export const SheetTrigger = DialogPrimitive.Trigger
export const SheetClose = DialogPrimitive.Close

export function SheetContent({
  className,
  children,
  title,
  description,
  ...props
}: React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content> & {
  title: string
  description?: string
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/65 backdrop-blur-sm animate-fade-in" />
      <DialogPrimitive.Content
        className={cn(
          // Mobile: smooth Bottom Sheet; Desktop (md+): crisp Right Drawer
          'fixed z-50 flex flex-col border-white/[0.09] bg-[#10141F]/95 backdrop-blur-2xl shadow-2xl shadow-black/70 focus:outline-none',
          'inset-x-0 bottom-0 max-h-[88dvh] pb-[var(--safe-bottom)] md:pb-0 rounded-t-2xl border-t animate-slide-bottom',
          'md:inset-y-0 md:right-0 md:left-auto md:max-h-none md:w-[440px] md:rounded-t-none md:rounded-l-2xl md:border-t-0 md:border-l md:animate-slide-right',
          className,
        )}
        {...props}
      >
        {/* Mobile drag handle indicator */}
        <div className="mx-auto mt-2.5 h-1 w-10 rounded-full bg-white/15 md:hidden" />
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.07] px-5 py-4">
          <div className="min-w-0">
            <DialogPrimitive.Title className="text-base font-semibold tracking-tight text-white">
              {title}
            </DialogPrimitive.Title>
            {description && (
              <DialogPrimitive.Description className="mt-0.5 text-xs text-slate-400">
                {description}
              </DialogPrimitive.Description>
            )}
          </div>
          <DialogPrimitive.Close
            className="rounded-lg p-1.5 text-slate-400 transition-colors hover:bg-white/[0.08] hover:text-white cursor-pointer"
            aria-label="关闭"
          >
            <X className="h-4 w-4" />
          </DialogPrimitive.Close>
        </div>
        <div className="flex-1 overflow-y-auto">{children}</div>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  )
}
