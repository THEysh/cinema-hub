import * as React from 'react'
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '@/lib/utils'

const badgeVariants = cva(
  'inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium tracking-tight border transition-colors',
  {
    variants: {
      variant: {
        default: 'bg-white/[0.07] text-slate-200 border-white/[0.1]',
        primary: 'bg-blue-500/15 text-blue-300 border-blue-400/30',
        ok: 'bg-emerald-500/15 text-emerald-300 border-emerald-400/30',
        warn: 'bg-amber-500/15 text-amber-300 border-amber-400/30',
        danger: 'bg-red-500/15 text-red-300 border-red-400/35',
        muted: 'bg-white/[0.04] text-slate-400 border-white/[0.06]',
      },
    },
    defaultVariants: {
      variant: 'default',
    },
  },
)

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />
}
