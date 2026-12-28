import { AlertTriangle, CheckCircle2, Copy, Lightbulb, RefreshCw, Shield, X } from 'lucide-react'
import { toast } from 'sonner'
import { copyTextSafe } from '@/lib/clipboard'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'

interface V2raySplitGuidePanelProps {
  v2rayJsonRules: string
  netChecking: boolean
  onCopyJson: () => void
  onVerifyNet: () => void
  onClose: () => void
}

function copyQuick(text: string, label: string) {
  void copyTextSafe(text).then((ok) => {
    if (ok) toast.success(`已复制 ${label}`)
    else toast.error('复制失败，请手动复制')
  })
}

export function V2raySplitGuidePanel({
  v2rayJsonRules,
  netChecking,
  onCopyJson,
  onVerifyNet,
  onClose,
}: V2raySplitGuidePanelProps) {
  void v2rayJsonRules
  return (
    <div className="rounded-2xl border border-blue-500/30 bg-gradient-to-b from-[#0E162B]/95 to-[#0A0F1D]/95 p-4 sm:p-5 text-xs space-y-4 shadow-xl shadow-black/40">
      {/* Header Banner */}
      <div className="flex items-start justify-between gap-3 border-b border-white/[0.08] pb-3.5">
        <div className="flex items-center gap-3 min-w-0">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-sky-500 to-blue-600 text-base font-black text-white shadow-lg shadow-blue-600/30">
            V
          </div>
          <div className="min-w-0">
            <h3 className="text-sm sm:text-base font-bold tracking-tight text-white">
              v2rayN 分流规则 + Docker 配置教程
            </h3>
            <p className="text-[11px] text-slate-400">
              让浏览器按系统代理访问外网，qBittorrent / Docker 按规则 100% 直连家宽、0 消耗机场流量
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭教程"
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white/[0.06] text-slate-400 transition-colors hover:bg-white/[0.12] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Tier 1: Choose Approach */}
      <section className="space-y-2.5">
        <div className="inline-flex items-center gap-2 text-xs font-semibold text-blue-200">
          <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
            1
          </span>
          先选方案
        </div>

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          {/* Option 1 */}
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/[0.06] p-3.5 flex flex-col justify-between gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex items-center gap-1.5 font-semibold text-emerald-300">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                <span>方式一｜最省心：关闭 TUN，仅开系统代理</span>
              </div>
              <Badge variant="ok">简单省心，推荐先试</Badge>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_168px] items-center">
              <p className="text-[11px] leading-relaxed text-slate-300">
                在 v2rayN 底部关闭 <strong className="text-white">「开启 TUN」</strong>，仅留{' '}
                <strong className="text-white">「自动配置系统代理」</strong>。浏览器照常科学上网，Docker 里的
                qBittorrent 完全不走系统代理，天然 100% 家宽直连、0 消耗机场流量。
              </p>
              <div className="rounded-lg border border-white/[0.09] bg-[#0B101E] p-2.5 space-y-2 text-[10.5px]">
                <div className="flex items-center justify-between text-slate-400">
                  <span>开启 TUN</span>
                  <span className="inline-flex h-4 w-7 items-center rounded-full bg-slate-700 p-0.5">
                    <span className="h-3 w-3 rounded-full bg-slate-300" />
                  </span>
                </div>
                <div className="flex items-center justify-between text-emerald-300 font-medium">
                  <span>自动配置系统代理</span>
                  <span className="inline-flex h-4 w-4 items-center justify-center rounded bg-blue-600 text-[9px] text-white">
                    ✓
                  </span>
                </div>
              </div>
            </div>
          </div>

          {/* Option 2 */}
          <div className="rounded-xl border border-blue-500/30 bg-blue-500/[0.06] p-3.5 flex flex-col justify-between gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex items-center gap-1.5 font-semibold text-blue-300">
                <Shield className="h-4 w-4 shrink-0" />
                <span>方式二｜必须开 TUN：导入 4 条直连规则并置顶</span>
              </div>
              <Badge variant="primary">开 TUN 必备</Badge>
            </div>
            <p className="text-[11px] leading-relaxed text-slate-300">
              下方 JSON 包含 4 条独立的 <code className="text-emerald-300">direct</code> 规则（每条仅一个匹配字段，避免
              AND 漏命中）：<strong className="text-white">Docker/WSL (vmmem) 与 qB 进程</strong>（加密 BT 同样 100%
              家宽直连）+ <strong className="text-white">BT 协议</strong> +{' '}
              <strong className="text-white">馒头域名</strong> + <strong className="text-white">Tracker IP</strong>。
            </p>
          </div>
        </div>
      </section>

      {/* Tier 2: 5-Step v2rayN JSON Import */}
      <section className="space-y-2.5">
        <div className="inline-flex items-center gap-2 text-xs font-semibold text-blue-200">
          <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
            2
          </span>
          v2rayN 导入 JSON 分流规则（仅方式二需要）
        </div>

        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
          {/* Step 1 */}
          <div className="rounded-xl border border-white/[0.08] bg-[#0B101E]/90 p-3 flex flex-col justify-between gap-2.5">
            <div className="flex items-center gap-1.5 font-semibold text-slate-100">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[10px] font-bold text-white">
                1
              </span>
              一键复制 JSON 规则
            </div>
            <p className="text-[10.5px] leading-relaxed text-slate-400">
              含 4 条独立 <code className="text-emerald-300">direct</code> 规则（进程 / BT / 域名 / IP）。
            </p>
            <Button size="xs" variant="default" className="w-full" onClick={onCopyJson}>
              <Copy className="h-3.5 w-3.5" />
              一键复制 JSON 规则
            </Button>
          </div>

          {/* Step 2 */}
          <div className="rounded-xl border border-white/[0.08] bg-[#0B101E]/90 p-3 flex flex-col justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-slate-100">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[10px] font-bold text-white">
                2
              </span>
              打开路由设置
            </div>
            <div className="rounded-lg border border-white/[0.08] bg-[#131B2E] p-2 space-y-1 text-[10px]">
              <div className="text-slate-400">v2rayN → 设置 → 路由设置</div>
              <div className="rounded bg-blue-500/20 border border-blue-400/35 px-2 py-1 text-blue-200 font-medium">
                双击：绕过大陆 / V4-绕过大陆
              </div>
            </div>
          </div>

          {/* Step 3 */}
          <div className="rounded-xl border border-white/[0.08] bg-[#0B101E]/90 p-3 flex flex-col justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-slate-100">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[10px] font-bold text-white">
                3
              </span>
              从剪贴板导入
            </div>
            <div className="rounded-lg border border-white/[0.08] bg-[#131B2E] p-2 space-y-1 text-[10px]">
              <div className="rounded bg-white/[0.05] px-2 py-1 text-slate-300">导入规则 ▾</div>
              <div className="rounded bg-blue-500/20 border border-blue-400/35 px-2 py-1 text-blue-200 font-medium">
                从剪贴板导入
              </div>
            </div>
          </div>

          {/* Step 4 (Highlighted critical step) */}
          <div className="rounded-xl border border-amber-400/40 bg-amber-500/[0.08] p-3 flex flex-col justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-amber-200">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-amber-500 text-[10px] font-bold text-black">
                4
              </span>
              置顶 4 条规则并保存
            </div>
            <div className="flex items-start gap-1.5 text-[10.5px] leading-relaxed text-amber-100/90">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" />
              <span>
                务必将 4 条规则<strong className="text-white">上移至最上方</strong>（排在代理规则之前），点确定并
                <strong className="text-white">重启一次 TUN / 按 Enter 重载</strong>。
              </span>
            </div>
          </div>

          {/* Step 5 */}
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/[0.06] p-3 flex flex-col justify-between gap-2.5">
            <div className="flex items-center gap-1.5 font-semibold text-emerald-200">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-emerald-500 text-[10px] font-bold text-white">
                5
              </span>
              验证配置
            </div>
            <p className="text-[10.5px] leading-relaxed text-slate-300">
              确认出口为 <code className="text-emerald-300">CN</code>，下载时 v2rayN 底部代理流量接近{' '}
              <code className="text-emerald-300">0 KB/s</code>。
            </p>
            <Button size="xs" variant="secondary" className="w-full" disabled={netChecking} onClick={onVerifyNet}>
              <RefreshCw className={cn('h-3.5 w-3.5', netChecking && 'animate-spin')} />
              配好了，立即验证
            </Button>
          </div>
        </div>
      </section>

      {/* Tier 3: Docker Desktop Companion Proxy */}
      <section className="space-y-2.5">
        <div className="inline-flex items-center gap-2 text-xs font-semibold text-blue-200">
          <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
            3
          </span>
          Docker Desktop 配套设置（避免 docker pull 拉镜像失败）
        </div>

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
          {/* Step 3-1 */}
          <div className="lg:col-span-3 rounded-xl border border-white/[0.08] bg-[#0B101E]/90 p-3 space-y-2">
            <div className="flex items-center gap-1.5 font-semibold text-slate-100">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[10px] font-bold text-white">
                1
              </span>
              打开 Docker Desktop
            </div>
            <p className="text-[11px] leading-relaxed text-slate-400">
              依次进入：<strong className="text-slate-200">Settings → Resources → Proxies</strong>
            </p>
          </div>

          {/* Step 3-2 */}
          <div className="lg:col-span-4 rounded-xl border border-white/[0.08] bg-[#0B101E]/90 p-3 space-y-2">
            <div className="flex items-center gap-1.5 font-semibold text-slate-100">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[10px] font-bold text-white">
                2
              </span>
              配置 Docker Desktop proxy（Manual）
            </div>
            <div className="space-y-1.5 text-[10.5px]">
              <div className="flex items-center justify-between gap-2 rounded-lg border border-white/[0.08] bg-black/35 px-2.5 py-1.5">
                <span className="text-slate-400 shrink-0">HTTP &amp; HTTPS 均填</span>
                <div className="flex items-center gap-1.5 min-w-0">
                  <code className="font-mono text-emerald-300 truncate">http://127.0.0.1:10808</code>
                  <button
                    type="button"
                    onClick={() => copyQuick('http://127.0.0.1:10808', '代理地址 http://127.0.0.1:10808')}
                    className="text-slate-400 hover:text-white cursor-pointer shrink-0"
                    title="复制代理地址"
                  >
                    <Copy className="h-3 w-3" />
                  </button>
                </div>
              </div>
              <div className="flex items-center justify-between gap-2 rounded-lg border border-white/[0.08] bg-black/35 px-2.5 py-1.5">
                <span className="text-slate-400 shrink-0">Bypass</span>
                <div className="flex items-center gap-1.5 min-w-0">
                  <code className="font-mono text-slate-200 truncate">localhost,127.0.0.1,.local</code>
                  <button
                    type="button"
                    onClick={() => copyQuick('localhost,127.0.0.1,.local', 'Bypass 列表')}
                    className="text-slate-400 hover:text-white cursor-pointer shrink-0"
                    title="复制 Bypass"
                  >
                    <Copy className="h-3 w-3" />
                  </button>
                </div>
              </div>
            </div>
          </div>

          {/* Step 3-3 */}
          <div className="lg:col-span-2 rounded-xl border border-white/[0.08] bg-[#0B101E]/90 p-3 flex flex-col justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-slate-100">
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[10px] font-bold text-white">
                3
              </span>
              Containers proxy
            </div>
            <div className="space-y-1.5 text-[10.5px]">
              <div className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-1 text-center font-semibold text-emerald-300">
                选择 No proxy
              </div>
              <div className="rounded bg-blue-600/85 py-1 text-center text-[10px] font-semibold text-white">
                Apply &amp; restart
              </div>
            </div>
          </div>

          {/* Important Notes */}
          <div className="lg:col-span-3 rounded-xl border border-amber-500/30 bg-amber-500/[0.06] p-3 space-y-1.5 text-[10.5px] leading-relaxed text-amber-100/90">
            <div className="inline-flex items-center gap-1.5 font-semibold text-amber-200">
              <Lightbulb className="h-3.5 w-3.5 text-amber-400" />
              重要区分
            </div>
            <p>
              • <strong className="text-white">Docker Desktop proxy</strong>：管宿主机{' '}
              <code className="text-amber-200">docker pull</code> 拉镜像（走 v2rayN 10808）。
            </p>
            <p>
              • <strong className="text-white">Containers proxy</strong>：管容器内部出站（qB 刷流），务必选{' '}
              <strong className="text-emerald-300">No proxy</strong> 确保直连家宽。
            </p>
          </div>
        </div>
      </section>
    </div>
  )
}
