import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Edit3,
  FolderOpen,
  HardDrive,
  Loader2,
  Plus,
  RotateCcw,
  Trash2,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, type DiskItem } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'

interface DiskRootsPanelProps {
  /** Optional form values + setters for the collapsed advanced container sub-directory overrides */
  form?: Record<string, string>
  onChangeField?: (key: string, val: string) => void
  onOpenDirPicker?: (key: string, title: string) => void
  compact?: boolean
}

function suggestSafeDrivePath(raw: string): string | null {
  const m = raw.trim().replace(/\\/g, '/').match(/^([A-Za-z]):\/?$/)
  if (!m) return null
  return `${m[1].toUpperCase()}:/cinema-hub`
}

function driveLetterOf(raw?: string): string {
  const m = (raw || '').trim().match(/^([A-Za-z]):/)
  return m ? m[1].toUpperCase() : ''
}

export function DiskRootsPanel({
  form,
  onChangeField,
  onOpenDirPicker,
  compact = false,
}: DiskRootsPanelProps) {
  const qc = useQueryClient()
  const disksQ = useQuery({ queryKey: ['disks'], queryFn: api.disks, staleTime: 15_000 })
  const smartQ = useQuery({ queryKey: ['smart'], queryFn: api.smart, staleTime: 60_000 })

  const [newPath, setNewPath] = useState('')
  const [newLabel, setNewLabel] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editPath, setEditPath] = useState('')
  const [editLabel, setEditLabel] = useState('')
  const [showAdvanced, setShowAdvanced] = useState(false)

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['disks'] })
    void qc.invalidateQueries({ queryKey: ['settings'] })
  }

  const addMut = useMutation({
    mutationFn: () => api.diskAdd({ host_path: newPath.trim(), label: newLabel.trim() }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '添加硬盘失败')
      toast.success(r.msg || '已添加硬盘根目录')
      setNewPath('')
      setNewLabel('')
      refresh()
    },
    onError: (e: Error) => toast.error(e.message || '添加硬盘失败'),
  })

  const updateMut = useMutation({
    mutationFn: () =>
      api.diskUpdate({
        id: editingId!,
        host_path: editPath.trim(),
        label: editLabel.trim(),
      }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '保存硬盘路径失败')
      toast.success(r.msg || '硬盘根目录已更新')
      setEditingId(null)
      refresh()
    },
    onError: (e: Error) => toast.error(e.message || '保存硬盘路径失败'),
  })

  const removeMut = useMutation({
    mutationFn: (id: string) => api.diskRemove({ id, purge_records: false, delete_qb: false }),
    onSuccess: (r) => {
      if (!r.ok) return toast.error(r.error || '移除失败')
      toast.success(r.msg || '已标记移除该硬盘')
      refresh()
    },
    onError: (e: Error) => toast.error(e.message || '移除失败'),
  })

  const revertMut = useMutation({
    mutationFn: api.diskRevert,
    onSuccess: (r) => {
      toast.success(r.msg || '已撤销未生效的磁盘更改')
      refresh()
    },
    onError: (e: Error) => toast.error(e.message || '撤销失败'),
  })

  const disks: DiskItem[] = disksQ.data?.disks || []
  const pendingDisks = disksQ.data?.pending_disks || []
  const pendingRestart = Boolean(disksQ.data?.pending_restart)
  const applyCmd = disksQ.data?.apply_cmd || 'apply-disks.bat'
  const hostVolumes = (smartQ.data?.volumes || []).filter((v) => !v.is_system)

  // 已占用的物理盘符（禁止重复添加同一块物理硬盘，避免双倍计容/跨挂载失效硬链接）
  const usedDrives: Record<string, { id: string; path: string }> = {}
  for (const d of disks) {
    const p = d.pending_host_path || d.host_root || ''
    const drv = driveLetterOf(p) || (d.drive || '').replace(/[:\\/]+$/, '').toUpperCase()
    if (drv && !usedDrives[drv]) usedDrives[drv] = { id: d.id, path: p }
  }
  for (const pd of pendingDisks) {
    const drv = driveLetterOf(pd.host_path)
    if (drv && !usedDrives[drv]) usedDrives[drv] = { id: pd.id, path: pd.host_path }
  }

  const newPathDrive = driveLetterOf(newPath)
  const duplicateDriveHit = newPathDrive ? usedDrives[newPathDrive] : undefined

  const bareDriveSuggestion = suggestSafeDrivePath(newPath)
  const editBareSuggestion = suggestSafeDrivePath(editPath)

  const copyCmd = async (txt: string) => {
    try {
      await navigator.clipboard.writeText(txt)
      toast.success('已复制应用命令')
    } catch {
      toast.info(txt)
    }
  }

  const startEdit = (d: DiskItem) => {
    setEditingId(d.id)
    setEditPath(d.pending_host_path || d.host_root || '')
    setEditLabel(d.label || '')
  }

  return (
    <div className="space-y-3.5">
      {/* Default directory convention banner */}
      <div className="rounded-xl border border-blue-500/20 bg-blue-500/[0.08] p-3 text-xs text-blue-100/90 space-y-1.5">
        <div className="font-medium text-blue-200">
          只需指定 1 块或多块硬盘根目录（例如 <code className="text-white">H:/lib</code>、<code className="text-white">F:/pt-finder</code> 或 <code className="text-white">/volume1/media</code>）
        </div>
        <p className="text-[11px] text-blue-200/75 leading-relaxed">
          子目录均保持默认自动创建，无需手动配置：<code className="text-blue-100">downloads/</code>（下载）、
          <code className="text-blue-100">media/movies/</code>（电影）、
          <code className="text-blue-100">media/tv/</code>（剧集）、
          <code className="text-blue-100">media/adult/</code>（成人区）、
          <code className="text-blue-100">.seed_vault/</code>（保种锚点）。
        </p>
      </div>

      {/* Pending restart apply notice */}
      {pendingRestart && (
        <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 space-y-2 text-xs text-amber-100">
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              <div>
                <div className="font-semibold text-amber-200">硬盘挂载变更已保存，需在宿主机生效</div>
                <p className="mt-0.5 text-[11px] text-amber-200/80">
                  Windows 请在项目根目录双击运行 <code className="text-white">{applyCmd}</code>；Linux/NAS 请在编排中更新对应挂载卷并执行 <code className="text-white">docker compose up -d</code>。
                </p>
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <Button size="xs" variant="secondary" onClick={() => void copyCmd(applyCmd)}>
                <Copy className="h-3 w-3" />
                复制
              </Button>
              <Button
                size="xs"
                variant="ghost"
                disabled={revertMut.isPending}
                onClick={() => revertMut.mutate()}
                title="撤销未生效的磁盘修改"
              >
                <RotateCcw className="h-3 w-3" />
                撤销
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Existing Configured Disks */}
      <div className="space-y-2">
        {disks.map((d) => {
          const isEditing = editingId === d.id
          const displayPath = d.pending_host_path || d.host_root || '（未记录宿主机路径，点右侧编辑填写）'
          return (
            <div
              key={d.id}
              className="rounded-xl border border-white/[0.08] bg-[#0B0E15]/90 p-3 space-y-2"
            >
              {isEditing ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-white">修改硬盘 {d.id} 根目录</span>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      className="text-slate-400 hover:text-white cursor-pointer"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                    <div className="sm:col-span-2">
                      <Input
                        value={editPath}
                        onChange={(e) => setEditPath(e.target.value)}
                        placeholder="如 H:/lib 或 F:/pt-finder 或 /volume1/media"
                        className="font-mono text-xs"
                      />
                    </div>
                    <Input
                      value={editLabel}
                      onChange={(e) => setEditLabel(e.target.value)}
                      placeholder="别名（如 H盘）"
                      className="text-xs"
                    />
                  </div>
                  {editBareSuggestion && (
                    <div className="flex items-center justify-between rounded-lg bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200">
                      <span>Windows 请勿直接挂整盘根，建议使用子目录：{editBareSuggestion}</span>
                      <button
                        type="button"
                        onClick={() => setEditPath(editBareSuggestion)}
                        className="ml-2 shrink-0 underline hover:text-white cursor-pointer"
                      >
                        采用此路径
                      </button>
                    </div>
                  )}
                  {d.online && (
                    <div className="rounded-lg border border-amber-500/25 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200/95 leading-relaxed">
                      ⚠️ <strong>改名安全提示：</strong>如果该盘已有下载或做种，更换目录（如 <code className="text-white">I:\lib</code> → <code className="text-white">I:\finder-lib</code>）前，请先停止容器并在宿主机直接把原文件夹重命名为新路径，再重启应用；切勿指向空文件夹，否则会导致已有做种报错和片库为空。
                    </div>
                  )}
                  <div className="flex justify-end gap-1.5">
                    <Button size="xs" variant="ghost" onClick={() => setEditingId(null)}>
                      取消
                    </Button>
                    <Button
                      size="xs"
                      disabled={updateMut.isPending || !editPath.trim()}
                      onClick={() => updateMut.mutate()}
                    >
                      {updateMut.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <Check className="h-3 w-3" />}
                      保存硬盘路径
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <HardDrive className="h-3.5 w-3.5 text-amber-400 shrink-0" />
                      <span className="text-xs font-semibold text-white">{d.label || d.id}</span>
                      <Badge variant={d.primary ? 'primary' : 'muted'} className="text-[10px]">
                        {d.id} · {d.root}
                      </Badge>
                      {d.online ? (
                        <Badge variant="ok" className="tnum text-[10px]">
                          在线 · 余 {d.free_gb.toFixed(0)} GB
                        </Badge>
                      ) : (
                        <Badge variant="warn" className="text-[10px]">
                          未挂载
                        </Badge>
                      )}
                      {d.pending_action && (
                        <Badge variant="warn" className="text-[10px]">
                          待生效
                        </Badge>
                      )}
                    </div>
                    <p className="truncate font-mono text-[11px] text-slate-400" title={displayPath}>
                      宿主机根目录：{displayPath}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Button size="xs" variant="secondary" onClick={() => startEdit(d)}>
                      <Edit3 className="h-3 w-3" />
                      修改目录
                    </Button>
                    {!d.primary && (
                      <Button
                        size="xs"
                        variant="ghost"
                        disabled={removeMut.isPending}
                        onClick={() => removeMut.mutate(d.id)}
                        title="移除此扩展盘"
                        className="text-slate-400 hover:text-red-300"
                      >
                        <Trash2 className="h-3 w-3" />
                      </Button>
                    )}
                  </div>
                </div>
              )}
            </div>
          )
        })}

        {/* Pending newly added disks */}
        {pendingDisks.map((pd) => (
          <div
            key={pd.id}
            className="flex items-center justify-between gap-2 rounded-xl border border-amber-500/30 bg-amber-500/[0.06] p-3"
          >
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <HardDrive className="h-3.5 w-3.5 text-amber-400" />
                <span className="text-xs font-semibold text-amber-100">{pd.label || pd.id}</span>
                <Badge variant="warn" className="text-[10px]">
                  新增待挂载 · {pd.mount}
                </Badge>
              </div>
              <p className="mt-0.5 truncate font-mono text-[11px] text-amber-200/80">
                宿主机根目录：{pd.host_path}
              </p>
            </div>
            <Button
              size="xs"
              variant="ghost"
              disabled={removeMut.isPending}
              onClick={() => removeMut.mutate(pd.id)}
              className="text-amber-200 hover:text-red-300"
            >
              <Trash2 className="h-3 w-3" />
            </Button>
          </div>
        ))}
      </div>

      {/* Add Another Disk Root */}
      <div className="rounded-xl border border-dashed border-white/[0.14] bg-white/[0.02] p-3 space-y-2.5">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-200">添加更多存储硬盘（支持多盘自动调度）</span>
        </div>

        {/* Quick detected host volume chips (Windows SMART probe) */}
        {hostVolumes.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[10px] text-slate-500">检测到本机盘符：</span>
            {hostVolumes.map((v) => {
              const letter = (v.letter || v.drive || '').replace(/[:\\/]+$/, '').toUpperCase()
              if (!letter) return null
              const used = usedDrives[letter]
              const suggested = `${letter}:/cinema-hub`
              return (
                <button
                  key={v.drive}
                  type="button"
                  disabled={Boolean(used)}
                  title={used ? `${letter}盘已被 ${used.id} 使用，无需重复添加` : `点击填入 ${suggested}`}
                  onClick={() => {
                    if (used) return
                    setNewPath(suggested)
                    if (!newLabel) setNewLabel(`${letter}盘`)
                  }}
                  className={cn(
                    'tnum inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10px]',
                    used
                      ? 'border-white/[0.05] bg-white/[0.02] text-slate-500 cursor-not-allowed'
                      : 'border-white/[0.08] bg-white/[0.04] text-slate-300 hover:border-blue-400/50 hover:bg-blue-500/15 hover:text-white cursor-pointer',
                  )}
                >
                  <span className={cn('font-mono font-semibold', used ? 'text-slate-500' : 'text-amber-300')}>
                    {letter}:
                  </span>
                  <span>{used ? `已选 (${used.id})` : `余 ${Math.round(v.free_gb)}GB`}</span>
                </button>
              )
            })}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
          <div className="sm:col-span-2">
            <Input
              value={newPath}
              onChange={(e) => setNewPath(e.target.value)}
              placeholder="输入新硬盘根目录，如 H:/lib、F:/pt-finder 或 /mnt/disk2/media"
              className="font-mono text-xs"
            />
          </div>
          <div className="flex gap-1.5">
            <Input
              value={newLabel}
              onChange={(e) => setNewLabel(e.target.value)}
              placeholder="别名（可选）"
              className="text-xs"
            />
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={addMut.isPending || !newPath.trim() || Boolean(duplicateDriveHit)}
              onClick={() => addMut.mutate()}
              className="shrink-0"
            >
              {addMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
              添加
            </Button>
          </div>
        </div>

        {duplicateDriveHit && (
          <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-2.5 py-1.5 text-[11px] text-red-200">
            {newPathDrive}盘 已被 <code className="text-white">{duplicateDriveHit.id}</code>（{duplicateDriveHit.path}）占用，同一块物理硬盘不能重复添加；如需更改目录请点击上方「修改目录」。
          </div>
        )}

        {bareDriveSuggestion && (
          <div className="flex items-center justify-between rounded-lg bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200">
            <span>Windows 不建议直接挂载整盘根，推荐使用子目录：{bareDriveSuggestion}</span>
            <button
              type="button"
              onClick={() => setNewPath(bareDriveSuggestion)}
              className="ml-2 shrink-0 underline hover:text-white cursor-pointer"
            >
              一键填入
            </button>
          </div>
        )}
      </div>

      {/* Collapsible Advanced: Container Subfolder Overrides */}
      {form && onChangeField && (
        <div className="pt-1">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            className="inline-flex items-center gap-1 text-[11px] text-slate-400 hover:text-slate-200 cursor-pointer"
          >
            {showAdvanced ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            高级选项：自定义容器内子目录名（默认无需修改）
          </button>

          {showAdvanced && (
            <div className={cn('mt-2.5 space-y-2.5 rounded-xl border border-white/[0.07] bg-[#0B0E15]/60 p-3', compact && 'p-2.5')}>
              {[
                { key: 'dl_dir', label: '下载根目录 (DL_DIR)', placeholder: '/data/downloads' },
                { key: 'movie_dir', label: '电影库目录 (MOVIE_DIR)', placeholder: '/data/media/movies' },
                { key: 'tv_dir', label: '剧集/番剧目录 (TV_DIR)', placeholder: '/data/media/tv' },
                { key: 'adult_dir', label: '成人区目录 (ADULT_DIR)', placeholder: '/data/media/adult' },
              ].map((item) => (
                <div key={item.key}>
                  <label className="mb-1 block text-[11px] text-slate-400">{item.label}</label>
                  <div className="flex gap-2">
                    <Input
                      value={form[item.key] || ''}
                      onChange={(e) => {
                        onChangeField(item.key, e.target.value)
                        if (item.key === 'dl_dir') onChangeField('save_path', e.target.value)
                      }}
                      placeholder={item.placeholder}
                      className="font-mono text-xs"
                    />
                    {onOpenDirPicker && (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        onClick={() => onOpenDirPicker(item.key, `选择 ${item.label}`)}
                      >
                        <FolderOpen className="h-3.5 w-3.5" />
                        浏览
                      </Button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
