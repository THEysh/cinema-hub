import { useEffect, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Film,
  Loader2,
  Plus,
  Search,
  SlidersHorizontal,
  Sparkles,
  Tv,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  posterUrl,
  type SubCreatePayload,
  type SubDryrunResp,
  type SubscriptionItem,
  type TmdbSearchCandidate,
} from '@/lib/api'
import { Sheet, SheetContent } from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { CategoryPicker } from '@/components/shared/CategoryPicker'
import { DryrunModal } from '@/components/subscriptions/DryrunModal'

export interface SubPrefill {
  tmdb_id?: number | string | null
  type: 'movie' | 'tv'
  title: string
  original_title?: string
  year?: number | string | null
  season?: number | null
  poster?: string
}

interface SubFormDrawerProps {
  open: boolean
  onClose: () => void
  editing: SubscriptionItem | null
  prefill?: SubPrefill | null
  onSaved: (item: SubscriptionItem) => void
}

const RES_OPTIONS = ['2160p', '1080p', '720p'] as const

export function SubFormDrawer({
  open,
  onClose,
  editing,
  prefill,
  onSaved,
}: SubFormDrawerProps) {
  // Required / Core fields
  const [mtype, setMtype] = useState<'movie' | 'tv'>('tv')
  const [tmdbId, setTmdbId] = useState<number | null>(null)
  const [title, setTitle] = useState('')
  const [originalTitle, setOriginalTitle] = useState('')
  const [season, setSeason] = useState<string>('')
  const [startEpisode, setStartEpisode] = useState('1')
  const [startEpTouched, setStartEpTouched] = useState(false)
  const [poster, setPoster] = useState('')
  const [tmdbQ, setTmdbQ] = useState('')
  const [tmdbHits, setTmdbHits] = useState<TmdbSearchCandidate[]>([])
  const [tmdbSearching, setTmdbSearching] = useState(false)

  // Collapsible optional settings
  const [moreOpen, setMoreOpen] = useState(false)
  const [year, setYear] = useState('')
  const [aliases, setAliases] = useState<string[]>([])
  const [aliasInput, setAliasInput] = useState('')
  const [disk, setDisk] = useState('')
  const [catPath, setCatPath] = useState('tv')
  const [sources, setSources] = useState<string[]>(['mteam'])
  const [res, setRes] = useState<string[]>(['2160p', '1080p'])
  const [subtitle, setSubtitle] = useState<'any' | 'zh'>('zh')
  const [subtitleLoose, setSubtitleLoose] = useState(true)
  const [includeText, setIncludeText] = useState('')
  const [excludeText, setExcludeText] = useState('CAM, TS')
  const [minGb, setMinGb] = useState('0')
  const [maxGb, setMaxGb] = useState('0')
  const [freeOnly, setFreeOnly] = useState(false)
  const [policy, setPolicy] = useState<'strict' | 'wait'>('strict')
  const [waitHours, setWaitHours] = useState('24')
  const [hotInterval, setHotInterval] = useState('3')

  // Dry-run state
  const [dryOpen, setDryOpen] = useState(false)
  const [dryResult, setDryResult] = useState<SubDryrunResp | null>(null)

  const disksQ = useQuery({
    queryKey: ['disks'],
    queryFn: api.disks,
    enabled: open,
    staleTime: 30_000,
  })
  const sourcesQ = useQuery({
    queryKey: ['sources'],
    queryFn: api.sources,
    enabled: open,
    staleTime: 60_000,
  })

  const parsedSeason = mtype === 'tv' && season.trim() && Number(season) > 0 ? Math.floor(Number(season)) : null

  // Live query local media library when user picks or types a title
  const localQ = useQuery({
    queryKey: ['sub-local', tmdbId, mtype, parsedSeason, title.trim()],
    queryFn: () =>
      api.subLocal({
        tmdb_id: tmdbId,
        type: mtype,
        season: parsedSeason,
        title: title.trim(),
      }),
    enabled: open && (!!tmdbId || title.trim().length >= 2),
    staleTime: 15_000,
  })

  // Initialize form whenever drawer opens / editing / prefill changes
  useEffect(() => {
    if (!open) return
    setTmdbHits([])
    setTmdbQ('')
    setAliasInput('')
    setMoreOpen(!!editing)
    if (editing) {
      const t = editing.target
      setMtype(t.type)
      setTmdbId(t.tmdb_id ?? null)
      setTitle(t.title || '')
      setOriginalTitle(t.original_title || '')
      setYear(t.year ? String(t.year) : '')
      setSeason(t.season != null && t.season > 0 ? String(t.season) : '')
      setPoster(t.poster || '')
      setAliases(t.aliases || [])
      setDisk(editing.dest.disk || '')
      setCatPath(editing.dest.cat_path || editing.dest.cat_key || (t.type === 'tv' ? 'tv' : 'movies'))
      setSources(editing.sources?.length ? editing.sources : ['mteam'])
      setRes(editing.rule.res || [])
      setSubtitle(editing.rule.subtitle || 'any')
      setSubtitleLoose(editing.rule.subtitle_loose ?? true)
      setIncludeText((editing.rule.include || []).join(', '))
      setExcludeText((editing.rule.exclude || []).join(', '))
      setMinGb(String(editing.rule.min_gb || 0))
      setMaxGb(String(editing.rule.max_gb || 0))
      setFreeOnly(!!editing.rule.free_only)
      setPolicy(editing.rule.policy || 'strict')
      setWaitHours(String(editing.rule.wait_hours || 24))
      setStartEpisode(String(editing.rule.start_episode || 1))
      setStartEpTouched(true)
      setHotInterval(String(editing.schedule?.hot_interval_min || 3))
    } else if (prefill) {
      setMtype(prefill.type)
      setTmdbId(prefill.tmdb_id != null && String(prefill.tmdb_id).trim() ? Number(prefill.tmdb_id) : null)
      setTitle(prefill.title || '')
      setOriginalTitle(prefill.original_title || '')
      setYear(prefill.year ? String(prefill.year).slice(0, 4) : '')
      setSeason(prefill.season != null && prefill.season > 0 ? String(prefill.season) : '')
      setPoster(prefill.poster || '')
      setAliases(prefill.original_title && prefill.original_title !== prefill.title ? [prefill.original_title] : [])
      setDisk('')
      setCatPath(prefill.type === 'tv' ? 'tv' : 'movies')
      setSources(
        sourcesQ.data?.mteam
          ? ['mteam']
          : (sourcesQ.data?.items || []).filter((i) => !i.adult).slice(0, 3).map((i) => i.id),
      )
      setRes(['2160p', '1080p'])
      setSubtitle('zh')
      setSubtitleLoose(true)
      setIncludeText('')
      setExcludeText('CAM, TS')
      setMinGb('0')
      setMaxGb('0')
      setFreeOnly(false)
      setPolicy('strict')
      setWaitHours('24')
      setStartEpisode('1')
      setStartEpTouched(false)
      setHotInterval('3')
    } else {
      setMtype('tv')
      setTmdbId(null)
      setTitle('')
      setOriginalTitle('')
      setYear('')
      setSeason('')
      setPoster('')
      setAliases([])
      setDisk('')
      setCatPath('tv')
      setSources(['mteam'])
      setRes(['2160p', '1080p'])
      setSubtitle('zh')
      setSubtitleLoose(true)
      setIncludeText('')
      setExcludeText('CAM, TS')
      setMinGb('0')
      setMaxGb('0')
      setFreeOnly(false)
      setPolicy('strict')
      setWaitHours('24')
      setStartEpisode('1')
      setStartEpTouched(false)
      setHotInterval('3')
    }
  }, [open, editing, prefill])

  // Auto-fill startEpisode from local library next_ep when creating a new TV sub
  useEffect(() => {
    if (!open || editing || mtype !== 'tv' || startEpTouched) return
    if (localQ.data?.ok && localQ.data.max_ep > 0) {
      setStartEpisode(String(localQ.data.next_ep))
    }
  }, [open, editing, mtype, startEpTouched, localQ.data])

  // Auto-select available non-adult sources when mteam is not configured
  useEffect(() => {
    if (!open || editing) return
    const items = sourcesQ.data?.items || []
    if (!items.length) return
    const validIds = new Set(items.map((i) => i.id))
    const hasValid = sources.some((s) => validIds.has(s))
    if (!hasValid) {
      const def = items.filter((i) => !i.adult).slice(0, 3).map((i) => i.id)
      if (def.length) setSources(def)
    }
  }, [open, editing, sourcesQ.data])

  const doTmdbSearch = async () => {
    const q = tmdbQ.trim()
    if (!q) return
    setTmdbSearching(true)
    try {
      const res = await api.tmdbSearch(q, mtype)
      setTmdbHits(res.items || [])
      if (!res.items?.length) toast.info('TMDB 未找到匹配作品，也可手动填片名')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'TMDB 搜索失败')
    } finally {
      setTmdbSearching(false)
    }
  }

  const pickTmdb = (c: TmdbSearchCandidate) => {
    setTmdbId(Number(c.tmdb_id) || null)
    setTitle(c.title)
    setOriginalTitle(c.original || '')
    setYear(c.year || '')
    setPoster(c.poster || '')
    setAliases(c.original && c.original !== c.title ? [c.original] : [])
    setStartEpTouched(false)
    setTmdbHits([])
  }

  const buildPayload = (): SubCreatePayload => {
    const splitCsv = (s: string) =>
      s
        .split(/[,，\n]/)
        .map((x) => x.trim())
        .filter(Boolean)
    const catKey = catPath.includes('/') ? catPath.split('/')[0] : catPath || (mtype === 'tv' ? 'tv' : 'movies')
    const startEpNum = mtype === 'tv' ? Math.max(1, Math.floor(Number(startEpisode) || 0)) : 1
    return {
      enabled: editing ? editing.enabled : true,
      target: {
        tmdb_id: tmdbId,
        type: mtype,
        title: title.trim(),
        original_title: originalTitle.trim(),
        year: year.trim() ? Number(year.trim().slice(0, 4)) || null : null,
        season: parsedSeason,
        aliases,
        poster,
      },
      dest: {
        disk,
        cat_key: catKey,
        cat_path: catPath,
      },
      sources: sources.length ? sources : ['mteam'],
      rule: {
        res,
        subtitle,
        subtitle_loose: subtitleLoose,
        include: splitCsv(includeText),
        exclude: splitCsv(excludeText),
        min_gb: Math.max(0, Number(minGb) || 0),
        max_gb: Math.max(0, Number(maxGb) || 0),
        free_only: freeOnly,
        policy,
        wait_hours: Math.max(1, Number(waitHours) || 24),
        backfill: startEpNum === 1,
        start_episode: startEpNum,
      },
      schedule: {
        hot_interval_min: Math.max(2, Math.min(1440, Number(hotInterval) || 3)),
      },
    }
  }

  const saveMut = useMutation({
    mutationFn: async () => {
      if (!title.trim()) throw new Error('请填写或搜索选择影片名称')
      if (mtype === 'tv' && (!startEpisode.trim() || Number(startEpisode) < 1)) {
        throw new Error('请填写有效的开始集数（≥ 1）')
      }
      const payload = buildPayload()
      if (editing) {
        return api.subUpdate(editing.id, payload)
      }
      return api.subCreate(payload)
    },
    onSuccess: (res) => {
      if (!res.ok || !res.item) {
        toast.error(res.error || '保存失败')
        return
      }
      toast.success(editing ? '已更新订阅' : '已添加订阅，即将排入检查')
      onSaved(res.item)
      onClose()
    },
    onError: (err: Error) => toast.error(err.message || '保存失败'),
  })

  const dryMut = useMutation({
    mutationFn: () => {
      if (!title.trim()) throw new Error('请先填写或选择影片名称')
      return api.subDryrunPreview(buildPayload())
    },
    onSuccess: (data) => setDryResult(data),
    onError: (err: Error) => setDryResult({ ok: false, error: err.message }),
  })

  const handleDryrun = () => {
    setDryResult(null)
    setDryOpen(true)
    dryMut.mutate()
  }

  const toggleSource = (id: string) => {
    setSources((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const toggleRes = (r: string) => {
    setRes((prev) => (prev.includes(r) ? prev.filter((x) => x !== r) : [...prev, r]))
  }

  const addAlias = () => {
    const v = aliasInput.trim()
    if (v && !aliases.includes(v)) setAliases([...aliases, v])
    setAliasInput('')
  }

  const disks = disksQ.data?.disks || []
  const sourceItems = sourcesQ.data?.items || []
  const pausedSources = sourcesQ.data?.guard?.paused || []
  const localInfo = localQ.data

  const optionalSummary = [
    mtype === 'tv' ? (parsedSeason ? `S${String(parsedSeason).padStart(2, '0')}` : '全季') : null,
    disk || '默认盘',
    catPath || (mtype === 'tv' ? 'tv' : 'movies'),
    res.length ? res.join('/') : '不限画质',
    subtitle === 'zh' ? '中字' : '不限字幕',
    `${sources.length} 个源`,
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <>
      <Sheet open={open} onOpenChange={(o) => !o && onClose()}>
        <SheetContent
          title={editing ? '编辑订阅' : '新建订阅'}
          description="只需填影片与开始集数即可保存，其余条件均已设好默认值"
          className="md:w-[540px]"
        >
          <div className="flex flex-col h-full">
            <div className="flex-1 space-y-5 p-5 pb-24">
              {/* Core Required Section */}
              <section className="space-y-3.5">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-blue-300">
                    必填信息
                  </h3>
                  <span className="text-[11px] text-slate-500">带 * 为必填</span>
                </div>

                {/* Type Toggle */}
                <div className="flex gap-2">
                  {(['tv', 'movie'] as const).map((k) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => {
                        setMtype(k)
                        if (!editing) setCatPath(k === 'tv' ? 'tv' : 'movies')
                      }}
                      className={`flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl border py-2 text-xs font-medium transition-colors cursor-pointer ${
                        mtype === k
                          ? 'border-blue-500/50 bg-blue-500/15 text-blue-200'
                          : 'border-white/[0.08] bg-white/[0.02] text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {k === 'tv' ? <Tv className="h-3.5 w-3.5" /> : <Film className="h-3.5 w-3.5" />}
                      {k === 'tv' ? '剧集 / 动漫' : '电影'}
                    </button>
                  ))}
                </div>

                {/* TMDB Search */}
                <div className="flex gap-2">
                  <Input
                    value={tmdbQ}
                    onChange={(e) => setTmdbQ(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), doTmdbSearch())}
                    placeholder="搜 TMDB 自动带入片名、IMDb、年份与集数…"
                    className="h-9 text-xs"
                  />
                  <Button type="button" size="sm" variant="secondary" onClick={doTmdbSearch} disabled={tmdbSearching}>
                    {tmdbSearching ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
                    搜 TMDB
                  </Button>
                </div>

                {tmdbHits.length > 0 && (
                  <div className="max-h-48 overflow-y-auto rounded-xl border border-white/10 bg-[#0B0F19] p-1.5 space-y-1">
                    {tmdbHits.map((c) => (
                      <button
                        key={c.tmdb_id}
                        type="button"
                        onClick={() => pickTmdb(c)}
                        className="flex w-full items-center gap-2.5 rounded-lg p-1.5 text-left hover:bg-white/[0.06] cursor-pointer"
                      >
                        <div className="h-10 w-7 shrink-0 overflow-hidden rounded bg-white/5">
                          {c.poster && <img src={c.poster} alt="" className="h-full w-full object-cover" />}
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="text-xs font-medium text-white truncate">
                            {c.title} {c.year ? `(${c.year})` : ''}
                          </div>
                          {c.original && <div className="text-[11px] text-slate-400 truncate">{c.original}</div>}
                        </div>
                        <Badge variant="default">TMDB #{c.tmdb_id}</Badge>
                      </button>
                    ))}
                  </div>
                )}

                {/* Title + Season + Start Episode */}
                <div className="flex gap-3">
                  {poster && (
                    <div className="h-24 w-16 shrink-0 overflow-hidden rounded-lg border border-white/10 bg-white/5">
                      <img src={posterUrl(poster, 'w342')} alt="" className="h-full w-full object-cover" />
                    </div>
                  )}
                  <div className="flex-1 grid grid-cols-2 gap-2.5">
                    <div className="col-span-2">
                      <label className="text-[11px] text-slate-300">
                        片名 <span className="text-rose-400">*</span>
                      </label>
                      <Input
                        value={title}
                        onChange={(e) => setTitle(e.target.value)}
                        placeholder="如：凡人修仙传"
                        className="mt-1 h-9 text-xs"
                      />
                    </div>
                    {mtype === 'tv' && (
                      <div className="col-span-2">
                        <label className="text-[11px] text-slate-300">
                          开始集数 <span className="text-rose-400">*</span>
                        </label>
                        <Input
                          type="number"
                          min={1}
                          value={startEpisode}
                          onChange={(e) => {
                            setStartEpisode(e.target.value)
                            setStartEpTouched(true)
                          }}
                          placeholder="如：200 或 1100"
                          className="mt-1 h-9 text-xs"
                        />
                      </div>
                    )}
                  </div>
                </div>

                {/* Local Library Status Hint */}
                {localInfo?.ok && localInfo.owned && (
                  <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200 flex items-start gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400 mt-0.5" />
                    <div className="space-y-0.5">
                      {mtype === 'tv' ? (
                        <>
                          <div>
                            本地片库已有 <strong className="tnum">{localInfo.count}</strong> 集（最高第{' '}
                            <strong className="tnum">{localInfo.max_ep}</strong> 集）
                          </div>
                          <div className="text-[11px] text-emerald-300/80">
                            下载时会自动核对本地片库：已存在的集直接跳过，缺失集或第 {localInfo.next_ep} 集起自动下载
                          </div>
                        </>
                      ) : (
                        <div>本地片库已存在该电影，自动匹配时将直接跳过</div>
                      )}
                    </div>
                  </div>
                )}
              </section>

              {/* Collapsible Optional Section */}
              <section className="rounded-2xl border border-white/[0.08] bg-white/[0.02] overflow-hidden">
                <button
                  type="button"
                  onClick={() => setMoreOpen((v) => !v)}
                  className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left hover:bg-white/[0.03] transition-colors cursor-pointer"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 text-xs font-medium text-slate-200">
                      <SlidersHorizontal className="h-3.5 w-3.5 text-blue-400" />
                      更多设置（可选）
                    </div>
                    {!moreOpen && (
                      <div className="mt-0.5 text-[11px] text-slate-400 truncate">{optionalSummary}</div>
                    )}
                  </div>
                  {moreOpen ? (
                    <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
                  ) : (
                    <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
                  )}
                </button>

                {moreOpen && (
                  <div className="border-t border-white/[0.06] p-4 space-y-5">
                    {/* Season & Year & Aliases */}
                    <div className="space-y-2.5">
                      <div className="grid grid-cols-2 gap-2.5">
                        {mtype === 'tv' && (
                          <div className="col-span-2">
                            <label className="text-[11px] text-slate-400">
                              限定季号（留空 = 不限季，长篇番剧如航海王/柯南推荐留空；美剧/季番可填如 2）
                            </label>
                            <Input
                              type="number"
                              min={1}
                              value={season}
                              onChange={(e) => setSeason(e.target.value)}
                              placeholder="不限（全部季）"
                              className="mt-1 h-8 text-xs"
                            />
                          </div>
                        )}
                        <div>
                          <label className="text-[11px] text-slate-400">年份</label>
                          <Input value={year} onChange={(e) => setYear(e.target.value)} placeholder="2026" className="mt-1 h-8 text-xs" />
                        </div>
                        <div>
                          <label className="text-[11px] text-slate-400">检查间隔（分钟，2–1440）</label>
                          <Input
                            type="number"
                            min={2}
                            max={1440}
                            value={hotInterval}
                            onChange={(e) => setHotInterval(e.target.value)}
                            className="mt-1 h-8 text-xs"
                          />
                          <p className="mt-1 text-[10px] text-slate-500">
                            热档按此间隔；温档 ≥15 分钟且不短于此值
                          </p>
                        </div>
                      </div>
                      <div>
                        <label className="text-[11px] text-slate-400">别名（用于匹配英文名 / 译名）</label>
                        <div className="mt-1 flex gap-1.5">
                          <Input
                            value={aliasInput}
                            onChange={(e) => setAliasInput(e.target.value)}
                            onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), addAlias())}
                            placeholder="输入别名后回车或点添加"
                            className="h-8 text-xs"
                          />
                          <Button type="button" size="xs" variant="secondary" onClick={addAlias}>
                            <Plus className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                        {aliases.length > 0 && (
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            {aliases.map((al) => (
                              <span
                                key={al}
                                className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.05] px-2 py-0.5 text-[11px] text-slate-200"
                              >
                                {al}
                                <button
                                  type="button"
                                  onClick={() => setAliases(aliases.filter((x) => x !== al))}
                                  className="text-slate-400 hover:text-white cursor-pointer"
                                >
                                  <X className="h-3 w-3" />
                                </button>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Destination */}
                    <div className="space-y-2.5 border-t border-white/[0.06] pt-4">
                      <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">下载位置</h4>
                      <div>
                        <label className="text-[11px] text-slate-400">目标磁盘（满盘暂停，绝不自动换盘）</label>
                        <select
                          value={disk}
                          onChange={(e) => setDisk(e.target.value)}
                          className="mt-1 h-8 w-full rounded-xl border border-white/[0.1] bg-[#0B0F19] px-3 text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
                        >
                          <option value="">默认磁盘</option>
                          {disks.map((d) => {
                            const disabled = !d.online || d.writable === false || (d.free_gb != null && d.free_gb < 2)
                            return (
                              <option key={d.id} value={d.id} disabled={disabled}>
                                {d.label || d.id} — 剩余 {d.free_gb != null ? `${d.free_gb} GB` : '未知'}
                                {!d.online ? '（已离线）' : d.writable === false ? '（只读）' : disabled ? '（空间不足）' : ''}
                              </option>
                            )
                          })}
                        </select>
                      </div>
                      <div>
                        <label className="text-[11px] text-slate-400">入库分类</label>
                        <CategoryPicker value={catPath} onChange={setCatPath} compact className="mt-1" />
                      </div>
                    </div>

                    {/* Sources */}
                    <div className="space-y-2 border-t border-white/[0.06] pt-4">
                      <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">搜索源</h4>
                      <div className="flex flex-wrap gap-1.5">
                        {sourceItems.map((src) => {
                          const active = sources.includes(src.id)
                          return (
                            <button
                              key={src.id}
                              type="button"
                              onClick={() => toggleSource(src.id)}
                              className={`rounded-lg border px-2.5 py-1 text-xs transition-colors cursor-pointer ${
                                active
                                  ? 'border-blue-500/50 bg-blue-500/20 text-blue-100'
                                  : 'border-white/[0.08] bg-white/[0.02] text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              {src.name}
                              {src.private ? ' · PT' : ''}
                            </button>
                          )
                        })}
                        {pausedSources.map((name) => (
                          <span
                            key={`paused-${name}`}
                            title="代理守卫已暂停该源"
                            className="rounded-lg border border-white/[0.05] bg-white/[0.01] px-2.5 py-1 text-xs text-slate-600 line-through cursor-not-allowed"
                          >
                            {name}（已暂停）
                          </span>
                        ))}
                      </div>
                      {pausedSources.length > 0 && (
                        <p className="text-[11px] text-amber-300/80 flex items-center gap-1">
                          <AlertTriangle className="h-3 w-3 shrink-0" />
                          {pausedSources.length} 个源被代理守卫暂停，已置灰
                        </p>
                      )}
                    </div>

                    {/* Filters & Policy */}
                    <div className="space-y-3 border-t border-white/[0.06] pt-4">
                      <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">过滤与策略</h4>

                      <div>
                        <label className="text-[11px] text-slate-400">分辨率（不选表示不限）</label>
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                          {RES_OPTIONS.map((r) => {
                            const active = res.includes(r)
                            return (
                              <button
                                key={r}
                                type="button"
                                onClick={() => toggleRes(r)}
                                className={`rounded-lg border px-3 py-1 text-xs font-medium cursor-pointer ${
                                  active
                                    ? 'border-blue-500/50 bg-blue-500/20 text-blue-100'
                                    : 'border-white/[0.08] bg-white/[0.02] text-slate-400'
                                }`}
                              >
                                {r === '2160p' ? '4K / 2160p' : r}
                              </button>
                            )
                          })}
                        </div>
                      </div>

                      <div className="space-y-2">
                        <label className="text-[11px] text-slate-400">中文字幕</label>
                        <div className="flex gap-2">
                          {[
                            { k: 'any' as const, label: '不限' },
                            { k: 'zh' as const, label: '必须中字' },
                          ].map((opt) => (
                            <button
                              key={opt.k}
                              type="button"
                              onClick={() => setSubtitle(opt.k)}
                              className={`flex-1 rounded-lg border py-1.5 text-xs cursor-pointer ${
                                subtitle === opt.k
                                  ? 'border-blue-500/50 bg-blue-500/20 text-blue-100'
                                  : 'border-white/[0.08] bg-white/[0.02] text-slate-400'
                              }`}
                            >
                              {opt.label}
                            </button>
                          ))}
                        </div>
                        {subtitle === 'zh' && (
                          <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={subtitleLoose}
                              onChange={(e) => setSubtitleLoose(e.target.checked)}
                              className="rounded border-white/20 bg-transparent"
                            />
                            信任标题/副标题关键词兜底（关闭则馒头仅认站内官方中字标）
                          </label>
                        )}
                      </div>

                      <div className="grid grid-cols-2 gap-2.5">
                        <div>
                          <label className="text-[11px] text-slate-400">最小体积 (GB, 0不限)</label>
                          <Input type="number" min={0} step="0.5" value={minGb} onChange={(e) => setMinGb(e.target.value)} className="mt-1 h-8 text-xs" />
                        </div>
                        <div>
                          <label className="text-[11px] text-slate-400">最大体积 (GB, 0不限)</label>
                          <Input type="number" min={0} step="0.5" value={maxGb} onChange={(e) => setMaxGb(e.target.value)} className="mt-1 h-8 text-xs" />
                        </div>
                        <div>
                          <label className="text-[11px] text-slate-400">必须包含关键词（逗号分隔）</label>
                          <Input value={includeText} onChange={(e) => setIncludeText(e.target.value)} placeholder="如：HDR, 60fps" className="mt-1 h-8 text-xs" />
                        </div>
                        <div>
                          <label className="text-[11px] text-slate-400">排除关键词（逗号分隔）</label>
                          <Input value={excludeText} onChange={(e) => setExcludeText(e.target.value)} placeholder="如：CAM, TS" className="mt-1 h-8 text-xs" />
                        </div>
                      </div>

                      <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={freeOnly}
                          onChange={(e) => setFreeOnly(e.target.checked)}
                          className="rounded border-white/20 bg-transparent"
                        />
                        仅下载 Free（免费）资源
                      </label>

                      <div className="space-y-2">
                        <label className="text-[11px] text-slate-400">匹配策略</label>
                        <div className="grid grid-cols-3 gap-1.5">
                          <button
                            type="button"
                            onClick={() => setPolicy('strict')}
                            className={`rounded-lg border py-1.5 text-xs cursor-pointer ${
                              policy === 'strict'
                                ? 'border-blue-500/50 bg-blue-500/20 text-blue-100'
                                : 'border-white/[0.08] bg-white/[0.02] text-slate-400'
                            }`}
                          >
                            严格（默认）
                          </button>
                          <button
                            type="button"
                            onClick={() => setPolicy('wait')}
                            className={`rounded-lg border py-1.5 text-xs cursor-pointer ${
                              policy === 'wait'
                                ? 'border-blue-500/50 bg-blue-500/20 text-blue-100'
                                : 'border-white/[0.08] bg-white/[0.02] text-slate-400'
                            }`}
                          >
                            等待窗口
                          </button>
                          <button
                            type="button"
                            disabled
                            title="洗版升级将在 P3 阶段提供"
                            className="rounded-lg border border-white/[0.05] bg-white/[0.01] py-1.5 text-xs text-slate-600 cursor-not-allowed"
                          >
                            升级 (P3)
                          </button>
                        </div>
                        {policy === 'wait' && (
                          <div className="flex items-center gap-2 text-xs text-slate-300">
                            <span>等待窗口：</span>
                            <Input
                              type="number"
                              min={1}
                              max={168}
                              value={waitHours}
                              onChange={(e) => setWaitHours(e.target.value)}
                              className="h-8 w-20 text-xs"
                            />
                            <span className="text-slate-400">小时后未出达标版本再降级</span>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                )}
              </section>
            </div>

            {/* Sticky Footer */}
            <div className="sticky bottom-0 flex items-center justify-between gap-2 border-t border-white/[0.08] bg-[#10141F]/95 px-5 py-3.5 backdrop-blur-xl">
              <Button type="button" variant="outline" size="sm" onClick={handleDryrun} disabled={dryMut.isPending}>
                <Sparkles className="h-3.5 w-3.5 text-blue-400" />
                试运行
              </Button>
              <div className="flex items-center gap-2">
                <Button type="button" variant="ghost" size="sm" onClick={onClose}>
                  取消
                </Button>
                <Button type="button" size="sm" onClick={() => saveMut.mutate()} disabled={saveMut.isPending}>
                  {saveMut.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  保存
                </Button>
              </div>
            </div>
          </div>
        </SheetContent>
      </Sheet>

      <DryrunModal
        open={dryOpen}
        onClose={() => setDryOpen(false)}
        loading={dryMut.isPending}
        result={dryResult}
        title={title}
      />
    </>
  )
}
