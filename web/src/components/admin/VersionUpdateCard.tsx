import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowUpCircle,
  CheckCircle2,
  Copy,
  ExternalLink,
  Loader2,
  RefreshCw,
  Terminal,
} from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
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
  const [jobMsg, setJobMsg] = useState('')
  const [showNotes, setShowNotes] = useState(false)
  const [manualCmd, setManualCmd] = useState('')

  const data = verQ.data
  const jobState = data?.job?.state || 'idle'

  useEffect(() => {
    if (!updating && jobState !== 'pulling' && jobState !== 'recreating') return
    let stopped = false
    const poll = async () => {
      try {
        const st = await api.systemUpdateStatus()
        if (stopped) return
        setJobMsg(st.job?.message || '正在更新容器...')
        if (st.job?.state === 'error') {
          setUpdating(false)
          toast.error(st.job.error || '更新失败')
          return
        }
        if (st.job?.state === 'done' || st.job?.state === 'recreating') {
          setJobMsg('新容器正在启动，等待服务恢复后将自动刷新...')
        }
        if (data?.current_version && st.current_version && st.current_version !== data.current_version) {
          toast.success(`已成功升级到 v${st.current_version}，即将刷新页面`)
          window.setTimeout(() => window.location.reload(), 1000)
          return
        }
      } catch {
        // 容器重启期间连接短暂断开属于正常现象
        if (!stopped) {
          setJobMsg('finder 容器正在重启，等待重新上线...')
        }
      }
    }
    const iv = window.setInterval(() => {
      void poll()
    }, 2500)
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
    setUpdating(true)
    setJobMsg(`正在触发更新至 v${target}...`)
    try {
      const r = await api.triggerSystemUpdate(target)
      if (r.ok) {
        toast.success(`已开始拉取并更新 finder 至 v${target}`)
        setJobMsg(r.job?.message || '正在拉取新镜像...')
      } else {
        setUpdating(false)
        setJobMsg('')
        if (r.update_cmd) setManualCmd(r.update_cmd)
        toast.info(r.error || '请使用宿主机命令手动更新')
      }
    } catch (e) {
      setUpdating(false)
      setJobMsg('')
      toast.error((e as Error).message || '触发更新失败')
    }
  }

  const copyCmd = async (cmd: string) => {
    try {
      await navigator.clipboard.writeText(cmd)
      toast.success('更新命令已复制到剪贴板')
    } catch {
      toast.error('复制失败，请手动选中复制')
    }
  }

  const curVer = data?.current_version || '2.2.2'
  const latestVer = data?.latest_version || ''
  const hasUpdate = Boolean(data?.has_update)
  const displayCmd = manualCmd || data?.update_cmd || ''

  return (
    <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-white">Finder 版本与更新</h2>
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
          <Button
            size="sm"
            variant="secondary"
            disabled={checking || updating}
            onClick={() => void onCheck()}
          >
            {checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            检查更新
          </Button>
          {hasUpdate && (
            <Button size="sm" disabled={updating} onClick={() => void onUpdate()}>
              {updating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ArrowUpCircle className="h-3.5 w-3.5" />}
              {data?.can_self_update ? `立即更新到 v${latestVer}` : `获取 v${latestVer} 更新命令`}
            </Button>
          )}
        </div>
      </div>

      {jobMsg && (
        <div className="flex items-center gap-2 rounded-xl border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-200">
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-sky-400" />
          <span>{jobMsg}</span>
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
