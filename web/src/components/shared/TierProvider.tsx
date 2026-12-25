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
import { Loader2, Lock, ShieldCheck, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, ApiError } from '@/lib/api'
import { cn } from '@/lib/utils'

interface TierContextValue {
  tier: 'L1' | 'L2'
  pinEnabled: boolean
  adultAllowed: boolean
  unlockLeft: number
  unlockMinutes: number
  openUnlockModal: () => void
  lockNow: () => Promise<void>
}

const TierContext = createContext<TierContextValue>({
  tier: 'L2',
  pinEnabled: false,
  adultAllowed: true,
  unlockLeft: 0,
  unlockMinutes: 30,
  openUnlockModal: () => {},
  lockNow: async () => {},
})

export function useTier() {
  return useContext(TierContext)
}

export function TierProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const [modalOpen, setModalOpen] = useState(false)
  const [digits, setDigits] = useState<string[]>(['', '', '', '', '', ''])
  const [submitting, setSubmitting] = useState(false)
  const [errMsg, setErrMsg] = useState('')
  const inputRefs = useRef<Array<HTMLInputElement | null>>([])

  const tierQ = useQuery({
    queryKey: ['tier-status'],
    queryFn: api.tierStatus,
    staleTime: 30_000,
    refetchInterval: (q) => (q.state.data?.pin_enabled && q.state.data?.adult_allowed ? 60_000 : false),
    retry: 1,
  })

  const pinEnabled = Boolean(tierQ.data?.pin_enabled)
  // Default true while loading if PIN is not configured; once data arrives, strictly obey backend
  const adultAllowed = tierQ.data ? Boolean(tierQ.data.adult_allowed) : true
  const tier: 'L1' | 'L2' = adultAllowed ? 'L2' : 'L1'
  const unlockLeft = Number(tierQ.data?.unlock_left || 0)
  const unlockMinutes = Number(tierQ.data?.unlock_minutes || 30)

  const openUnlockModal = useCallback(() => {
    if (!pinEnabled) {
      toast.info('尚未开启分级 PIN 码（可在「管理 → 系统设置 → 访问安全」中设置 6 位 PIN）')
      return
    }
    if (adultAllowed) {
      toast.info('当前已处于 L2 完整模式，点击顶栏锁头图标可一键落锁')
      return
    }
    setDigits(['', '', '', '', '', ''])
    setErrMsg('')
    setModalOpen(true)
    setTimeout(() => inputRefs.current[0]?.focus(), 50)
  }, [pinEnabled, adultAllowed])

  const lockNow = useCallback(async () => {
    try {
      await api.tierLock()
      await qc.invalidateQueries()
      toast.success('已落锁至 L1 纯净模式')
    } catch (e) {
      toast.error((e as Error)?.message || '落锁失败')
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
          toast.success(`已解锁 L2 完整模式（无操作 ${res.unlock_minutes || 30} 分钟或关闭浏览器自动落锁）`)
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
    <TierContext.Provider
      value={{ tier, pinEnabled, adultAllowed, unlockLeft, unlockMinutes, openUnlockModal, lockNow }}
    >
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
                  <Lock className="h-4 w-4" />
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-white">输入 6 位安全 PIN 码</h3>
                  <p className="text-[11px] text-slate-400">解锁完整模式 · 关闭浏览器或无操作自动落锁</p>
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
              <span>连续输错 5 次锁定 5 分钟</span>
            </div>
          </div>
        </div>
      )}
    </TierContext.Provider>
  )
}
