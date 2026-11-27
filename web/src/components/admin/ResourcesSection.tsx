import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Anchor,
  ArchiveRestore,
  ChevronDown,
  ChevronUp,
  EyeOff,
  FileWarning,
  Ghost,
  Link2,
  Loader2,
  RefreshCw,
  RotateCcw,
  Search,
  Shield,
  ShieldCheck,
  Sparkles,
  Wrench,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  jobIdOf,
  waitAsyncJob,
  type AsyncJobRef,
  type ResourceFileTrack,
  type ResourceRow,
} from '@/lib/api'
import { cn, fmtBytes, qbStateLabel } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'

const STATUS_TABS = [
  ['issues', '需处理'],
  ['partial_deleted', '片库删减'],
  ['all', '全部'],
  ['complete', '正常'],
  ['downloading', '下载中'],
  ['checking', '校验中'],
  ['seeding_error', '做种异常'],
  ['missing_files', '缺文件'],
  ['copies', '库内副本'],
  ['ignored', '已忽略'],
] as const

const STATUS_META: Record<string, { label: string; variant: 'ok' | 'warn' | 'danger' | 'primary' | 'muted' }> = {
  complete: { label: '正常', variant: 'ok' },
  downloading: { label: '下载中', variant: 'primary' },
  checking: { label: '校验中', variant: 'muted' },
  partial_deleted: { label: '片库删减', variant: 'warn' },
  seeding_error: { label: '做种异常', variant: 'danger' },
  missing_files: { label: '缺文件', variant: 'danger' },
  no_torrent_usable: { label: '脱种可重加', variant: 'warn' },
  no_torrent_broken: { label: '脱种损坏', variant: 'danger' },
  record_only: { label: '仅剩记录', variant: 'muted' },
}

const FILE_STATE_META: Record<string, { label: string; variant: 'ok' | 'warn' | 'danger' | 'primary' | 'muted' }> = {
  ok: { label: '已对齐', variant: 'ok' },
  moved: { label: '已追踪移动', variant: 'primary' },
  deleted_media: { label: '片库已删', variant: 'warn' },
  missing: { label: '文件缺失', variant: 'danger' },
  ignored: { label: '已忽略', variant: 'muted' },
  cross_disk: { label: '跨盘移动', variant: 'primary' },
  restoring: { label: '补齐中', variant: 'primary' },
}

function ResourceFilesDrawer({
  resourceId,
  onMutated,
}: {
  resourceId: string
  onMutated: () => void
}) {
  const qc = useQueryClient()
  const filesQ = useQuery({
    queryKey: ['resource-files', resourceId],
    queryFn: () => api.resourceFiles(resourceId),
    staleTime: 10_000,
  })

  const fileActMut = useMutation({
    mutationFn: (p: { op: 'restore_files' | 'ignore_files'; files: string[]; ignored?: boolean }) =>
      api.resourceAct({ resource_id: resourceId, ...p }),
    onSuccess: (r) => {
      if (r.ok === false) return toast.error(r.error || '操作失败')
      toast.success(r.msg || '操作成功')
      qc.invalidateQueries({ queryKey: ['resource-files', resourceId] })
      onMutated()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  if (filesQ.isLoading) {
    return (
      <div className="mt-3 rounded-xl border border-white/[0.06] bg-[#0B0E17] p-3 text-xs text-slate-400 flex items-center gap-2">
        <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-400" />
        正在加载文件级追踪明细…
      </div>
    )
  }

  const files: ResourceFileTrack[] = filesQ.data?.files || []
  if (files.length === 0) {
    return (
      <div className="mt-3 rounded-xl border border-dashed border-white/[0.08] bg-[#0B0E17]/70 p-3 text-xs text-slate-500">
        暂无文件级身份记录，请先点上方「核对磁盘」建立 NTFS 文件指纹索引。
      </div>
    )
  }

  // 把异常/删减/移动文件排在最前，方便大合集一眼找到需要处理的那几条
  const priorityRank = (s: string) => {
    if (s === 'deleted_media' || s === 'missing') return 0
    if (s === 'restoring') return 1
    if (s === 'moved' || s === 'cross_disk') return 2
    if (s === 'ignored') return 3
    return 4
  }
  const sorted = [...files].sort((a, b) => priorityRank(a.state) - priorityRank(b.state))

  return (
    <div className="mt-3 rounded-xl border border-white/[0.07] bg-[#0B0E17]/90 p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
        <span className="tnum">共追踪 {files.length} 个文件（同盘移动/改名自动对齐，删除自动跳过保其余做种）</span>
      </div>
      <div className="max-h-72 overflow-y-auto divide-y divide-white/[0.05] pr-1">
        {sorted.map((f) => {
          const meta = FILE_STATE_META[f.state] || { label: f.state, variant: 'muted' as const }
          const canRestore = f.state === 'deleted_media' || f.state === 'missing' || Boolean(f.ignored)
          const isDeleted = f.state === 'deleted_media' || f.state === 'missing'
          const isIgnored = Boolean(f.ignored) || f.state === 'ignored'
          return (
            <div
              key={f.orig_rel}
              className="flex flex-col gap-2 py-2 sm:flex-row sm:items-center sm:justify-between text-xs"
            >
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant={meta.variant} className="text-[10px]">
                    {meta.label}
                  </Badge>
                  <span className="truncate font-medium text-slate-200" title={f.orig_rel}>
                    {f.orig_rel}
                  </span>
                  <span className="tnum text-[11px] text-slate-500">{fmtBytes(f.size)}</span>
                </div>
                {f.media_path && (
                  <p className="truncate font-mono text-[10px] text-slate-500" title={f.media_path}>
                    片库位置：{f.media_path}
                  </p>
                )}
                {f.note && <p className="text-[11px] text-amber-200/80">{f.note}</p>}
              </div>

              <div className="flex shrink-0 items-center gap-1.5">
                {canRestore && (
                  <Button
                    size="xs"
                    variant="default"
                    disabled={fileActMut.isPending}
                    onClick={() => fileActMut.mutate({ op: 'restore_files', files: [f.orig_rel] })}
                    title={f.trash_path ? '回收站仍有副本，0 空间秒级恢复' : '通知 qB 仅重新下载这 1 个文件'}
                  >
                    <RotateCcw className="h-3 w-3" />
                    {f.trash_path ? '秒补' : '重下补齐'}
                  </Button>
                )}
                {isDeleted && !isIgnored && (
                  <Button
                    size="xs"
                    variant="secondary"
                    disabled={fileActMut.isPending}
                    onClick={() =>
                      fileActMut.mutate({ op: 'ignore_files', files: [f.orig_rel], ignored: true })
                    }
                  >
                    <EyeOff className="h-3 w-3" />
                    忽略
                  </Button>
                )}
                {isIgnored && (
                  <Button
                    size="xs"
                    variant="ghost"
                    disabled={fileActMut.isPending}
                    onClick={() =>
                      fileActMut.mutate({ op: 'ignore_files', files: [f.orig_rel], ignored: false })
                    }
                  >
                    取消忽略
                  </Button>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function ResourcesSection() {
  const qc = useQueryClient()
  const [status, setStatus] = useState('issues')
  const [site, setSite] = useState('all')
  const [q, setQ] = useState('')
  const [bgProgress, setBgProgress] = useState<string>('')
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({})

  const resQ = useQuery({
    queryKey: ['resources', status, site, q],
    queryFn: () => api.resources({ status, site, q }),
    staleTime: 15_000,
  })
  const trashQ = useQuery({ queryKey: ['trash'], queryFn: api.trash, staleTime: 30_000 })
  const ghostQ = useQuery({ queryKey: ['jf-purge'], queryFn: api.jfPurgePreview, staleTime: 60_000 })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['resources'] })
    qc.invalidateQueries({ queryKey: ['resource-files'] })
    qc.invalidateQueries({ queryKey: ['trash'] })
  }

  const runAsync = async (
    label: string,
    fn: () => Promise<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>,
  ) => {
    setBgProgress(`${label}…`)
    try {
      const r = await fn()
      if (!r.ok) {
        toast.error(r.error || `${label}失败`)
        return
      }
      const jid = jobIdOf(r.job)
      if (r.async && jid) {
        const done = await waitAsyncJob(jid, (p) => setBgProgress(`${label}：${p}`))
        if (done.ok) toast.success(done.msg || `${label}完成`)
        else toast.error(done.error || `${label}失败`)
      } else {
        toast.success(r.msg || `${label}完成`)
      }
      invalidate()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : `${label}失败`)
    } finally {
      setBgProgress('')
    }
  }

  const busy = !!bgProgress

  const actMut = useMutation({
    mutationFn: async (p: {
      resource_id: string
      op: string
      days?: number
      files?: string[]
      ignored?: boolean
    }) => {
      const isHeavy = p.op === 'relink' || p.op === 'fill' || p.op === 'migrate_vault'
      const r = await api.resourceAct({ ...p, async: isHeavy })
      const jid = jobIdOf(r.job)
      if (r.ok && r.async && jid) {
        setBgProgress('正在后台处理资源操作…')
        try {
          return await waitAsyncJob(jid, (msg) => setBgProgress(msg))
        } finally {
          setBgProgress('')
        }
      }
      return r
    },
    onSuccess: (r) => {
      if (r.ok === false) return toast.error(r.error || '操作失败')
      toast.success(r.msg || '操作成功')
      invalidate()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const bankMut = useMutation({
    mutationFn: api.seedBankSync,
    onSuccess: (r) => toast.success(r.msg || '种子仓库已同步'),
    onError: (e: Error) => toast.error(e.message),
  })

  const ghostMut = useMutation({
    mutationFn: api.jfPurgeRun,
    onSuccess: (r) => {
      toast.success(r.msg || `已清理 ${r.deleted || 0} 个幽灵条目`)
      qc.invalidateQueries({ queryKey: ['jf-purge'] })
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const restoreMut = useMutation({
    mutationFn: (dir: string) => api.trashRestore(dir),
    onSuccess: (r) => {
      toast.success(r.msg || '已还原回收站批次')
      invalidate()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const toggleExpand = (rid: string) =>
    setExpandedIds((prev) => ({ ...prev, [rid]: !prev[rid] }))

  const counts = resQ.data?.counts || {}
  const items: ResourceRow[] = resQ.data?.items || []
  const copiesCnt = counts.copies || 0
  const ghostTotal = ghostQ.data?.total || 0
  const batches = trashQ.data?.batches || []

  return (
    <div className="space-y-5">
      {/* Live Background Progress Strip */}
      {bgProgress && (
        <div className="flex items-center gap-2.5 rounded-xl border border-blue-500/35 bg-blue-500/10 px-4 py-2.5 text-xs text-blue-100">
          <Loader2 className="h-4 w-4 animate-spin text-blue-400 shrink-0" />
          <span>{bgProgress}</span>
        </div>
      )}

      {/* Action Bar */}
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={busy} onClick={() => runAsync('一键全量巡检', api.resourceSyncAll)}>
          <Sparkles className={cn('h-3.5 w-3.5', busy && 'animate-spin')} />
          一键巡检
        </Button>
        <Button
          size="sm"
          variant="secondary"
          className="text-emerald-200 border-emerald-500/30"
          disabled={busy}
          onClick={() => {
            if (
              confirm(
                '将所有尚未入锚点的做种资源通过「0 空间硬链接」迁入隐藏做种锚点（.seed_vault），迁入后你在媒体库里任意移动、改名、打散合集均不会断种。确认执行？',
              )
            ) {
              runAsync('一键迁入做种锚点', api.resourceVaultMigrateAll)
            }
          }}
        >
          <Anchor className="h-3.5 w-3.5" />
          一键迁入做种锚点
        </Button>
        {copiesCnt > 0 && (
          <Button
            size="sm"
            variant="secondary"
            className="text-amber-200 border-amber-500/35"
            disabled={busy}
            onClick={() => {
              if (confirm(`确认批量对 ${copiesCnt} 条含独立副本的资源执行换链去重？`)) {
                runAsync('批量换链去重', api.resourceRelinkAll)
              }
            }}
          >
            <Link2 className="h-3.5 w-3.5" />
            一键换链去重 ({copiesCnt})
          </Button>
        )}
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => runAsync('同步 qB 种子', () => api.resourceSync('qb', true))}>
          同步 qB
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => runAsync('核对磁盘与文件身份', () => api.resourceSync('disk', true))}>
          核对磁盘
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => runAsync('检查 PT 做种', () => api.resourceSync('pt', true))}>
          检查 PT
        </Button>
        <Button size="sm" variant="ghost" disabled={bankMut.isPending} onClick={() => bankMut.mutate()}>
          同步种子仓库
        </Button>
        {ghostTotal > 0 && (
          <Button
            size="sm"
            variant="danger"
            disabled={ghostMut.isPending}
            onClick={() => {
              if (confirm(`确认清理 Jellyfin 中的 ${ghostTotal} 个幽灵条目？`)) ghostMut.mutate()
            }}
          >
            <Ghost className="h-3.5 w-3.5" />
            清理幽灵 ({ghostTotal})
          </Button>
        )}
      </div>

      {/* Status Pills */}
      <div className="flex flex-wrap items-center gap-1.5">
        {STATUS_TABS.map(([k, lbl]) => {
          const n = counts[k] || 0
          return (
            <button
              key={k}
              type="button"
              onClick={() => setStatus(k)}
              className={cn(
                'tnum rounded-xl px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                status === k ? 'bg-blue-600 text-white' : 'bg-white/[0.05] text-slate-300 hover:bg-white/[0.1]',
              )}
            >
              {lbl} <span className="opacity-75">{n}</span>
            </button>
          )
        })}

        <div className="ml-auto flex items-center gap-2 w-full sm:w-auto mt-2 sm:mt-0">
          <select
            value={site}
            onChange={(e) => setSite(e.target.value)}
            className="h-9 rounded-xl border border-white/[0.1] bg-[#111520] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
          >
            <option value="all">全部站点</option>
            <option value="mteam">馒头 (M-Team)</option>
            <option value="public">公开站</option>
          </select>
          <div className="relative flex-1 sm:w-52">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <Input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜名称 / 路径 / hash…"
              className="h-9 pl-8 text-xs"
            />
          </div>
        </div>
      </div>

      {/* Resource Rows */}
      {resQ.isLoading ? (
        <div className="space-y-2.5">
          <Skeleton className="h-20" />
          <Skeleton className="h-20" />
          <Skeleton className="h-20" />
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-white/[0.09] py-14 text-center">
          <ShieldCheck className="mx-auto h-8 w-8 text-emerald-400/80" />
          <p className="mt-2.5 text-sm font-medium text-slate-200">
            {status === 'issues' ? '太棒了！当前全库零异常' : '当前筛选条件下没有记录'}
          </p>
        </div>
      ) : (
        <div className="space-y-2.5">
          {items.map((r) => {
            const st = STATUS_META[r.status] || { label: r.status, variant: 'muted' as const }
            const isIgnored = (r.ignored_until || 0) > Date.now() / 1000
            const hasCopies = (r.copy_files || 0) > 0
            const deletedCnt = r.deleted_count || 0
            const movedCnt = r.moved_count || 0
            const ignoredFileCnt = r.ignored_file_count || 0
            const inVault = Boolean(r.vault_path)
            const isExpanded = Boolean(expandedIds[r.resource_id])
            const canShowFiles =
              r.qb_exists === 1 || deletedCnt > 0 || movedCnt > 0 || ignoredFileCnt > 0

            return (
              <div
                key={r.resource_id}
                className="rounded-2xl border border-white/[0.07] bg-[#111520]/85 p-4"
              >
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={st.variant}>{st.label}</Badge>
                      {r.site && <Badge variant="muted">{r.site === 'mteam' ? '馒头' : r.site}</Badge>}
                      {r.qb_state && <Badge variant="default">{qbStateLabel(r.qb_state)}</Badge>}
                      {r.is_local_only === 1 && <Badge variant="muted">纯本地</Badge>}
                      {inVault && (
                        <Badge variant="ok" className="gap-1">
                          <Shield className="h-2.5 w-2.5" />
                          锚点护航
                        </Badge>
                      )}
                      {deletedCnt > 0 && (
                        <Badge variant="warn" className="tnum gap-1">
                          <FileWarning className="h-2.5 w-2.5" />
                          片库删减 {deletedCnt}
                        </Badge>
                      )}
                      {movedCnt > 0 && (
                        <Badge variant="primary" className="tnum">
                          已追踪移动 {movedCnt}
                        </Badge>
                      )}
                      {ignoredFileCnt > 0 && (
                        <Badge variant="muted" className="tnum">
                          已忽略文件 {ignoredFileCnt}
                        </Badge>
                      )}
                      {hasCopies && (
                        <Badge variant="warn" className="tnum">
                          库内副本 {r.copy_files} ({fmtBytes(r.copy_bytes)})
                        </Badge>
                      )}
                      {isIgnored && <Badge variant="muted">已忽略</Badge>}
                    </div>
                    <p className="text-sm font-medium text-slate-100 break-all">
                      {r.display_name || r.name}
                    </p>
                    {r.display_name && r.display_name !== r.name && (
                      <p className="text-[11px] text-slate-400 break-all">
                        原种名：{r.name}
                      </p>
                    )}
                    {r.status_reason && r.status !== 'complete' && (
                      <p className="text-xs text-amber-200/90">{r.status_reason}</p>
                    )}
                    {r.pt_check_msg && r.status === 'seeding_error' && (
                      <p className="text-xs text-amber-200/85">{r.pt_check_msg}</p>
                    )}
                    {r.save_path && <p className="font-mono text-[11px] text-slate-500 truncate">{r.save_path}</p>}
                  </div>

                  <div className="flex flex-wrap shrink-0 items-center gap-1.5">
                    {deletedCnt > 0 && (
                      <>
                        <Button
                          size="xs"
                          disabled={actMut.isPending}
                          onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'restore_files' })}
                        >
                          <RotateCcw className="h-3 w-3" />
                          补齐 ({deletedCnt})
                        </Button>
                        <Button
                          size="xs"
                          variant="secondary"
                          disabled={actMut.isPending}
                          onClick={() =>
                            actMut.mutate({ resource_id: r.resource_id, op: 'ignore_files', ignored: true })
                          }
                        >
                          <EyeOff className="h-3 w-3" />
                          忽略删减
                        </Button>
                      </>
                    )}
                    {r.qb_exists === 1 && !inVault && (
                      <Button
                        size="xs"
                        variant="secondary"
                        disabled={actMut.isPending}
                        onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'migrate_vault' })}
                        title="0 空间硬链接迁入 .seed_vault，防止日后移动/改名/打散断种"
                      >
                        <Anchor className="h-3 w-3" />
                        迁入锚点
                      </Button>
                    )}
                    {r.status === 'seeding_error' && r.qb_exists === 1 && (
                      <Button
                        size="xs"
                        disabled={actMut.isPending}
                        onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'fix_seeding' })}
                      >
                        <Wrench className="h-3 w-3" />
                        重建会话
                      </Button>
                    )}
                    {r.status === 'no_torrent_usable' && (
                      <Button
                        size="xs"
                        variant="secondary"
                        disabled={actMut.isPending}
                        onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'mark_local' })}
                        title="确认这是手动上传的纯本地资源，不再提示脱种"
                      >
                        标为纯本地
                      </Button>
                    )}
                    {(r.status === 'no_torrent_usable' || r.qb_exists === 0) && r.in_seedbank === 1 && (
                      <Button
                        size="xs"
                        disabled={actMut.isPending}
                        onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'readd' })}
                      >
                        <RefreshCw className="h-3 w-3" />
                        重加种子
                      </Button>
                    )}
                    {hasCopies && (
                      <Button
                        size="xs"
                        variant="secondary"
                        disabled={actMut.isPending}
                        onClick={() => {
                          if (confirm(`确认把「${r.name}」的 ${r.copy_files} 个独立副本换成硬链接？`)) {
                            actMut.mutate({ resource_id: r.resource_id, op: 'relink' })
                          }
                        }}
                      >
                        <Link2 className="h-3 w-3" />
                        换链去重 ({r.copy_files})
                      </Button>
                    )}
                    {canShowFiles && (
                      <Button size="xs" variant="ghost" onClick={() => toggleExpand(r.resource_id)}>
                        {isExpanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                        明细
                      </Button>
                    )}
                    {isIgnored ? (
                      <Button
                        size="xs"
                        variant="ghost"
                        onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'unignore' })}
                      >
                        取消忽略
                      </Button>
                    ) : (
                      r.status !== 'complete' && deletedCnt === 0 && (
                        <Button
                          size="xs"
                          variant="ghost"
                          onClick={() => actMut.mutate({ resource_id: r.resource_id, op: 'ignore', days: 30 })}
                        >
                          忽略30天
                        </Button>
                      )
                    )}
                    <Button
                      size="xs"
                      variant="danger"
                      onClick={() => {
                        if (confirm(`确认移除账本记录「${r.name}」？（不删除媒体文件）`)) {
                          actMut.mutate({ resource_id: r.resource_id, op: 'delete' })
                        }
                      }}
                    >
                      移除
                    </Button>
                  </div>
                </div>

                {isExpanded && (
                  <ResourceFilesDrawer resourceId={r.resource_id} onMutated={invalidate} />
                )}
              </div>
            )
          })}
        </div>
      )}

      {/* Trash Batches Strip */}
      {batches.length > 0 && (
        <section className="rounded-2xl border border-white/[0.07] bg-[#111520]/70 p-4 space-y-2.5">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-slate-200">
              回收站（{trashQ.data?.files || 0} 个文件 · {fmtBytes(trashQ.data?.bytes)} · 保留 {trashQ.data?.keep_days || 7} 天）
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {batches.slice(0, 8).map((b) => (
              <div
                key={b.dir}
                className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-white/[0.03] px-3 py-1.5 text-xs"
              >
                <span className="tnum text-slate-300">
                  {b.batch} · {b.files} 文件 ({fmtBytes(b.bytes)})
                </span>
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={restoreMut.isPending}
                  onClick={() => {
                    if (confirm(`确认还原回收站批次 ${b.batch}？`)) restoreMut.mutate(b.dir)
                  }}
                >
                  <ArchiveRestore className="h-3 w-3" />
                  还原
                </Button>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
