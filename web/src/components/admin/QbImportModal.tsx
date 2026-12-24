import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowRightLeft,
  CheckCircle2,
  CheckSquare,
  Download,
  FolderOpen,
  HardDrive,
  Loader2,
  RefreshCw,
  Search,
  Square,
  X,
  XCircle,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, type QbImportItem } from '@/lib/api'
import { cn, fmtBytes } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

type FilterTab = 'importable' | 'ready' | 'same_drive_relocate' | 'cross_disk' | 'all'

const CAT_OPTIONS: Array<{ value: 'movies' | 'tv' | 'adult'; label: string }> = [
  { value: 'movies', label: '电影' },
  { value: 'tv', label: '剧集/番剧' },
  { value: 'adult', label: '成人' },
]

export function QbImportModal({
  open,
  onClose,
  onImported,
}: {
  open: boolean
  onClose: () => void
  onImported?: () => void
}) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [tab, setTab] = useState<FilterTab>('importable')
  const [kw, setKw] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [catOverrides, setCatOverrides] = useState<Record<string, 'movies' | 'tv' | 'adult'>>({})
  const [allowRelocate, setAllowRelocate] = useState(true)
  const [initedSelection, setInitedSelection] = useState(false)
  const [pollingJob, setPollingJob] = useState(false)

  const prevQ = useQuery({
    queryKey: ['qb-import-preview'],
    queryFn: api.qbImportPreview,
    enabled: open,
    staleTime: 0,
  })

  const statusQ = useQuery({
    queryKey: ['qb-import-status'],
    queryFn: api.qbImportStatus,
    enabled: open && pollingJob,
    refetchInterval: (q) => (q.state.data?.running ? 1000 : false),
  })

  // Open时检查是否已有后台任务在跑
  useEffect(() => {
    if (!open) {
      setInitedSelection(false)
      return
    }
    api.qbImportStatus().then((st) => {
      if (st?.running) setPollingJob(true)
    }).catch(() => {})
  }, [open])

  // 默认勾选所有「可原地硬链接」和「同盘秒移」的条目
  useEffect(() => {
    if (!open || initedSelection || !prevQ.data?.ok) return
    const list = prevQ.data.items || []
    const init = new Set<string>()
    for (const it of list) {
      if (it.status === 'ready' || it.status === 'same_drive_relocate') {
        init.add(it.hash)
      }
    }
    setSelected(init)
    setInitedSelection(true)
  }, [open, initedSelection, prevQ.data])

  // 任务结束时刷新片库与资源列表
  const job = statusQ.data
  const jobFinished = Boolean(pollingJob && job && !job.running && job.total > 0)
  useEffect(() => {
    if (!jobFinished || !job) return
    qc.invalidateQueries({ queryKey: ['library'] })
    qc.invalidateQueries({ queryKey: ['resources'] })
    qc.invalidateQueries({ queryKey: ['qb-import-preview'] })
    onImported?.()
    if (job.ok_count > 0) {
      toast.success(`存量导入完成：成功 ${job.ok_count} 部${job.skip_count ? `，跳过 ${job.skip_count}` : ''}${job.fail_count ? `，失败 ${job.fail_count}` : ''}`)
    }
  }, [jobFinished, job?.job_id])

  const runMut = useMutation({
    mutationFn: () => {
      const allItems = prevQ.data?.items || []
      const payload = allItems
        .filter((it) => selected.has(it.hash) && (it.status === 'ready' || (it.status === 'same_drive_relocate' && allowRelocate)))
        .map((it) => ({
          hash: it.hash,
          cat: catOverrides[it.hash] || it.suggested_cat,
        }))
      return api.qbImportRun(payload, allowRelocate)
    },
    onSuccess: (r) => {
      if (!r.ok) {
        toast.error(r.error || '启动导入失败')
        return
      }
      setPollingJob(true)
      qc.invalidateQueries({ queryKey: ['qb-import-status'] })
    },
    onError: (e: Error) => toast.error(e.message || '启动导入失败'),
  })

  const items = prevQ.data?.items || []
  const summary = prevQ.data?.summary || { ready: 0, same_drive_relocate: 0, cross_disk: 0 }

  const filtered = useMemo(() => {
    const q = kw.trim().toLowerCase()
    return items.filter((it) => {
      if (tab === 'importable' && it.status === 'cross_disk') return false
      if (tab === 'ready' && it.status !== 'ready') return false
      if (tab === 'same_drive_relocate' && it.status !== 'same_drive_relocate') return false
      if (tab === 'cross_disk' && it.status !== 'cross_disk') return false
      if (q && !it.name.toLowerCase().includes(q) && !it.group_dir.toLowerCase().includes(q)) return false
      return true
    })
  }, [items, tab, kw])

  const actionableSelectedCount = useMemo(() => {
    return items.filter(
      (it) => selected.has(it.hash) && (it.status === 'ready' || (it.status === 'same_drive_relocate' && allowRelocate)),
    ).length
  }, [items, selected, allowRelocate])

  const toggleOne = (h: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(h)) next.delete(h)
      else next.add(h)
      return next
    })
  }

  const selectAllFiltered = (check: boolean) => {
    setSelected((prev) => {
      const next = new Set(prev)
      for (const it of filtered) {
        if (it.status === 'cross_disk') continue
        if (check) next.add(it.hash)
        else next.delete(it.hash)
      }
      return next
    })
  }

  if (!open) return null

  const renderStatusBadge = (it: QbImportItem) => {
    if (it.status === 'ready') {
      return (
        <Badge variant="ok" title="与数据盘同卷且容器可见，直接原地硬链接入库，0 额外空间、0 断种">
          原地硬链 · {it.disk_label}
        </Badge>
      )
    }
    if (it.status === 'same_drive_relocate') {
      return (
        <Badge variant="primary" title={`与 ${it.disk_label} 同盘，勾选「同盘秒移」后 qB 将毫秒级移入下载目录并硬链入库`}>
          同盘秒移 · {it.disk_label}
        </Badge>
      )
    }
    return (
      <Badge variant="warn" title="位于未挂载到容器的其它盘，跨盘无法硬链接，请先在存储与硬盘添加该盘">
        跨盘需挂盘
      </Badge>
    )
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-3 sm:p-6 backdrop-blur-md"
      onClick={(e) => {
        if (e.target === e.currentTarget && !job?.running) onClose()
      }}
    >
      <div className="flex max-h-[88vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-white/[0.1] bg-[#0F1422] shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Download className="h-4 w-4 text-sky-400" />
              <h2 className="text-base font-semibold text-white">从 qBittorrent 导入存量资源</h2>
              <Badge variant="muted">0 断种 · 0 双倍空间</Badge>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              自动扫描 qB 已完成种子，过滤刷流种、非视频与已入库条目，通过同盘硬链接无缝纳管到片库与 Jellyfin。
            </p>
          </div>
          <button
            type="button"
            disabled={Boolean(job?.running)}
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-white/[0.08] hover:text-white disabled:opacity-40 cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {/* Active / Finished Job Progress Panel */}
          {pollingJob && job && (
            <div className="rounded-xl border border-blue-400/25 bg-blue-500/[0.08] p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-sm font-medium text-white">
                  {job.running ? (
                    <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
                  ) : (
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                  )}
                  <span>
                    {job.running
                      ? `正在批量导入（${job.done} / ${job.total}）…`
                      : `导入已结束：成功 ${job.ok_count} · 跳过 ${job.skip_count} · 失败 ${job.fail_count}`}
                  </span>
                </div>
                {!job.running && (
                  <Button
                    size="xs"
                    variant="secondary"
                    onClick={() => {
                      setPollingJob(false)
                      setInitedSelection(false)
                      prevQ.refetch()
                    }}
                  >
                    返回列表
                  </Button>
                )}
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-white/[0.08]">
                <div
                  className={cn(
                    'h-full transition-all duration-300',
                    job.running ? 'bg-blue-400' : 'bg-emerald-400',
                  )}
                  style={{ width: `${job.total > 0 ? Math.min(100, Math.round((job.done / job.total) * 100)) : 0}%` }}
                />
              </div>
              {job.running && job.current_name && (
                <p className="truncate text-xs text-slate-300">当前处理：{job.current_name}</p>
              )}
              {job.error && (
                <p className="text-xs text-red-300">异常：{job.error}</p>
              )}
              {job.results.length > 0 && (
                <div className="max-h-48 overflow-y-auto rounded-lg border border-white/[0.06] bg-[#0A0D16] divide-y divide-white/[0.05] text-xs">
                  {job.results.map((r) => (
                    <div key={r.hash} className="flex items-center justify-between gap-3 px-3 py-2">
                      <div className="flex min-w-0 items-center gap-2">
                        {r.status === 'ok' && <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />}
                        {r.status === 'skip' && <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />}
                        {r.status === 'fail' && <XCircle className="h-3.5 w-3.5 shrink-0 text-red-400" />}
                        <span className="truncate text-slate-200">{r.name}</span>
                      </div>
                      <span className="shrink-0 text-[11px] text-slate-400">{r.msg}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Loading / Error */}
          {prevQ.isLoading && (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
              正在扫描 qBittorrent 存量种子并体检磁盘路径…
            </div>
          )}

          {prevQ.data && !prevQ.data.ok && (
            <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-xs text-red-200">
              {prevQ.data.error || '扫描失败'}
            </div>
          )}

          {prevQ.data?.ok && (
            <>
              {/* Stats Summary */}
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 text-xs">
                <div className="rounded-xl border border-white/[0.07] bg-white/[0.03] px-3 py-2.5">
                  <div className="text-[11px] text-slate-400">qB 已完成总数</div>
                  <div className="mt-1 tnum text-lg font-semibold text-white">{prevQ.data.total_completed ?? 0}</div>
                  <div className="mt-0.5 text-[10px] text-slate-500">
                    已入库 {prevQ.data.already_imported ?? 0} · 刷流 {prevQ.data.skipped_brush ?? 0} · 非视频 {prevQ.data.skipped_non_video ?? 0}
                  </div>
                </div>
                <div className="rounded-xl border border-emerald-400/20 bg-emerald-500/[0.06] px-3 py-2.5">
                  <div className="text-[11px] text-emerald-300/90">可原地硬链接</div>
                  <div className="mt-1 tnum text-lg font-semibold text-emerald-300">{summary.ready}</div>
                  <div className="mt-0.5 text-[10px] text-emerald-200/70">不动原文件 · 零复制</div>
                </div>
                <div className="rounded-xl border border-blue-400/20 bg-blue-500/[0.06] px-3 py-2.5">
                  <div className="text-[11px] text-blue-300/90">可同盘秒移入库</div>
                  <div className="mt-1 tnum text-lg font-semibold text-blue-300">{summary.same_drive_relocate}</div>
                  <div className="mt-0.5 text-[10px] text-blue-200/70">qB setLocation 不断种</div>
                </div>
                <div className="rounded-xl border border-amber-400/20 bg-amber-500/[0.06] px-3 py-2.5">
                  <div className="text-[11px] text-amber-300/90">跨盘待挂载</div>
                  <div className="mt-1 tnum text-lg font-semibold text-amber-300">{summary.cross_disk}</div>
                  <div className="mt-0.5 text-[10px] text-amber-200/70">添加为 D2 盘后可导入</div>
                </div>
              </div>

              {/* Same-drive relocate option */}
              {summary.same_drive_relocate > 0 && (
                <label className="flex items-start gap-2.5 rounded-xl border border-blue-400/25 bg-blue-500/[0.07] px-3.5 py-2.5 text-xs text-slate-200 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={allowRelocate}
                    onChange={(e) => setAllowRelocate(e.target.checked)}
                    className="mt-0.5 accent-blue-500"
                  />
                  <span>
                    <strong className="font-medium text-blue-200">
                      <ArrowRightLeft className="mr-1 inline h-3.5 w-3.5" />
                      允许对「同盘外部目录」执行 qB 同盘秒移（推荐）
                    </strong>
                    <span className="mt-0.5 block text-[11px] text-slate-400">
                      发现 {summary.same_drive_relocate} 个种子与数据盘在同一块硬盘但不在下载目录内；开启后将调用 qB 官方 setLocation 毫秒级原子移动至数据盘 downloads 目录，不断种、不占双倍空间，随即硬链接入库。
                    </span>
                  </span>
                </label>
              )}

              {/* Cross-disk hint */}
              {summary.cross_disk > 0 && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-400/25 bg-amber-500/[0.07] px-3.5 py-2.5 text-xs text-amber-100">
                  <div className="flex items-center gap-2">
                    <HardDrive className="h-4 w-4 shrink-0 text-amber-400" />
                    <span>
                      另有 <strong>{summary.cross_disk}</strong> 个种子位于未挂载到容器的其它硬盘，跨盘无法硬链接；将该盘挂载为第二块盘（D2）后即可原地零拷贝入库。
                    </span>
                  </div>
                  <Button
                    size="xs"
                    variant="secondary"
                    onClick={() => {
                      onClose()
                      navigate('/admin?tab=disks')
                    }}
                  >
                    前往存储与硬盘
                  </Button>
                </div>
              )}

              {/* Filter & Search Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      ['importable', `可导入 (${summary.ready + summary.same_drive_relocate})`],
                      ['ready', `原地硬链 (${summary.ready})`],
                      ['same_drive_relocate', `同盘秒移 (${summary.same_drive_relocate})`],
                      ['cross_disk', `跨盘 (${summary.cross_disk})`],
                      ['all', `全部 (${items.length})`],
                    ] as const
                  ).map(([id, label]) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => setTab(id)}
                      className={cn(
                        'rounded-lg border px-2.5 py-1 text-xs transition-colors cursor-pointer',
                        tab === id
                          ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                          : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                      )}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-2">
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                    <Input
                      value={kw}
                      onChange={(e) => setKw(e.target.value)}
                      placeholder="按片名或目录筛选…"
                      className="h-8 w-44 pl-8 text-xs"
                    />
                  </div>
                  <Button size="xs" variant="ghost" onClick={() => selectAllFiltered(true)}>
                    <CheckSquare className="h-3.5 w-3.5" />
                    全选
                  </Button>
                  <Button size="xs" variant="ghost" onClick={() => selectAllFiltered(false)}>
                    <Square className="h-3.5 w-3.5" />
                    清空
                  </Button>
                  <Button
                    size="xs"
                    variant="ghost"
                    disabled={prevQ.isFetching}
                    onClick={() => {
                      setInitedSelection(false)
                      prevQ.refetch()
                    }}
                  >
                    <RefreshCw className={cn('h-3.5 w-3.5', prevQ.isFetching && 'animate-spin')} />
                    重扫
                  </Button>
                </div>
              </div>

              {/* Items List */}
              {filtered.length === 0 ? (
                <div className="rounded-xl border border-dashed border-white/[0.08] bg-[#0A0D16]/60 py-10 text-center text-xs text-slate-400">
                  {items.length === 0
                    ? '太棒了！qB 中所有已完成的影视种子都已经导入片库，暂无待导入存量。'
                    : '当前筛选条件下没有匹配的种子。'}
                </div>
              ) : (
                <div className="overflow-hidden rounded-xl border border-white/[0.07] bg-[#0B0E17] divide-y divide-white/[0.05]">
                  {filtered.map((it) => {
                    const disabled = it.status === 'cross_disk' || (it.status === 'same_drive_relocate' && !allowRelocate)
                    const checked = !disabled && selected.has(it.hash)
                    const curCat = catOverrides[it.hash] || it.suggested_cat
                    return (
                      <div
                        key={it.hash}
                        className={cn(
                          'flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5 transition-colors',
                          checked ? 'bg-blue-500/[0.06]' : 'hover:bg-white/[0.02]',
                          disabled && 'opacity-60',
                        )}
                      >
                        <div className="flex min-w-0 flex-1 items-start gap-2.5">
                          <input
                            type="checkbox"
                            disabled={disabled}
                            checked={checked}
                            onChange={() => toggleOne(it.hash)}
                            className="mt-1 accent-blue-500 cursor-pointer disabled:cursor-not-allowed"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="truncate text-xs font-medium text-slate-100" title={it.name}>
                                {it.name}
                              </span>
                              {renderStatusBadge(it)}
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                              <span className="tnum text-slate-400">{fmtBytes(it.size)}</span>
                              <span className="inline-flex items-center gap-1 truncate max-w-[420px]" title={it.host_path}>
                                <FolderOpen className="h-3 w-3 shrink-0" />
                                <span className="truncate font-mono">{it.group_dir}</span>
                              </span>
                            </div>
                          </div>
                        </div>

                        <div className="flex shrink-0 items-center gap-2">
                          <select
                            disabled={disabled}
                            value={curCat}
                            onChange={(e) =>
                              setCatOverrides((prev) => ({
                                ...prev,
                                [it.hash]: e.target.value as 'movies' | 'tv' | 'adult',
                              }))
                            }
                            className="h-7 rounded-lg border border-white/[0.1] bg-[#0F1422] px-2 text-[11px] text-slate-200 outline-none focus:border-blue-500/60"
                            title="导入目标分类"
                          >
                            {CAT_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </>
          )}
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] bg-[#0B0E17]/80 px-5 py-3.5">
          <div className="text-xs text-slate-400">
            已勾选 <strong className="tnum text-white">{actionableSelectedCount}</strong> 部可导入资源
          </div>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="ghost" disabled={Boolean(job?.running)} onClick={onClose}>
              关闭
            </Button>
            <Button
              size="sm"
              disabled={actionableSelectedCount === 0 || runMut.isPending || Boolean(job?.running)}
              onClick={() => runMut.mutate()}
            >
              {runMut.isPending || job?.running ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Download className="h-3.5 w-3.5" />
              )}
              开始导入 ({actionableSelectedCount})
            </Button>
          </div>
        </div>
      </div>
    </div>
  )
}
