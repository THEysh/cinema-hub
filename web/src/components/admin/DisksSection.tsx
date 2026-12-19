import { useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  Copy,
  Edit3,
  HardDrive,
  Lock,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Stethoscope,
  Thermometer,
  Trash2,
  Unlock,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, type DiskItem, type SmartDisk } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { ModalShell } from '@/components/ui/ModalShell'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'

export function DisksSection() {
  const qc = useQueryClient()
  const [editOpen, setEditOpen] = useState(false)
  const [editId, setEditId] = useState<string | null>(null)
  const [hostPath, setHostPath] = useState('')
  const [label, setLabel] = useState('')
  const [rmId, setRmId] = useState<string | null>(null)
  const [roConfirmId, setRoConfirmId] = useState<string | null>(null)
  const [rmPurge, setRmPurge] = useState(false)
  const [showDoctor, setShowDoctor] = useState(false)

  const disksQ = useQuery({ queryKey: ['disks'], queryFn: api.disks, staleTime: 15_000 })
  const smartQ = useQuery({ queryKey: ['smart'], queryFn: api.smart, staleTime: 30_000 })
  const doctorQ = useQuery({
    queryKey: ['doctor'],
    queryFn: () => api.doctor(false),
    enabled: showDoctor,
    staleTime: 30_000,
  })
  const impactQ = useQuery({
    queryKey: ['disk-impact', rmId],
    queryFn: () => api.diskImpact(rmId!),
    enabled: !!rmId,
  })

  const refreshDisks = () => qc.invalidateQueries({ queryKey: ['disks'] })
  const refreshSmart = () => qc.invalidateQueries({ queryKey: ['smart'] })

  const ackMut = useMutation({
    mutationFn: (deviceId: string) => api.smartAck(deviceId),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '标记失败')
      toast.success('已标记为已处理')
      refreshSmart()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const defMut = useMutation({
    mutationFn: (disk: string) => api.diskDefault(disk),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '切换失败')
      toast.success(r.msg || '默认下载盘已更新')
      refreshDisks()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const modeMut = useMutation({
    mutationFn: ({ id, mode }: { id: string; mode: 'rw' | 'ro' }) => api.diskUpdate({ id, mode }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '切换失败')
      toast.success(r.msg || '模式已切换')
      refreshDisks()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const editingDisk = editId ? (disksQ.data?.disks || []).find((d) => d.id === editId) : undefined
  const editingPathLocked = Boolean(
    editingDisk &&
      editingDisk.online &&
      editingDisk.host_root &&
      !['./data', 'data'].includes(editingDisk.host_root.trim().replace(/\\/g, '/').replace(/\/+$/, '')) &&
      !editingDisk.pending_action,
  )

  const saveMut = useMutation({
    mutationFn: () =>
      editId
        ? api.diskUpdate(
            editingPathLocked
              ? { id: editId, label: label.trim() }
              : { id: editId, host_path: hostPath.trim(), label: label.trim() },
          )
        : api.diskAdd({ host_path: hostPath.trim(), label: label.trim() }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '保存失败')
      toast.success(r.msg || '配置已保存')
      setEditOpen(false)
      refreshDisks()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const rmMut = useMutation({
    mutationFn: () => api.diskRemove({ id: rmId!, purge_records: rmPurge, delete_qb: rmPurge }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '移除失败')
      toast.success(r.msg || '已标记移除磁盘')
      setRmId(null)
      setRmPurge(false)
      refreshDisks()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const revertMut = useMutation({
    mutationFn: api.diskRevert,
    onSuccess: (r) => {
      toast.success(r.msg || '已撤销未生效更改')
      refreshDisks()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const disks: DiskItem[] = disksQ.data?.disks || []
  const pendDisks = disksQ.data?.pending_disks || []
  const mediaDef = disksQ.data?.media_default || 'auto'
  const smartDisks = smartQ.data?.disks || []
  const volumes = smartQ.data?.volumes || []

  const smartByDrv: Record<string, SmartDisk> = {}
  for (const s of smartDisks) {
    for (const p of (s.drive || '').split(',')) {
      const k = p.replace(':', '').trim().toUpperCase()
      if (k) smartByDrv[k] = s
    }
  }
  const smartAlerts = smartDisks.filter((s) => s.level === 'crit' || s.level === 'alert')
  const smartWarns = smartDisks.filter((s) => s.level === 'warn')
  const writableCnt = disks.filter((d) => d.writable !== false && d.pending_action !== 'remove').length

  const openModal = (dk?: DiskItem | { id: string; host_path?: string; label?: string }) => {
    if (dk) {
      setEditId(dk.id)
      const hp = ('pending_host_path' in dk && dk.pending_host_path) || ('host_root' in dk && dk.host_root) || ('host_path' in dk && dk.host_path) || ''
      setHostPath(hp.replace(/\\/g, '/'))
      setLabel(dk.label || '')
    } else {
      setEditId(null)
      setHostPath('')
      setLabel('')
    }
    setEditOpen(true)
  }

  const usedDrives = new Set(
    [...disks, ...pendDisks]
      .filter((x) => (!editId || x.id !== editId) && (!('pending_action' in x) || x.pending_action !== 'remove'))
      .map((x) => {
        const hp = ('host_root' in x && x.host_root) || ('host_path' in x && x.host_path) || ''
        return hp.length >= 2 && hp[1] === ':' ? hp[0].toUpperCase() : ''
      })
      .filter(Boolean),
  )

  return (
    <div className="space-y-5">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="default">
            选盘策略：{mediaDef === 'auto' ? '自动（空盘优先）' : `手动固定 ${mediaDef.toUpperCase()}`}
          </Badge>
          {mediaDef !== 'auto' && disks.length > 1 && (
            <Button size="xs" variant="ghost" onClick={() => defMut.mutate('auto')}>
              切回自动选盘
            </Button>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => openModal()}>
            <Plus className="h-4 w-4" />
            添加磁盘
          </Button>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              setShowDoctor((v) => !v)
              if (showDoctor) qc.fetchQuery({ queryKey: ['doctor'], queryFn: () => api.doctor(true) })
            }}
          >
            <Stethoscope className="h-3.5 w-3.5" />
            {showDoctor ? '刷新系统体检' : '系统体检'}
          </Button>
        </div>
      </div>

      {/* SMART Alert Banner */}
      {smartAlerts.length > 0 && (
        <div className="rounded-2xl border border-red-500/40 bg-red-500/10 p-4 text-xs leading-relaxed text-red-100">
          <div className="flex items-center gap-2 font-semibold text-red-200">
            <ShieldAlert className="h-4 w-4" />
            宿主机硬盘健康告警（巡检时间 {smartQ.data?.iso || '—'}）
          </div>
          <ul className="mt-2 space-y-1.5">
            {smartAlerts.map((a) => (
              <li key={a.device_id} className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  <b>{a.drive || a.name}</b>：
                  {a.temp != null ? ` 温度 ${a.temp}℃` : ''}
                  {a.read_err_unc > 0 ? ` · 不可纠正读错 ${a.read_err_unc}${a.err_delta > 0 ? `（新增 ${a.err_delta}）` : ''}` : ''}
                  {a.health !== 'Healthy' ? ` · 状态 ${a.health}` : ''}
                  {a.level === 'alert' ? ` · 处理：停 Docker 和 qB → chkdsk ${a.drive} /r /x（全盘扫+标坏簇+修文件系统结构，4 小时以上）→ 完成后点右侧「标记已处理」` : ''}
                </span>
                {a.level === 'alert' && (
                  <Button
                    size="xs"
                    variant="secondary"
                    disabled={ackMut.isPending}
                    className="shrink-0 border border-red-400/50 bg-red-500/25 text-red-50 hover:bg-red-500/40"
                    onClick={() => ackMut.mutate(a.device_id)}
                  >
                    <Check className="h-3 w-3" />
                    标记已处理
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* SMART Temp Warn Banner */}
      {smartWarns.length > 0 && (
        <div className="rounded-2xl border border-amber-500/45 bg-amber-500/10 p-4 text-xs leading-relaxed text-amber-100">
          <div className="flex items-center gap-2 font-semibold text-amber-200">
            <Thermometer className="h-4 w-4" />
            宿主机硬盘温度提醒（巡检时间 {smartQ.data?.iso || '—'}）
          </div>
          <ul className="mt-2 space-y-1">
            {smartWarns.map((a) => (
              <li key={a.device_id}>
                <b>{a.drive || a.name}</b>：温度 {a.temp}℃
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Pending Restart Banner */}
      {disksQ.data?.pending_restart && (disksQ.data.pending_changes || []).length > 0 && (
        <div className="rounded-2xl border border-amber-500/45 bg-amber-500/10 p-4 text-xs text-amber-100 space-y-2.5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1.5">
              <div className="flex items-center gap-2 font-semibold text-amber-200">
                <AlertTriangle className="h-4 w-4" />
                磁盘挂载配置已修改，等待重启容器生效
              </div>
              <ul className="list-disc pl-5 space-y-0.5 text-amber-100/90">
                {disksQ.data.pending_changes!.map((c, i) => (
                  <li key={i}>{c}</li>
                ))}
              </ul>
              <p className="text-amber-200/80">
                请在宿主机项目目录双击 <code className="rounded bg-black/40 px-1.5 py-0.5 text-white">apply-disks.bat</code> 自动建目录、生成挂载、重启容器并同步 Jellyfin。
              </p>
            </div>
            <div className="flex items-center gap-2">
              <Button
                size="xs"
                onClick={async () => {
                  const cmd = disksQ.data?.apply_cmd || '.\\apply-disks.bat'
                  try {
                    await navigator.clipboard.writeText(cmd)
                    toast.success(`已复制：${cmd}`)
                  } catch {
                    toast.info(cmd)
                  }
                }}
              >
                <Copy className="h-3.5 w-3.5" />
                复制命令
              </Button>
              <Button size="xs" variant="secondary" disabled={revertMut.isPending} onClick={() => revertMut.mutate()}>
                <RotateCcw className="h-3.5 w-3.5" />
                撤销更改
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Disk Cards */}
      {disksQ.isLoading ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <Skeleton className="h-44" />
          <Skeleton className="h-44" />
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {disks.map((dk) => {
            const drv = (dk.drive || '').toUpperCase()
            const sm = drv ? smartByDrv[drv] : undefined
            const vol = volumes.find((v) => v.letter.toUpperCase() === drv)
            const totalGb = vol?.total_gb || 0
            const usedPct = totalGb > 0 ? Math.min(100, Math.max(0, ((totalGb - dk.free_gb) / totalGb) * 100)) : 0
            const isRo = dk.mode === 'ro' || dk.writable === false
            const isDef = mediaDef === dk.id
            const pa = dk.pending_action || ''

            return (
              <div
                key={dk.id}
                className={cn(
                  'rounded-2xl border bg-[#111520]/90 p-5 shadow-lg shadow-black/25 space-y-3.5 transition-all',
                  pa === 'remove'
                    ? 'border-dashed border-red-500/50 opacity-75'
                    : isRo
                      ? 'border-amber-500/40'
                      : isDef
                        ? 'border-blue-500/50 shadow-blue-950/30'
                        : 'border-white/[0.08]',
                )}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <HardDrive className="h-4 w-4 text-blue-400 shrink-0" />
                      <h3 className="text-base font-semibold text-white">
                        {dk.label} {drv ? `(${drv}:)` : ''}
                      </h3>
                      {dk.primary && <Badge variant="primary">主盘</Badge>}
                      {isRo && <Badge variant="warn">已停写</Badge>}
                      {pa === 'remove' && <Badge variant="danger">待重启卸载</Badge>}
                      {pa === 'path_change' && <Badge variant="warn">路径将切换 → {dk.pending_host_path}</Badge>}
                    </div>
                    <p className="mt-1 font-mono text-[11px] text-slate-500 truncate">
                      容器 {dk.root} · 宿主 {dk.host_root || '—'}
                    </p>
                  </div>
                  <span className={cn('tnum text-sm font-semibold shrink-0', dk.online ? 'text-emerald-400' : 'text-red-400')}>
                    {dk.online ? `可用 ${dk.free_gb} GB` : '离线'}
                  </span>
                </div>

                {/* Capacity Bar */}
                {totalGb > 0 && (
                  <div className="space-y-1">
                    <div className="h-2 w-full overflow-hidden rounded-full bg-white/[0.07]">
                      <div
                        className={cn(
                          'h-full rounded-full transition-all',
                          usedPct > 90 ? 'bg-red-500' : usedPct > 75 ? 'bg-amber-500' : 'bg-blue-500',
                        )}
                        style={{ width: `${usedPct}%` }}
                      />
                    </div>
                    <div className="tnum flex justify-between text-[11px] text-slate-500">
                      <span>已用 {(totalGb - dk.free_gb).toFixed(1)} GB ({usedPct.toFixed(0)}%)</span>
                      <span>总容量 {totalGb.toFixed(0)} GB</span>
                    </div>
                  </div>
                )}

                {/* SMART Telemetry */}
                <div className="flex flex-wrap items-center gap-1.5">
                  {sm?.temp != null && (
                    <Badge
                      variant={sm.temp >= 60 ? 'danger' : sm.temp >= 55 ? 'warn' : 'ok'}
                      className="tnum"
                    >
                      <Thermometer className="h-3 w-3" />
                      {sm.temp}℃
                    </Badge>
                  )}
                  {sm && (
                    <Badge
                      variant={sm.level === 'crit' || sm.level === 'alert' ? 'danger' : 'ok'}
                      className="tnum"
                    >
                      <ShieldCheck className="h-3 w-3" />
                      {sm.level === 'crit' || sm.level === 'alert'
                        ? `不可纠正读错 ${sm.read_err_unc}${sm.err_delta > 0 ? `（+${sm.err_delta}）` : ''}`
                        : sm.level === 'handled'
                          ? `已处理 · ${sm.read_err_unc} 坏扇区`
                          : 'SMART 正常'}
                    </Badge>
                  )}
                  {sm && sm.level === 'alert' && (
                    <Button
                      size="xs"
                      variant="secondary"
                      disabled={ackMut.isPending}
                      className="border border-red-400/50 bg-red-500/20 text-red-100 hover:bg-red-500/35"
                      onClick={() => ackMut.mutate(sm.device_id)}
                    >
                      <Check className="h-3 w-3" />
                      标记已处理
                    </Button>
                  )}
                  {sm && sm.power_on_hours > 0 && (
                    <Badge variant="muted" className="tnum">
                      通电 {Math.round(sm.power_on_hours / 24)} 天
                    </Badge>
                  )}
                </div>

                {/* Actions */}
                <div className="flex flex-wrap items-center gap-1.5 border-t border-white/[0.07] pt-3">
                  {pa !== 'remove' ? (
                    <>
                      {!isRo && writableCnt > 1 && (
                        isDef ? (
                          <Badge variant="ok" className="py-1">
                            <Check className="h-3 w-3" />
                            当前默认盘
                          </Badge>
                        ) : (
                          <Button size="xs" variant="secondary" onClick={() => defMut.mutate(dk.id)}>
                            设为默认盘
                          </Button>
                        )
                      )}
                      {isRo ? (
                        <Button size="xs" variant="secondary" onClick={() => modeMut.mutate({ id: dk.id, mode: 'rw' })}>
                          <Unlock className="h-3 w-3" />
                          恢复写入
                        </Button>
                      ) : writableCnt > 1 ? (
                        <Button
                          size="xs"
                          variant="ghost"
                          onClick={() => setRoConfirmId(dk.id)}
                        >
                          <Lock className="h-3 w-3" />
                          停止写入
                        </Button>
                      ) : null}
                      <Button size="xs" variant="ghost" onClick={() => openModal(dk)}>
                        <Edit3 className="h-3 w-3" />
                        编辑 / 换路径
                      </Button>
                      {!dk.primary && (
                        <Button size="xs" variant="danger" onClick={() => setRmId(dk.id)}>
                          <Trash2 className="h-3 w-3" />
                          移除磁盘
                        </Button>
                      )}
                    </>
                  ) : (
                    <Button size="xs" variant="secondary" onClick={() => revertMut.mutate()}>
                      <RotateCcw className="h-3 w-3" />
                      撤销移除
                    </Button>
                  )}
                </div>
              </div>
            )
          })}

          {/* Pending Add Cards */}
          {pendDisks.map((pd) => (
            <div
              key={pd.id}
              className="rounded-2xl border border-dashed border-amber-500/50 bg-amber-500/[0.05] p-5 space-y-3"
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <HardDrive className="h-4 w-4 text-amber-400" />
                  <h3 className="text-base font-semibold text-white">{pd.label || pd.id.toUpperCase()}</h3>
                  <Badge variant="warn">待重启挂载 · {pd.id.toUpperCase()}</Badge>
                </div>
              </div>
              <p className="font-mono text-[11px] text-slate-400">
                容器 {pd.mount} · 宿主 {pd.host_path}
              </p>
              <div className="flex items-center gap-2 pt-1">
                <Button size="xs" variant="secondary" onClick={() => openModal(pd)}>
                  编辑
                </Button>
                <Button size="xs" variant="danger" onClick={() => setRmId(pd.id)}>
                  取消添加
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* System Doctor Grid */}
      {showDoctor && (
        <section className="rounded-2xl border border-white/[0.08] bg-[#111520]/80 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Stethoscope className="h-4 w-4 text-blue-400" />
              系统体检：{doctorQ.data?.verdict || '检查中…'}
            </div>
            <Button
              size="xs"
              variant="ghost"
              onClick={() => qc.fetchQuery({ queryKey: ['doctor'], queryFn: () => api.doctor(true) })}
            >
              <RefreshCw className={cn('h-3.5 w-3.5', doctorQ.isFetching && 'animate-spin')} />
              重测
            </Button>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {(doctorQ.data?.rows || []).map((r, i) => (
              <div
                key={i}
                className="flex items-start gap-2 rounded-xl border border-white/[0.06] bg-white/[0.025] p-3 text-xs"
              >
                <Badge
                  variant={r.level === 'fail' ? 'danger' : r.level === 'warn' ? 'warn' : 'ok'}
                  className="shrink-0"
                >
                  {r.level === 'fail' ? '异常' : r.level === 'warn' ? '提醒' : '正常'}
                </Badge>
                <div className="min-w-0">
                  <p className="font-medium text-slate-100">{r.label}</p>
                  <p className="mt-0.5 text-[11px] text-slate-400 break-words">{r.detail}</p>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Add / Edit Disk Modal */}
      <ModalShell open={editOpen} onOpenChange={setEditOpen} maxWidthClass="md:max-w-lg">
            <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
              <DialogPrimitive.Title className="text-base font-semibold text-white">
                {editId ? `编辑磁盘 ${editId.toUpperCase()}` : '添加新磁盘'}
              </DialogPrimitive.Title>
              <DialogPrimitive.Description className="sr-only">配置宿主机磁盘挂载目录</DialogPrimitive.Description>
              <button type="button" onClick={() => setEditOpen(false)} className="text-slate-400 hover:text-white cursor-pointer">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-4 p-5 overflow-y-auto">
              {volumes.length > 0 && !editingPathLocked && (
                <div className="space-y-1.5">
                  <p className="text-xs text-slate-400">宿主机已检测到的磁盘（点选快速填入）</p>
                  <div className="flex flex-wrap gap-2">
                    {volumes.map((v) => {
                      const used = usedDrives.has(v.letter.toUpperCase())
                      return (
                        <button
                          key={v.drive}
                          type="button"
                          disabled={used}
                          onClick={() => {
                            setHostPath(`${v.letter.toUpperCase()}:/lib`)
                            if (!label.trim()) setLabel(`${v.letter.toUpperCase()}盘`)
                          }}
                          className={cn(
                            'rounded-xl border px-3 py-2 text-left text-xs transition-colors',
                            used
                              ? 'border-white/[0.06] bg-white/[0.02] text-slate-500 cursor-not-allowed'
                              : 'border-white/[0.1] bg-white/[0.04] text-slate-200 hover:border-blue-400/50 hover:bg-blue-500/10 cursor-pointer',
                          )}
                        >
                          <div className="font-semibold">
                            {v.drive} {v.label || v.fs} {used ? '（已挂）' : v.is_system ? '（系统盘）' : ''}
                          </div>
                          <div className="tnum text-[11px] text-slate-400">
                            剩 {v.free_gb}/{v.total_gb} GB{v.temp != null ? ` · ${v.temp}℃` : ''}
                          </div>
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}

              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <label className="text-xs text-slate-400">宿主机路径（如 J:/lib）</label>
                  {editingPathLocked && (
                    <span className="inline-flex items-center gap-1 text-[11px] text-slate-400">
                      <Lock className="h-3 w-3" />
                      已挂载锁定
                    </span>
                  )}
                </div>
                <Input
                  value={hostPath}
                  disabled={editingPathLocked}
                  onChange={(e) => setHostPath(e.target.value)}
                  placeholder="J:/lib"
                  className={cn(editingPathLocked && 'opacity-60 cursor-not-allowed')}
                />
                {editingPathLocked && (
                  <p className="text-[11px] text-slate-500">
                    已正式挂载的硬盘路径不可直接修改（防止误改导致做种和片库找不到文件），此处仅可安全修改显示名称。
                  </p>
                )}
              </div>
              <div className="space-y-1.5">
                <label className="text-xs text-slate-400">显示名称（可选）</label>
                <Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="例如 J盘扩展" />
              </div>
            </div>
            <div className="flex justify-end gap-2 border-t border-white/[0.08] px-5 py-3.5">
              <Button variant="ghost" onClick={() => setEditOpen(false)}>取消</Button>
              <Button disabled={saveMut.isPending || !hostPath.trim()} onClick={() => saveMut.mutate()}>
                {saveMut.isPending ? '保存中…' : '保存配置'}
              </Button>
            </div>
      </ModalShell>

      {/* Remove Disk Modal */}
      <ModalShell open={!!rmId} onOpenChange={(o) => !o && setRmId(null)} maxWidthClass="md:max-w-md">
            <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
              <DialogPrimitive.Title className="text-base font-semibold text-white">
                移除磁盘 {rmId?.toUpperCase()}
              </DialogPrimitive.Title>
              <DialogPrimitive.Description className="sr-only">确认移除磁盘的影响范围与清理策略</DialogPrimitive.Description>
              <button type="button" onClick={() => setRmId(null)} className="text-slate-400 hover:text-white cursor-pointer">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-4 p-5 text-xs overflow-y-auto">
              <div className="rounded-xl border border-white/[0.08] bg-white/[0.03] p-3.5 leading-relaxed text-slate-300">
                {impactQ.isLoading ? (
                  '正在检查该盘上的影片、种子与账本条目…'
                ) : impactQ.data ? (
                  <>
                    媒体库入库记录：<b>{impactQ.data.media_records}</b> 条 · qB 任务：<b>{impactQ.data.qb_torrents}</b> 个 · 账本条目：<b>{impactQ.data.ledger_rows}</b> 条
                  </>
                ) : (
                  '未获取到统计，仍可继续移除。'
                )}
              </div>
              <div className="space-y-2">
                <label className="flex items-start gap-2.5 rounded-xl border border-white/[0.08] p-3 cursor-pointer">
                  <input type="radio" checked={!rmPurge} onChange={() => setRmPurge(false)} className="mt-0.5" />
                  <div>
                    <div className="font-semibold text-slate-100">仅卸载（保留记录，推荐）</div>
                    <p className="mt-0.5 text-slate-400">适合拔盘检修，以后插回可无缝恢复。</p>
                  </div>
                </label>
                <label className="flex items-start gap-2.5 rounded-xl border border-red-500/35 p-3 cursor-pointer">
                  <input type="radio" checked={rmPurge} onChange={() => setRmPurge(true)} className="mt-0.5" />
                  <div>
                    <div className="font-semibold text-red-300">退役并清理该盘 qB 种子与入库记录</div>
                    <p className="mt-0.5 text-slate-400">不删除硬盘上的物理文件，只清理软件侧残留记录。</p>
                  </div>
                </label>
              </div>
            </div>
            <div className="flex justify-end gap-2 border-t border-white/[0.08] px-5 py-3.5">
              <Button variant="ghost" onClick={() => setRmId(null)}>取消</Button>
              <Button variant="danger" disabled={rmMut.isPending} onClick={() => rmMut.mutate()}>
                {rmMut.isPending ? '处理中…' : '确认移除'}
              </Button>
            </div>
      </ModalShell>

      <ConfirmDialog
        open={!!roConfirmId}
        onOpenChange={(o) => {
          if (!o) setRoConfirmId(null)
        }}
        title={`将 ${roConfirmId?.toUpperCase() || ''} 设为只读停写`}
        description="新下载任务将不再写入此盘，已入库的老片照常播放，随时可恢复写入。"
        tone="warn"
        icon={<Lock className="h-5 w-5 text-amber-400" />}
        confirmLabel="确认停写"
        pending={modeMut.isPending}
        onConfirm={() => {
          if (!roConfirmId) return
          const id = roConfirmId
          setRoConfirmId(null)
          modeMut.mutate({ id, mode: 'ro' })
        }}
      />
    </div>
  )
}
