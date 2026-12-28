import { AlertTriangle, Bell, CheckCircle2, Copy, ExternalLink, Sparkles, X } from 'lucide-react'
import { toast } from 'sonner'
import { copyTextSafe } from '@/lib/clipboard'
import { ModalShell } from '@/components/ui/ModalShell'
import barkIcon from '@/assets/bark-icon.jpg'
import meowIcon from '@/assets/meow-icon.ico'

interface NotifyGuideModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

function copyHint(text: string, label: string) {
  void copyTextSafe(text).then((ok) => {
    if (ok) toast.success(`已复制 ${label}`)
    else toast.error('复制失败，请手动复制')
  })
}

export function NotifyGuideModal({ open, onOpenChange }: NotifyGuideModalProps) {
  return (
    <ModalShell open={open} onOpenChange={onOpenChange} maxWidthClass="md:max-w-4xl">
      {/* Header */}
      <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] bg-gradient-to-r from-sky-600/15 via-[#11182A] to-emerald-600/10 px-5 py-4">
        <div className="flex items-center gap-3 min-w-0">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-sky-500 to-blue-600 text-white shadow-lg shadow-sky-600/30">
            <Bell className="h-5 w-5" />
          </div>
          <div className="min-w-0">
            <h3 className="text-base font-bold tracking-tight text-white">
              消息通知推送配置指南（Bark · MeoW）
            </h3>
            <p className="text-[11px] text-slate-400">
              苹果设备推荐 Bark，鸿蒙 / 安卓推荐 MeoW；支持双端同时开启，杀后台也能秒收推送
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => onOpenChange(false)}
          aria-label="关闭"
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white/[0.06] text-slate-400 transition-colors hover:bg-white/[0.12] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Scrollable Body */}
      <div className="overflow-y-auto px-5 py-4 space-y-5 text-xs">
        {/* Section 1: Bark (iOS) */}
        <section className="space-y-3">
          <div className="inline-flex items-center gap-2 rounded-full border border-sky-500/35 bg-sky-500/15 px-3 py-1 text-xs font-semibold text-sky-200">
            <span className="flex h-4 w-4 items-center justify-center rounded-full bg-sky-500 text-[10px] font-bold text-white">
              1
            </span>
            一、Bark 推送配置（iOS / iPadOS / macOS 专用）
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {/* Step 1-1 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-sky-600 text-[11px] font-bold text-white">
                  1
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  在 App Store 安装 Bark 并允许通知
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2.5 text-[11px]">
                <div className="flex items-center gap-2.5">
                  <img
                    src={barkIcon}
                    alt="Bark 图标"
                    className="h-10 w-10 shrink-0 rounded-xl border border-white/15 bg-white/5 object-cover shadow-md"
                  />
                  <div className="min-w-0">
                    <div className="font-semibold text-white leading-tight">Bark</div>
                    <div className="text-[10px] text-sky-300 mt-0.5">给你的手机发推送 · 免费开源</div>
                  </div>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  请认准上方官方图标，首次打开务必点<strong className="text-slate-200">「允许通知」</strong>，走苹果系统级 APNs 通道，无需常驻后台。
                </p>
              </div>
            </div>

            {/* Step 1-2 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-sky-600 text-[11px] font-bold text-white">
                  2
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  复制首页的专属推送地址
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="text-[10px] text-slate-400">正确格式（只需保留到 Key 为止）</div>
                <div className="flex items-start justify-between gap-1.5 rounded border border-white/[0.1] bg-black/40 px-2 py-1.5 font-mono text-[10.5px] leading-relaxed text-sky-300">
                  <span className="break-all">https://api.day.app/你的Key</span>
                  <button
                    type="button"
                    onClick={() => copyHint('https://api.day.app/', 'Bark 地址前缀')}
                    className="mt-0.5 text-slate-400 hover:text-white cursor-pointer shrink-0"
                    title="复制地址前缀"
                  >
                    <Copy className="h-3 w-3" />
                  </button>
                </div>
                <div className="flex items-start gap-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-[10px] text-amber-200 leading-relaxed">
                  <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0 text-amber-400" />
                  <span>
                    若复制的地址末尾带有{' '}
                    <code className="rounded bg-black/30 px-1 font-mono text-amber-100">/这里改成你自己的推送内容</code>
                    ，请删掉后面那段
                  </span>
                </div>
              </div>
            </div>

            {/* Step 1-3 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-sky-600 text-[11px] font-bold text-white">
                  3
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  粘贴测试并保存生效
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="rounded-md bg-blue-600/90 py-1.5 text-center text-[11px] font-semibold text-white shadow">
                  点击右上角「发送测试消息」
                </div>
                <div className="flex items-start gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-1.5 text-[10px] text-emerald-200 leading-relaxed">
                  <CheckCircle2 className="mt-0.5 h-3 w-3 shrink-0 text-emerald-400" />
                  <span>iPhone 锁屏将显示 Cinema Hub 图标与测试通知，确认收到后点底部「保存并立即生效」</span>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Section 2: MeoW (HarmonyOS / Android / iOS) */}
        <section className="space-y-3">
          <div className="inline-flex items-center gap-2 rounded-full border border-emerald-500/35 bg-emerald-500/15 px-3 py-1 text-xs font-semibold text-emerald-200">
            <span className="flex h-4 w-4 items-center justify-center rounded-full bg-emerald-500 text-[10px] font-bold text-white">
              2
            </span>
            二、MeoW 推送配置（鸿蒙 Next / 安卓 / iOS 全平台）
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {/* Step 2-1 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-[11px] font-bold text-white">
                  1
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  安装 MeoW 并开启系统通知
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2.5 text-[11px]">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <img
                      src={meowIcon}
                      alt="MeoW 图标"
                      className="h-10 w-10 shrink-0 rounded-xl border border-white/15 bg-white/5 object-cover shadow-md"
                    />
                    <div className="min-w-0">
                      <div className="font-semibold text-white leading-tight">MeoW</div>
                      <div className="text-[10px] text-emerald-300 mt-0.5">华为应用市场 / 酷安</div>
                    </div>
                  </div>
                  <a
                    href="https://www.chuckfang.com/MeoW/api_doc.html"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex shrink-0 items-center gap-0.5 text-[10px] text-sky-300 hover:underline"
                  >
                    文档 <ExternalLink className="h-2.5 w-2.5" />
                  </a>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  请认准上方官方图标，原生适配<strong className="text-slate-200">鸿蒙与国产安卓厂商推送通道</strong>，省电不杀后台。
                </p>
              </div>
            </div>

            {/* Step 2-2 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-[11px] font-bold text-white">
                  2
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  设置专属昵称并拼接地址
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="text-[10px] text-slate-400">在 MeoW 中设定昵称后，推送地址格式为：</div>
                <div className="flex items-start justify-between gap-1.5 rounded border border-white/[0.1] bg-black/40 px-2 py-1.5 font-mono text-[10.5px] leading-relaxed text-emerald-300">
                  <span className="break-all">https://api.chuckfang.com/你的昵称</span>
                  <button
                    type="button"
                    onClick={() => copyHint('https://api.chuckfang.com/', 'MeoW 地址前缀')}
                    className="mt-0.5 text-slate-400 hover:text-white cursor-pointer shrink-0"
                    title="复制地址前缀"
                  >
                    <Copy className="h-3 w-3" />
                  </button>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  建议设置不易被猜到的复杂昵称（如英文+数字组合），也支持填写自建 MeoW 服务端地址。
                </p>
              </div>
            </div>

            {/* Step 2-3 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-[11px] font-bold text-white">
                  3
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  测试连通并保存生效
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="rounded-md bg-emerald-600/90 py-1.5 text-center text-[11px] font-semibold text-white shadow">
                  粘贴至「MeoW 推送地址」→ 发送测试
                </div>
                <div className="flex items-start gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-1.5 text-[10px] text-emerald-200 leading-relaxed">
                  <CheckCircle2 className="mt-0.5 h-3 w-3 shrink-0 text-emerald-400" />
                  <span>系统会自动携带 Cinema Hub 图标（imgUrl）与分类名，收到后点底部保存即可</span>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Tips Footer */}
        <div className="flex items-start gap-2.5 rounded-xl border border-white/[0.08] bg-white/[0.03] px-3.5 py-2.5 text-[11px] text-slate-300">
          <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
          <div className="space-y-1 leading-relaxed">
            <p>
              <strong className="text-white">双端同时接收：</strong>
              Bark 与 MeoW 可同时填写（例如主力机 iPhone + 备用机鸿蒙/安卓同时收到通知），留空的通道会自动跳过。
            </p>
            <p className="text-slate-400">
              下方 4 个事件开关（新片入库 / 低分享率拦截 / 馒头限流告警 / 每日上传达上限）均在后台异步发送并自带防刷屏冷却，不会影响下载与刷流速度。
            </p>
          </div>
        </div>
      </div>
    </ModalShell>
  )
}
