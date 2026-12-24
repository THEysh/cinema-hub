import { useNavigate } from 'react-router-dom'
import { Flame, ShieldAlert, SlidersHorizontal, X } from 'lucide-react'
import { useAppStore } from '@/store/app'
import { Button } from '@/components/ui/button'

export function RatioGuardModal() {
  const navigate = useNavigate()
  const block = useAppStore((s) => s.ratioGuardBlock)
  const setBlock = useAppStore((s) => s.setRatioGuardBlock)

  if (!block) return null

  const close = () => setBlock(null)

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/75 p-4 backdrop-blur-md"
      onClick={(e) => {
        if (e.target === e.currentTarget) close()
      }}
    >
      <div className="w-full max-w-md overflow-hidden rounded-2xl border border-red-500/30 bg-[#0F1422] shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.08] bg-red-500/[0.08] px-5 py-4">
          <div className="flex items-start gap-3 min-w-0">
            <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-red-400/35 bg-red-500/15 text-red-400">
              <ShieldAlert className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h3 className="text-sm font-semibold text-white">已拦截收费资源下载 · 防封号保护</h3>
              <p className="mt-0.5 text-xs text-red-200/80">
                当前馒头分享率低于安全线，继续下载计费种可能触发封号
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={close}
            className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="space-y-3.5 px-5 py-4 text-xs">
          {block.title && (
            <div className="truncate rounded-lg border border-white/[0.06] bg-white/[0.03] px-3 py-2 text-slate-300" title={block.title}>
              拦截资源：<span className="text-slate-100">{block.title}</span>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2.5">
            <div className="rounded-xl border border-red-500/25 bg-red-500/[0.07] px-3.5 py-2.5">
              <div className="text-[11px] text-red-300/85">当前站内分享率</div>
              <div className="mt-1 tnum text-2xl font-bold text-red-400">
                {Number(block.ratio || 0).toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl border border-amber-400/25 bg-amber-500/[0.07] px-3.5 py-2.5">
              <div className="text-[11px] text-amber-300/85">防封号保护线</div>
              <div className="mt-1 tnum text-2xl font-bold text-amber-300">
                {Number(block.minRatio || 0.3).toFixed(2)}
              </div>
            </div>
          </div>

          <p className="leading-relaxed text-[11px] text-slate-400">
            免费种（<span className="text-emerald-300">FREE / 2XFree</span>）与刷流中心不受此限制，可继续免费下载涨上传与时魔；待分享率回升至安全线以上后自动恢复收费下载。
          </p>
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-white/[0.08] bg-[#0B0E17]/80 px-5 py-3.5">
          <Button size="sm" variant="ghost" onClick={close}>
            我知道了
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              close()
              navigate('/admin?tab=brush&openCfg=1')
            }}
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            调整保护线
          </Button>
          <Button
            size="sm"
            onClick={() => {
              close()
              navigate('/admin?tab=brush')
            }}
          >
            <Flame className="h-3.5 w-3.5" />
            去刷流救分享率 →
          </Button>
        </div>
      </div>
    </div>
  )
}
