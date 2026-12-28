import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  CheckSquare,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  Eye,
  File,
  FileText,
  Film,
  Folder,
  FolderOpen,
  Image as ImageIcon,
  Loader2,
  MinusSquare,
  RefreshCw,
  Search,
  Square,
  Target,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { copyTextSafe } from '@/lib/clipboard'
import { api, splitCategoryPath, type MetaItem, type TorrentFileItem } from '@/lib/api'
import { fileMatchesIntent, type SearchIntent } from '@/lib/episodeIntent'
import { cn, fmtBytes } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { ModalShell } from '@/components/ui/ModalShell'
import { CategoryPicker } from '@/components/shared/CategoryPicker'

const VIDEO_RE = /\.(mkv|mp4|avi|wmv|mov|ts|m2ts|flv|webm|rmvb|iso)$/i
const SUB_RE = /\.(srt|ass|ssa|vtt|sub|idx|sup)$/i
const IMG_RE = /\.(jpg|jpeg|png|gif|webp|bmp|avif)$/i

// 62：手机上一行只放得下 40 来个字符（[凡人修仙传].A.Mortal's.Journey.S01E18 就被切了），
// 文件/目录名改成两行，足够放下常见的长片名；更长的名字点一下看全文。
const ROW_HEIGHT = 62 // Fixed height (2-line name + meta line) for the virtualized folder tree
const VIEWPORT_H = 380
const OVERSCAN = 8

interface DirNode {
  path: string
  name: string
  depth: number
  dirs: DirNode[]
  files: Array<{ file: TorrentFileItem; basename: string }>
  allIndices: number[]
  totalSize: number
  fileCount: number
}

type FlatTreeRow =
  | { kind: 'dir'; node: DirNode; depth: number; open: boolean }
  | { kind: 'file'; file: TorrentFileItem; basename: string; depth: number }

function naturalCmp(a: string, b: string): number {
  return a.localeCompare(b, 'zh-Hans-CN', { numeric: true, sensitivity: 'base' })
}

function buildFileTree(list: TorrentFileItem[]): { root: DirNode; allDirPaths: string[] } {
  const root: DirNode = {
    path: '',
    name: '',
    depth: -1,
    dirs: [],
    files: [],
    allIndices: [],
    totalSize: 0,
    fileCount: 0,
  }
  const dirMap = new Map<string, DirNode>()
  dirMap.set('', root)
  const allDirPaths: string[] = []

  const ensureDir = (dirPath: string): DirNode => {
    const hit = dirMap.get(dirPath)
    if (hit) return hit
    const parts = dirPath.split('/')
    const name = parts[parts.length - 1]
    const parentPath = parts.slice(0, -1).join('/')
    const parent = ensureDir(parentPath)
    const node: DirNode = {
      path: dirPath,
      name,
      depth: parent.depth + 1,
      dirs: [],
      files: [],
      allIndices: [],
      totalSize: 0,
      fileCount: 0,
    }
    parent.dirs.push(node)
    dirMap.set(dirPath, node)
    allDirPaths.push(dirPath)
    return node
  }

  for (const f of list) {
    const norm = (f.name || '').replace(/\\/g, '/').replace(/^\/+/, '')
    const slash = norm.lastIndexOf('/')
    const dirPath = slash >= 0 ? norm.slice(0, slash) : ''
    const basename = slash >= 0 ? norm.slice(slash + 1) : norm
    const parent = ensureDir(dirPath)
    parent.files.push({ file: f, basename })
  }

  const finalize = (node: DirNode) => {
    node.dirs.sort((a, b) => naturalCmp(a.name, b.name))
    node.files.sort((a, b) => naturalCmp(a.basename, b.basename))
    const indices: number[] = []
    let totalSize = 0
    for (const d of node.dirs) {
      finalize(d)
      for (const idx of d.allIndices) indices.push(idx)
      totalSize += d.totalSize
    }
    for (const { file } of node.files) {
      indices.push(file.index)
      totalSize += Number(file.size || 0)
    }
    node.allIndices = indices
    node.totalSize = totalSize
    node.fileCount = indices.length
  }
  finalize(root)
  return { root, allDirPaths }
}

type PreviewItemStatus = {
  state: 'starting' | 'queued' | 'downloading' | 'done' | 'error'
  pct: number
  msg: string
  task: string
  imgUrl: string
}

interface TorrentFilesModalProps {
  target: {
    url: string
    title: string
    cat_key?: string
    cat_path?: string
    meta?: MetaItem
    isExistingQb?: boolean
  } | null
  intent?: SearchIntent | null
  onClose: () => void
  onQueued?: (url: string) => void
}

export function TorrentFilesModal({ target, intent, onClose, onQueued }: TorrentFilesModalProps) {
  const qc = useQueryClient()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [hint, setHint] = useState('')
  const [pending, setPending] = useState(false)
  const [files, setFiles] = useState<TorrentFileItem[]>([])
  const [inQb, setInQb] = useState(false)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [intentMatched, setIntentMatched] = useState<Set<number>>(new Set())
  const [onlyIntentView, setOnlyIntentView] = useState(false)
  const [filterQ, setFilterQ] = useState('')
  const [catPath, setCatPath] = useState('__auto__')
  const [expandedDirs, setExpandedDirs] = useState<Set<string>>(new Set())

  // Virtual list scroll state
  const listRef = useRef<HTMLDivElement>(null)
  const [scrollTop, setScrollTop] = useState(0)

  // Non-blocking per-file preview state map (file.index -> PreviewItemStatus)
  const [previewMap, setPreviewMap] = useState<Record<number, PreviewItemStatus>>({})
  // Currently opened Lightbox image file index (only opened when user clicks "可预览"!)
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null)
  // 点文件名弹出全文：手机上没有 hover，title 属性等于不存在，虚拟列表又不能auto高度
  const [namePeek, setNamePeek] = useState<{ index: number; name: string; size?: number } | null>(null)
  const pollTimersRef = useRef<Record<number, number>>({})
  const aliveRef = useRef(true)

  const clearAllPolls = useCallback(() => {
    for (const id of Object.values(pollTimersRef.current)) {
      window.clearTimeout(id)
    }
    pollTimersRef.current = {}
  }, [])

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      clearAllPolls()
    }
  }, [clearAllPolls])

  const hasIntent = !!(intent && (intent.wantSeason != null || intent.wantRng != null))
  const intentLabel = useMemo(() => {
    if (!hasIntent || !intent) return ''
    const parts: string[] = []
    if (intent.wantSeason != null) parts.push(`S${intent.wantSeason}`)
    if (intent.wantRng) {
      parts.push(
        intent.wantRng[0] === intent.wantRng[1]
          ? `第 ${intent.wantRng[0]} 集`
          : `第 ${intent.wantRng[0]}–${intent.wantRng[1]} 集`,
      )
    }
    return parts.join(' · ')
  }, [hasIntent, intent])

  const loadFiles = async (url: string) => {
    setLoading(true)
    setError('')
    setHint('')
    setPending(false)
    setIntentMatched(new Set())
    setOnlyIntentView(false)
    setScrollTop(0)
    try {
      const res = await api.torrentFilesList(url)
      if (!res.ok) {
        setError(res.error || '解析种子文件失败')
        if (res.hint) setHint(res.hint)
        setFiles([])
        return
      }
      const list = res.files || []
      setFiles(list)
      setInQb(!!res.in_qb)
      setPending(!!res.pending)
      if (res.hint) setHint(res.hint)

      const matched = new Set<number>()
      if (hasIntent) {
        for (const f of list) {
          if (fileMatchesIntent(f.name, intent)) matched.add(f.index)
        }
      }
      setIntentMatched(matched)

      const initSel = new Set<number>()
      if (res.in_qb) {
        for (const f of list) {
          if (f.selected || (f.priority != null && f.priority > 0)) initSel.add(f.index)
        }
        if (matched.size > 0) {
          for (const idx of matched) initSel.add(idx)
        }
      } else if (matched.size > 0) {
        for (const idx of matched) initSel.add(idx)
      } else {
        const videos = list.filter((f) => VIDEO_RE.test(f.name) || SUB_RE.test(f.name))
        for (const f of videos.length ? videos : list) initSel.add(f.index)
      }
      setSelected(initSel)

      // Smart default folder expansion: expand root level (and shallow trees <= 12 dirs),
      // while keeping mega-pack subfolder lists neatly collapsed for instant overview.
      const { root, allDirPaths } = buildFileTree(list)
      const initOpen = new Set<string>()
      if (allDirPaths.length <= 12) {
        for (const p of allDirPaths) initOpen.add(p)
      } else {
        for (const d of root.dirs) initOpen.add(d.path)
        // Also expand folders containing intent-matched files
        if (matched.size > 0) {
          for (const f of list) {
            if (!matched.has(f.index)) continue
            const parts = (f.name || '').replace(/\\/g, '/').replace(/^\/+/, '').split('/')
            for (let i = 1; i < parts.length; i++) {
              initOpen.add(parts.slice(0, i).join('/'))
            }
          }
        }
      }
      setExpandedDirs(initOpen)
    } catch (e) {
      setError(e instanceof Error ? e.message : '解析失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    clearAllPolls()
    setPreviewMap({})
    setLightboxIdx(null)
    if (!target) return
    setFiles([])
    setSelected(new Set())
    setFilterQ('')
    setCatPath(target.cat_path || target.cat_key || '__auto__')
    loadFiles(target.url)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target])

  // Reset scroll when filter changes
  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = 0
    setScrollTop(0)
  }, [filterQ, onlyIntentView])

  const pickMut = useMutation({
    mutationFn: () => {
      const indices = Array.from(selected).sort((a, b) => a - b)
      if (target!.isExistingQb || target!.url.startsWith('qbtorrent:')) {
        return api.torrentFilesPick({ url: target!.url, indices })
      }
      const chosen = catPath === '__auto__' ? target!.cat_path || target!.cat_key || 'other' : catPath
      const { cat_key, cat_path } = splitCategoryPath(chosen)
      return api.torrentFilesPick({
        url: target!.url,
        indices,
        cat_key,
        cat_path,
        name: target!.title,
        meta: target!.meta,
      })
    },
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '提交选集下载失败')
      toast.success(res.message || res.msg || `已提交选中 ${selected.size} 个文件`)
      qc.invalidateQueries({ queryKey: ['jobs'] })
      if (target) onQueued?.(target.url)
      onClose()
    },
    onError: (e: Error) => toast.error(e.message || '提交失败'),
  })

  // Image files list for prev/next navigation in Lightbox
  const imageFiles = useMemo(() => files.filter((f) => IMG_RE.test(f.name)), [files])
  const fileByIndex = useMemo(() => {
    const m = new Map<number, TorrentFileItem>()
    for (const f of files) m.set(f.index, f)
    return m
  }, [files])

  // Non-blocking background image fetch: 预览 -> 20% -> 100% -> 可预览 (clicking 可预览 opens Lightbox)
  const startBackgroundPreview = useCallback(
    async (file: TorrentFileItem) => {
      if (!target) return
      const idx = file.index

      // Clear any previous timer for this file
      if (pollTimersRef.current[idx]) {
        window.clearTimeout(pollTimersRef.current[idx])
        delete pollTimersRef.current[idx]
      }

      setPreviewMap((prev) => ({
        ...prev,
        [idx]: { state: 'starting', pct: 0, msg: '连接中…', task: '', imgUrl: '' },
      }))

      try {
        const res = await api.previewStart(target.url, idx)
        if (!aliveRef.current) return
        if (!res.ok || !res.task) {
          const msg = res.error || '拉取失败'
          toast.error(msg)
          setPreviewMap((prev) => ({
            ...prev,
            [idx]: { state: 'error', pct: 0, msg, task: '', imgUrl: '' },
          }))
          return
        }
        const task = res.task
        setPreviewMap((prev) => ({
          ...prev,
          [idx]: { state: 'downloading', pct: 1, msg: '连源中…', task, imgUrl: '' },
        }))

        const poll = async (attempt: number) => {
          if (!aliveRef.current) return
          if (attempt > 100) {
            setPreviewMap((prev) => ({
              ...prev,
              [idx]: { state: 'error', pct: 0, msg: '超时（无源）', task, imgUrl: '' },
            }))
            return
          }
          try {
            const st = await api.previewStatus(task)
            if (!aliveRef.current) return
            if (!st.ok) {
              setPreviewMap((prev) => ({
                ...prev,
                [idx]: { state: 'error', pct: 0, msg: st.error || '任务过期', task, imgUrl: '' },
              }))
              return
            }
            if (st.state === 'done') {
              const imgUrl = api.previewImgUrl(task)
              setPreviewMap((prev) => ({
                ...prev,
                [idx]: { state: 'done', pct: 100, msg: '可预览', task, imgUrl },
              }))
              return
            }
            if (st.state === 'error') {
              setPreviewMap((prev) => ({
                ...prev,
                [idx]: { state: 'error', pct: 0, msg: st.msg || '拉取失败', task, imgUrl: '' },
              }))
              return
            }
            const rawPct = Number(st.pct || 0)
            const pct = Math.min(99, Math.max(0, Math.round(rawPct <= 1 && rawPct > 0 ? rawPct * 100 : rawPct)))
            setPreviewMap((prev) => ({
              ...prev,
              [idx]: {
                state: (st.state as PreviewItemStatus['state']) || 'downloading',
                pct,
                msg: st.msg || `${pct}%`,
                task,
                imgUrl: '',
              },
            }))
            pollTimersRef.current[idx] = window.setTimeout(() => poll(attempt + 1), 900)
          } catch {
            pollTimersRef.current[idx] = window.setTimeout(() => poll(attempt + 1), 1200)
          }
        }
        pollTimersRef.current[idx] = window.setTimeout(() => poll(0), 600)
      } catch (e) {
        if (!aliveRef.current) return
        const msg = e instanceof Error ? e.message : '拉取失败'
        toast.error(msg)
        setPreviewMap((prev) => ({
          ...prev,
          [idx]: { state: 'error', pct: 0, msg, task: '', imgUrl: '' },
        }))
      }
    },
    [target],
  )

  const handlePreviewBtnClick = (e: React.MouseEvent, file: TorrentFileItem) => {
    e.stopPropagation()
    const st = previewMap[file.index]
    if (st?.state === 'done' && st.imgUrl) {
      // Ready -> open Lightbox instantly!
      setLightboxIdx(file.index)
      return
    }
    if (st?.state === 'starting' || st?.state === 'queued' || st?.state === 'downloading') {
      return // already downloading in background
    }
    startBackgroundPreview(file)
  }

  const filtered = useMemo(() => {
    const kw = filterQ.trim().toLowerCase()
    return files.filter((f) => {
      if (onlyIntentView && intentMatched.size > 0 && !intentMatched.has(f.index)) return false
      if (kw && !f.name.toLowerCase().includes(kw)) return false
      return true
    })
  }, [files, filterQ, onlyIntentView, intentMatched])

  const { root: treeRoot, allDirPaths } = useMemo(() => buildFileTree(filtered), [filtered])
  const hasFolders = allDirPaths.length > 0
  const forceExpandAll = Boolean(filterQ.trim() || onlyIntentView)

  const flatRows = useMemo<FlatTreeRow[]>(() => {
    const out: FlatTreeRow[] = []
    const walk = (node: DirNode) => {
      for (const d of node.dirs) {
        const open = forceExpandAll || expandedDirs.has(d.path)
        out.push({ kind: 'dir', node: d, depth: d.depth, open })
        if (open) walk(d)
      }
      for (const { file, basename } of node.files) {
        out.push({ kind: 'file', file, basename, depth: node.depth + 1 })
      }
    }
    walk(treeRoot)
    return out
  }, [treeRoot, expandedDirs, forceExpandAll])

  const allExpanded = hasFolders && allDirPaths.every((p) => expandedDirs.has(p))
  const toggleExpandAll = () => {
    if (allExpanded) {
      setExpandedDirs(new Set())
    } else {
      setExpandedDirs(new Set(allDirPaths))
    }
  }

  const toggleDirExpand = (dirPath: string) => {
    setExpandedDirs((prev) => {
      const next = new Set(prev)
      if (next.has(dirPath)) next.delete(dirPath)
      else next.add(dirPath)
      return next
    })
  }

  const toggleDirSelection = (e: React.MouseEvent, node: DirNode) => {
    e.stopPropagation()
    setSelected((prev) => {
      const next = new Set(prev)
      const allOn = node.allIndices.length > 0 && node.allIndices.every((idx) => next.has(idx))
      if (allOn) {
        for (const idx of node.allIndices) next.delete(idx)
      } else {
        for (const idx of node.allIndices) next.add(idx)
      }
      return next
    })
  }

  // Virtual windowing slice over flattened visible tree rows
  const totalHeight = flatRows.length * ROW_HEIGHT
  const startRow = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN)
  const visibleCount = Math.ceil(VIEWPORT_H / ROW_HEIGHT) + OVERSCAN * 2
  const endRow = Math.min(flatRows.length, startRow + visibleCount)
  const visibleSlice = flatRows.slice(startRow, endRow)

  const selectedBytes = useMemo(() => {
    let sum = 0
    for (const f of files) {
      if (selected.has(f.index)) sum += f.size || 0
    }
    return sum
  }, [files, selected])

  const allFilteredSelected = filtered.length > 0 && filtered.every((f) => selected.has(f.index))
  const toggleAllVisible = () => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (allFilteredSelected) {
        for (const f of filtered) next.delete(f.index)
      } else {
        for (const f of filtered) next.add(f.index)
      }
      return next
    })
  }

  const toggle = (idx: number) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(idx)) next.delete(idx)
      else next.add(idx)
      return next
    })
  }

  const selectVideoOnly = () =>
    setSelected(new Set(filtered.filter((f) => VIDEO_RE.test(f.name) || SUB_RE.test(f.name)).map((f) => f.index)))

  const restoreIntentSelection = () => {
    if (intentMatched.size > 0) setSelected(new Set(intentMatched))
  }

  const lbFile = lightboxIdx != null ? fileByIndex.get(lightboxIdx) || null : null
  const lbStatus = lightboxIdx != null ? previewMap[lightboxIdx] : undefined
  const curImgPos = lightboxIdx != null ? imageFiles.findIndex((x) => x.index === lightboxIdx) : -1

  return (
    <ModalShell open={!!target} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-3xl">
      <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
        <div className="min-w-0">
          <DialogPrimitive.Title className="text-base font-semibold text-white">
            解析种子文件 · 选择性下载
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-0.5 line-clamp-2 break-all text-xs leading-snug text-slate-400">
            {target?.title}
          </DialogPrimitive.Description>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1.5 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="relative flex flex-1 flex-col gap-3 overflow-hidden p-5">
        {loading ? (
          <div className="flex flex-col items-center justify-center py-14 text-slate-400">
            <Loader2 className="h-7 w-7 animate-spin text-blue-400" />
            <p className="mt-3 text-sm text-slate-300">正在解析种子文件列表…</p>
            <p className="mt-1 text-xs text-slate-500">馒头直取种子秒开，磁力链接可能需要几秒抓取元数据</p>
          </div>
        ) : error ? (
          <div className="rounded-xl border border-red-500/35 bg-red-500/10 p-4 text-xs text-red-200 space-y-2">
            <p className="font-semibold">{error}</p>
            {hint && <p className="text-red-200/80">{hint}</p>}
            <Button size="xs" variant="secondary" onClick={() => target && loadFiles(target.url)}>
              <RefreshCw className="h-3.5 w-3.5" />
              重试解析
            </Button>
          </div>
        ) : pending && files.length === 0 ? (
          <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-5 text-center text-xs text-amber-100 space-y-3">
            <p>{hint || '磁力元数据仍在获取中，请稍候点击重试'}</p>
            <Button size="sm" variant="secondary" onClick={() => target && loadFiles(target.url)}>
              <RefreshCw className="h-3.5 w-3.5" />
              重新获取文件列表
            </Button>
          </div>
        ) : (
          <>
            {/* Search Intent Auto-Preselect Banner */}
            {hasIntent && intentMatched.size > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2 text-xs text-emerald-100">
                <span className="inline-flex items-center gap-1.5">
                  <Target className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                  已按搜索意图 <b>{intentLabel}</b> 自动预选 <b>{intentMatched.size}</b> 个文件
                </span>
                <button
                  type="button"
                  onClick={() => setOnlyIntentView((v) => !v)}
                  className="rounded-md border border-emerald-400/35 bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-200 hover:bg-emerald-500/25 cursor-pointer"
                >
                  {onlyIntentView ? `查看全部 (${files.length})` : `只看命中 (${intentMatched.size})`}
                </button>
              </div>
            )}
            {hasIntent && intentMatched.size === 0 && files.length > 0 && (
              <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.08] px-3.5 py-2 text-xs text-amber-200/90">
                搜索意图为 <b>{intentLabel}</b>，但此种子文件名未匹配到对应集号，已回落为常规视频选择，可手动勾选或过滤。
              </div>
            )}

            {/* Quick Selection & Search Toolbar */}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="xs"
                variant={allFilteredSelected ? 'default' : 'secondary'}
                onClick={toggleAllVisible}
              >
                {allFilteredSelected ? (
                  <CheckSquare className="h-3.5 w-3.5" />
                ) : (
                  <Square className="h-3.5 w-3.5" />
                )}
                {allFilteredSelected ? `全不选 (${filtered.length})` : `全选 (${filtered.length})`}
              </Button>

              <Button size="xs" variant="secondary" onClick={selectVideoOnly}>
                <Film className="h-3 w-3 text-blue-400" />
                仅选视频/字幕
              </Button>

              {intentMatched.size > 0 && (
                <Button size="xs" variant="secondary" className="text-emerald-300" onClick={restoreIntentSelection}>
                  <Target className="h-3 w-3" />
                  只选意图 ({intentMatched.size})
                </Button>
              )}

              {hasFolders && !forceExpandAll && (
                <Button size="xs" variant="ghost" onClick={toggleExpandAll} className="text-slate-300">
                  {allExpanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                  {allExpanded ? '全部折叠' : '全部展开'}
                </Button>
              )}

              {imageFiles.length > 0 && (
                <Badge
                  variant="muted"
                  className="tnum"
                  title="预览图仅缓存到 temp_dl/preview 临时目录，不计入正式下载，闲置 30 分钟自动清理"
                >
                  <ImageIcon className="h-3 w-3" />
                  {imageFiles.length} 张可预览（临时目录）
                </Badge>
              )}
              {inQb && <Badge variant="primary">已在 qB 中</Badge>}

              <div className="relative ml-auto flex-1 sm:flex-none sm:w-48">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                <Input
                  value={filterQ}
                  onChange={(e) => setFilterQ(e.target.value)}
                  placeholder="过滤文件名/集号…"
                  className="h-8 pl-8 text-xs rounded-lg"
                />
              </div>
            </div>

            {/* Virtualized Collapsible Folder Tree (buttery 60fps even with 2000+ files!) */}
            <div
              ref={listRef}
              onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
              style={{ height: Math.min(VIEWPORT_H, Math.max(120, totalHeight)) }}
              className="overflow-y-auto rounded-xl border border-white/[0.08] bg-[#0A0D15]"
            >
              <div style={{ height: totalHeight, position: 'relative' }}>
                {visibleSlice.map((row, idxInSlice) => {
                  const rowIdx = startRow + idxInSlice

                  if (row.kind === 'dir') {
                    const { node, depth, open } = row
                    let selCount = 0
                    for (const idx of node.allIndices) {
                      if (selected.has(idx)) selCount++
                    }
                    const allOn = selCount > 0 && selCount === node.fileCount
                    const partialOn = selCount > 0 && selCount < node.fileCount

                    return (
                      <div
                        key={`dir:${node.path}`}
                        onClick={() => !forceExpandAll && toggleDirExpand(node.path)}
                        style={{
                          position: 'absolute',
                          top: rowIdx * ROW_HEIGHT,
                          left: 0,
                          right: 0,
                          height: ROW_HEIGHT,
                          paddingLeft: 12 + depth * 18,
                        }}
                        className={cn(
                          'flex items-center gap-2 border-b border-white/[0.05] pr-3.5 text-left text-xs transition-colors hover:bg-white/[0.05] cursor-pointer select-none',
                          allOn ? 'bg-blue-500/[0.06]' : 'bg-white/[0.015]',
                        )}
                      >
                        <span className="flex h-5 w-4 shrink-0 items-center justify-center text-slate-400">
                          {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                        </span>
                        <button
                          type="button"
                          onClick={(e) => toggleDirSelection(e, node)}
                          className="shrink-0 cursor-pointer"
                          title={allOn ? '取消勾选此文件夹全部文件' : '全选此文件夹全部文件'}
                        >
                          {allOn ? (
                            <CheckSquare className="h-4 w-4 text-blue-400" />
                          ) : partialOn ? (
                            <MinusSquare className="h-4 w-4 text-blue-300/90" />
                          ) : (
                            <Square className="h-4 w-4 text-slate-600 hover:text-slate-400" />
                          )}
                        </button>
                        {open ? (
                          <FolderOpen className="h-4 w-4 shrink-0 text-amber-400/90" />
                        ) : (
                          <Folder className="h-4 w-4 shrink-0 text-amber-400/75" />
                        )}
                        <span className="min-w-0 flex-1 line-clamp-2 break-all font-medium leading-tight text-slate-100" title={node.path}>
                          {node.name}
                        </span>
                        <span className="tnum shrink-0 text-[11px] text-slate-400">
                          {selCount > 0 ? (
                            <span className="text-blue-300">{selCount}/{node.fileCount}</span>
                          ) : (
                            <span>{node.fileCount} 项</span>
                          )}
                          <span className="mx-1.5 text-slate-600">·</span>
                          <span>{fmtBytes(node.totalSize)}</span>
                        </span>
                      </div>
                    )
                  }

                  const { file: f, basename, depth } = row
                  const on = selected.has(f.index)
                  const isVid = VIDEO_RE.test(basename)
                  const isSub = SUB_RE.test(basename)
                  const isImg = IMG_RE.test(basename)
                  const isHit = intentMatched.has(f.index)
                  const pSt = previewMap[f.index]
                  const pct = f.progress != null ? Math.round(f.progress <= 1 ? f.progress * 100 : f.progress) : null

                  return (
                    <div
                      key={`file:${f.index}`}
                      onClick={() => toggle(f.index)}
                      style={{
                        position: 'absolute',
                        top: rowIdx * ROW_HEIGHT,
                        left: 0,
                        right: 0,
                        height: ROW_HEIGHT,
                        paddingLeft: 12 + depth * 18 + (hasFolders ? 18 : 0),
                      }}
                      className={cn(
                        'flex items-center gap-2.5 border-b border-white/[0.04] pr-3.5 text-left text-xs transition-colors hover:bg-white/[0.04] cursor-pointer',
                        on && 'bg-blue-500/[0.08]',
                      )}
                    >
                      {on ? (
                        <CheckSquare className="h-4 w-4 text-blue-400 shrink-0" />
                      ) : (
                        <Square className="h-4 w-4 text-slate-600 shrink-0" />
                      )}

                      {isVid ? (
                        <Film className="h-3.5 w-3.5 shrink-0 text-blue-400/80" />
                      ) : isSub ? (
                        <FileText className="h-3.5 w-3.5 shrink-0 text-emerald-400/80" />
                      ) : isImg ? (
                        <ImageIcon className="h-3.5 w-3.5 shrink-0 text-purple-400/80" />
                      ) : (
                        <File className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                      )}

                      <div className="min-w-0 flex-1">
                        {/* 名字单独可点：点它看全文（不改变勾选），勾选交给左边复选框或行空白 */}
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            setNamePeek({ index: f.index, name: f.name, size: f.size })
                          }}
                          title={f.name}
                          className="block w-full text-left cursor-pointer"
                        >
                          <span
                            className={cn(
                              'line-clamp-2 break-all leading-tight',
                              on ? 'text-slate-100' : 'text-slate-400',
                            )}
                          >
                            {basename}
                          </span>
                        </button>
                        <div className="tnum mt-0.5 flex items-center gap-2 text-[10.5px] text-slate-500">
                          <span>{fmtBytes(f.size)}</span>
                          {isHit && <span className="text-emerald-400 font-medium">🎯 命中意图</span>}
                          {pct != null && pct > 0 && (
                            <span className={pct >= 100 ? 'text-emerald-400' : 'text-blue-300'}>已下 {pct}%</span>
                          )}
                          {f.in_lib && <span className="text-emerald-400">· 已在片库</span>}
                        </div>
                      </div>

                      {/* Non-blocking Per-file Preview Button: 预览 -> 20% -> 100% -> 可预览 */}
                      {isImg && (
                        <button
                          type="button"
                          onClick={(e) => handlePreviewBtnClick(e, f)}
                          title={
                            pSt?.state === 'done'
                              ? '图片已就绪，点击打开大图预览'
                              : pSt?.state === 'error'
                                ? `${pSt.msg}（点击重试）`
                                : '后台单独拉取至临时目录，不阻塞继续选文件'
                          }
                          className={cn(
                            'tnum relative overflow-hidden inline-flex h-7 min-w-[78px] shrink-0 items-center justify-center gap-1 rounded-lg border px-2.5 text-[11px] font-medium transition-all cursor-pointer',
                            pSt?.state === 'done'
                              ? 'border-emerald-400/45 bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30'
                              : pSt?.state === 'error'
                                ? 'border-red-400/40 bg-red-500/15 text-red-200 hover:bg-red-500/25'
                                : pSt && (pSt.state === 'starting' || pSt.state === 'queued' || pSt.state === 'downloading')
                                  ? 'border-blue-400/40 bg-blue-500/15 text-blue-200 cursor-wait'
                                  : 'border-white/[0.12] bg-white/[0.05] text-slate-200 hover:border-blue-400/45 hover:text-white',
                          )}
                        >
                          {/* Subtle inline progress fill */}
                          {pSt && (pSt.state === 'downloading' || pSt.state === 'starting' || pSt.state === 'queued') && (
                            <span
                              className="pointer-events-none absolute inset-y-0 left-0 bg-blue-500/25 transition-all duration-300"
                              style={{ width: `${Math.max(10, pSt.pct)}%` }}
                            />
                          )}
                          <span className="relative z-10 inline-flex items-center gap-1">
                            {pSt?.state === 'done' ? (
                              <>
                                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300" />
                                可预览
                              </>
                            ) : pSt?.state === 'error' ? (
                              <>
                                <RefreshCw className="h-3 w-3" />
                                重试
                              </>
                            ) : pSt && (pSt.state === 'starting' || pSt.state === 'queued' || pSt.state === 'downloading') ? (
                              <>
                                <Loader2 className="h-3 w-3 animate-spin" />
                                {pSt.pct > 0 ? `${pSt.pct}%` : '拉取中'}
                              </>
                            ) : (
                              <>
                                <Eye className="h-3.5 w-3.5 text-blue-300" />
                                预览
                              </>
                            )}
                          </span>
                        </button>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>

            {/* Destination picker (for new torrents) */}
            {!target?.isExistingQb && !target?.url.startsWith('qbtorrent:') && (
              <div className="space-y-1.5 pt-1">
                <label className="flex items-center gap-1.5 text-xs text-slate-400">
                  <FolderOpen className="h-3.5 w-3.5 text-blue-400" />
                  下载保存位置
                </label>
                <CategoryPicker
                  value={catPath}
                  onChange={setCatPath}
                  allowAuto
                  autoLabel={`智能推荐（${target?.cat_path || target?.cat_key || '自动识别'}）`}
                  compact
                />
              </div>
            )}
          </>
        )}

        {/* Instant Lightbox (opened when clicking "可预览") */}
        {lbFile && (
          <div className="absolute inset-0 z-30 flex flex-col bg-[#080A10]/96 backdrop-blur-xl animate-fade-in">
            <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] px-4 py-3">
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-medium text-white">{lbFile.name}</p>
                <p className="tnum text-[11px] text-slate-400">
                  {fmtBytes(lbFile.size)} · 临时预览（不进正式下载目录）
                  {imageFiles.length > 1 && curImgPos >= 0 ? ` · 第 ${curImgPos + 1} / ${imageFiles.length} 张` : ''}
                </p>
              </div>
              <div className="flex items-center gap-1.5">
                {lbStatus?.state === 'done' && lbStatus.imgUrl && (
                  <Button asChild size="xs" variant="secondary">
                    <a href={lbStatus.imgUrl} target="_blank" rel="noopener noreferrer">
                      <ExternalLink className="h-3 w-3" />
                      原图
                    </a>
                  </Button>
                )}
                <Button size="xs" variant="ghost" onClick={() => setLightboxIdx(null)}>
                  <X className="h-4 w-4" />
                  关闭
                </Button>
              </div>
            </div>

            <div className="relative flex flex-1 items-center justify-center overflow-auto p-4">
              {lbStatus?.state === 'done' && lbStatus.imgUrl ? (
                <img
                  src={lbStatus.imgUrl}
                  alt={lbFile.name}
                  className="max-h-full max-w-full rounded-xl object-contain shadow-2xl"
                />
              ) : lbStatus?.state === 'error' ? (
                <div className="max-w-sm rounded-2xl border border-red-500/35 bg-red-500/10 p-5 text-center text-xs text-red-200 space-y-3">
                  <p>{lbStatus.msg}</p>
                  <Button size="xs" variant="secondary" onClick={() => startBackgroundPreview(lbFile)}>
                    <RefreshCw className="h-3.5 w-3.5" />
                    重试拉取
                  </Button>
                </div>
              ) : lbStatus ? (
                <div className="w-full max-w-xs space-y-3 text-center">
                  <Loader2 className="mx-auto h-8 w-8 animate-spin text-blue-400" />
                  <p className="text-xs text-slate-200">{lbStatus.msg}</p>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
                    <div
                      className="h-full rounded-full bg-blue-500 transition-all duration-300"
                      style={{ width: `${Math.max(8, lbStatus.pct)}%` }}
                    />
                  </div>
                  <p className="tnum text-[11px] text-slate-500">{lbStatus.pct}%</p>
                </div>
              ) : (
                <div className="text-center space-y-3">
                  <p className="text-xs text-slate-400">这张图片尚未拉取到临时目录</p>
                  <Button size="sm" onClick={() => startBackgroundPreview(lbFile)}>
                    <Eye className="h-4 w-4" />
                    开始拉取预览
                  </Button>
                </div>
              )}

              {imageFiles.length > 1 && curImgPos > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    const prevF = imageFiles[curImgPos - 1]
                    setLightboxIdx(prevF.index)
                    if (!previewMap[prevF.index]) startBackgroundPreview(prevF)
                  }}
                  className="absolute left-3 top-1/2 -translate-y-1/2 flex h-10 w-10 items-center justify-center rounded-full border border-white/15 bg-black/65 text-white hover:bg-black/85 cursor-pointer"
                  aria-label="上一张"
                >
                  <ChevronLeft className="h-5 w-5" />
                </button>
              )}
              {imageFiles.length > 1 && curImgPos >= 0 && curImgPos < imageFiles.length - 1 && (
                <button
                  type="button"
                  onClick={() => {
                    const nextF = imageFiles[curImgPos + 1]
                    setLightboxIdx(nextF.index)
                    if (!previewMap[nextF.index]) startBackgroundPreview(nextF)
                  }}
                  className="absolute right-3 top-1/2 -translate-y-1/2 flex h-10 w-10 items-center justify-center rounded-full border border-white/15 bg-black/65 text-white hover:bg-black/85 cursor-pointer"
                  aria-label="下一张"
                >
                  <ChevronRight className="h-5 w-5" />
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {/* 完整文件名浮层：移动端唯一能看全长文件名的地方 */}
      {namePeek && (
        <div
          className="absolute inset-0 z-40 flex items-end justify-center bg-black/70 p-4 sm:items-center"
          onClick={() => setNamePeek(null)}
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-white/[0.12] bg-[#111520] p-4 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-2 flex items-center justify-between gap-2 text-xs text-slate-400">
              <span className="inline-flex items-center gap-1.5">
                <FileText className="h-3.5 w-3.5 text-blue-400" />
                完整文件名
              </span>
              <button
                type="button"
                onClick={() => setNamePeek(null)}
                className="rounded-md p-1 text-slate-400 hover:bg-white/10 hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="max-h-56 select-text overflow-auto break-all text-xs leading-relaxed text-slate-100">
              {namePeek.name}
            </p>
            <div className="mt-3 flex items-center justify-between gap-2">
              <span className="tnum text-[11px] text-slate-500">
                {namePeek.size != null ? fmtBytes(namePeek.size) : ''}
              </span>
              <div className="flex items-center gap-2">
                {/* 点名字看全文时顺手能勾选，不用退回去再点行 */}
                <Button
                  size="xs"
                  variant={selected.has(namePeek.index) ? 'secondary' : 'default'}
                  onClick={() => toggle(namePeek.index)}
                >
                  {selected.has(namePeek.index) ? '取消勾选' : '勾选此文件'}
                </Button>
                <Button
                  size="xs"
                  variant="secondary"
                  onClick={() => {
                    void copyTextSafe(namePeek.name).then((ok) => {
                      if (ok) toast.success('已复制文件名')
                      else toast.error('复制失败')
                    })
                  }}
                >
                  <Copy className="h-3.5 w-3.5" />
                  复制文件名
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] px-5 py-3.5">
        <span className="tnum text-xs text-slate-400">
          已选 <b className="text-white">{selected.size}</b> / {files.length} 个文件（{fmtBytes(selectedBytes)}）
        </span>
        <div className="flex items-center gap-2">
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button
            disabled={pickMut.isPending || selected.size === 0 || loading}
            onClick={() => pickMut.mutate()}
          >
            <Download className="h-4 w-4" />
            {pickMut.isPending ? '提交中…' : target?.isExistingQb ? '更新选中文件' : '下载选中文件'}
          </Button>
        </div>
      </div>
    </ModalShell>
  )
}
