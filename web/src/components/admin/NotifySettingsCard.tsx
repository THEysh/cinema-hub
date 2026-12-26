import { useState, type ReactNode } from 'react'
import { Bell, CheckCircle2, Loader2, Send, XCircle } from 'lucide-react'
import { toast } from 'sonner'
import { api, type NotifyTestResp } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'

interface NotifySettingsCardProps {
  form: Record<string, string>
  setVal: (key: string, value: string) => void
  renderSecretInput: (key: string, label: string, placeholder: string) => ReactNode
}

const EVENT_TOGGLES: Array<{ key: string; label: string; desc: string }> = [
  { key: 'notify_on_organize', label: '新片入库 / 追更完成', desc: '媒体整理入片库时推送' },
  { key: 'notify_on_ratio_block', label: '低分享率防封拦截', desc: '触发保护线拦截收费种时提醒' },
  { key: 'notify_on_throttle', label: '馒头接口限流告警', desc: '命中限流静默时提醒（30m 冷却）' },
  { key: 'notify_on_daily_ul_cap', label: '每日上传达上限', desc: '触发 24h 上传限额保护时提醒' },
]

export function NotifySettingsCard({ form, setVal, renderSecretInput }: NotifySettingsCardProps) {
  const [testing, setTesting] = useState(false)
  const [testRes, setTestRes] = useState<NotifyTestResp | null>(null)

  const runTest = async () => {
    setTesting(true)
    setTestRes(null)
    try {
      const ov: Record<string, string> = {}
      if (form.notify_bark_url) ov.NOTIFY_BARK_URL = form.notify_bark_url
      if (form.notify_webhook_url) ov.NOTIFY_WEBHOOK_URL = form.notify_webhook_url
      if (form.notify_sckey) ov.NOTIFY_SCKEY = form.notify_sckey
      const res = await api.notifyTest(ov)
      setTestRes(res)
      if (res.ok) {
        toast.success('测试通知发送成功')
      } else {
        toast.error(res.error || '发送失败，请检查配置')
      }
    } catch (e) {
      const msg = (e as Error)?.message || '发送失败'
      setTestRes({ ok: false, error: msg })
      toast.error(msg)
    } finally {
      setTesting(false)
    }
  }

  return (
    <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Bell className="h-4 w-4 text-sky-400" />
          <h3 className="text-sm font-semibold text-white">消息通知推送</h3>
          <Badge variant="muted">PushPlus · Server酱 · 企微/钉钉/飞书 · Bark</Badge>
        </div>
        <Button size="xs" variant="secondary" disabled={testing} onClick={() => void runTest()}>
          {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
          发送测试消息
        </Button>
      </div>

      <p className="text-xs text-slate-400">
        支持同时启用多个通道，异步后台发送不阻塞下载与刷流；留空的通道自动跳过。
      </p>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
        <div className="rounded-xl border border-white/[0.06] bg-[#0B0E16]/60 p-3.5 space-y-1.5">
          {renderSecretInput(
            'notify_sckey',
            '微信推送（PushPlus Token / Server酱 SendKey）',
            '直接填 32 位 PushPlus Token 或 SCT... SendKey',
          )}
          <p className="text-[10px] text-slate-500">自动识别 32 位 PushPlus Token 与 SCT 开头 Server酱，无需写前缀。</p>
        </div>

        <div className="rounded-xl border border-white/[0.06] bg-[#0B0E16]/60 p-3.5 space-y-1.5">
          {renderSecretInput(
            'notify_webhook_url',
            '群机器人 Webhook（企微 / 钉钉 / 飞书 / 通用）',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...',
          )}
          <p className="text-[10px] text-slate-500">按域名自动适配企业微信 / 钉钉 / 飞书 Markdown 报文。</p>
        </div>

        <div className="rounded-xl border border-white/[0.06] bg-[#0B0E16]/60 p-3.5 space-y-1.5">
          {renderSecretInput('notify_bark_url', 'Bark 推送地址 (iOS)', 'https://api.day.app/你的Key')}
          <p className="text-[10px] text-slate-500">iOS 原生弹窗推送，支持官方或自建 Bark 服务端。</p>
        </div>
      </div>

      {/* Event Switches */}
      <div className="space-y-2 border-t border-white/[0.06] pt-3.5">
        <div className="text-xs font-medium text-slate-300">推送触发事件</div>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
          {EVENT_TOGGLES.map((ev) => {
            const on = (form[ev.key] || '1') !== '0'
            return (
              <button
                key={ev.key}
                type="button"
                onClick={() => setVal(ev.key, on ? '0' : '1')}
                className={cn(
                  'rounded-xl border px-3 py-2 text-left transition-colors cursor-pointer',
                  on
                    ? 'border-emerald-500/35 bg-emerald-500/[0.08]'
                    : 'border-white/[0.07] bg-white/[0.02] opacity-70',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-slate-100">{ev.label}</span>
                  <span className={cn('text-[10px] font-semibold', on ? 'text-emerald-300' : 'text-slate-500')}>
                    {on ? '已开启' : '已关闭'}
                  </span>
                </div>
                <p className="mt-0.5 text-[10px] text-slate-400">{ev.desc}</p>
              </button>
            )
          })}
        </div>
      </div>

      {/* Test Result Banner */}
      {testRes && (
        <div
          className={cn(
            'flex flex-wrap items-center gap-2 rounded-xl border px-3 py-2 text-xs',
            testRes.ok
              ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'
              : 'border-red-500/35 bg-red-500/10 text-red-200',
          )}
        >
          {testRes.ok ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          ) : (
            <XCircle className="h-4 w-4 shrink-0 text-red-400" />
          )}
          <div className="flex flex-wrap items-center gap-2">
            {testRes.results && testRes.results.length > 0 ? (
              testRes.results.map((r) => (
                <span key={r.channel} className="font-mono text-[11px]">
                  {r.channel}: {r.ok ? `成功 (${r.latency_ms ?? 0}ms)` : `失败 (${r.error})`}
                </span>
              ))
            ) : (
              <span>{testRes.error || (testRes.ok ? '发送成功' : '发送失败')}</span>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
