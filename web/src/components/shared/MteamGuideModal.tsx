import { AlertTriangle, CheckCircle2, Copy, KeyRound, ShieldCheck, Smartphone, X } from 'lucide-react'
import { toast } from 'sonner'
import { copyTextSafe } from '@/lib/clipboard'
import { ModalShell } from '@/components/ui/ModalShell'

interface MteamGuideModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

function copyHint(text: string, label: string) {
  void copyTextSafe(text).then((ok) => {
    if (ok) toast.success(`已复制 ${label}`)
    else toast.error('复制失败，请手动复制')
  })
}

export function MteamGuideModal({ open, onOpenChange }: MteamGuideModalProps) {
  return (
    <ModalShell open={open} onOpenChange={onOpenChange} maxWidthClass="md:max-w-3xl">
      {/* Header */}
      <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] bg-gradient-to-r from-blue-600/15 via-[#11182A] to-indigo-600/10 px-5 py-4">
        <div className="flex items-center gap-3 min-w-0">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 text-base font-black text-white shadow-lg shadow-blue-600/30">
            M
          </div>
          <div className="min-w-0">
            <h3 className="text-base font-bold tracking-tight text-white">
              M-Team API Key 与 2FA 保活配置指南
            </h3>
            <p className="text-[11px] text-slate-400">
              先配置 API 接口（搜片/刷流/卡市），再完成两步验证与自动保活密钥绑定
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
        {/* Section 1: API Key */}
        <section className="space-y-3">
          <div className="inline-flex items-center gap-2 rounded-full border border-blue-500/35 bg-blue-500/15 px-3 py-1 text-xs font-semibold text-blue-200">
            <span className="flex h-4 w-4 items-center justify-center rounded-full bg-blue-500 text-[10px] font-bold text-white">
              1
            </span>
            一、M-Team API Key 配置
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {/* Step 1-1 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
                  1
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  登录 M-Team 网页，进入控制面板
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-1.5 text-[11px]">
                <div className="flex items-center justify-between border-b border-white/[0.06] pb-1.5 text-[10px] text-slate-400">
                  <span className="font-semibold text-blue-300">M-Team ▾</span>
                  <span>右上角头像</span>
                </div>
                <div className="rounded-md bg-blue-500/20 border border-blue-400/35 px-2.5 py-1 text-blue-200 font-medium">
                  控制台 → 實驗室（实验室）
                </div>
                <div className="px-2.5 py-0.5 text-slate-400">安全設定（账号安全）</div>
                <div className="px-2.5 py-0.5 text-slate-500">通用设置</div>
              </div>
            </div>

            {/* Step 1-2 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
                  2
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  实验室 → 存取令牌 → 生成新令牌
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="flex items-center justify-between text-[10px] text-slate-400">
                  <span>实验室 / 存取令牌</span>
                  <span className="text-sky-300">x-api-key</span>
                </div>
                <div className="rounded-md bg-blue-600 py-1.5 text-center text-[11px] font-semibold text-white shadow">
                  + 生成新令牌
                </div>
                <div className="flex items-start gap-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-[10px] text-amber-200">
                  <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0 text-amber-400" />
                  <span>令牌仅生成时显示一次，请立即复制并妥善保存</span>
                </div>
              </div>
            </div>

            {/* Step 1-3 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
                  3
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  填写 API 域名与 Key 并测试
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div>
                  <div className="text-[10px] text-slate-400 mb-0.5">API 域名</div>
                  <div className="flex items-center justify-between gap-1 rounded border border-white/[0.1] bg-black/40 px-2 py-1 font-mono text-[10.5px] text-sky-300">
                    <span className="truncate">api2.m-team.cc</span>
                    <button
                      type="button"
                      onClick={() => copyHint('api2.m-team.cc', 'API 域名')}
                      className="text-slate-400 hover:text-white cursor-pointer shrink-0"
                      title="复制 API 域名"
                    >
                      <Copy className="h-3 w-3" />
                    </button>
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-slate-400 mb-0.5">M-Team API Key</div>
                  <div className="rounded border border-white/[0.1] bg-black/40 px-2 py-1 font-mono text-[10px] text-slate-400">
                    a1b2c3d4-••••-••••-••••
                  </div>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  API Key 是长字符串（非 6 位码），填入后点「测试 API」确认连通。
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* Section 2: 2FA & Auto Keepalive */}
        <section className="space-y-3">
          <div className="inline-flex items-center gap-2 rounded-full border border-emerald-500/35 bg-emerald-500/15 px-3 py-1 text-xs font-semibold text-emerald-200">
            <span className="flex h-4 w-4 items-center justify-center rounded-full bg-emerald-500 text-[10px] font-bold text-white">
              2
            </span>
            二、2FA 两步验证与每日自动保活配置（防 40 天删号）
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {/* Step 2-1 */}
            <div className="rounded-xl border border-white/[0.08] bg-[#0B0F1A] p-3.5 flex flex-col justify-between gap-3">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-[11px] font-bold text-white">
                  1
                </span>
                <div className="font-semibold text-slate-100 leading-snug">
                  在 M-Team 开启两步验证
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="text-[10px] text-slate-400">控制台 → 安全設定（安全设置）</div>
                <div className="flex items-center justify-between rounded-md border border-white/[0.08] bg-black/30 px-2.5 py-2">
                  <span className="text-slate-200 font-medium">密碼 + 動態驗證碼二級驗證</span>
                  <span className="inline-flex h-4 w-7 items-center justify-end rounded-full bg-blue-500 p-0.5">
                    <span className="h-3 w-3 rounded-full bg-white" />
                  </span>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  开启后页面会同时给出二维码和一串 <strong className="text-slate-200">Base32 原始密钥</strong>。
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
                  手机扫码绑定 2FAS，同时记下 Base32 密钥
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="flex items-center gap-1.5 text-slate-200 font-medium">
                  <Smartphone className="h-3.5 w-3.5 text-emerald-400" />
                  <span>2FAS / Google Authenticator</span>
                </div>
                <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-1.5 space-y-0.5">
                  <div className="text-[10px] text-emerald-300 font-semibold">★ 务必复制这串 Base32 密钥：</div>
                  <div className="font-mono text-[10.5px] text-white">JBSWY3DPEHPK3PXP</div>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  手机验证器扫码备用，这串 Base32 密钥用于填进 Cinema Hub 自动算码。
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
                  6 位码完成站方绑定，密钥填入本系统
                </div>
              </div>
              <div className="rounded-lg border border-white/[0.08] bg-[#131929] p-2.5 space-y-2 text-[11px]">
                <div className="flex items-center justify-between rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-1.5">
                  <span className="inline-flex items-center gap-1 text-emerald-300 font-medium">
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    站方绑定成功
                  </span>
                  <span className="font-mono text-xs font-bold tracking-widest text-white">123 456</span>
                </div>
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  把第 ② 步的 <strong className="text-amber-300">Base32 密钥</strong>（不是 6 位临时数字）连同用户名、密码填入本系统并点「测试登录」即可。
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* Quick Comparison Strip */}
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <div className="flex items-start gap-2.5 rounded-xl border border-blue-500/25 bg-blue-500/[0.08] px-3.5 py-2.5">
            <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-blue-400" />
            <div>
              <div className="font-semibold text-blue-200">API Key（长字符串）</div>
              <p className="mt-0.5 text-[11px] text-slate-300/90">
                填入「M-Team API Key」，用于搜片、自动刷流、站内账号统计与馒头卡市。
              </p>
            </div>
          </div>
          <div className="flex items-start gap-2.5 rounded-xl border border-emerald-500/25 bg-emerald-500/[0.08] px-3.5 py-2.5">
            <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
            <div>
              <div className="font-semibold text-emerald-200">2FA Base32 密钥（非 6 位码）</div>
              <p className="mt-0.5 text-[11px] text-slate-300/90">
                填入「二级验证密钥」，系统每天凌晨 03:00 自动算码网页登录，防止 40 天不活跃删号。
              </p>
            </div>
          </div>
        </div>

        {/* Security Notice */}
        <div className="flex items-center gap-2 rounded-xl border border-amber-500/25 bg-amber-500/[0.07] px-3.5 py-2 text-[11px] text-amber-200/90">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
          <span>请勿向他人泄露 API Key、登录密码或 2FA 密钥；所有凭据仅保存在本机状态目录中。</span>
        </div>
      </div>
    </ModalShell>
  )
}
