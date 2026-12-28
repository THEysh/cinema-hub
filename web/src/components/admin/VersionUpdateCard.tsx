import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowUpCircle,
  CheckCircle2,
  Copy,
  ExternalLink,
  Loader2,
  RefreshCw,
  Star,
  Terminal,
  XCircle,
} from 'lucide-react'
import { toast } from 'sonner'
import { copyTextSafe } from '@/lib/clipboard'
import { api, type SystemUpdateJob } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

export function VersionUpdateCard() {
  const qc = useQueryClient()
  const verQ = useQuery({
    queryKey: ['system-version'],
    queryFn: () => api.systemVersion(true),
    staleTime: 10 * 60_000,
  })

  const [checking, setChecking] = useState(false)
  const [updating, setUpdating] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [liveJob, setLiveJob] = useState<Partial<SystemUpdateJob> | null>(null)
  const [showNotes, setShowNotes] = useState(false)
  const [manualCmd, setManualCmd] = useState('')
  const sawDisconnectRef = useRef(false)
  const prevVerRef = useRef('')

  const data = verQ.data
  const jobState = data?.job?.state || 'idle'

  useEffect(() => {
    if (!updating && jobState !== 'pulling' && jobState !== 'recreating') return
    if (data?.current_version && !prevVerRef.current) {
      prevVerRef.current = data.current_version
    }
    let stopped = false
    const poll = async () => {
      try {
        const st = await api.systemUpdateStatus()
        if (stopped) return
        const job = st.job
        const prev = prevVerRef.current || data?.current_version || ''

        // 检测到版本号已变化，或者重启断连后新容器已恢复到 idle 状态 -> 升级完成！
        if ((prev && st.current_version && st.current_version !== prev) || (sawDisconnectRef.current && job?.state === 'idle')) {
          setLiveJob({
            state: 'done',
            stage: '更新完成',
            progress: 100,
            message: `已成功升级到 v${st.current_version}，正在刷新页面...`,
          })
          toast.success(`已成功升级到 v${st.current_version}，即将刷新页面`)
          stopped = true
          window.setTimeout(() => window.location.reload(), 900)
          return
        }

        if (job?.state === 'error') {
          setUpdating(false)
          setLiveJob(job)
          toast.error(job.error || '更新失败')
          return
        }

        if (job?.state === 'cancelled') {
          setUpdating(false)
          setLiveJob(job)
          void qc.invalidateQueries({ queryKey: ['system-version'] })
          return
        }

        if (job && job.state !== 'idle') {
          setLiveJob(job)
        }
      } catch {
        // 容器重启期间连接短暂断开属于正常现象
        sawDisconnectRef.current = true
        if (!stopped) {
          setLiveJob((prev) => ({
            ...prev,
            state: 'recreating',
            stage: '等待重启',
            progress: Math.max(95, prev?.progress || 95),
            message: 'finder 容器正在重启，等待新版本上线...',
          }))
        }
      }
    }
    let inFlight = false
    const runPoll = () => {
      if (inFlight || stopped) return
      inFlight = true
      void poll().finally(() => {
        inFlight = false
      })
    }
    runPoll()
    const iv = window.setInterval(runPoll, 1000)
    return () => {
      stopped = true
      window.clearInterval(iv)
    }
  }, [updating, jobState, data?.current_version])

  const onCheck = async () => {
    setChecking(true)
    try {
      const r = await api.checkSystemUpdate()
      qc.setQueryData(['system-version'], r)
      if (!r.ok) {
        toast.error(r.error || '检查更新失败')
      } else if (r.has_update) {
        toast.success(`发现新版本 v${r.latest_version}`)
        setShowNotes(true)
      } else {
        toast.success(`当前 v${r.current_version} 已是最新版本`)
      }
    } catch (e) {
      toast.error((e as Error).message || '检查更新失败')
    } finally {
      setChecking(false)
    }
  }

  const onUpdate = async () => {
    const target = data?.latest_version || 'latest'
    sawDisconnectRef.current = false
    prevVerRef.current = data?.current_version || ''
    setUpdating(true)
    setLiveJob({
      state: 'pulling',
      stage: '准备中',
      progress: 3,
      message: `正在连接镜像源准备拉取 v${target}...`,
    })
    try {
      const r = await api.triggerSystemUpdate(target)
      if (r.ok) {
        if (r.already_running) {
          const runVer = r.job?.target_version || target
          toast.info(`当前正在更新 v${runVer}，如需切换版本请先点「取消更新」`)
        } else {
          toast.success(`已开始拉取并更新 finder 至 v${target}`)
        }
        if (r.job) setLiveJob(r.job)
      } else {
        setUpdating(false)
        setLiveJob(null)
        if (r.update_cmd) setManualCmd(r.update_cmd)
        toast.info(r.error || '请使用宿主机命令手动更新')
      }
    } catch (e) {
      setUpdating(false)
      setLiveJob(null)
      toast.error((e as Error).message || '触发更新失败')
    }
  }

  const onCancelUpdate = async () => {
    setCancelling(true)
    try {
      const r = await api.cancelSystemUpdate()
      if (r.ok) {
        setUpdating(false)
        setLiveJob(r.job || { state: 'cancelled', stage: '已取消', message: r.message || '已取消更新', progress: 0 })
        void qc.invalidateQueries({ queryKey: ['system-version'] })
        toast.info(r.message || '已取消更新，可重新选择最新版本')
      } else {
        toast.warning(r.error || '当前阶段无法取消更新')
      }
    } catch (e) {
      toast.error((e as Error).message || '取消更新失败')
    } finally {
      setCancelling(false)
    }
  }

  const copyCmd = async (cmd: string) => {
    const ok = await copyTextSafe(cmd)
    if (ok) toast.success('更新命令已复制到剪贴板')
    else toast.error('复制失败，请手动选中复制')
  }

  const curVer = data?.current_version || '2.6.3'
  const latestVer = data?.latest_version || ''
  const hasUpdate = Boolean(data?.has_update)
  const displayCmd = manualCmd || data?.update_cmd || ''
  const activeState = liveJob?.state || jobState
  const isRunning = updating || activeState === 'pulling' || activeState === 'recreating'
  const canCancel = activeState === 'pulling'
  const pct = Math.max(0, Math.min(100, Number(liveJob?.progress ?? 0)))
  const showProgress = Boolean(liveJob && (updating || liveJob.state === 'pulling' || liveJob.state === 'recreating' || liveJob.state === 'done'))

  return (
    <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-white">Cinema Hub 版本与更新</h2>
            <Badge variant="primary">当前 v{curVer}</Badge>
            {hasUpdate ? (
              <Badge variant="warn">发现新版本 v{latestVer}</Badge>
            ) : latestVer ? (
              <Badge variant="ok">
                <CheckCircle2 className="mr-1 h-3 w-3" />
                已是最新
              </Badge>
            ) : null}
            {data?.can_self_update ? (
              <Badge variant="ok">支持 Web 一键更新</Badge>
            ) : (
              <Badge variant="muted">手动命令模式</Badge>
            )}
          </div>
          <p className="text-xs text-slate-400">
            镜像源：<code className="text-slate-200">{data?.image_repo || 'ghcr.io/theysh/cinema-hub'}</code>
            {data?.release_url && (
              <>
                {' · '}
                <a
                  href={data.release_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-sky-400 hover:underline"
                >
                  GitHub Releases
                  <ExternalLink className="h-3 w-3" />
                </a>
              </>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <a
            href="https://github.com/THEysh/cinema-hub"
            target="_blank"
            rel="noopener noreferrer"
            title="喜欢 Cinema Hub？前往 GitHub 点一颗 Star 支持项目持续迭代"
            className="group inline-flex h-8 items-center gap-1.5 rounded-lg border border-amber-400/35 bg-amber-500/10 px-2.5 text-xs font-medium text-amber-200 transition-colors hover:border-amber-400/60 hover:bg-amber-500/20 hover:text-amber-100"
          >
            <Star className="h-3.5 w-3.5 text-amber-400 transition-transform group-hover:scale-110 group-hover:fill-amber-400" />
            <span>GitHub Star</span>
            <ExternalLink className="h-3 w-3 opacity-65" />
          </a>
          <Button
            size="sm"
            variant="secondary"
            disabled={checking || isRunning}
            onClick={() => void onCheck()}
          >
            {checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            检查更新
          </Button>
          {hasUpdate && (
            <Button size="sm" disabled={isRunning} onClick={() => void onUpdate()}>
              {isRunning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ArrowUpCircle className="h-3.5 w-3.5" />}
              {data?.can_self_update ? `立即更新到 v${latestVer}` : `获取 v${latestVer} 更新命令`}
            </Button>
          )}
        </div>
      </div>

      {showProgress && (
        <div className="rounded-xl border border-sky-500/30 bg-sky-500/10 p-3 space-y-2 text-xs text-sky-100">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {pct >= 100 ? (
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
              ) : (
                <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-sky-400" />
              )}
              <span className="font-medium text-white">
                {liveJob?.stage || '正在更新'}
              </span>
              <span className="text-sky-200/90">{liveJob?.message || '处理中...'}</span>
            </div>
            <div className="tnum flex items-center gap-2 text-[11px] text-sky-200/80">
              {Boolean(liveJob?.elapsed_sec && liveJob.elapsed_sec > 0) && (
                <span>已用 {liveJob?.elapsed_sec}s</span>
              )}
              <span className="font-semibold text-white">{pct}%</span>
              {canCancel && (
                <Button
                  size="xs"
                  variant="danger"
                  disabled={cancelling}
                  onClick={() => void onCancelUpdate()}
                >
                  {cancelling ? <Loader2 className="h-3 w-3 animate-spin" /> : <XCircle className="h-3 w-3" />}
                  取消更新
                </Button>
              )}
            </div>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-black/40">
            <div
              className="h-full rounded-full bg-gradient-to-r from-blue-500 to-sky-400 transition-all duration-300"
              style={{ width: `${Math.max(3, pct)}%` }}
            />
          </div>
        </div>
      )}

      {liveJob?.state === 'error' && liveJob.error && (
        <div className="rounded-xl border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-200">
          更新失败：{liveJob.error}
        </div>
      )}

      {data?.release_notes && (
        <div className="space-y-1.5">
          <button
            type="button"
            onClick={() => setShowNotes((v) => !v)}
            className="text-xs text-sky-400 hover:underline cursor-pointer"
          >
            {showNotes ? '收起更新日志' : `查看 v${latestVer || curVer} 更新日志`}
          </button>
          {showNotes && (
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded-xl border border-white/[0.06] bg-black/30 p-3 text-xs leading-relaxed text-slate-300">
              {data.release_notes}
            </pre>
          )}
        </div>
      )}

      {(!data?.can_self_update && (hasUpdate || manualCmd)) && displayCmd && (
        <div className="rounded-xl border border-white/[0.08] bg-black/30 p-3 space-y-2">
          <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <span className="inline-flex items-center gap-1.5">
              <Terminal className="h-3.5 w-3.5 text-slate-300" />
              宿主机手动更新命令（也可叠加 <code className="text-slate-200">compose/docker-compose.updater.yml</code> 开启网页一键更新）
            </span>
            <Button size="xs" variant="ghost" onClick={() => void copyCmd(displayCmd)}>
              <Copy className="h-3 w-3" />
              复制
            </Button>
          </div>
          <code className="block overflow-x-auto text-xs text-emerald-300">{displayCmd}</code>
        </div>
      )}
    </section>
  )
}
