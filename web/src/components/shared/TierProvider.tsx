import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Copy, KeyRound, Loader2, Lock, ShieldCheck, Terminal, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, ApiError } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

interface TierContextValue {
  tier: 'L1' | 'L2'
  pinEnabled: boolean
  adultAllowed: boolean
  openUnlockModal: () => void
  lockNow: () => Promise<void>
}

const TierContext = createContext<TierContextValue>({
  tier: 'L2',
  pinEnabled: false,
  adultAllowed: true,
  openUnlockModal: () => {},
  lockNow: async () => {},
})

export function useTier() {
  return useContext(TierContext)
}

const CLI_RESET_CMD = 'docker exec finder python tier_guard.py --reset && docker restart finder'

export function TierProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const [modalOpen, setModalOpen] = useState(false)
  const [forgotMode, setForgotMode] = useState(false)
  const [digits, setDigits] = useState<string[]>(['', '', '', '', '', ''])
  const [adminPass, setAdminPass] = useState('')
  const [newPin, setNewPin] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [errMsg, setErrMsg] = useState('')
  const inputRefs = useRef<Array<HTMLInputElement | null>>([])

  const tierQ = useQuery({
    queryKey: ['tier-status'],
    queryFn: api.tierStatus,
    staleTime: 30_000,
    retry: 1,
  })

  const pinEnabled = Boolean(tierQ.data?.pin_enabled)
  const adultAllowed = tierQ.data ? Boolean(tierQ.data.adult_allowed) : true
  const canResetByAdminPass = Boolean(tierQ.data?.can_reset_by_admin_pass)
  const tier: 'L1' | 'L2' = adultAllowed ? 'L2' : 'L1'

  const openUnlockModal = useCallback(() => {
    if (!pinEnabled) {
      toast.info('尚未开启分级 PIN 码（可在「管理 → 系统设置 → 访问安全」中设置 6 位 PIN）')
      return
    }
    if (adultAllowed) {
      toast.info('当前已处于 L2 完整模式，点击顶栏「落锁」或系统设置中按钮可切回 L1')
      return
    }
    setDigits(['', '', '', '', '', ''])
    setAdminPass('')
    setNewPin('')
    setForgotMode(false)
    setErrMsg('')
    setModalOpen(true)
    setTimeout(() => inputRefs.current[0]?.focus(), 50)
  }, [pinEnabled, adultAllowed])

  const lockNow = useCallback(async () => {
    try {
      await api.tierLock()
      await qc.invalidateQueries()
      toast.success('已切换至 L1 纯净模式')
    } catch (e) {
      toast.error((e as Error)?.message || '切换失败')
    }
  }, [qc])

  // Global keyboard shortcut: Alt + Shift + L
  useEffect(() => {
    const onKeyDown = (e: globalThis.KeyboardEvent) => {
      if (e.altKey && e.shiftKey && (e.key === 'L' || e.key === 'l' || e.code === 'KeyL')) {
        e.preventDefault()
        if (pinEnabled && adultAllowed) {
          void lockNow()
        } else {
          openUnlockModal()
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [pinEnabled, adultAllowed, openUnlockModal, lockNow])

  const submitPin = useCallback(
    async (pin: string) => {
      if (pin.length !== 6 || submitting) return
      setSubmitting(true)
      setErrMsg('')
      try {
        const res = await api.tierUnlock(pin)
        if (res.ok && res.adult_allowed) {
          setModalOpen(false)
          setDigits(['', '', '', '', '', ''])
          await qc.invalidateQueries()
          toast.success('已切换至 L2 完整模式（可随时手动切回 L1，关闭浏览器自动落锁）')
        } else {
          setErrMsg(res.error || 'PIN 码错误')
          setDigits(['', '', '', '', '', ''])
          setTimeout(() => inputRefs.current[0]?.focus(), 50)
        }
      } catch (e) {
        const msg = e instanceof ApiError ? e.message : (e as Error)?.message || '验证失败'
        setErrMsg(msg)
        setDigits(['', '', '', '', '', ''])
        setTimeout(() => inputRefs.current[0]?.focus(), 50)
      } finally {
        setSubmitting(false)
      }
    },
    [submitting, qc],
  )

  const submitAdminReset = async () => {
    if (!adminPass.trim() || submitting) return
    const cleanNew = newPin.trim()
    if (cleanNew && !/^\d{6}$/.test(cleanNew)) {
      setErrMsg('新 PIN 码必须是 6 位纯数字（留空表示关闭分级锁）')
      return
    }
    setSubmitting(true)
    setErrMsg('')
    try {
      const res = await api.tierReset(adminPass.trim(), cleanNew)
      if (res.ok) {
        setModalOpen(false)
        setAdminPass('')
        setNewPin('')
        setForgotMode(false)
        await qc.invalidateQueries()
        toast.success(res.msg || 'PIN 码已重置')
      } else {
        setErrMsg(res.error || '重置失败')
      }
    } catch (e) {
      setErrMsg(e instanceof ApiError ? e.message : (e as Error)?.message || '重置失败')
    } finally {
      setSubmitting(false)
    }
  }

  const handleDigitChange = (idx: number, raw: string) => {
    const clean = raw.replace(/\D/g, '')
    if (!clean) {
      const next = [...digits]
      next[idx] = ''
      setDigits(next)
      return
    }
    const next = [...digits]
    if (clean.length === 1) {
      next[idx] = clean
      setDigits(next)
      if (idx < 5) {
        inputRefs.current[idx + 1]?.focus()
      }
    } else {
      for (let i = 0; i < clean.length && idx + i < 6; i++) {
        next[idx + i] = clean[i]
      }
      setDigits(next)
      const focusIdx = Math.min(5, idx + clean.length)
      inputRefs.current[focusIdx]?.focus()
    }
    const joined = next.join('')
    if (joined.length === 6) {
      void submitPin(joined)
    }
  }

  const handleKeyDown = (idx: number, e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Backspace' && !digits[idx] && idx > 0) {
      const next = [...digits]
      next[idx - 1] = ''
      setDigits(next)
      inputRefs.current[idx - 1]?.focus()
    } else if (e.key === 'Escape') {
      setModalOpen(false)
    }
  }

  const handlePaste = (e: ClipboardEvent<HTMLInputElement>) => {
    const pasted = (e.clipboardData.getData('text') || '').replace(/\D/g, '').slice(0, 6)
    if (!pasted) return
    e.preventDefault()
    const next = ['', '', '', '', '', '']
    for (let i = 0; i < pasted.length; i++) next[i] = pasted[i]
    setDigits(next)
    if (pasted.length === 6) {
      void submitPin(pasted)
    } else {
      inputRefs.current[Math.min(5, pasted.length)]?.focus()
    }
  }

  return (
    <TierContext.Provider value={{ tier, pinEnabled, adultAllowed, openUnlockModal, lockNow }}>
      {children}

      {modalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={() => !submitting && setModalOpen(false)}
        >
          <div
            className="w-full max-w-sm rounded-2xl border border-white/[0.12] bg-[#111520] p-6 shadow-2xl space-y-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-blue-500/30 bg-blue-500/15 text-blue-300">
                  {forgotMode ? <KeyRound className="h-4 w-4" /> : <Lock className="h-4 w-4" />}
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-white">
                    {forgotMode ? '找回 / 重置 6 位 PIN 码' : '输入 6 位安全 PIN 码'}
                  </h3>
                  <p className="text-[11px] text-slate-400">
                    {forgotMode
                      ? '验证管理员权限后可重设或关闭分级锁'
                      : '解锁 L2 完整模式 · 可随时手动切回或关浏览器落锁'}
                  </p>
                </div>
              </div>
              <button
                type="button"
                disabled={submitting}
                onClick={() => setModalOpen(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.06] hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {!forgotMode ? (
              <>
                <div className="flex items-center justify-center gap-2.5">
                  {digits.map((d, idx) => (
                    <input
                      key={idx}
                      ref={(el) => {
                        inputRefs.current[idx] = el
                      }}
                      type="password"
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      maxLength={6}
                      disabled={submitting}
                      value={d}
                      onChange={(e) => handleDigitChange(idx, e.target.value)}
                      onKeyDown={(e) => handleKeyDown(idx, e)}
                      onPaste={handlePaste}
                      className={cn(
                        'h-12 w-11 rounded-xl border bg-[#0B0E16] text-center font-mono text-lg font-bold text-white outline-none transition-all',
                        errMsg
                          ? 'border-red-500/60 focus:border-red-400'
                          : 'border-white/[0.12] focus:border-blue-500 focus:ring-2 focus:ring-blue-500/25',
                      )}
                    />
                  ))}
                </div>

                {submitting && (
                  <div className="flex items-center justify-center gap-2 text-xs text-blue-300">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    正在校验…
                  </div>
                )}

                {errMsg && (
                  <p className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-center text-xs text-red-200">
                    {errMsg}
                  </p>
                )}

                <div className="flex items-center justify-between text-[11px] text-slate-500 pt-1">
                  <span className="inline-flex items-center gap-1">
                    <ShieldCheck className="h-3.5 w-3.5 text-slate-400" />
                    快捷键 Alt + Shift + L
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setForgotMode(true)
                      setErrMsg('')
                    }}
                    className="text-slate-400 hover:text-blue-300 underline decoration-dotted cursor-pointer"
                  >
                    忘记 PIN 码？
                  </button>
                </div>
              </>
            ) : (
              <div className="space-y-3.5 text-xs">
                {canResetByAdminPass ? (
                  <>
                    <div className="space-y-1.5">
                      <label className="block text-[11px] text-slate-400">管理员登录密码（FINDER_PASS）</label>
                      <Input
                        type="password"
                        autoComplete="new-password"
                        value={adminPass}
                        onChange={(e) => setAdminPass(e.target.value)}
                        placeholder="输入你的管理员登录密码"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="block text-[11px] text-slate-400">新 6 位 PIN 码（留空 = 直接关闭分级锁）</label>
                      <Input
                        type="password"
                        inputMode="numeric"
                        autoComplete="new-password"
                        maxLength={6}
                        value={newPin}
                        onChange={(e) => setNewPin(e.target.value.replace(/\D/g, '').slice(0, 6))}
                        placeholder="留空清空，或填新 6 位数字"
                        className="font-mono"
                      />
                    </div>
                    {errMsg && (
                      <p className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-200">
                        {errMsg}
                      </p>
                    )}
                    <div className="flex items-center justify-between gap-2 pt-1">
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={submitting}
                        onClick={() => {
                          setForgotMode(false)
                          setErrMsg('')
                        }}
                      >
                        返回输入 PIN
                      </Button>
                      <Button size="sm" disabled={submitting || !adminPass.trim()} onClick={() => void submitAdminReset()}>
                        {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                        验证并重置
                      </Button>
                    </div>
                  </>
                ) : (
                  <div className="space-y-3">
                    <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16] p-3 space-y-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-200">
                        <Terminal className="h-3.5 w-3.5 text-sky-400" />
                        在宿主机终端执行以下命令即可清空 PIN 码：
                      </div>
                      <div className="flex items-start justify-between gap-2 rounded-lg border border-white/[0.1] bg-black/50 p-2 font-mono text-[10.5px] leading-relaxed text-sky-300">
                        <span className="break-all">{CLI_RESET_CMD}</span>
                        <button
                          type="button"
                          onClick={() => {
                            navigator.clipboard
                              ?.writeText(CLI_RESET_CMD)
                              .then(() => toast.success('已复制重置命令'))
                              .catch(() => toast.error('复制失败'))
                          }}
                          className="mt-0.5 shrink-0 text-slate-400 hover:text-white cursor-pointer"
                          title="复制命令"
                        >
                          <Copy className="h-3.5 w-3.5" />
                        </button>
                      </div>
                      <p className="text-[10px] text-slate-500">
                        提示：若在「系统设置」开启了管理员登录认证，后续忘记 PIN 码也可直接在网页验证管理员密码重置。
                      </p>
                    </div>
                    <div className="flex justify-end">
                      <Button size="sm" variant="ghost" onClick={() => setForgotMode(false)}>
                        返回输入 PIN
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </TierContext.Provider>
  )
}
