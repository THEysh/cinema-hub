import { useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { Check, CheckCircle2, Globe, Play, RotateCcw, Smartphone, X } from 'lucide-react'
import { toast } from 'sonner'
import { getApiBase, setApiBase } from '@/lib/api'
import {
  EXTERNAL_PLAYERS,
  isIosDevice,
  isStandalonePwa,
  useExternalPlayer,
} from '@/lib/player'
import { cn } from '@/lib/utils'
import { ModalShell } from '@/components/ui/ModalShell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'

interface ClientSettingsModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function ClientSettingsModal({ open, onOpenChange }: ClientSettingsModalProps) {
  const [player, setPlayer] = useExternalPlayer()
  const [serverInput, setServerInput] = useState(() => getApiBase())
  const [testing, setTesting] = useState(false)

  const showIosInstallTip = isIosDevice() && !isStandalonePwa()

  const saveServer = async () => {
    const clean = serverInput.trim().replace(/\/+$/, '')
    if (!clean) {
      setApiBase('')
      toast.success('已恢复同源默认服务器地址')
      return
    }
    if (!/^https?:\/\/.+/i.test(clean)) {
      toast.error('地址必须以 http:// 或 https:// 开头')
      return
    }
    setTesting(true)
    try {
      const r = await fetch(`${clean}/api/ping`, { credentials: 'include' })
      if (!r.ok && r.status !== 401) {
        throw new Error(`HTTP ${r.status}`)
      }
      setApiBase(clean)
      toast.success('连接成功，已保存服务器地址（刷新生效）')
    } catch (e) {
      toast.error(`连接失败：${(e as Error).message || '无法访问该地址'}`)
    } finally {
      setTesting(false)
    }
  }

  return (
    <ModalShell open={open} onOpenChange={onOpenChange} maxWidthClass="md:max-w-xl">
      <DialogPrimitive.Title className="sr-only">客户端与手机播放设置</DialogPrimitive.Title>
      <DialogPrimitive.Description className="sr-only">
        配置 iOS 外部播放器偏好、桌面安装提示与服务端连接地址
      </DialogPrimitive.Description>

      <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
        <div>
          <h2 className="text-base font-semibold text-white">客户端与播放设置</h2>
          <p className="mt-0.5 text-xs text-slate-400">偏好保存在当前设备，Web 与手机端同步生效</p>
        </div>
        <button
          type="button"
          onClick={() => onOpenChange(false)}
          aria-label="关闭"
          className="flex h-8 w-8 items-center justify-center rounded-full bg-white/[0.06] text-slate-300 hover:bg-white/[0.12] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-6">
        {/* iOS Add to Home Screen Tip */}
        {showIosInstallTip && (
          <div className="flex items-start gap-3 rounded-2xl border border-blue-400/25 bg-blue-500/10 p-3.5 text-xs text-blue-100">
            <Smartphone className="mt-0.5 h-4 w-4 shrink-0 text-blue-400" />
            <div className="space-y-1">
              <p className="font-semibold text-white">将「找片助手」安装到 iPhone 主屏幕</p>
              <p className="leading-relaxed text-blue-200/85">
                点 Safari 底部「分享」图标 → 选择「添加到主屏幕」，即可全屏无地址栏运行，后续更新与 Web 端实时同步。
              </p>
            </div>
          </div>
        )}

        {/* Default External Player */}
        <section className="space-y-2.5">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
            <Play className="h-3.5 w-3.5 text-blue-400" />
            默认播放器（iPhone / Mac / 原画直放）
          </div>
          <div className="grid grid-cols-1 gap-2">
            {EXTERNAL_PLAYERS.map((opt) => {
              const active = player === opt.id
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => {
                    setPlayer(opt.id)
                    toast.success(`默认播放器已切换为「${opt.name}」`)
                  }}
                  className={cn(
                    'flex items-start gap-3 rounded-xl border p-3 text-left transition-all cursor-pointer',
                    active
                      ? 'border-blue-400/50 bg-blue-500/12 text-white'
                      : 'border-white/[0.08] bg-white/[0.025] text-slate-300 hover:border-white/[0.16] hover:bg-white/[0.05]',
                  )}
                >
                  <div
                    className={cn(
                      'mt-0.5 flex h-4.5 w-4.5 shrink-0 items-center justify-center rounded-full border',
                      active
                        ? 'border-blue-400 bg-blue-500 text-white'
                        : 'border-white/25 bg-transparent',
                    )}
                  >
                    {active && <Check className="h-3 w-3" />}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold text-white">{opt.name}</span>
                      <Badge variant={active ? 'primary' : 'muted'} className="text-[10px]">
                        {opt.badge}
                      </Badge>
                    </div>
                    <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">{opt.desc}</p>
                  </div>
                </button>
              )
            })}
          </div>
        </section>

        {/* Server Endpoint (Reserved for multi-server / standalone app shell) */}
        <section className="space-y-2.5 border-t border-white/[0.08] pt-5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
              <Globe className="h-3.5 w-3.5 text-emerald-400" />
              服务端连接地址
            </div>
            <span className="font-mono text-[11px] text-slate-500 truncate max-w-[200px]">
              当前：{getApiBase() || window.location.origin}
            </span>
          </div>
          <p className="text-[11px] leading-relaxed text-slate-400">
            浏览器与桌面 PWA 留空即可自动使用当前域名；独立打包客户端可在此指定局域网或公网服务端地址。
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={serverInput}
              onChange={(e) => setServerInput(e.target.value)}
              placeholder="留空默认同源，例如 https://finder.example.com"
              className="flex-1 min-w-[200px] text-xs font-mono"
            />
            <Button size="sm" onClick={saveServer} disabled={testing}>
              <CheckCircle2 className="h-3.5 w-3.5" />
              {testing ? '测试中…' : '测试并保存'}
            </Button>
            {getApiBase() && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setApiBase('')
                  setServerInput('')
                  toast.success('已恢复同源默认')
                }}
              >
                <RotateCcw className="h-3.5 w-3.5" />
                重置
              </Button>
            )}
          </div>
        </section>
      </div>
    </ModalShell>
  )
}
