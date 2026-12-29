import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Anchor,
  ArchiveRestore,
  CheckSquare,
  ChevronDown,
  ChevronUp,
  EyeOff,
  FileWarning,
  FolderX,
  Ghost,
  Link2,
  Loader2,
  RefreshCw,
  RotateCcw,
  Search,
  Shield,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  Wrench,
  X,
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
import { runPersistentResourcesJob, useAdminTasksStore } from '@/store/adminTasks'
import { cn, fmtBytes, qbStateLabel } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'
import { QbImportModal } from '@/components/admin/QbImportModal'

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
  const [importOpen, setImportOpen] = useState(false)
  const status = useAdminTasksStore((s) => s.resourcesStatus)
  const setStatus = useAdminTasksStore((s) => s.setResourcesStatus)
  const site = useAdminTasksStore((s) => s.resourcesSite)
  const setSite = useAdminTasksStore((s) => s.setResourcesSite)
  const q = useAdminTasksStore((s) => s.resourcesQ)
  const setQ = useAdminTasksStore((s) => s.setResourcesQ)
  const bgProgress = useAdminTasksStore((s) => s.resourcesProgress)
  const setBgProgress = useAdminTasksStore((s) => s.setResourcesProgress)
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({})
  const [batchMode, setBatchMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [batchBusy, setBatchBusy] = useState(false)
  const [batchDelOpen, setBatchDelOpen] = useState(false)
  const [batchDelMode, setBatchDelMode] = useState<'record' | 'full'>('record')

  // 切换状态/站点/搜索筛选时清空多选，防止误操作到被隐藏的行
  useEffect(() => {
    setSelectedIds(new Set())
  }, [status, site, q])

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

  const runAsync = (
    label: string,
    fn: () => Promise<{ ok: boolean; async?: boolean; job?: AsyncJobRef; msg?: string; error?: string }>,
  ) => {
    void runPersistentResourcesJob(label, fn, qc)
  }

  const busy = !!bgProgress

  const [rmTarget, setRmTarget] = useState<ResourceRow | null>(null)
  const [rmMode, setRmMode] = useState<'record' | 'full'>('record')
  const [confirmDlg, setConfirmDlg] = useState<{
    title: string
    description: string
    tone?: 'danger' | 'warn' | 'default'
    confirmLabel?: string
    onConfirm: () => void
  } | null>(null)

  const delPreviewQ = useQuery({
    queryKey: ['resource-delete-preview', rmTarget?.resource_id],
    queryFn: () => api.resourceDeletePreview(rmTarget!.resource_id),
    enabled: !!rmTarget && rmMode === 'full',
    staleTime: 15_000,
  })

  const actMut = useMutation({
    mutationFn: async (p: {
      resource_id: string
      op: string
      days?: number
      files?: string[]
      ignored?: boolean
      delete_qb?: boolean
      delete_files?: boolean
    }) => {
      const isHeavy =
        p.op === 'relink' ||
        p.op === 'fill' ||
        p.op === 'migrate_vault' ||
        (p.op === 'delete' && !!p.delete_files)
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

  const selectedItems = useMemo(
    () => items.filter((it) => selectedIds.has(it.resource_id)),
    [items, selectedIds],
  )
  const selFixable = useMemo(
    () => selectedItems.filter((r) => r.qb_exists === 1),
    [selectedItems],
  )
  const selVaultable = useMemo(
    () => selectedItems.filter((r) => r.qb_exists === 1 && !r.vault_path),
    [selectedItems],
  )
  const selReaddable = useMemo(
    () => selectedItems.filter((r) => r.qb_exists === 0 && r.in_seedbank === 1),
    [selectedItems],
  )
  const selIgnored = useMemo(
    () => selectedItems.filter((r) => (r.ignored_until || 0) > Date.now() / 1000),
    [selectedItems],
  )

  const toggleSelect = (rid: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(rid)) next.delete(rid)
      else next.add(rid)
      return next
    })
  }

  const runBatch = async (
    label: string,
    targets: ResourceRow[],
    makePayload: (r: ResourceRow) => {
      resource_id: string
      op: string
      days?: number
      delete_qb?: boolean
      delete_files?: boolean
    },
  ) => {
    if (!targets.length || batchBusy) return
    setBatchBusy(true)
    let okCnt = 0
    let failCnt = 0
    try {
      for (let i = 0; i < targets.length; i++) {
        const t = targets[i]
        setBgProgress(`批量${label} (${i + 1}/${targets.length})：${t.display_name || t.name}`)
        try {
          const p = makePayload(t)
          const isHeavy = p.op === 'migrate_vault' || (p.op === 'delete' && !!p.delete_files)
          let r = await api.resourceAct({ ...p, async: isHeavy })
          const jid = jobIdOf(r.job)
          if (r.ok && r.async && jid) {
            r = await waitAsyncJob(jid, (msg) =>
              setBgProgress(`批量${label} (${i + 1}/${targets.length})：${msg}`),
            )
          }
          if (r.ok === false) failCnt++
          else okCnt++
        } catch {
          failCnt++
        }
      }
      if (failCnt === 0) {
        toast.success(`批量${label}完成：成功 ${okCnt} 条`)
      } else {
        toast.warning(`批量${label}完成：成功 ${okCnt} 条，失败 ${failCnt} 条`)
      }
      setSelectedIds(new Set())
      invalidate()
    } finally {
      setBgProgress('')
      setBatchBusy(false)
    }
  }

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
          onClick={() =>
            setConfirmDlg({
              title: '一键迁入做种锚点',
              description:
                '将所有尚未入锚点的做种资源通过「0 空间硬链接」迁入隐藏做种锚点（.seed_vault），迁入后你在媒体库里任意移动、改名、打散合集均不会断种。',
              tone: 'default',
              confirmLabel: '确认迁入',
              onConfirm: () => {
                setConfirmDlg(null)
                runAsync('一键迁入做种锚点', api.resourceVaultMigrateAll)
              },
            })
          }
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
            onClick={() =>
              setConfirmDlg({
                title: '批量换链去重',
                description: `将对 ${copiesCnt} 条含独立副本的资源把副本替换为硬链接，释放重复占用的磁盘空间。`,
                tone: 'warn',
                confirmLabel: '开始去重',
                onConfirm: () => {
                  setConfirmDlg(null)
                  runAsync('批量换链去重', api.resourceRelinkAll)
                },
              })
            }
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
        <Button size="sm" variant="secondary" disabled={bankMut.isPending} onClick={() => bankMut.mutate()}>
          同步种子仓库
        </Button>
        <Button
          size="sm"
          variant={batchMode ? 'default' : 'secondary'}
          disabled={batchBusy}
          onClick={() => {
            setBatchMode((v) => {
              if (v) setSelectedIds(new Set())
              return !v
            })
          }}
        >
          <CheckSquare className="h-3.5 w-3.5" />
          {batchMode ? '退出批量' : '批量管理'}
        </Button>
        {ghostTotal > 0 && (
          <Button
            size="sm"
            variant="danger"
            disabled={ghostMut.isPending}
            onClick={() =>
              setConfirmDlg({
                title: '清理 Jellyfin 幽灵条目',
                description: `确认清理 Jellyfin 中的 ${ghostTotal} 个幽灵条目？（磁盘文件已不存在的残留记录）`,
                tone: 'danger',
                confirmLabel: '确认清理',
                onConfirm: () => {
                  setConfirmDlg(null)
                  ghostMut.mutate()
                },
              })
            }
          >
            <Ghost className="h-3.5 w-3.5" />
            清理幽灵 ({ghostTotal})
          </Button>
        )}
      </div>

      {/* Standalone Row: Import qB torrents not yet in library */}
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => setImportOpen(true)}>
          <ArchiveRestore className="h-3.5 w-3.5 text-sky-400" />
          从 qB 导入不存在于影视库的资源
        </Button>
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

      {/* Inline Sticky Batch Control Bar (placed right below status filter bar for immediate visibility) */}
      {batchMode && (
        <div className="sticky top-[60px] z-20 rounded-2xl border border-blue-500/35 bg-[#111624]/95 px-4 py-2.5 shadow-lg shadow-black/40 backdrop-blur-xl">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="tnum font-semibold text-white">
                已选 <span className="text-blue-400">{selectedItems.length}</span> / {items.length}
              </span>
              <Button
                size="xs"
                variant="secondary"
                disabled={batchBusy || busy || items.length === 0}
                onClick={
                  items.length > 0 && selectedItems.length >= items.length
                    ? () => setSelectedIds(new Set())
                    : () => setSelectedIds(new Set(items.map((it) => it.resource_id)))
                }
              >
                {items.length > 0 && selectedItems.length >= items.length ? (
                  <>
                    <Square className="h-3.5 w-3.5" />
                    取消全选
                  </>
                ) : (
                  <>
                    <CheckSquare className="h-3.5 w-3.5" />
                    全选当前 ({items.length})
                  </>
                )}
              </Button>
              {selectedItems.length > 0 && selectedItems.length < items.length && (
                <Button size="xs" variant="ghost" disabled={batchBusy || busy} onClick={() => setSelectedIds(new Set())}>
                  清空
                </Button>
              )}
              {selectedItems.length === 0 && (
                <span className="text-[11px] text-slate-400">勾选下方条目或点「全选」后即可批量操作</span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {selFixable.length > 0 && (
                <Button
                  size="xs"
                  disabled={batchBusy || busy}
                  onClick={() =>
                    void runBatch('重建会话', selFixable, (r) => ({
                      resource_id: r.resource_id,
                      op: 'fix_seeding',
                    }))
                  }
                >
                  <Wrench className="h-3 w-3" />
                  重建会话 ({selFixable.length})
                </Button>
              )}
              {selVaultable.length > 0 && (
                <Button
                  size="xs"
                  variant="secondary"
                  disabled={batchBusy || busy}
                  onClick={() =>
                    void runBatch('迁入锚点', selVaultable, (r) => ({
                      resource_id: r.resource_id,
                      op: 'migrate_vault',
                    }))
                  }
                >
                  <Anchor className="h-3 w-3" />
                  迁入锚点 ({selVaultable.length})
                </Button>
              )}
              {selReaddable.length > 0 && (
                <Button
                  size="xs"
                  variant="secondary"
                  disabled={batchBusy || busy}
                  onClick={() =>
                    void runBatch('重加种子', selReaddable, (r) => ({
                      resource_id: r.resource_id,
                      op: 'readd',
                    }))
                  }
                >
                  <RefreshCw className="h-3 w-3" />
                  重加种子 ({selReaddable.length})
                </Button>
              )}
              {selectedItems.length > 0 && selIgnored.length === selectedItems.length ? (
                <Button
                  size="xs"
                  variant="secondary"
                  disabled={batchBusy || busy}
                  onClick={() =>
                    void runBatch('取消忽略', selectedItems, (r) => ({
                      resource_id: r.resource_id,
                      op: 'unignore',
                    }))
                  }
                >
                  取消忽略 ({selectedItems.length})
                </Button>
              ) : (
                selectedItems.length > 0 && (
                  <Button
                    size="xs"
                    variant="secondary"
                    disabled={batchBusy || busy}
                    onClick={() =>
                      void runBatch('忽略30天', selectedItems, (r) => ({
                        resource_id: r.resource_id,
                        op: 'ignore',
                        days: 30,
                      }))
                    }
                  >
                    <EyeOff className="h-3 w-3" />
                    忽略30天 ({selectedItems.length})
                  </Button>
                )
              )}
              {selectedItems.length > 0 && (
                <Button
                  size="xs"
                  variant="danger"
                  disabled={batchBusy || busy}
                  onClick={() => {
                    setBatchDelMode('record')
                    setBatchDelOpen(true)
                  }}
                >
                  <Trash2 className="h-3 w-3" />
                  批量移除 ({selectedItems.length})
                </Button>
              )}
              <Button
                size="xs"
                variant="ghost"
                disabled={batchBusy || busy}
                onClick={() => {
                  setBatchMode(false)
                  setSelectedIds(new Set())
                }}
                title="退出批量管理"
              >
                <X className="h-3.5 w-3.5" />
                退出
              </Button>
            </div>
          </div>
        </div>
      )}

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

            const isSelected = selectedIds.has(r.resource_id)

            return (
              <div
                key={r.resource_id}
                className={cn(
                  'rounded-2xl border p-4 transition-colors',
                  batchMode && isSelected
                    ? 'border-blue-500/55 bg-blue-500/[0.08]'
                    : 'border-white/[0.07] bg-[#111520]/85',
                )}
              >
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="flex min-w-0 flex-1 items-start gap-3">
                    {batchMode && (
                      <button
                        type="button"
                        onClick={() => toggleSelect(r.resource_id)}
                        className="mt-0.5 shrink-0 text-slate-300 hover:text-blue-300 cursor-pointer"
                        title={isSelected ? '取消选中' : '选中此条'}
                      >
                        {isSelected ? (
                          <CheckSquare className="h-4.5 w-4.5 text-blue-400" />
                        ) : (
                          <Square className="h-4.5 w-4.5 text-slate-500" />
                        )}
                      </button>
                    )}
                    <div
                      className={cn('min-w-0 flex-1 space-y-1.5', batchMode && 'cursor-pointer')}
                      onClick={batchMode ? () => toggleSelect(r.resource_id) : undefined}
                    >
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
                        onClick={() =>
                          setConfirmDlg({
                            title: '换链去重',
                            description: `将「${r.name}」的 ${r.copy_files} 个独立副本替换为硬链接，释放重复磁盘空间。`,
                            tone: 'warn',
                            confirmLabel: '确认换链',
                            onConfirm: () => {
                              setConfirmDlg(null)
                              actMut.mutate({ resource_id: r.resource_id, op: 'relink' })
                            },
                          })
                        }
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
                        setRmMode('record')
                        setRmTarget(r)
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
                  onClick={() =>
                    setConfirmDlg({
                      title: '还原回收站批次',
                      description: `确认还原回收站批次 ${b.batch}（${b.files} 个文件 · ${fmtBytes(b.bytes)}）到原位置？`,
                      tone: 'default',
                      confirmLabel: '确认还原',
                      onConfirm: () => {
                        setConfirmDlg(null)
                        restoreMut.mutate(b.dir)
                      },
                    })
                  }
                >
                  <ArchiveRestore className="h-3 w-3" />
                  还原
                </Button>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Remove Resource Modal (choose: record only vs full purge) */}
      <ConfirmDialog
        open={!!rmTarget}
        onOpenChange={(o) => {
          if (!o) setRmTarget(null)
        }}
        title="移除资源"
        description={rmTarget ? `请选择「${rmTarget.display_name || rmTarget.name}」的移除方式` : ''}
        tone={rmMode === 'full' ? 'danger' : 'warn'}
        icon={<Trash2 className={cn('h-5 w-5', rmMode === 'full' ? 'text-red-400' : 'text-amber-400')} />}
        confirmLabel={rmMode === 'full' ? '确认彻底删除' : '仅移除记录'}
        pending={actMut.isPending || (rmMode === 'full' && delPreviewQ.isLoading)}
        onConfirm={() => {
          if (!rmTarget) return
          const target = rmTarget
          const full = rmMode === 'full'
          setRmTarget(null)
          actMut.mutate({
            resource_id: target.resource_id,
            op: 'delete',
            delete_qb: full,
            delete_files: full,
          })
        }}
      >
        <div className="space-y-2.5 text-xs">
          <button
            type="button"
            onClick={() => setRmMode('record')}
            className={cn(
              'w-full rounded-xl border p-3 text-left transition-all cursor-pointer',
              rmMode === 'record'
                ? 'border-amber-400/50 bg-amber-500/12 text-white'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:bg-white/[0.06]',
            )}
          >
            <div className="flex items-center justify-between">
              <span className="font-semibold">仅移除账本记录</span>
              <span
                className={cn(
                  'h-4 w-4 rounded-full border flex items-center justify-center',
                  rmMode === 'record' ? 'border-amber-400 bg-amber-400/20' : 'border-white/25',
                )}
              >
                {rmMode === 'record' && <span className="h-2 w-2 rounded-full bg-amber-400" />}
              </span>
            </div>
            <p className="mt-1 text-[11px] leading-relaxed text-slate-400">
              保留 qB 种子与磁盘/媒体库文件；如果该种子仍在 qB 中运行，下次同步 qB 时会自动重新纳管。
            </p>
          </button>

          <button
            type="button"
            onClick={() => setRmMode('full')}
            className={cn(
              'w-full rounded-xl border p-3 text-left transition-all cursor-pointer',
              rmMode === 'full'
                ? 'border-red-500/55 bg-red-500/15 text-white'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:bg-white/[0.06]',
            )}
          >
            <div className="flex items-center justify-between">
              <span className="font-semibold text-red-200">彻底删除（种子 + 记录 + 全部文件）</span>
              <span
                className={cn(
                  'h-4 w-4 rounded-full border flex items-center justify-center',
                  rmMode === 'full' ? 'border-red-400 bg-red-400/20' : 'border-white/25',
                )}
              >
                {rmMode === 'full' && <span className="h-2 w-2 rounded-full bg-red-400" />}
              </span>
            </div>
            <p className="mt-1 text-[11px] leading-relaxed text-slate-400">
              同步删除 <span className="text-red-300">qB 种子、下载源文件、媒体库硬链接、做种锚点与种子仓库备份</span>，彻底释放磁盘空间（不可撤销）。
            </p>
          </button>

          {/* 彻底删除路径预览：分组展示下载源、做种锚点与媒体库文件，支持滚轮浏览 */}
          {rmMode === 'full' && (
            <div className="rounded-xl border border-red-500/25 bg-[#0A0D16]/90 p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <span className="font-semibold text-red-200 flex items-center gap-1.5">
                  <FolderX className="h-3.5 w-3.5 text-red-400" />
                  将同步删除以下位置的文件
                </span>
                {delPreviewQ.data?.total_size ? (
                  <span className="tnum text-slate-400">
                    约 {fmtBytes(delPreviewQ.data.total_size)}
                  </span>
                ) : null}
              </div>

              {delPreviewQ.isLoading ? (
                <div className="flex items-center gap-2 py-2 text-[11px] text-slate-400">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-red-400" />
                  正在读取待删除路径清单…
                </div>
              ) : delPreviewQ.data?.ok ? (
                <div className="max-h-48 overflow-y-auto pr-1 space-y-2 text-[11px]">
                  {delPreviewQ.data.save_path && (
                    <div className="rounded-lg border border-amber-500/20 bg-amber-500/[0.06] px-2.5 py-1.5 space-y-0.5">
                      <div className="flex items-center gap-1.5">
                        <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-medium text-amber-200">
                          下载源
                        </span>
                        {!delPreviewQ.data.save_exists && (
                          <span className="text-[10px] text-slate-500">（磁盘已不存在）</span>
                        )}
                      </div>
                      <p className="font-mono text-[11px] text-slate-200 break-all">
                        {delPreviewQ.data.save_path}
                      </p>
                    </div>
                  )}

                  {delPreviewQ.data.vault_path && (
                    <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/[0.06] px-2.5 py-1.5 space-y-0.5">
                      <div className="flex items-center gap-1.5">
                        <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-medium text-emerald-200">
                          做种锚点
                        </span>
                        {!delPreviewQ.data.vault_exists && (
                          <span className="text-[10px] text-slate-500">（磁盘已不存在）</span>
                        )}
                      </div>
                      <p className="font-mono text-[11px] text-slate-200 break-all">
                        {delPreviewQ.data.vault_path}
                      </p>
                    </div>
                  )}

                  {(delPreviewQ.data.media_count || 0) > 0 && (
                    <div className="rounded-lg border border-rose-500/20 bg-rose-500/[0.06] px-2.5 py-1.5 space-y-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-medium text-rose-200">
                          媒体库文件（共 {delPreviewQ.data.media_count} 个）
                        </span>
                        {(delPreviewQ.data.media_dirs?.length || 0) > 0 && (
                          <span className="text-[10px] text-slate-400">
                            {delPreviewQ.data.media_dirs?.length} 个目录
                          </span>
                        )}
                      </div>
                      <div className="space-y-1">
                        {(delPreviewQ.data.media_files || []).map((f, idx) => (
                          <div
                            key={`${f.path}-${idx}`}
                            className="flex items-start justify-between gap-2 border-t border-white/[0.04] pt-1 first:border-t-0 first:pt-0"
                          >
                            <span
                              className={cn(
                                'font-mono text-[10.5px] break-all leading-snug',
                                f.exists ? 'text-slate-200' : 'text-slate-500 line-through',
                              )}
                            >
                              {f.path}
                            </span>
                            {f.size > 0 && (
                              <span className="tnum shrink-0 text-[10px] text-slate-400">
                                {fmtBytes(f.size)}
                              </span>
                            )}
                          </div>
                        ))}
                        {(delPreviewQ.data.media_count || 0) > (delPreviewQ.data.media_files?.length || 0) && (
                          <p className="pt-1 text-[10px] text-slate-500">
                            …及其他 {(delPreviewQ.data.media_count || 0) - (delPreviewQ.data.media_files?.length || 0)} 个同目录文件
                          </p>
                        )}
                      </div>
                    </div>
                  )}

                  {!delPreviewQ.data.save_path &&
                    !delPreviewQ.data.vault_path &&
                    (delPreviewQ.data.media_count || 0) === 0 && (
                      <p className="py-1 text-slate-500">未检测到关联的本地磁盘路径（仅清理记录与 qB 任务）。</p>
                    )}
                </div>
              ) : (
                <p className="text-[11px] text-slate-500">无法读取详细文件清单，请谨慎确认。</p>
              )}
            </div>
          )}
        </div>
      </ConfirmDialog>

      {/* General Confirm Dialog (replaces native window.confirm) */}
      <ConfirmDialog
        open={!!confirmDlg}
        onOpenChange={(o) => {
          if (!o) setConfirmDlg(null)
        }}
        title={confirmDlg?.title || '确认操作'}
        description={confirmDlg?.description}
        tone={confirmDlg?.tone || 'default'}
        confirmLabel={confirmDlg?.confirmLabel || '确认'}
        onConfirm={() => confirmDlg?.onConfirm()}
      />

      {/* Batch Remove Confirm Dialog */}
      <ConfirmDialog
        open={batchDelOpen}
        onOpenChange={(o) => {
          if (!o) setBatchDelOpen(false)
        }}
        title={`批量移除 ${selectedItems.length} 条资源`}
        description={`请选择对已选 ${selectedItems.length} 条资源的移除方式`}
        tone={batchDelMode === 'full' ? 'danger' : 'warn'}
        icon={<Trash2 className={cn('h-5 w-5', batchDelMode === 'full' ? 'text-red-400' : 'text-amber-400')} />}
        confirmLabel={batchDelMode === 'full' ? `彻底删除 (${selectedItems.length})` : `仅移除记录 (${selectedItems.length})`}
        pending={batchBusy}
        onConfirm={() => {
          const targets = [...selectedItems]
          const full = batchDelMode === 'full'
          setBatchDelOpen(false)
          void runBatch(full ? '彻底删除' : '移除记录', targets, (r) => ({
            resource_id: r.resource_id,
            op: 'delete',
            delete_qb: full,
            delete_files: full,
          }))
        }}
      >
        <div className="space-y-2.5 text-xs">
          <button
            type="button"
            onClick={() => setBatchDelMode('record')}
            className={cn(
              'w-full rounded-xl border p-3 text-left transition-all cursor-pointer',
              batchDelMode === 'record'
                ? 'border-amber-400/50 bg-amber-500/12 text-white'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:bg-white/[0.06]',
            )}
          >
            <div className="font-semibold">仅移除账本记录</div>
            <p className="mt-1 text-[11px] text-slate-400">保留 qB 种子与磁盘/媒体库文件，下次同步 qB 时仍在运行的种子会自动重新纳管。</p>
          </button>
          <button
            type="button"
            onClick={() => setBatchDelMode('full')}
            className={cn(
              'w-full rounded-xl border p-3 text-left transition-all cursor-pointer',
              batchDelMode === 'full'
                ? 'border-red-500/55 bg-red-500/15 text-white'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-300 hover:bg-white/[0.06]',
            )}
          >
            <div className="font-semibold text-red-200">彻底删除（种子 + 记录 + 全部文件）</div>
            <p className="mt-1 text-[11px] text-slate-400">
              同步删除这 {selectedItems.length} 条资源的 qB 种子、下载源文件、媒体库硬链接与做种锚点（不可撤销）。
            </p>
          </button>
        </div>
      </ConfirmDialog>
      <QbImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => {
          qc.invalidateQueries({ queryKey: ['resources'] })
          qc.invalidateQueries({ queryKey: ['library'] })
        }}
      />
    </div>
  )
}
