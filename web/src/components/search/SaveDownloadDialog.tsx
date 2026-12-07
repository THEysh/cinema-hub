import { useEffect, useMemo, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Download, FolderOpen, HardDrive, Loader2, X } from 'lucide-react'
import { api, type MetaItem, type SearchRow } from '@/lib/api'
import { extractJavCode } from '@/lib/ownedStatus'
import { enqueueDownloads, resolveAutoSavePath, type PushTask } from '@/lib/pushQueue'
import { useAppStore } from '@/store/app'
import { fmtBytes } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ModalShell } from '@/components/ui/ModalShell'
import { BASE_KINDS, CategoryPicker } from '@/components/shared/CategoryPicker'

interface SaveDownloadDialogProps {
  rows: SearchRow[] | null
  metaMap?: Record<string, MetaItem>
  onClose: () => void
  onQueued?: (urls: string[]) => void
}

export function SaveDownloadDialog({ rows, metaMap, onClose, onQueued }: SaveDownloadDialogProps) {
  const qc = useQueryClient()
  const setDownloadsOpen = useAppStore((s) => s.setDownloadsOpen)
  const [catPath, setCatPath] = useState('__auto__')
  const [perRowPaths, setPerRowPaths] = useState<Record<string, string>>({})
  const [diskId, setDiskId] = useState('auto')

  const open = !!rows && rows.length > 0
  const first = rows?.[0]
  const isBatch = (rows?.length || 0) > 1
  const rowTitles = useMemo(() => (rows || []).map((r) => r.title), [rows])

  const diskQ = useQuery({
    queryKey: ['disks'],
    queryFn: api.disks,
    enabled: open,
    staleTime: 30_000,
  })

  const catQ = useQuery({
    queryKey: ['categories'],
    queryFn: api.categories,
    enabled: open && isBatch,
    staleTime: 120_000,
  })

  // 打开下载弹窗时自动查重：检查本次待下载标题里的番号是否已存在于成人片库或 qB 队列
  const javCheckQ = useQuery({
    queryKey: ['jav-check-exists', rowTitles.join('||')],
    queryFn: () => api.javCheckExists(rowTitles),
    enabled: open && rowTitles.length > 0,
    staleTime: 15_000,
  })

  const dupMatches = javCheckQ.data?.matches || {}

  // 同时检测「本次多选内部」是否重复勾选了同一个番号的多个种子（保留第 1 条，其余标为同批重复）
  const { intraDupMap, intraCodeCount, dupRows, freshRows } = useMemo(() => {
    const list = rows || []
    const codeCounts = new Map<string, number>()
    const rowCodes = list.map((r) => (metaMap?.[r.title]?.jav_code || extractJavCode(r.title) || '').toUpperCase())
    for (const c of rowCodes) {
      if (c) codeCounts.set(c, (codeCounts.get(c) || 0) + 1)
    }
    const seenFresh = new Set<string>()
    const intraMap: Record<string, string> = {}
    const dRows: SearchRow[] = []
    const fRows: SearchRow[] = []
    list.forEach((r, idx) => {
      const code = rowCodes[idx]
      const inExt = Boolean(dupMatches[r.title] || dupMatches[r.title.trim()])
      if (inExt) {
        dRows.push(r)
        return
      }
      if (code && (codeCounts.get(code) || 0) > 1) {
        if (seenFresh.has(code)) {
          intraMap[r.url] = code
          dRows.push(r)
          return
        }
        seenFresh.add(code)
      }
      fRows.push(r)
    })
    return {
      intraDupMap: intraMap,
      intraCodeCount: Object.keys(intraMap).length,
      dupRows: dRows,
      freshRows: fRows,
    }
  }, [rows, dupMatches, metaMap])

  useEffect(() => {
    if (open) {
      setCatPath('__auto__')
      setPerRowPaths({})
      setDiskId('auto')
    }
  }, [open, first?.url, rows?.length])

  const allPathChoices = useMemo(() => {
    const items = catQ.data?.items || []
    const userCats = items.filter((it) => it.user && it.cat.includes('/')).map((u) => u.cat)
    const presetCats = items.filter((it) => !it.user && it.cat.includes('/')).map((p) => p.cat)
    return {
      userCats,
      presetCats,
    }
  }, [catQ.data])

  const effectivePathOf = (r: SearchRow): string => {
    const custom = perRowPaths[r.url]
    if (custom && custom !== '__auto__') return custom
    if (catPath !== '__auto__') return catPath
    return resolveAutoSavePath(r)
  }

  const startDownloadList = (list: SearchRow[]) => {
    if (!list.length) return
    const tasks: PushTask[] = list.map((r) => ({
      row: r,
      chosenPath: effectivePathOf(r),
      meta: metaMap?.[r.title],
      disk: diskId === 'auto' ? undefined : diskId,
    }))
    // 立即关闭弹窗，转交后台异步队列推送（不卡“推送中…”，失败可一键重试）
    onClose()
    enqueueDownloads(tasks, { qc, setDownloadsOpen, onQueued })
  }

  const writableDisks = (diskQ.data?.disks || []).filter((d) => d.writable !== false && d.online)
  const firstAuto = resolveAutoSavePath(first)
  const firstDup = first ? (dupMatches[first.title] || dupMatches[first.title.trim()]) : undefined

  return (
    <ModalShell
      open={open}
      onOpenChange={(o) => !o && onClose()}
      maxWidthClass={isBatch ? 'md:max-w-2xl' : 'md:max-w-lg'}
    >
      <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
        <DialogPrimitive.Title className="text-base font-semibold text-white">
          {isBatch ? `批量下载（已选 ${rows?.length} 项）· 保存位置` : '下载 · 选择保存位置'}
        </DialogPrimitive.Title>
        <DialogPrimitive.Description className="sr-only">
          选择分类路径或为每条资源单独指定保存目录后后台推送下载
        </DialogPrimitive.Description>
        <button
          type="button"
          onClick={onClose}
          className="rounded-lg p-1 text-slate-400 hover:bg-white/[0.08] hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="space-y-4 p-5 overflow-y-auto">
        {/* JAV Duplicate Pre-Check Banner */}
        {javCheckQ.isFetching && (
          <div className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-white/[0.03] px-3 py-2 text-[11px] text-slate-400">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-400" />
            正在检查片库与下载队列是否已有相同番号…
          </div>
        )}

        {!javCheckQ.isFetching && !isBatch && firstDup && (
          <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3.5 space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-xs font-semibold text-amber-200">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
              <span>检测到番号 {firstDup.code} 已存在</span>
              {firstDup.in_library && <Badge variant="warn">片库已有</Badge>}
              {firstDup.in_qb && <Badge variant="primary">下载队列已有</Badge>}
              {firstDup.actor && <Badge variant="muted">{firstDup.actor}</Badge>}
            </div>
            {firstDup.files.length > 0 && (
              <div className="space-y-1 text-[11px] text-amber-100/85">
                <p className="text-amber-300/80">片库现有文件：</p>
                {firstDup.files.slice(0, 3).map((f, idx) => (
                  <p key={idx} className="truncate font-mono text-[11px]">
                    · {f.name}
                    {f.size ? ` (${fmtBytes(f.size)})` : ''}
                  </p>
                ))}
              </div>
            )}
            {firstDup.qb_names.length > 0 && (
              <div className="space-y-1 text-[11px] text-amber-100/85">
                <p className="text-amber-300/80">qBittorrent 已有任务：</p>
                {firstDup.qb_names.map((n, idx) => (
                  <p key={idx} className="truncate font-mono text-[11px]">
                    · {n}
                  </p>
                ))}
              </div>
            )}
            <p className="text-[11px] text-amber-200/75">
              如不需要洗版或保留多版本，可点下方「取消」避免重复下载；仍需下载请点「仍要下载」。
            </p>
          </div>
        )}

        {!javCheckQ.isFetching && isBatch && dupRows.length > 0 && (
          <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3.5 space-y-1.5">
            <div className="flex items-center gap-2 text-xs font-semibold text-amber-200">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
              <span>
                已选 {rows?.length} 项中有 {dupRows.length} 项重复
                {intraCodeCount > 0 ? `（含本次多选内部重复 ${intraCodeCount} 项）` : ''}
                （下方已标黄）
              </span>
            </div>
            <p className="text-[11px] text-amber-200/80">
              {freshRows.length > 0
                ? `可一键「去重后仅下新片 (${freshRows.length})」（自动跳过库内已有与同批重复番号），或选择「全部下载含重复」。`
                : '本次所选番号均已存在，如无洗版需求建议取消。'}
            </p>
          </div>
        )}

        <div className="space-y-1.5">
          <label className="flex items-center gap-1.5 text-xs text-slate-400">
            <FolderOpen className="h-3.5 w-3.5 text-blue-400" />
            {isBatch
              ? '默认/统一保存目录（下方可为任意单条单独改路径）'
              : '保存目录（可点右侧「新建路径」自定义子目录）'}
          </label>
          <CategoryPicker
            value={catPath}
            onChange={(v) => {
              setCatPath(v)
              if (isBatch) setPerRowPaths({})
            }}
            allowAuto
            autoLabel={
              isBatch
                ? '按每条智能推荐（不同类型自动分流）'
                : `智能推荐（${firstAuto}）`
            }
          />
        </div>

        {isBatch ? (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] text-slate-400">
              <span>逐条确认保存路径（共 {rows?.length} 项）</span>
              {Object.keys(perRowPaths).length > 0 && (
                <button
                  type="button"
                  onClick={() => setPerRowPaths({})}
                  className="text-blue-400 hover:text-blue-300 cursor-pointer"
                >
                  重置全部为默认
                </button>
              )}
            </div>
            <div className="max-h-64 space-y-1.5 overflow-y-auto rounded-xl border border-white/[0.07] bg-white/[0.02] p-2.5">
              {(rows || []).map((r, i) => {
                const autoP = resolveAutoSavePath(r)
                const curVal = perRowPaths[r.url] || (catPath === '__auto__' ? '__auto__' : catPath)
                const dup = dupMatches[r.title]
                const intraCode = intraDupMap[r.url]
                const isDupRow = Boolean(dup || intraCode)
                return (
                  <div
                    key={`${r.url}-${i}`}
                    className={`flex flex-col gap-1.5 rounded-lg border px-2.5 py-2 sm:flex-row sm:items-center sm:justify-between sm:gap-2 ${
                      isDupRow
                        ? 'border-amber-500/35 bg-amber-500/[0.07]'
                        : 'border-white/[0.05] bg-[#0D111C]/90'
                    }`}
                  >
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex items-center gap-1.5">
                        {dup ? (
                          <Badge variant="warn" className="shrink-0 text-[10px]">
                            {dup.in_library ? `已有 ${dup.code}` : `队列已有 ${dup.code}`}
                          </Badge>
                        ) : intraCode ? (
                          <Badge variant="warn" className="shrink-0 text-[10px]">
                            同批重复 {intraCode}
                          </Badge>
                        ) : null}
                        <p className="min-w-0 flex-1 truncate text-xs text-slate-200" title={r.title}>
                          {r.title}
                        </p>
                      </div>
                      {dup && dup.files[0] && (
                        <p className="truncate text-[10px] text-amber-200/75 font-mono">
                          现有：{dup.actor ? `${dup.actor} / ` : ''}{dup.files[0].name}
                          {dup.files[0].size ? ` (${fmtBytes(dup.files[0].size)})` : ''}
                        </p>
                      )}
                    </div>
                    <select
                      value={curVal}
                      onChange={(e) => {
                        const v = e.target.value
                        setPerRowPaths((prev) => ({ ...prev, [r.url]: v }))
                      }}
                      className="h-7 shrink-0 rounded-lg border border-white/[0.1] bg-[#080B12] px-2 text-[11px] text-slate-200 focus:border-blue-500 focus:outline-none sm:w-44"
                    >
                      <option value="__auto__">智能 ({autoP})</option>
                      <optgroup label="基础大类">
                        {BASE_KINDS.map((b) => (
                          <option key={b.key} value={b.key}>
                            {b.key}
                          </option>
                        ))}
                      </optgroup>
                      {allPathChoices.userCats.length > 0 && (
                        <optgroup label="自定义路径">
                          {allPathChoices.userCats.map((c) => (
                            <option key={c} value={c}>
                              {c}
                            </option>
                          ))}
                        </optgroup>
                      )}
                      {allPathChoices.presetCats.length > 0 && (
                        <optgroup label="系统细分分类">
                          {allPathChoices.presetCats.map((c) => (
                            <option key={c} value={c}>
                              {c}
                            </option>
                          ))}
                        </optgroup>
                      )}
                    </select>
                  </div>
                )
              })}
            </div>
          </div>
        ) : (
          <p className="rounded-xl border border-white/[0.06] bg-white/[0.03] p-3 text-xs leading-relaxed text-slate-300 break-all">
            {first?.title}
          </p>
        )}

        {writableDisks.length > 1 && (
          <div className="space-y-1.5">
            <label className="flex items-center gap-1.5 text-xs text-slate-400">
              <HardDrive className="h-3.5 w-3.5 text-emerald-400" />
              目标硬盘
            </label>
            <select
              value={diskId}
              onChange={(e) => setDiskId(e.target.value)}
              className="h-10 w-full rounded-xl border border-white/[0.1] bg-[#0B0F19] px-3 text-sm text-slate-100 focus:border-blue-500 focus:outline-none"
            >
              <option value="auto">跟随系统默认选盘策略</option>
              {writableDisks.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.label}（{d.drive ? `${d.drive}: · ` : ''}可用 {d.free_gb} GB）
                </option>
              ))}
            </select>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] px-5 py-3.5">
        <span className="text-[11px] text-slate-500">点击后将转入后台推送，不阻塞浏览</span>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="ghost" onClick={onClose}>
            取消
          </Button>
          {isBatch && dupRows.length > 0 && freshRows.length > 0 && (
            <Button onClick={() => startDownloadList(freshRows)}>
              <Download className="h-4 w-4" />
              去重后仅下新片 ({freshRows.length})
            </Button>
          )}
          <Button
            variant={dupRows.length > 0 ? 'secondary' : 'default'}
            onClick={() => startDownloadList(rows || [])}
            className={dupRows.length > 0 ? 'border-amber-500/40 text-amber-200 hover:bg-amber-500/15' : ''}
          >
            <Download className="h-4 w-4" />
            {isBatch
              ? dupRows.length > 0
                ? `全部下载含重复 (${rows?.length})`
                : `后台批量下载 (${rows?.length})`
              : firstDup
                ? '仍要下载（多版本/洗版）'
                : '开始下载'}
          </Button>
        </div>
      </div>
    </ModalShell>
  )
}
