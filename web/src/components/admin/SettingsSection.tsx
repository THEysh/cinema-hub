import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  BookOpen,
  CheckCircle2,
  Download,
  ExternalLink,
  Film,
  HardDrive,
  Loader2,
  Plug,
  Save,
  Shield,
  Sparkles,
  Trash2,
  Wand2,
  XCircle,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, buildJellyfinApiKeysUrl, isEmbyServer, mediaServerDisplayName, type SettingsTestResp } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { DirPickerModal } from '@/components/settings/DirPickerModal'
import { DiskRootsPanel } from '@/components/settings/DiskRootsPanel'
import { SetupWizardModal } from '@/components/settings/SetupWizardModal'
import { QbSettingsCard } from '@/components/shared/QbSettingsCard'
import { MteamGuideModal } from '@/components/shared/MteamGuideModal'
import { VersionUpdateCard } from '@/components/admin/VersionUpdateCard'
import { NotifySettingsCard } from '@/components/admin/NotifySettingsCard'
import { useTier } from '@/components/shared/TierProvider'

type TestTarget = 'qb' | 'jellyfin' | 'tmdb' | 'mteam' | 'mteam_login'

function SourceTag({ source, isTmdb }: { source?: string; isTmdb?: boolean }) {
  if (source === 'file') return <Badge variant="primary">UI 已保存</Badge>
  if (source === 'env') return <Badge variant="muted">.env 默认</Badge>
  if (source === 'default') return <Badge variant="ok">{isTmdb ? '内置公共 Key' : '内置默认'}</Badge>
  return <Badge variant="warn">未配置</Badge>
}

export function SettingsSection() {
  const qc = useQueryClient()
  const { adultAllowed, pinEnabled, openUnlockModal, lockNow } = useTier()
  const settingsQ = useQuery({ queryKey: ['settings'], queryFn: api.settings, staleTime: 30_000 })
  const portalQ = useQuery({ queryKey: ['portal'], queryFn: api.portal, staleTime: 60_000 })

  const [form, setForm] = useState<Record<string, string>>({})
  const [touched, setTouched] = useState<Record<string, boolean>>({})
  const [clearSecrets, setClearSecrets] = useState<string[]>([])
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState<Record<string, boolean>>({})
  const [testRes, setTestRes] = useState<Record<string, SettingsTestResp | undefined>>({})
  const [detectingQb, setDetectingQb] = useState(false)
  const [qbCandidates, setQbCandidates] = useState<Array<{ url: string; version?: string; latency_ms?: number }>>([])
  const [detectingJf, setDetectingJf] = useState(false)
  const [jfCandidates, setJfCandidates] = useState<Array<{ url: string; server_type?: string; server_name?: string; version?: string; is_builtin?: boolean }>>([])
  const [detectingProxy, setDetectingProxy] = useState(false)
  const [proxyCandidates, setProxyCandidates] = useState<Array<{ url: string; label: string; port: number }>>([])
  const [pickerField, setPickerField] = useState<{ key: string; title: string } | null>(null)
  const [wizardOpen, setWizardOpen] = useState(false)
  const [showMteamGuide, setShowMteamGuide] = useState(false)

  useEffect(() => {
    if (!settingsQ.data?.values || dirty) return
    setForm({ ...settingsQ.data.values })
    setTouched({})
    setClearSecrets([])
    setDirty(false)
  }, [settingsQ.data, dirty])

  const setVal = (key: string, val: string) => {
    setForm((prev) => ({ ...prev, [key]: val }))
    setTouched((prev) => ({ ...prev, [key]: true }))
    if (clearSecrets.includes(key) && val) {
      setClearSecrets((prev) => prev.filter((k) => k !== key))
    }
    setDirty(true)
  }

  const markClearSecret = (key: string) => {
    setClearSecrets((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]))
    setForm((prev) => ({ ...prev, [key]: '' }))
    setDirty(true)
  }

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
    setDirty(true)
    void runTest(target, nextForm)
  }

  const runDetectQb = async () => {
    setDetectingQb(true)
    setQbCandidates([])
    try {
      const r = await api.detectQb(form.qb_url)
      if (r.found && r.found.length > 0) {
        setQbCandidates(r.found)
        setVal('qb_url', r.found[0].url)
        toast.success(`已检测到 ${r.found.length} 个 qBittorrent 服务，已自动填入 ${r.found[0].url}`)
      } else {
        toast.info(`已扫描 ${r.scanned} 个常见地址/端口（${r.elapsed_ms}ms），未发现 qBittorrent，请确认 qB WebUI 已开启`)
      }
    } catch (e) {
      toast.error((e as Error).message || '自动检测失败')
    } finally {
      setDetectingQb(false)
    }
  }

  const runDetectJf = async () => {
    setDetectingJf(true)
    setJfCandidates([])
    try {
      const r = await api.detectJellyfin(form.jellyfin_url)
      if (r.found && r.found.length > 0) {
        setJfCandidates(r.found)
        const first = r.found[0]
        setVal('jellyfin_url', first.url)
        const kindLbl = first.server_type === 'emby' ? 'Emby' : 'Jellyfin'
        toast.success(
          `已检测到 ${r.found.length} 个媒体服务器，已自动填入 ${kindLbl} · ${first.url}${first.server_name ? ` (${first.server_name})` : ''}`,
        )
      } else {
        toast.info(`已扫描 ${r.scanned} 个常见地址/端口（${r.elapsed_ms}ms），未发现 Jellyfin / Emby 服务`)
      }
    } catch (e) {
      toast.error((e as Error).message || '自动检测媒体服务器失败')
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
        toast.info(`已扫描 ${r.scanned} 个常见代理端口（10808/7890/7897 等），未检测到可用代理`)
      }
    } catch (e) {
      toast.error((e as Error).message || '自动检测代理失败')
    } finally {
      setDetectingProxy(false)
    }
  }

  const mediaType = (form.media_server_type || 'auto').toLowerCase()
  const activeMediaEmby = isEmbyServer(portalQ.data, mediaType === 'auto' ? undefined : mediaType)
  const activeMediaName = mediaServerDisplayName(portalQ.data, mediaType === 'auto' ? undefined : mediaType)
  const jfKeyPageUrl = buildJellyfinApiKeysUrl(
    form.jellyfin_url,
    form.jellyfin_public_url,
    portalQ.data,
    mediaType === 'auto' ? undefined : mediaType,
  )

  const saveAll = async () => {
    setSaving(true)
    try {
      const patch: Record<string, string> = {}
      for (const [k, isTouched] of Object.entries(touched)) {
        if (isTouched) patch[k] = form[k] ?? ''
      }
      await api.saveSettings({
        values: patch,
        clear_secrets: clearSecrets,
        complete_setup: true,
      })
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['settings'] }),
        qc.invalidateQueries({ queryKey: ['ping'] }),
        qc.invalidateQueries({ queryKey: ['portal'] }),
        qc.invalidateQueries({ queryKey: ['sources'] }),
        qc.invalidateQueries({ queryKey: ['tier-status'] }),
      ])
      setDirty(false)
      setTouched({})
      setClearSecrets([])
      toast.success('系统设置已保存并立即生效（无需重启容器）')
    } catch (e) {
      toast.error((e as Error).message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  if (settingsQ.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-28 rounded-2xl" />
        <Skeleton className="h-44 rounded-2xl" />
        <Skeleton className="h-44 rounded-2xl" />
      </div>
    )
  }

  const sources = settingsQ.data?.sources || {}
  const secrets = settingsQ.data?.secrets || {}

  const renderSecretInput = (key: string, label: string, placeholder: string) => {
    const meta = secrets[key]
    const pendingClear = clearSecrets.includes(key)
    return (
      <div>
        <div className="mb-1 flex items-center justify-between gap-2">
          <label className="text-[11px] text-slate-400">{label}</label>
          <div className="flex items-center gap-1.5">
            {pendingClear ? (
              <Badge variant="danger">保存后清空</Badge>
            ) : (
              <SourceTag source={meta?.source} isTmdb={key === 'tmdb_api_key'} />
            )}
            {meta?.is_set && meta?.source !== 'default' && (
              <button
                type="button"
                onClick={() => markClearSecret(key)}
                title={pendingClear ? '撤销清空' : '清空该密钥'}
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-slate-400 hover:bg-white/[0.08] hover:text-red-300 cursor-pointer"
              >
                <Trash2 className="h-3 w-3" />
                {pendingClear ? '撤销' : '清空'}
              </button>
            )}
          </div>
        </div>
        <Input
          type="password"
          autoComplete="new-password"
          name={`cfg-secret-${key}`}
          value={form[key] || ''}
          onChange={(e) => setVal(key, e.target.value)}
          placeholder={
            pendingClear
              ? '保存后将清空此项'
              : key === 'tmdb_api_key' && meta?.source === 'default'
                ? '当前使用内置公共体验 Key，建议填入自己的免费 Key 避免限流'
                : meta?.is_set
                  ? `已配置 (${meta.masked})，留空保持不变`
                  : placeholder
          }
        />
      </div>
    )
  }

  const renderTestResult = (target: TestTarget) => {
    const r = testRes[target]
    if (!r) return null
    return (
      <div
        className={cn(
          'flex flex-col gap-2 rounded-lg border px-3 py-2 text-xs',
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
    <div className="space-y-5">
      {/* Finder Version & Update Card */}
      <VersionUpdateCard />

      {/* Top Action Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/[0.08] bg-[#111520] p-4">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-white">服务端运行时配置</h2>
            {dirty && <Badge variant="warn">有未保存更改</Badge>}
          </div>
          <p className="mt-1 text-xs text-slate-400">
            UI 保存的配置写入服务端 <code className="text-slate-200">settings.json</code>，优先级高于 <code className="text-slate-200">.env</code>，保存即刻热生效。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="secondary" size="sm" onClick={() => setWizardOpen(true)}>
            <Wand2 className="h-3.5 w-3.5" />
            打开配置向导
          </Button>
          <Button size="sm" disabled={saving || !dirty} onClick={() => void saveAll()}>
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            保存全部更改
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Card 1: qBittorrent */}
        <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 sm:p-5 space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Download className="h-4 w-4 shrink-0 text-emerald-400" />
              <h3 className="text-sm font-semibold text-white whitespace-nowrap">qBittorrent 下载器</h3>
            </div>
            <div className="flex items-center gap-1.5">
              <Button size="sm" variant="ghost" disabled={detectingQb} onClick={() => void runDetectQb()}>
                {detectingQb ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wand2 className="h-3.5 w-3.5" />}
                自动检测
              </Button>
              <Button size="sm" variant="secondary" disabled={testing.qb} onClick={() => void runTest('qb')}>
                {testing.qb ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plug className="h-3.5 w-3.5" />}
                测试连接
              </Button>
            </div>
          </div>
          {qbCandidates.length > 1 && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
              <span>发现多个 qB：</span>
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
          <div className="space-y-3">
            <div>
              <div className="mb-1 flex items-center justify-between">
                <label className="text-[11px] text-slate-400">服务地址 (QB_URL)</label>
                <SourceTag source={sources.qb_url} />
              </div>
              <Input value={form.qb_url || ''} onChange={(e) => setVal('qb_url', e.target.value)} placeholder="http://host.docker.internal:8080" />
              <p className="mt-1 text-[10px] text-slate-500">
                宿主机请填 <code className="text-slate-300">http://host.docker.internal:端口</code> 或局域网 IP（可点上方「自动检测」），勿填 localhost；未安装可从{' '}
                <a
                  href="https://github.com/qbittorrent/qBittorrent/releases"
                  target="_blank"
                  rel="noreferrer"
                  className="text-sky-400 hover:underline"
                >
                  GitHub Releases
                </a>{' '}
                下载。
              </p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">用户名</label>
                <Input value={form.qb_user || ''} onChange={(e) => setVal('qb_user', e.target.value)} placeholder="admin" />
              </div>
              <div>{renderSecretInput('qb_pass', '密码', '输入 qB 密码')}</div>
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">外部 / 自定义面板地址（留空则 IP 访问时默认同源）</label>
              <Input value={form.qb_public_url || ''} onChange={(e) => setVal('qb_public_url', e.target.value)} placeholder="https://qb.example.com" />
            </div>
          </div>
          {renderTestResult('qb')}
        </section>

        {/* Card 2: Media Server (Jellyfin / Emby) */}
        <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 sm:p-5 space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Film className={cn('h-4 w-4 shrink-0', activeMediaEmby ? 'text-emerald-400' : 'text-indigo-400')} />
              <h3 className="text-sm font-semibold text-white whitespace-nowrap">媒体服务器（Jellyfin / Emby）</h3>
            </div>
            <div className="flex items-center gap-1.5">
              <Button size="sm" variant="ghost" disabled={detectingJf} onClick={() => void runDetectJf()}>
                {detectingJf ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wand2 className="h-3.5 w-3.5" />}
                自动检测
              </Button>
              <Button size="sm" variant="secondary" disabled={testing.jellyfin} onClick={() => void runTest('jellyfin')}>
                {testing.jellyfin ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plug className="h-3.5 w-3.5" />}
                测试连接
              </Button>
            </div>
          </div>

          {/* Server Type Selector: auto / jellyfin / emby */}
          <div className="flex flex-wrap items-center justify-between gap-2">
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
                    mediaType === opt.id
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
            {portalQ.data?.media_server?.type && (
              <span className="text-[11px] text-slate-400">
                当前运行：
                <strong className={activeMediaEmby ? 'text-emerald-300' : 'text-indigo-300'}>
                  {portalQ.data.media_server.display_name || activeMediaName}
                  {portalQ.data.media_server.version ? ` ${portalQ.data.media_server.version}` : ''}
                </strong>
              </span>
            )}
          </div>

          {jfCandidates.length > 1 && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
              <span>发现多个媒体服务器：</span>
              {jfCandidates.map((c) => (
                <button
                  key={c.url}
                  type="button"
                  onClick={() => setVal('jellyfin_url', c.url)}
                  className={cn(
                    'rounded-md border px-2 py-0.5 cursor-pointer',
                    c.server_type === 'emby'
                      ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20'
                      : 'border-indigo-500/30 bg-indigo-500/10 text-indigo-300 hover:bg-indigo-500/20',
                  )}
                >
                  {c.server_type === 'emby' ? 'Emby' : 'Jellyfin'} · {c.url}
                  {c.is_builtin ? ' · 内置' : ''}
                  {c.server_name ? ` (${c.server_name})` : ''}
                </button>
              ))}
            </div>
          )}
          <div className="space-y-3">
            <div>
              <div className="mb-1 flex items-center justify-between">
                <label className="text-[11px] text-slate-400">服务地址 (JELLYFIN_URL / EMBY_URL)</label>
                <SourceTag source={sources.jellyfin_url} />
              </div>
              <Input
                value={form.jellyfin_url || ''}
                onChange={(e) => setVal('jellyfin_url', e.target.value)}
                placeholder={activeMediaEmby ? 'http://emby:8096 或 http://192.168.1.10:8096' : 'http://jellyfin:8096'}
              />
              <p className="mt-1 text-[10px] text-slate-500">
                支持 Jellyfin 与 Emby（默认端口 8096）；Docker 内填服务名或宿主机地址（<code className="text-slate-300">http://host.docker.internal:端口</code> / 局域网 IP），可点上方「自动检测」。
              </p>
            </div>
            <div>
              {renderSecretInput('jellyfin_api_key', `${activeMediaName} API Key`, `粘贴 ${activeMediaName} 控制台生成的 API Key`)}
              <div className="mt-1.5 flex items-center justify-between gap-2 text-[10px] text-slate-500">
                <span>在 {activeMediaName} 控制台 → 高级 → API 密钥 中点「+」新建并复制。</span>
                <a
                  href={jfKeyPageUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex shrink-0 items-center gap-1 text-sky-400 hover:underline"
                >
                  打开 API 密钥页
                  <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="mb-1 flex items-center justify-between gap-2 text-[11px] text-slate-400">
                  <span>外部 / 自定义访问地址（留空则同源 IP 访问）</span>
                  {form.jellyfin_public_url ? (
                    <span className="rounded bg-blue-500/20 px-1.5 py-0.5 text-[10px] text-blue-300">
                      已自定义
                    </span>
                  ) : (
                    <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-300">
                      默认同源
                    </span>
                  )}
                </label>
                <Input value={form.jellyfin_public_url || ''} onChange={(e) => setVal('jellyfin_public_url', e.target.value)} placeholder="留空：局域网自动同源 / 外网按域名派生" />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">媒体库容器根</label>
                <Input value={form.jf_media_root || ''} onChange={(e) => setVal('jf_media_root', e.target.value)} placeholder="/media" />
              </div>
            </div>
          </div>
          {renderTestResult('jellyfin')}
        </section>

        {/* Card 3: TMDB & M-Team */}
        <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-5 space-y-4">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-sky-400" />
            <h3 className="text-sm font-semibold text-white">片源索引与刮削 API</h3>
          </div>

          <div className="space-y-2.5 border-b border-white/[0.06] pb-3.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-slate-200">TMDB 海报与榜单</span>
              <Button size="sm" variant="ghost" disabled={testing.tmdb} onClick={() => void runTest('tmdb')}>
                {testing.tmdb ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plug className="h-3 w-3" />}
                测试 TMDB
              </Button>
            </div>
            {renderSecretInput('tmdb_api_key', 'TMDB API Key（支持逗号多把轮换）', '填入 TMDB v3 API Key')}
            <div>
              <div className="mb-1 flex items-center justify-between gap-2">
                <label className="text-[11px] text-slate-400">TMDB 代理（可选）</label>
                <Button size="xs" variant="ghost" disabled={detectingProxy} onClick={() => void runDetectProxy()}>
                  {detectingProxy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Wand2 className="h-3 w-3" />}
                  自动检测代理
                </Button>
              </div>
              <Input value={form.tmdb_proxy || ''} onChange={(e) => setVal('tmdb_proxy', e.target.value)} placeholder="http://host.docker.internal:10808（自动检测 v2rayN / Clash）" />
              {proxyCandidates.length > 1 && (
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                  <span>发现多个代理：</span>
                  {proxyCandidates.map((c) => (
                    <button
                      key={c.url}
                      type="button"
                      onClick={() => setVal('tmdb_proxy', c.url)}
                      className="rounded-md border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-sky-300 hover:bg-sky-500/20 cursor-pointer"
                    >
                      {c.label} ({c.port})
                    </button>
                  ))}
                </div>
              )}
            </div>
            {renderTestResult('tmdb')}
          </div>

          <div className="space-y-2.5 border-b border-white/[0.06] pb-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-slate-200">M-Team 馒头 PT</span>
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
            {renderSecretInput('mteam_api_key', 'M-Team API Key', '粘贴馒头 x-api-key')}
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">API 域名</label>
              <Input value={form.mteam_base || ''} onChange={(e) => setVal('mteam_base', e.target.value)} placeholder="api2.m-team.cc" />
            </div>
            {renderTestResult('mteam')}

            {/* 馒头防删号保活登录（密码 + 动态验证码二级验证 2FA/TOTP） */}
            <div className="mt-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="text-xs font-medium text-slate-200">账号防删号保活（每日自动真登录）</span>
                  <p className="text-[10px] text-slate-500">
                    馒头 40 天不登录网页会删号（仅刷 API 不算活跃）；填好账号密码与二级验证密钥即可每天凌晨 03:00 自动保活。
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

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <div className="mb-1 flex items-center justify-between">
                    <label className="text-[11px] text-slate-400">登录用户名（非昵称）</label>
                    <SourceTag source={sources.mteam_user} />
                  </div>
                  <Input
                    value={form.mteam_user || ''}
                    onChange={(e) => setVal('mteam_user', e.target.value)}
                    placeholder="填入馒头登录账号"
                  />
                </div>
                <div>{renderSecretInput('mteam_pass', '登录密码', '填入馒头登录密码')}</div>
              </div>

              <div>
                {renderSecretInput(
                  'mteam_totp',
                  '动态验证码二级验证密钥（2FA / TOTP Base32 密钥）',
                  '例如 JBSWY3DPEHPK3PXP（填绑定时给的 Base32 密钥，不是 6 位临时数字）',
                )}
              </div>
              {renderTestResult('mteam_login')}
            </div>
            <MteamGuideModal open={showMteamGuide} onOpenChange={setShowMteamGuide} />
          </div>

          <div className="space-y-2.5 border-t border-white/[0.06] pt-3.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-slate-200">字幕补全（OpenSubtitles）</span>
            </div>
            {renderSecretInput('os_api_key', 'OpenSubtitles API Key', '填入 opensubtitles.com 的 API Key')}
            <p className="text-[11px] text-slate-500">
              用于给媒体库自动补中文字幕；留空则关闭自动补字幕。
            </p>
          </div>

          {adultAllowed && (
            <div className="space-y-2.5 border-t border-white/[0.06] pt-3.5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-slate-200">成人番号刮削（JavBus）</span>
                <button
                  type="button"
                  onClick={() => setVal('jav_scrape', (form.jav_scrape || '1') === '1' ? '0' : '1')}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors',
                    (form.jav_scrape || '1') === '1'
                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                      : 'border-white/15 bg-white/[0.04] text-slate-400',
                  )}
                >
                  {(form.jav_scrape || '1') === '1' ? '已开启' : '已关闭'}
                </button>
              </div>
              <p className="text-[11px] text-slate-500">
                识别种子名里的番号（如 SSIS-001）并刮削片名/演员/封面；关闭后番号不再刮削，回落到普通片名识别。
              </p>
            </div>
          )}
        </section>

        {/* Card 4: Storage Disks & Admin Auth */}
        <section className="rounded-2xl border border-white/[0.08] bg-[#111520] p-5 space-y-4">
          <div className="flex items-center gap-2">
            <HardDrive className="h-4 w-4 text-amber-400" />
            <h3 className="text-sm font-semibold text-white">存储硬盘与访问安全</h3>
          </div>

          <div className="space-y-3 border-b border-white/[0.06] pb-4">
            <DiskRootsPanel
              form={form}
              onChangeField={setVal}
              onOpenDirPicker={(key, title) => setPickerField({ key, title })}
            />
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">边下边播内部地址 (STREAM_INTERNAL)</label>
              <Input value={form.streamer_url || ''} onChange={(e) => setVal('streamer_url', e.target.value)} placeholder="http://streamer:8900" className="font-mono text-xs" />
            </div>
          </div>

          <div className="space-y-2.5">
            <div className="flex items-center gap-2">
              <Shield className="h-4 w-4 text-blue-400" />
              <span className="text-xs font-semibold text-white">管理员登录认证</span>
              <Badge variant={settingsQ.data?.auth_mode === 'account' ? 'ok' : 'muted'}>
                {settingsQ.data?.auth_mode === 'account' ? '已开启密码保护' : '免登录模式'}
              </Badge>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">管理员用户名</label>
                <Input value={form.finder_user || ''} onChange={(e) => setVal('finder_user', e.target.value)} placeholder="留空则关闭登录" />
              </div>
              <div>{renderSecretInput('finder_pass', '管理员密码', '设置登录密码')}</div>
            </div>
            <p className="text-[11px] text-slate-500">
              账号和密码需同时填写或同时清空；修改后系统会自动续签当前浏览器登录态。
            </p>
          </div>

          <div className="space-y-3 border-t border-white/[0.06] pt-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="text-xs font-semibold text-white">内容分级锁（6 位 PIN 码）</span>
                <Badge variant={pinEnabled ? (adultAllowed ? 'ok' : 'primary') : 'muted'}>
                  {pinEnabled ? (adultAllowed ? 'L2 完整模式' : 'L1 纯净模式') : '未开启'}
                </Badge>
              </div>
              {pinEnabled && (
                <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16]/80 p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => {
                      if (adultAllowed) void lockNow()
                    }}
                    className={cn(
                      'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                      !adultAllowed ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-slate-200',
                    )}
                  >
                    L1 纯净模式
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (!adultAllowed) openUnlockModal()
                    }}
                    className={cn(
                      'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                      adultAllowed ? 'bg-emerald-600 text-white' : 'text-slate-400 hover:text-slate-200',
                    )}
                  >
                    L2 完整模式
                  </button>
                </div>
              )}
            </div>
            {pinEnabled && !adultAllowed ? (
              <p className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/70 px-3 py-2 text-[11px] text-slate-400">
                当前处于 L1 纯净模式（已隐藏所有成人内容）；点击上方「L2 完整模式」、按 <kbd className="rounded border border-white/15 px-1 font-mono text-[10px]">Alt+Shift+L</kbd> 或连点左上角图标 5 次输入 6 位 PIN 码即可切换至 L2 并修改 PIN 设置。
              </p>
            ) : (
              <>
                <div>
                  {renderSecretInput(
                    'adult_pin',
                    '6 位数字 PIN 码（留空 = 关闭分级）',
                    '输入 6 位纯数字，如 123456',
                  )}
                </div>
                <p className="text-[11px] text-slate-500">
                  开启后可在上方自由切换 L1 纯净模式 / L2 完整模式（从 L1 切至 L2 需输入 6 位 PIN；关闭浏览器或点击顶栏「落锁」自动回到 L1）。
                </p>
              </>
            )}
          </div>
        </section>
      </div>

      {/* qBittorrent Download Speed, Queue & PT Settings (synced with Brush Center) */}
      <QbSettingsCard />

      {/* Multi-Channel Push Notification Settings */}
      <NotifySettingsCard
        form={form}
        setVal={setVal}
        renderSecretInput={renderSecretInput}
      />

      {dirty && (
        <div className="sticky bottom-[calc(68px+var(--safe-bottom))] md:bottom-3 z-30 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-blue-500/35 bg-[#111520]/95 px-4 py-3 shadow-2xl backdrop-blur-md">
          <div className="flex items-center gap-2 text-xs text-slate-200">
            <span className="h-2 w-2 rounded-full bg-amber-400 animate-pulse" />
            <span>
              有 {Object.keys(touched).length + clearSecrets.length} 项未保存修改，保存后立即生效（无需重启容器）
            </span>
          </div>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="ghost"
              disabled={saving}
              onClick={() => {
                if (settingsQ.data?.values) setForm({ ...settingsQ.data.values })
                setTouched({})
                setClearSecrets([])
                setDirty(false)
              }}
            >
              放弃修改
            </Button>
            <Button size="sm" disabled={saving} onClick={() => void saveAll()}>
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
              保存并立即生效
            </Button>
          </div>
        </div>
      )}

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

      <SetupWizardModal
        open={wizardOpen}
        onOpenChange={setWizardOpen}
        initialData={settingsQ.data}
      />
    </div>
  )
}
