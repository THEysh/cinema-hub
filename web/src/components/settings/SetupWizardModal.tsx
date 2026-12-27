import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  Download,
  Film,
  HardDrive,
  Loader2,
  Plug,
  Server,
  Shield,
  Sparkles,
  X,
  XCircle,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, buildJellyfinApiKeysUrl, type RuntimeSettingsResp, type SettingsTestResp } from '@/lib/api'
import { cn } from '@/lib/utils'
import { ModalShell } from '@/components/ui/ModalShell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { DirPickerModal } from '@/components/settings/DirPickerModal'
import { DiskRootsPanel } from '@/components/settings/DiskRootsPanel'
import { MteamGuideModal } from '@/components/shared/MteamGuideModal'
import { QbImportModal } from '@/components/admin/QbImportModal'

interface SetupWizardModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  initialData?: RuntimeSettingsResp | null
}

type TestTarget = 'qb' | 'jellyfin' | 'tmdb' | 'mteam' | 'mteam_login'

const STEPS = [
  { id: 0, label: '部署与安全', icon: Shield },
  { id: 1, label: 'qBittorrent', icon: Download },
  { id: 2, label: 'Jellyfin', icon: Film },
  { id: 3, label: '片源与刮削', icon: Sparkles },
  { id: 4, label: '存储硬盘', icon: HardDrive },
] as const

export function SetupWizardModal({ open, onOpenChange, initialData }: SetupWizardModalProps) {
  const qc = useQueryClient()
  const portalQ = useQuery({ queryKey: ['portal'], queryFn: api.portal, enabled: open, staleTime: 60_000 })
  const [step, setStep] = useState(0)
  const [qbImportOpen, setQbImportOpen] = useState(false)
  const [mode, setMode] = useState<'fullstack' | 'existing'>('fullstack')
  const [form, setForm] = useState<Record<string, string>>({})
  const [touched, setTouched] = useState<Record<string, boolean>>({})
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState<Record<string, boolean>>({})
  const [testRes, setTestRes] = useState<Record<string, SettingsTestResp | undefined>>({})
  const [detectingQb, setDetectingQb] = useState(false)
  const [syncingQbPath, setSyncingQbPath] = useState(false)
  const [qbCandidates, setQbCandidates] = useState<Array<{ url: string; version?: string; latency_ms?: number }>>([])
  const [detectingJf, setDetectingJf] = useState(false)
  const [jfCandidates, setJfCandidates] = useState<Array<{ url: string; server_name?: string; version?: string; is_builtin?: boolean }>>([])
  const [detectingProxy, setDetectingProxy] = useState(false)
  const [proxyCandidates, setProxyCandidates] = useState<Array<{ url: string; label: string; port: number }>>([])
  const [autoDetectedMode, setAutoDetectedMode] = useState<'fullstack' | 'existing' | null>(null)
  const [pickerField, setPickerField] = useState<{ key: string; title: string } | null>(null)
  const [showMteamGuide, setShowMteamGuide] = useState(false)

  useEffect(() => {
    if (!open) return
    setStep(0)
    setTestRes({})
    setTouched({})
    const v = initialData?.values || {}
    setForm({
      finder_user: v.finder_user || '',
      finder_pass: '',
      qb_url: v.qb_url || 'http://host.docker.internal:8080',
      qb_user: v.qb_user || 'admin',
      qb_pass: '',
      qb_public_url: v.qb_public_url || '',
      save_path: v.save_path || '/data/downloads',
      jellyfin_url: v.jellyfin_url || 'http://jellyfin:8096',
      jellyfin_api_key: '',
      jellyfin_public_url: v.jellyfin_public_url || '',
      jf_media_root: v.jf_media_root || '/media',
      tmdb_api_key: '',
      tmdb_proxy: v.tmdb_proxy || '',
      mteam_api_key: '',
      mteam_base: v.mteam_base || 'api2.m-team.cc',
      mteam_user: v.mteam_user || '',
      mteam_pass: '',
      mteam_totp: '',
      dl_dir: v.dl_dir || '/data/downloads',
      movie_dir: v.movie_dir || '/data/media/movies',
      tv_dir: v.tv_dir || '/data/media/tv',
      adult_dir: v.adult_dir || '/data/media/adult',
    })
    // 打开向导时自动静默识别部署模式（3 容器内置 Jellyfin vs 2 容器轻量接入）
    let cancelled = false
    void api
      .detectDeployMode()
      .then((r) => {
        if (cancelled || !r.ok) return
        setAutoDetectedMode(r.mode)
        setMode(r.mode)
        if (initialData?.needs_setup) {
          setForm((prev) => ({
            ...prev,
            jellyfin_url: r.mode === 'fullstack' ? 'http://jellyfin:8096' : prev.jellyfin_url === 'http://jellyfin:8096' ? 'http://host.docker.internal:8096' : prev.jellyfin_url,
          }))
        }
      })
      .catch(() => {
        // 静默忽略，保持默认选择
      })
    return () => {
      cancelled = true
    }
  }, [open, initialData])

  const secrets = initialData?.secrets || {}
  const sources = initialData?.sources || {}

  const setVal = (k: string, v: string) => {
    setForm((prev) => ({ ...prev, [k]: v }))
    setTouched((prev) => ({ ...prev, [k]: true }))
  }

  const applyMode = (nextMode: 'fullstack' | 'existing') => {
    setMode(nextMode)
    // 仅在首次未配置（或尚未手动修改）时预填默认模板，绝不覆盖老用户已配好的真实地址
    const isFresh = Boolean(initialData?.needs_setup)
    if (!isFresh) return
    if (nextMode === 'fullstack') {
      setVal('qb_url', 'http://host.docker.internal:8080')
      setVal('jellyfin_url', 'http://jellyfin:8096')
    } else {
      if (sources.qb_url === 'default' || form.qb_url === 'http://qbittorrent:8080') {
        setVal('qb_url', 'http://host.docker.internal:8080')
      }
      if (sources.jellyfin_url === 'default' || form.jellyfin_url === 'http://jellyfin:8096') {
        setVal('jellyfin_url', 'http://host.docker.internal:8096')
      }
    }
  }

  const runDetectQb = async () => {
    setDetectingQb(true)
    setQbCandidates([])
    try {
      const r = await api.detectQb(form.qb_url)
      if (r.found && r.found.length > 0) {
        setQbCandidates(r.found)
        setVal('qb_url', r.found[0].url)
        toast.success(`已自动检测到 qBittorrent：${r.found[0].url}`)
      } else {
        toast.info(`已扫描 ${r.scanned} 个常见端口（${r.elapsed_ms}ms），未发现 qBittorrent，请确认 qB WebUI 已启用`)
      }
    } catch (e) {
      toast.error((e as Error).message || '自动检测失败')
    } finally {
      setDetectingQb(false)
    }
  }

  const runSyncQbPath = async () => {
    setSyncingQbPath(true)
    try {
      const r = await api.syncQbPath(form)
      if (r.ok) {
        toast.success(r.message || '已对齐 qB 默认保存路径')
        await runTest('qb')
      } else {
        toast.error(r.error || '对齐失败')
      }
    } catch (e) {
      toast.error((e as Error).message || '对齐请求失败')
    } finally {
      setSyncingQbPath(false)
    }
  }

  const runDetectJf = async () => {
    setDetectingJf(true)
    setJfCandidates([])
    try {
      const r = await api.detectJellyfin(form.jellyfin_url)
      if (r.found && r.found.length > 0) {
        setJfCandidates(r.found)
        setVal('jellyfin_url', r.found[0].url)
        toast.success(
          `已检测到 Jellyfin：${r.found[0].server_name || 'Jellyfin'} ${r.found[0].version ? `v${r.found[0].version} ` : ''}(${r.found[0].url})`,
        )
      } else {
        toast.info(`已扫描 ${r.scanned} 个常见地址/端口（${r.elapsed_ms}ms），未发现 Jellyfin 服务`)
      }
    } catch (e) {
      toast.error((e as Error).message || '自动检测 Jellyfin 失败')
    } finally {
      setDetectingJf(false)
    }
  }

  const runDetectProxy = async () => {
    setDetectingProxy(true)
    setProxyCandidates([])
    try {
      const r = await api.detectProxy()
      if (r.found && r.found.length > 0) {
        setProxyCandidates(r.found)
        setVal('tmdb_proxy', r.found[0].url)
        toast.success(`已检测到本地代理：${r.found[0].label} (${r.found[0].url})`)
      } else {
        toast.info(`已扫描 ${r.scanned} 个常见代理端口（10808/7890/7897 等），未检测到可用代理；TMDB 内置直连也可直接使用`)
      }
    } catch (e) {
      toast.error((e as Error).message || '检测代理失败')
    } finally {
      setDetectingProxy(false)
    }
  }

  const buildJfKeyPageUrl = () =>
    buildJellyfinApiKeysUrl(form.jellyfin_url, form.jellyfin_public_url, portalQ.data)

  const runTest = async (target: TestTarget, overrideForm?: Record<string, string>) => {
    const payload = overrideForm || form
    setTesting((p) => ({ ...p, [target]: true }))
    try {
      const r = await api.testSettings(target, payload)
      setTestRes((p) => ({ ...p, [target]: r }))
      if (r.ok) toast.success(r.message || '连接测试通过')
      else toast.error(r.error || '连接失败')
    } catch (e) {
      const msg = (e as Error).message || '测试请求失败'
      setTestRes((p) => ({ ...p, [target]: { ok: false, target, error: msg } }))
      toast.error(msg)
    } finally {
      setTesting((p) => ({ ...p, [target]: false }))
    }
  }

  const applySuggestedAndRetest = (target: TestTarget, field: string, suggestedUrl: string) => {
    const nextForm = { ...form, [field]: suggestedUrl }
    setForm(nextForm)
    setTouched((prev) => ({ ...prev, [field]: true }))
    void runTest(target, nextForm)
  }

  const skipWizard = async () => {
    setSaving(true)
    try {
      await api.saveSettings({ skip_setup: true })
      await qc.invalidateQueries({ queryKey: ['settings'] })
      onOpenChange(false)
      toast.message('已跳过向导，随时可在「管理 → 系统设置」中配置')
    } catch (e) {
      toast.error((e as Error).message || '跳过失败')
    } finally {
      setSaving(false)
    }
  }

  const finishWizard = async () => {
    setSaving(true)
    try {
      // 只提交用户实际修改过的字段，避免把未动的 .env 项固化进 settings.json 覆盖未来 .env 变更
      const patch: Record<string, string> = {}
      for (const [k, isTouched] of Object.entries(touched)) {
        if (isTouched) patch[k] = form[k] ?? ''
      }
      await api.saveSettings({ values: patch, complete_setup: true })
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['settings'] }),
        qc.invalidateQueries({ queryKey: ['ping'] }),
        qc.invalidateQueries({ queryKey: ['portal'] }),
        qc.invalidateQueries({ queryKey: ['sources'] }),
      ])
      toast.success(Object.keys(patch).length > 0 ? '配置已保存并热加载生效，无需重启容器' : '已完成配置向导')
      onOpenChange(false)
    } catch (e) {
      toast.error((e as Error).message || '保存配置失败')
    } finally {
      setSaving(false)
    }
  }

  const renderTestBadge = (target: TestTarget) => {
    const r = testRes[target]
    if (!r) return null
    return (
      <div
        className={cn(
          'mt-2 flex flex-col gap-2 rounded-lg border px-3 py-2 text-xs',
          r.ok
            ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
            : 'border-red-500/30 bg-red-500/10 text-red-200',
        )}
      >
        <div className="flex items-start gap-2">
          {r.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-400" />}
          <span className="break-all leading-relaxed">{r.ok ? r.message : r.error}</span>
        </div>
        {!r.ok && r.suggested_url && r.suggested_field && (
          <div className="flex items-center justify-end">
            <Button
              size="xs"
              variant="secondary"
              disabled={testing[target]}
              onClick={() => applySuggestedAndRetest(target, r.suggested_field!, r.suggested_url!)}
            >
              一键改用 {r.suggested_url} 并重测
            </Button>
          </div>
        )}
      </div>
    )
  }

  return (
    <>
      <ModalShell open={open} onOpenChange={onOpenChange} maxWidthClass="md:max-w-2xl">
        <DialogPrimitive.Title className="sr-only">Cinema Hub 首次开机配置向导</DialogPrimitive.Title>
        <DialogPrimitive.Description className="sr-only">
          无需手改 .env，通过可视化向导完成 qBittorrent、Jellyfin、TMDB、M-Team 与目录映射配置
        </DialogPrimitive.Description>

        {/* Header */}
        <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 shadow-lg shadow-blue-600/30">
              <Sparkles className="h-4 w-4 text-white" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-white">Cinema Hub 开机配置向导</h2>
              <p className="text-xs text-slate-400">可视化填写所有连接参数，保存后即时热生效</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onOpenChange(false)}
            aria-label="关闭"
            className="flex h-8 w-8 items-center justify-center rounded-full bg-white/[0.06] text-slate-300 hover:bg-white/[0.12] hover:text-white cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Stepper */}
        <div className="flex items-center gap-1.5 overflow-x-auto border-b border-white/[0.06] bg-white/[0.02] px-5 py-2.5">
          {STEPS.map((s) => {
            const Icon = s.icon
            const active = step === s.id
            const done = step > s.id
            return (
              <button
                key={s.id}
                type="button"
                onClick={() => setStep(s.id)}
                className={cn(
                  'inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-all cursor-pointer',
                  active
                    ? 'bg-blue-500/20 text-blue-200 ring-1 ring-blue-400/40'
                    : done
                      ? 'text-emerald-300 hover:bg-white/[0.05]'
                      : 'text-slate-400 hover:bg-white/[0.05] hover:text-slate-200',
                )}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{s.label}</span>
              </button>
            )
          })}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5 min-h-[320px]">
          {step === 0 && (
            <div className="space-y-5">
              <div>
                <h3 className="text-sm font-semibold text-white">1. 选择你的部署模式</h3>
                <p className="mt-1 text-xs text-slate-400">
                  向导会根据你的部署方式预填默认服务地址，后续每一步都可自由修改。
                </p>
                <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <button
                    type="button"
                    onClick={() => applyMode('fullstack')}
                    className={cn(
                      'rounded-xl border p-3.5 text-left transition-all cursor-pointer',
                      mode === 'fullstack'
                        ? 'border-blue-500/60 bg-blue-500/15'
                        : 'border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.06]',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-white">基础 + Jellyfin（3 容器）</span>
                      <div className="flex items-center gap-1.5">
                        {autoDetectedMode === 'fullstack' && <Badge variant="ok">已自动识别</Badge>}
                        <Badge variant={mode === 'fullstack' ? 'primary' : 'muted'}>docker-compose.yml</Badge>
                      </div>
                    </div>
                    <p className="mt-1.5 text-xs text-slate-400 leading-relaxed">
                      内置 finder + streamer + Jellyfin，自动预填 Jellyfin 容器地址；宿主机 qBittorrent 可在下一步自动检测端口。
                    </p>
                  </button>

                  <button
                    type="button"
                    onClick={() => applyMode('existing')}
                    className={cn(
                      'rounded-xl border p-3.5 text-left transition-all cursor-pointer',
                      mode === 'existing'
                        ? 'border-blue-500/60 bg-blue-500/15'
                        : 'border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.06]',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-white">基础轻量接入（2 容器）</span>
                      <div className="flex items-center gap-1.5">
                        {autoDetectedMode === 'existing' && <Badge variant="ok">已自动识别</Badge>}
                        <Badge variant={mode === 'existing' ? 'primary' : 'muted'}>docker-compose.lite.yml</Badge>
                      </div>
                    </div>
                    <p className="mt-1.5 text-xs text-slate-400 leading-relaxed">
                      仅运行 finder + streamer，适合已有现成 Jellyfin 与 qBittorrent 的设备，填写局域网地址或自动检测即可接管。
                    </p>
                  </button>
                </div>
              </div>

              <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4 space-y-3">
                <div className="flex items-center justify-between">
                  <div>
                    <h4 className="text-xs font-semibold text-white">管理员登录保护（可选）</h4>
                    <p className="text-[11px] text-slate-400">
                      准备公网访问时建议设置；仅家庭局域网使用可留空。
                    </p>
                  </div>
                  {secrets.finder_pass?.is_set && <Badge variant="ok">已设密码</Badge>}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="mb-1 block text-[11px] text-slate-400">管理员账号</label>
                    <Input
                      value={form.finder_user || ''}
                      onChange={(e) => setVal('finder_user', e.target.value)}
                      placeholder="例如 admin（留空不开启登录）"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[11px] text-slate-400">管理员密码</label>
                    <Input
                      type="password"
                      value={form.finder_pass || ''}
                      onChange={(e) => setVal('finder_pass', e.target.value)}
                      placeholder={secrets.finder_pass?.is_set ? `已设置 (${secrets.finder_pass.masked})，留空不变` : '设置登录密码'}
                    />
                  </div>
                </div>
              </div>
            </div>
          )}

          {step === 1 && (
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <div>
                  <h3 className="text-sm font-semibold text-white">2. 连接 qBittorrent 下载器</h3>
                  <p className="mt-0.5 text-xs text-slate-400">用于一键推种、管理进度、自动整理与 PT 刷流。</p>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={detectingQb}
                    onClick={() => void runDetectQb()}
                  >
                    {detectingQb ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                    自动检测端口
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={testing.qb}
                    onClick={() => void runTest('qb')}
                  >
                    {testing.qb ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plug className="h-3.5 w-3.5" />}
                    测试连接
                  </Button>
                </div>
              </div>

              {qbCandidates.length > 1 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                  <span>检测到多个 qB：</span>
                  {qbCandidates.map((c) => (
                    <button
                      key={c.url}
                      type="button"
                      onClick={() => setVal('qb_url', c.url)}
                      className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-300 hover:bg-emerald-500/20 cursor-pointer"
                    >
                      {c.url}{c.version ? ` (${c.version})` : ''}
                    </button>
                  ))}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="sm:col-span-2">
                  <label className="mb-1 block text-[11px] text-slate-400">qBittorrent 地址（容器内可访问）</label>
                  <Input
                    value={form.qb_url || ''}
                    onChange={(e) => setVal('qb_url', e.target.value)}
                    placeholder="http://host.docker.internal:8080 或 http://192.168.1.10:8080"
                  />
                  <p className="mt-1 text-[10px] text-slate-500">
                    尚未安装 qBittorrent？前往{' '}
                    <a
                      href="https://github.com/qbittorrent/qBittorrent/releases"
                      target="_blank"
                      rel="noreferrer"
                      className="text-sky-400 hover:underline"
                    >
                      GitHub Releases 下载
                    </a>
                    ，在选项中开启 Web UI 后点击上方「自动检测端口」。
                  </p>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">WebUI 用户名</label>
                  <Input
                    value={form.qb_user || ''}
                    onChange={(e) => setVal('qb_user', e.target.value)}
                    placeholder="admin"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">WebUI 密码</label>
                  <Input
                    type="password"
                    value={form.qb_pass || ''}
                    onChange={(e) => setVal('qb_pass', e.target.value)}
                    placeholder={secrets.qb_pass?.is_set ? `已保存 (${secrets.qb_pass.masked})，留空不变` : '填入 qB 登录密码'}
                  />
                </div>
                <div className="sm:col-span-2">
                  <label className="mb-1 block text-[11px] text-slate-400">外网面板地址（可选）</label>
                  <Input
                    value={form.qb_public_url || ''}
                    onChange={(e) => setVal('qb_public_url', e.target.value)}
                    placeholder="留空则外网自动隐藏 qB 入口按钮"
                  />
                </div>
              </div>
              {renderTestBadge('qb')}
              {testRes.qb?.ok && testRes.qb.save_path_match === false && testRes.qb.expected_save_path && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
                  <span>
                    qB 默认保存路径（<code className="text-amber-200">{testRes.qb.qb_save_path}</code>）与数据盘下载目录（
                    <code className="text-white">{testRes.qb.expected_save_path}</code>）不一致，可能影响硬链入库。
                  </span>
                  <Button size="xs" variant="secondary" disabled={syncingQbPath} onClick={() => void runSyncQbPath()}>
                    {syncingQbPath ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
                    一键对齐保存路径
                  </Button>
                </div>
              )}
              {testRes.qb?.ok && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-sky-400/25 bg-sky-500/[0.08] px-3 py-2 text-xs text-sky-100">
                  <span>
                    之前用 qB 已经下载过很多老电影/剧集？可一键扫描并以同盘硬链接无损导入片库（0 断种、0 双倍空间）。
                  </span>
                  <Button size="xs" variant="secondary" onClick={() => setQbImportOpen(true)}>
                    <Download className="h-3 w-3" />
                    从 qB 导入不存在于影视库的资源
                  </Button>
                </div>
              )}
            </div>
          )}

          {step === 2 && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold text-white">3. 连接媒体服务器（Jellyfin / Emby）</h3>
                  <p className="mt-0.5 text-xs text-slate-400">
                    支持 Jellyfin 与 Emby：在控制台 → API 密钥 中新建一把密钥填入即可同步片库与直连播放。
                  </p>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={detectingJf}
                    onClick={() => void runDetectJf()}
                  >
                    {detectingJf ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                    自动检测端口
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={testing.jellyfin}
                    onClick={() => void runTest('jellyfin')}
                  >
                    {testing.jellyfin ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plug className="h-3.5 w-3.5" />}
                    测试连接
                  </Button>
                </div>
              </div>

              <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16] p-0.5 text-[11px]">
                {(
                  [
                    { id: 'auto', label: '自动识别' },
                    { id: 'jellyfin', label: 'Jellyfin' },
                    { id: 'emby', label: 'Emby' },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setVal('media_server_type', opt.id)}
                    className={cn(
                      'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                      (form.media_server_type || 'auto') === opt.id
                        ? opt.id === 'emby'
                          ? 'bg-emerald-600 text-white'
                          : 'bg-blue-600 text-white'
                        : 'text-slate-400 hover:text-slate-200',
                    )}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {jfCandidates.length > 1 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                  <span>检测到多个 Jellyfin：</span>
                  {jfCandidates.map((c) => (
                    <button
                      key={c.url}
                      type="button"
                      onClick={() => setVal('jellyfin_url', c.url)}
                      className="rounded-md border border-indigo-500/35 bg-indigo-500/10 px-2 py-0.5 text-indigo-200 hover:bg-indigo-500/20 cursor-pointer"
                    >
                      {c.url}{c.version ? ` (v${c.version})` : ''}
                    </button>
                  ))}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="sm:col-span-2">
                  <label className="mb-1 block text-[11px] text-slate-400">Jellyfin 地址</label>
                  <Input
                    value={form.jellyfin_url || ''}
                    onChange={(e) => setVal('jellyfin_url', e.target.value)}
                    placeholder="http://jellyfin:8096 或 http://192.168.1.10:8096"
                  />
                </div>
                <div className="sm:col-span-2">
                  <div className="mb-1 flex items-center justify-between gap-2">
                    <label className="text-[11px] text-slate-400">Jellyfin API Key</label>
                    <a
                      href={buildJfKeyPageUrl()}
                      target="_blank"
                      rel="noreferrer"
                      className="text-[11px] text-sky-400 hover:underline"
                    >
                      打开 Jellyfin API 密钥页 →
                    </a>
                  </div>
                  <Input
                    type="password"
                    value={form.jellyfin_api_key || ''}
                    onChange={(e) => setVal('jellyfin_api_key', e.target.value)}
                    placeholder={secrets.jellyfin_api_key?.is_set ? `已保存 (${secrets.jellyfin_api_key.masked})，留空不变` : '粘贴 Jellyfin API Key'}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">Jellyfin 内媒体库根路径</label>
                  <Input
                    value={form.jf_media_root || ''}
                    onChange={(e) => setVal('jf_media_root', e.target.value)}
                    placeholder="/media"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">外网访问地址（可选）</label>
                  <Input
                    value={form.jellyfin_public_url || ''}
                    onChange={(e) => setVal('jellyfin_public_url', e.target.value)}
                    placeholder="https://jellyfin.example.com"
                  />
                </div>
              </div>
              {renderTestBadge('jellyfin')}
            </div>
          )}

          {step === 3 && (
            <div className="space-y-4">
              <div>
                <h3 className="text-sm font-semibold text-white">4. 片源索引与 TMDB 刮削</h3>
                <p className="mt-0.5 text-xs text-slate-400">按需填写，未填的服务自动关闭，不影响其他功能。</p>
              </div>

              {/* TMDB */}
              <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">TMDB（电影/剧集海报与热榜推荐）</span>
                  <div className="flex items-center gap-1">
                    <Button size="sm" variant="ghost" disabled={detectingProxy} onClick={() => void runDetectProxy()}>
                      {detectingProxy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
                      自动检测代理
                    </Button>
                    <Button size="sm" variant="ghost" disabled={testing.tmdb} onClick={() => void runTest('tmdb')}>
                      {testing.tmdb ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plug className="h-3 w-3" />}
                      测试 TMDB
                    </Button>
                  </div>
                </div>
                {proxyCandidates.length > 1 && (
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                    <span>检测到多个本地代理：</span>
                    {proxyCandidates.map((c) => (
                      <button
                        key={c.url}
                        type="button"
                        onClick={() => setVal('tmdb_proxy', c.url)}
                        className="rounded-md border border-sky-500/35 bg-sky-500/10 px-2 py-0.5 text-sky-200 hover:bg-sky-500/20 cursor-pointer"
                      >
                        {c.label} ({c.port})
                      </button>
                    ))}
                  </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  <Input
                    type="password"
                    value={form.tmdb_api_key || ''}
                    onChange={(e) => setVal('tmdb_api_key', e.target.value)}
                    placeholder={
                      secrets.tmdb_api_key?.source === 'default'
                        ? '已内置公共体验 Key，可留空直接用，或填自己的 Key'
                        : secrets.tmdb_api_key?.is_set
                          ? `已保存 (${secrets.tmdb_api_key.masked})，支持逗号多 Key`
                          : 'TMDB v3 API Key（逗号分隔可多把）'
                    }
                  />
                  <Input
                    value={form.tmdb_proxy || ''}
                    onChange={(e) => setVal('tmdb_proxy', e.target.value)}
                    placeholder="可选代理，如 http://127.0.0.1:7890"
                  />
                </div>
                {renderTestBadge('tmdb')}
              </div>

              {/* M-Team */}
              <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3.5 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">M-Team 馒头 PT（直连官方 API）</span>
                  <div className="flex items-center gap-1.5">
                    <Button size="sm" variant="ghost" onClick={() => setShowMteamGuide(true)}>
                      <BookOpen className="h-3 w-3 text-sky-400" />
                      图文教程
                    </Button>
                    <Button size="sm" variant="ghost" disabled={testing.mteam} onClick={() => void runTest('mteam')}>
                      {testing.mteam ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plug className="h-3 w-3" />}
                      测试 API
                    </Button>
                  </div>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  <Input
                    type="password"
                    value={form.mteam_api_key || ''}
                    onChange={(e) => setVal('mteam_api_key', e.target.value)}
                    placeholder={secrets.mteam_api_key?.is_set ? `已保存 (${secrets.mteam_api_key.masked})` : 'M-Team 存取令牌 (x-api-key)'}
                  />
                  <Input
                    value={form.mteam_base || ''}
                    onChange={(e) => setVal('mteam_base', e.target.value)}
                    placeholder="api2.m-team.cc（受限时自动切换备用入口）"
                  />
                </div>
                {renderTestBadge('mteam')}

                {/* 账号防删号保活（密码 + 动态验证码二级验证 2FA/TOTP） */}
                <div className="mt-2 rounded-lg border border-white/[0.06] bg-black/20 p-3 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="text-[11px] font-medium text-slate-200">账号防删号保活（可选，每日 03:00 自动真登录）</span>
                      <p className="text-[10px] text-slate-500">
                        馒头 40 天不登录网页会删号，仅刷 API 不算活跃。
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <Button size="xs" variant="secondary" disabled={testing.mteam_login} onClick={() => void runTest('mteam_login')}>
                        {testing.mteam_login ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plug className="h-3 w-3" />}
                        测试登录
                      </Button>
                      <button
                        type="button"
                        onClick={() => setShowMteamGuide(true)}
                        className="inline-flex items-center gap-1 text-[11px] text-sky-400 hover:underline cursor-pointer"
                      >
                        <BookOpen className="h-3 w-3" />
                        配置教程
                      </button>
                    </div>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <Input
                      value={form.mteam_user || ''}
                      onChange={(e) => setVal('mteam_user', e.target.value)}
                      placeholder="馒头登录用户名（非昵称）"
                    />
                    <Input
                      type="password"
                      value={form.mteam_pass || ''}
                      onChange={(e) => setVal('mteam_pass', e.target.value)}
                      placeholder={secrets.mteam_pass?.is_set ? `已保存 (${secrets.mteam_pass.masked})` : '馒头登录密码'}
                    />
                  </div>
                  <Input
                    type="password"
                    value={form.mteam_totp || ''}
                    onChange={(e) => setVal('mteam_totp', e.target.value)}
                    placeholder={
                      secrets.mteam_totp?.is_set
                        ? `二级验证密钥已保存 (${secrets.mteam_totp.masked})，留空不变`
                        : '动态验证码二级验证密钥（2FA Base32 密钥，非 6 位临时数字）'
                    }
                  />
                  {renderTestBadge('mteam_login')}
                </div>
                <MteamGuideModal open={showMteamGuide} onOpenChange={setShowMteamGuide} />
              </div>
            </div>
          )}

          {step === 4 && (
            <div className="space-y-4">
              <div>
                <h3 className="text-sm font-semibold text-white">5. 选择存储硬盘根目录</h3>
                <p className="mt-0.5 text-xs text-slate-400">
                  指定 1 块或多块存放影片的硬盘根目录，下载区与电影/剧集库默认自动建在盘根下（同盘 0 空间硬链接入库）。
                </p>
              </div>

              {(!initialData?.d1_root || initialData.d1_root === './data' || initialData.d1_root === 'data') && (
                <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 text-xs leading-relaxed text-amber-100">
                  当前挂载的是项目默认目录 <code className="rounded bg-black/30 px-1 py-0.5 text-white">./data</code>（通常位于系统盘）。建议在宿主机运行{' '}
                  <code className="rounded bg-black/30 px-1 py-0.5 text-white">setup.bat</code> / <code className="rounded bg-black/30 px-1 py-0.5 text-white">setup.sh</code>{' '}
                  或修改 <code className="rounded bg-black/30 px-1 py-0.5 text-white">.env</code> 中的 <code className="text-amber-200">D1_ROOT</code> 指向大容量数据盘，避免下载撑爆系统盘。
                </div>
              )}

              <DiskRootsPanel
                compact
                form={form}
                onChangeField={setVal}
                onOpenDirPicker={(key, title) => setPickerField({ key, title })}
              />

              <div className="flex items-start gap-2.5 rounded-xl border border-white/[0.08] bg-white/[0.03] p-3 text-xs text-slate-300">
                <Server className="mt-0.5 h-4 w-4 shrink-0 text-blue-400" />
                <span>
                  所有配置将保存到服务端的 <code className="text-white">settings.json</code> 与 <code className="text-white">disks.json</code>，电脑 Web 与手机端自动同步。
                </span>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between border-t border-white/[0.08] px-5 py-3.5">
          <button
            type="button"
            disabled={saving}
            onClick={() => void skipWizard()}
            className="text-xs text-slate-400 hover:text-slate-200 cursor-pointer"
          >
            稍后在设置里配
          </button>

          <div className="flex items-center gap-2">
            {step > 0 && (
              <Button variant="secondary" size="sm" onClick={() => setStep((s) => Math.max(0, s - 1))}>
                <ArrowLeft className="h-3.5 w-3.5" />
                上一步
              </Button>
            )}
            {step < STEPS.length - 1 ? (
              <Button size="sm" onClick={() => setStep((s) => Math.min(STEPS.length - 1, s + 1))}>
                下一步
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
            ) : (
              <Button size="sm" disabled={saving} onClick={() => void finishWizard()}>
                {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
                保存并立即生效
              </Button>
            )}
          </div>
        </div>
      </ModalShell>

      <DirPickerModal
        open={Boolean(pickerField)}
        title={pickerField?.title}
        initialPath={pickerField ? form[pickerField.key] : ''}
        onOpenChange={(v) => {
          if (!v) setPickerField(null)
        }}
        onSelect={(selected) => {
          if (pickerField) {
            setVal(pickerField.key, selected)
            if (pickerField.key === 'dl_dir') setVal('save_path', selected)
          }
        }}
      />
      <QbImportModal open={qbImportOpen} onClose={() => setQbImportOpen(false)} />
    </>
  )
}
