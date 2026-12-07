import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Captions, Download, Loader2, Search, Sparkles, X } from 'lucide-react'
import { toast } from 'sonner'
import { api, waitAsyncJob, type SubtitleCandidate } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { ModalShell } from '@/components/ui/ModalShell'

interface SubtitlePickerModalProps {
  src: string | null
  defaultTitle?: string
  onClose: () => void
}

/**
 * 字幕管理 / 手动选字幕弹窗：
 * - 支持选择该条入库记录下的具体视频文件（剧集可挑任意单集）；
 * - 支持按片名/关键词手动搜索 OpenSubtitles 候选列表，预览发布组/语言/下载量后人工点击下载；
 * - 同时保留「一键自动补全缺失」快捷入口。
 */
export function SubtitlePickerModal({ src, defaultTitle = '', onClose }: SubtitlePickerModalProps) {
  const qc = useQueryClient()
  const [selectedFile, setSelectedFile] = useState('')
  const [query, setQuery] = useState('')
  const [candidates, setCandidates] = useState<SubtitleCandidate[]>([])
  const [searched, setSearched] = useState(false)

  const filesQ = useQuery({
    queryKey: ['lib-sub-files', src],
    queryFn: () => api.librarySubtitleFiles(src!),
    enabled: !!src,
    staleTime: 180_000,
  })

  const files = filesQ.data?.files || []

  const searchMut = useMutation({
    mutationFn: ({ file, q, force = false }: { file: string; q: string; force?: boolean }) =>
      api.librarySubtitleCandidates(src!, file, q, force),
    onSuccess: (res) => {
      setSearched(true)
      if (res.ok === false) {
        toast.error(res.error || '搜索候选字幕失败')
        setCandidates([])
        return
      }
      setCandidates(res.candidates || [])
    },
    onError: (e: Error) => {
      setSearched(true)
      toast.error(e.message || '搜索候选字幕失败')
    },
  })

  // 打开时自动选中第一个缺少外挂字幕的视频并拉一次候选
  useEffect(() => {
    if (!src) {
      setSelectedFile('')
      setQuery('')
      setCandidates([])
      setSearched(false)
      return
    }
    if (files.length > 0 && !selectedFile) {
      const firstMissing = files.find((f) => !f.has_sidecar) || files[0]
      setSelectedFile(firstMissing.path)
      searchMut.mutate({ file: firstMissing.path, q: '' })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [src, files.length])

  const dlMut = useMutation({
    mutationFn: (cand: SubtitleCandidate) =>
      api.librarySubtitleDownload(src!, selectedFile, {
        file_id: cand.file_id,
        url: cand.url,
        ext: cand.ext,
        lang: cand.lang,
      }),
    onSuccess: (res) => {
      if (res.ok === false) return toast.error(res.error || '下载字幕失败')
      toast.success(res.msg || '字幕已下载并保存')
      qc.invalidateQueries({ queryKey: ['lib-sub'] })
      qc.invalidateQueries({ queryKey: ['lib-sub-files', src] })
    },
    onError: (e: Error) => toast.error(e.message || '下载字幕失败'),
  })

  const autoMut = useMutation({
    mutationFn: async () => {
      const res = await api.librarySubtitleSearch(src!)
      if (res.ok === false) throw new Error(res.error || '自动补字幕失败')
      if (res.async && res.job) {
        const outcome = await waitAsyncJob(res.job, () => {})
        if (!outcome.ok) throw new Error(outcome.error || outcome.msg || '自动补字幕失败')
        return outcome.msg || '自动补字幕完成'
      }
      return res.msg || '自动补字幕完成'
    },
    onSuccess: (msg) => {
      toast.success(msg)
      qc.invalidateQueries({ queryKey: ['lib-sub'] })
      qc.invalidateQueries({ queryKey: ['lib-sub-files', src] })
    },
    onError: (e: Error) => toast.error(e.message || '自动补字幕失败'),
  })

  return (
    <ModalShell open={!!src} onOpenChange={(o) => !o && onClose()} maxWidthClass="md:max-w-2xl">
      <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
        <div className="min-w-0 pr-2">
          <DialogPrimitive.Title className="flex items-center gap-2 text-base font-semibold text-white">
            <Captions className="h-4.5 w-4.5 text-blue-400" />
            字幕管理 · 手动挑选下载
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-0.5 truncate text-[11px] text-slate-400">
            {defaultTitle || src}
          </DialogPrimitive.Description>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="space-y-4 p-5 overflow-y-auto max-h-[75vh]">
        {/* Target Video File Selector (especially useful for multi-episode TV packs) */}
        {files.length > 1 && (
          <div className="space-y-1">
            <label className="text-[11px] text-slate-400">选择要匹配字幕的具体视频文件（共 {files.length} 集）</label>
            <select
              value={selectedFile}
              onChange={(e) => {
                const next = e.target.value
                setSelectedFile(next)
                setCandidates([])
                setSearched(false)
                searchMut.mutate({ file: next, q: query.trim() })
              }}
              className="h-9 w-full rounded-xl border border-white/[0.1] bg-[#0B0F19] px-3 text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
            >
              {files.map((f) => (
                <option key={f.path} value={f.path}>
                  {f.ep ? `[${f.ep}] ` : ''}
                  {f.name}
                  {f.has_sidecar ? '（已有外挂中字）' : ''}
                </option>
              ))}
            </select>
          </div>
        )}

        {/* Custom Query Search + Auto-Fill Button */}
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (selectedFile) searchMut.mutate({ file: selectedFile, q: query.trim(), force: true })
          }}
          className="flex flex-wrap items-center gap-2"
        >
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="留空按 TMDB/IMDB 精准搜，或输入英文/中文片名手动搜…"
            className="h-9 flex-1 min-w-[200px] text-xs"
          />
          <Button size="sm" type="submit" disabled={searchMut.isPending || !selectedFile}>
            {searchMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
            搜候选字幕
          </Button>
          <Button
            size="sm"
            type="button"
            variant="secondary"
            disabled={autoMut.isPending}
            onClick={() => autoMut.mutate()}
            title="按默认打分自动补全当前记录所有缺失字幕的视频"
          >
            {autoMut.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
            {autoMut.isPending ? '补全中…' : '一键自动补全'}
          </Button>
        </form>

        {/* Candidate List */}
        {filesQ.isLoading || searchMut.isPending ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
            正在多源（射手 Hash / 免 Key 公共源 / OpenSubtitles）拉取候选字幕…
          </div>
        ) : candidates.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-white/[0.08] py-10 text-center text-xs text-slate-500">
            {searched
              ? '未搜到中文候选字幕，可尝试在上方输入英文原名重新搜索'
              : '点击「搜候选字幕」查看可下载的中文字幕列表'}
          </div>
        ) : (
          <div className="space-y-2">
            {candidates.map((c, idx) => {
              const cid = c.id || String(c.file_id || idx)
              const busy =
                dlMut.isPending &&
                (dlMut.variables?.id || String(dlMut.variables?.file_id || '')) === cid
              return (
                <div
                  key={cid}
                  className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.07] bg-white/[0.025] px-3.5 py-2.5 hover:border-blue-400/35"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <p className="truncate text-xs font-medium text-slate-100" title={c.release}>
                      {c.release}
                    </p>
                    <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                      <Badge variant={c.source === 'shooter' ? 'ok' : c.source === 'stremio' ? 'primary' : 'default'}>
                        {c.source_label || 'OpenSubtitles'}
                      </Badge>
                      <Badge variant="muted">{c.lang}</Badge>
                      {c.ext && <Badge variant="muted">.{c.ext}</Badge>}
                      {c.downloads > 0 && <span className="tnum text-slate-400">下载 {c.downloads}</span>}
                      {c.from_trusted && c.source !== 'shooter' && <Badge variant="ok">可信来源</Badge>}
                      {c.ai_translated && <Badge variant="muted">AI 翻译</Badge>}
                      {c.machine_translated && <Badge variant="warn">机翻</Badge>}
                      {c.hearing_impaired && <Badge variant="muted">HI</Badge>}
                      {c.uploader && <span className="truncate text-slate-500">by {c.uploader}</span>}
                    </div>
                  </div>
                  <Button
                    size="xs"
                    disabled={dlMut.isPending}
                    onClick={() => dlMut.mutate(c)}
                    className="shrink-0"
                  >
                    {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" />}
                    {busy ? '下载中…' : '下载此字幕'}
                  </Button>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </ModalShell>
  )
}
