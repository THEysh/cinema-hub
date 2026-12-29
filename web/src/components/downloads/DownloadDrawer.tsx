import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronUp,
  Download,
  FileUp,
  ListChecks,
  Pause,
  Play,
  Plus,
  RotateCcw,
  Sliders,
  Trash2,
  Tv,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, openStreamPlayer, splitCategoryPath, type JobItem } from '@/lib/api'
import { fmtBytes, fmtEta, fmtSpeed, qbStateLabel } from '@/lib/utils'
import { useAppStore } from '@/store/app'
import { Sheet, SheetContent } from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { CategoryPicker } from '@/components/shared/CategoryPicker'
import { QbSettingsCard } from '@/components/shared/QbSettingsCard'
import { TorrentFilesModal } from '@/components/search/TorrentFilesModal'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'

function isErrorJob(j: JobItem): boolean {
  const rs = j.raw_state || ''
  return rs === 'error' || rs === 'missingFiles' || /出错|缺失/.test(j.state || '')
}

function isPausedJob(j: JobItem): boolean {
  if (typeof j.paused === 'boolean') return j.paused
  return /paused|stopped/i.test(j.raw_state || '') || /暂停/.test(j.state || '')
}

function isDoneJob(j: JobItem): boolean {
  if (typeof j.done === 'boolean') return j.done
  return (j.progress || 0) >= 99.99
}

function isCheckingJob(j: JobItem): boolean {
  return /checking|moving/i.test(j.raw_state || '') || /校验|移动/.test(j.state || '')
}

function jobProgressPct(j: JobItem): number {
  const p = Number(j.progress || 0)
  if (!Number.isFinite(p) || p <= 0) return 0
  // Backend jobs_payload() already returns 0..100 (e.g. 71.6). Never multiply 71.6 * 100!
  return Math.min(100, Math.max(0, p))
}

function jobSizeText(size: string | number | undefined): string {
  if (typeof size === 'string' && size.trim()) return size
  return fmtBytes(Number(size || 0))
}

function jobSpeedText(sp: string | number | undefined): string {
  if (typeof sp === 'string' && sp.trim()) return sp
  return fmtSpeed(Number(sp || 0))
}

export function DownloadDrawer() {
  const open = useAppStore((s) => s.downloadsOpen)
  const setOpen = useAppStore((s) => s.setDownloadsOpen)
  const qc = useQueryClient()
  const fileRef = useRef<HTMLInputElement>(null)

  const [showAdd, setShowAdd] = useState(false)
  const [showQbPrefs, setShowQbPrefs] = useState(false)
  const [magnet, setMagnet] = useState('')
  const [catPath, setCatPath] = useState('tv')
  const [torFile, setTorFile] = useState<{ name: string; b64: string } | null>(null)
  const [filter, setFilter] = useState<'all' | 'downloading' | 'paused' | 'error' | 'done'>('all')
  const [filesTarget, setFilesTarget] = useState<{ url: string; title: string; isExistingQb: boolean } | null>(null)
  const [delJobTarget, setDelJobTarget] = useState<{ hash: string; name: string } | null>(null)
  // 展开全文的任务（手机端没有 hover，长名字只能靠点击展开）
  const [openNames, setOpenNames] = useState<Record<string, boolean>>({})

  const jobsQ = useQuery({
    queryKey: ['jobs'],
    queryFn: api.jobs,
    enabled: open,
    refetchInterval: open ? 3000 : false,
    refetchIntervalInBackground: false,
  })
  // Real-time numeric total speeds from brush/status.qb
  const stQ = useQuery({
    queryKey: ['brush-status'],
    queryFn: api.brushStatus,
    enabled: open,
    refetchInterval: open ? 4000 : false,
    refetchIntervalInBackground: false,
  })

  const actMut = useMutation({
    mutationFn: ({ hash, action }: { hash: string; action: 'pause' | 'resume' | 'delete' | 'force' | 'top' }) =>
      api.taskAction(hash, action),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '操作失败')
      toast.success(res.msg || '操作已发送')
      qc.invalidateQueries({ queryKey: ['jobs'] })
      qc.invalidateQueries({ queryKey: ['subs'] })
      qc.invalidateQueries({ queryKey: ['sub-status'] })
      qc.invalidateQueries({ queryKey: ['sub-local'] })
    },
    onError: (err: Error) => toast.error(err.message || '操作失败'),
  })

  const addMut = useMutation({
    mutationFn: () => {
      const { cat_key, cat_path } = splitCategoryPath(catPath)
      return api.addDownload({
        url: torFile ? undefined : magnet.trim(),
        torrent_b64: torFile?.b64,
        filename: torFile?.name,
        cat_key,
        cat_path,
      })
    },
    onSuccess: (res) => {
      if (res.ok === false) {
        if (res.code === 'ratio_guard_blocked') {
          useAppStore.getState().setRatioGuardBlock({
            ratio: Number(res.ratio ?? 0),
            minRatio: Number(res.min_ratio ?? 0.3),
            title: torFile?.name || magnet.trim(),
            error: res.error,
          })
          return
        }
        return toast.error(res.error || '添加失败')
      }
      toast.success(res.message || res.msg || '已推送到 qBittorrent')
      setMagnet('')
      setTorFile(null)
      setShowAdd(false)
      qc.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (err: Error) => toast.error(err.message || '推送下载失败'),
  })

  const onFilePick = (file?: File) => {
    if (!file) return
    const reader = new FileReader()
    reader.onload = () => {
      const res = String(reader.result || '')
      const b64 = res.includes(',') ? res.split(',', 2)[1] : res
      setTorFile({ name: file.name, b64 })
      setMagnet('')
    }
    reader.readAsDataURL(file)
  }

  const rawList: JobItem[] = jobsQ.data?.jobs || jobsQ.data?.items || []
  const dlTotal = stQ.data?.qb?.dl_speed || 0
  const upTotal = stQ.data?.qb?.up_speed || 0

  const cntError = rawList.filter(isErrorJob).length
  const cntPaused = rawList.filter((j) => !isErrorJob(j) && isPausedJob(j)).length
  const cntDone = rawList.filter((j) => !isErrorJob(j) && !isPausedJob(j) && isDoneJob(j)).length
  const cntDownloading = rawList.filter((j) => !isErrorJob(j) && !isPausedJob(j) && !isDoneJob(j)).length

  const filtered = rawList.filter((j) => {
    if (filter === 'error') return isErrorJob(j)
    if (filter === 'paused') return !isErrorJob(j) && isPausedJob(j)
    if (filter === 'done') return !isErrorJob(j) && !isPausedJob(j) && isDoneJob(j)
    if (filter === 'downloading') return !isErrorJob(j) && !isPausedJob(j) && !isDoneJob(j)
    return true
  })

  return (
    <>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent
          title="下载与传输队列"
          description={`实时同步 qBittorrent · ${rawList.length} 个任务`}
        >
          <div className="flex flex-col gap-3 p-4">
            {/* Real-time qB Speed summary */}
            <div className="grid grid-cols-2 gap-2.5">
              <div className="rounded-xl border border-white/[0.07] bg-white/[0.03] px-3.5 py-2.5">
                <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                  <ArrowDown className="h-3.5 w-3.5 text-blue-400" />
                  <span>qB 实时下载</span>
                </div>
                <div className="tnum mt-1 text-base font-semibold text-white">{fmtSpeed(dlTotal)}</div>
              </div>
              <div className="rounded-xl border border-white/[0.07] bg-white/[0.03] px-3.5 py-2.5">
                <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                  <ArrowUp className="h-3.5 w-3.5 text-emerald-400" />
                  <span>qB 实时上传</span>
                </div>
                <div className="tnum mt-1 text-base font-semibold text-emerald-300">{fmtSpeed(upTotal)}</div>
              </div>
            </div>

            {/* Collapsible qB Speed & Concurrency Quick Settings */}
            <div className="rounded-xl border border-white/[0.08] bg-white/[0.02]">
              <button
                type="button"
                onClick={() => setShowQbPrefs((v) => !v)}
                className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-slate-200 hover:text-white cursor-pointer"
              >
                <span className="flex items-center gap-2">
                  <Sliders className="h-3.5 w-3.5 text-emerald-400" />
                  qB 限速与并发设置
                </span>
                {showQbPrefs ? <ChevronUp className="h-3.5 w-3.5 text-slate-400" /> : <ChevronDown className="h-3.5 w-3.5 text-slate-400" />}
              </button>
              {showQbPrefs && (
                <div className="border-t border-white/[0.07] p-2.5">
                  <QbSettingsCard compact />
                </div>
              )}
            </div>

            {/* Collapsible manual magnet / torrent add */}
            <div className="rounded-xl border border-white/[0.08] bg-white/[0.02]">
              <button
                type="button"
                onClick={() => setShowAdd((v) => !v)}
                className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-slate-200 hover:text-white cursor-pointer"
              >
                <span className="flex items-center gap-2">
                  <Plus className="h-3.5 w-3.5 text-blue-400" />
                  手动添加磁力 / 上传种子文件
                </span>
                {showAdd ? <ChevronUp className="h-3.5 w-3.5 text-slate-400" /> : <ChevronDown className="h-3.5 w-3.5 text-slate-400" />}
              </button>
              {showAdd && (
                <form
                  onSubmit={(e) => {
                    e.preventDefault()
                    if (!torFile && !magnet.trim()) return toast.warning('请粘贴磁力链接或选择 .torrent 文件')
                    addMut.mutate()
                  }}
                  className="flex flex-col gap-2.5 border-t border-white/[0.07] p-3.5"
                >
                  <Input
                    value={magnet}
                    onChange={(e) => {
                      setMagnet(e.target.value)
                      if (e.target.value) setTorFile(null)
                    }}
                    placeholder="magnet:?xt=urn:btih:... 或种子链接"
                    className="h-9 text-xs"
                  />
                  <div className="flex items-center gap-2">
                    <input
                      ref={fileRef}
                      type="file"
                      accept=".torrent,application/x-bittorrent"
                      className="hidden"
                      onChange={(e) => onFilePick(e.target.files?.[0])}
                    />
                    <Button type="button" size="xs" variant="secondary" onClick={() => fileRef.current?.click()}>
                      <FileUp className="h-3.5 w-3.5" />
                      选 .torrent 文件
                    </Button>
                    <span className="truncate text-[11px] text-slate-400">
                      {torFile ? `已选：${torFile.name}` : '或粘贴上方磁力链接'}
                    </span>
                  </div>
                  <CategoryPicker value={catPath} onChange={setCatPath} compact />
                  <Button type="submit" size="sm" disabled={addMut.isPending}>
                    <Download className="h-3.5 w-3.5" />
                    {addMut.isPending ? '推送中…' : '开始下载'}
                  </Button>
                </form>
              )}
            </div>

            {/* Full qB State Filter Pills */}
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  ['all', `全部 ${rawList.length}`],
                  ['downloading', `下载中 ${cntDownloading}`],
                  ['paused', `已暂停 ${cntPaused}`],
                  ...(cntError > 0 ? ([['error', `出错 ${cntError}`]] as const) : []),
                  ['done', `已完成 ${cntDone}`],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setFilter(key)}
                  className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                    filter === key
                      ? key === 'error'
                        ? 'bg-red-500/25 text-red-200 border border-red-400/40'
                        : 'bg-blue-500/20 text-blue-300 border border-blue-400/35'
                      : 'bg-white/[0.04] text-slate-400 border border-transparent hover:text-slate-200'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            {/* Task list */}
            {jobsQ.isLoading ? (
              <div className="flex flex-col gap-2.5">
                <Skeleton className="h-24 w-full" />
                <Skeleton className="h-24 w-full" />
              </div>
            ) : filtered.length === 0 ? (
              <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-white/[0.08] py-12 text-center">
                <Download className="h-8 w-8 text-slate-600" />
                <p className="mt-2.5 text-sm text-slate-400">当前状态下暂无任务</p>
              </div>
            ) : (
              <div className="flex flex-col gap-2.5 pb-6">
                {filtered.map((job) => {
                  const pct = jobProgressPct(job)
                  const paused = isPausedJob(job)
                  const err = isErrorJob(job)
                  const done = isDoneJob(job)
                  const checking = isCheckingJob(job)
                  const rawLbl = job.raw_state ? qbStateLabel(job.raw_state) : ''
                  const stateText = job.state || rawLbl || '未知'
                  const badgeVariant = err
                    ? 'danger'
                    : done
                      ? 'ok'
                      : paused
                        ? 'muted'
                        : checking
                          ? 'warn'
                          : 'primary'
                  const speedStr = jobSpeedText(job.dlspeed)
                  const showSpeed = speedStr && speedStr !== '0 B/s'

                  return (
                    <div
                      key={job.hash}
                      className={`rounded-xl border p-3.5 transition-colors ${
                        err
                          ? 'border-red-500/35 bg-red-500/[0.06]'
                          : 'border-white/[0.07] bg-[#141926]/80 hover:border-white/[0.14]'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          {/* 默认两行；点一下整名展开（break-all 保证长种子名不溢出） */}
                          <p
                            onClick={() => setOpenNames((m) => ({ ...m, [job.hash]: !m[job.hash] }))}
                            title={job.name}
                            className={`text-xs font-medium leading-relaxed text-slate-100 cursor-pointer ${
                              openNames[job.hash] ? 'break-all' : 'line-clamp-2'
                            }`}
                          >
                            {job.name}
                          </p>
                          {!openNames[job.hash] && (job.name || '').length > 28 && (
                            <span className="text-[10px] text-blue-400/70">点名字看全文</span>
                          )}
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10.5px] text-slate-500">
                            {job.cat_key && <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-slate-300">{job.cat_key}</span>}
                            {job.topup && job.want != null && job.total != null && (
                              <span className="tnum text-blue-300">
                                选集 {job.want_done ?? 0}/{job.want}（共 {job.total} 文件）
                              </span>
                            )}
                          </div>
                        </div>
                        <Badge variant={badgeVariant} className="shrink-0">
                          {err && <AlertTriangle className="h-3 w-3" />}
                          {stateText}
                        </Badge>
                      </div>

                      {/* Accurate 0..100 progress bar */}
                      <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-white/[0.07]">
                        <div
                          className={`h-full rounded-full transition-all duration-500 ${
                            err
                              ? 'bg-red-500'
                              : done
                                ? 'bg-emerald-500'
                                : paused
                                  ? 'bg-amber-400/70'
                                  : 'bg-blue-500'
                          }`}
                          style={{ width: `${pct}%` }}
                        />
                      </div>

                      <div className="tnum mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-slate-100">{pct.toFixed(done ? 0 : 1)}%</span>
                          <span>{jobSizeText(job.size)}</span>
                          {!done && !paused && job.eta > 0 && job.eta < 8640000 && <span>剩 {fmtEta(job.eta)}</span>}
                        </div>
                        <div className="flex items-center gap-2">
                          {showSpeed && <span className="text-blue-300">↓ {speedStr}</span>}
                          {job.raw_state && <span className="font-mono text-[10px] text-slate-500">{job.raw_state}</span>}
                        </div>
                      </div>

                      {/* qB-aligned Action Bar */}
                      <div className="mt-2.5 flex flex-wrap items-center gap-1 border-t border-white/[0.06] pt-2.5">
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => openStreamPlayer(job.hash)}
                          className="text-blue-300"
                        >
                          <Tv className="h-3 w-3" />
                          边下边播
                        </Button>

                        {err ? (
                          <Button
                            variant="secondary"
                            size="xs"
                            className="text-amber-300"
                            disabled={actMut.isPending}
                            onClick={() => actMut.mutate({ hash: job.hash, action: 'force' })}
                          >
                            <RotateCcw className="h-3 w-3" />
                            强制重试
                          </Button>
                        ) : (
                          <Button
                            variant="ghost"
                            size="xs"
                            disabled={actMut.isPending}
                            onClick={() =>
                              actMut.mutate({ hash: job.hash, action: paused ? 'resume' : 'pause' })
                            }
                          >
                            {paused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
                            {paused ? '继续' : '暂停'}
                          </Button>
                        )}

                        {!done && (
                          <>
                            <Button
                              variant="ghost"
                              size="xs"
                              title="置顶并跳过排队限制强制下载"
                              disabled={actMut.isPending}
                              onClick={() => actMut.mutate({ hash: job.hash, action: 'top' })}
                            >
                              <Zap className="h-3 w-3 text-amber-400" />
                              强制/插队
                            </Button>
                            <Button
                              variant="ghost"
                              size="xs"
                              title="选择/调整此种子内要下载的文件"
                              onClick={() =>
                                setFilesTarget({
                                  url: `qbtorrent:${job.hash}`,
                                  title: job.name,
                                  isExistingQb: true,
                                })
                              }
                            >
                              <ListChecks className="h-3 w-3" />
                              选文件
                            </Button>
                          </>
                        )}

                        <div className="flex-1" />
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          className="text-slate-400 hover:text-red-300 hover:bg-red-500/10"
                          title="彻底删除任务（同步清理种子、下载文件与媒体库硬链接）"
                          onClick={() => setDelJobTarget({ hash: job.hash, name: job.name })}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </SheetContent>
      </Sheet>

      <TorrentFilesModal target={filesTarget} onClose={() => setFilesTarget(null)} />

      <ConfirmDialog
        open={!!delJobTarget}
        onOpenChange={(o) => {
          if (!o) setDelJobTarget(null)
        }}
        title="彻底删除下载任务"
        description={
          delJobTarget
            ? `确认彻底删除「${delJobTarget.name}」？将同步清理 qB 种子、下载文件与媒体库硬链接（不可撤销）。`
            : ''
        }
        tone="danger"
        icon={<Trash2 className="h-5 w-5 text-red-400" />}
        confirmLabel="确认删除"
        pending={actMut.isPending}
        onConfirm={() => {
          if (!delJobTarget) return
          const h = delJobTarget.hash
          setDelJobTarget(null)
          actMut.mutate({ hash: h, action: 'delete' })
        }}
      />
    </>
  )
}
