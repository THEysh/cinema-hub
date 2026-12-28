import { CheckSquare } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

const CAT_LABELS: Record<string, string> = {
  all: '全部分类',
  movies: '电影',
  tv: '剧集',
  adult: '成人',
  music: '音乐',
  books: '图书',
  other: '其他',
}

export interface SearchFilterBarProps {
  catCounts: Record<string, number>
  fCat: string
  onFCatChange: (cat: string) => void
  resFilter: 'any' | '4K' | '1080P'
  onResFilterChange: (res: 'any' | '4K' | '1080P') => void
  specHdr: boolean
  onToggleHdr: () => void
  specDv: boolean
  onToggleDv: () => void
  specRemux: boolean
  onToggleRemux: () => void
  specFps60: boolean
  onToggleFps60: () => void
  onlyFree: boolean
  onToggleOnlyFree: () => void
  onlySub: boolean
  onToggleOnlySub: () => void
  onlyUnowned: boolean
  onToggleOnlyUnowned: () => void
  srcList: Array<[string, number]>
  fSrc: string
  onFSrcChange: (src: string) => void
  refine: string
  onRefineChange: (val: string) => void
  sortBy: 'score' | 'sub' | 'seeders' | 'size'
  onSortByChange: (val: 'score' | 'sub' | 'seeders' | 'size') => void
  batchMode: boolean
  onToggleBatchMode: () => void
}

export function SearchFilterBar({
  catCounts,
  fCat,
  onFCatChange,
  resFilter,
  onResFilterChange,
  specHdr,
  onToggleHdr,
  specDv,
  onToggleDv,
  specRemux,
  onToggleRemux,
  specFps60,
  onToggleFps60,
  onlyFree,
  onToggleOnlyFree,
  onlySub,
  onToggleOnlySub,
  onlyUnowned,
  onToggleOnlyUnowned,
  srcList,
  fSrc,
  onFSrcChange,
  refine,
  onRefineChange,
  sortBy,
  onSortByChange,
  batchMode,
  onToggleBatchMode,
}: SearchFilterBarProps) {
  return (
    <section className="flex flex-wrap items-center gap-2">
      <div className="flex flex-wrap gap-1.5">
        {Object.entries(catCounts).map(([k, n]) => (
          <button
            key={k}
            type="button"
            onClick={() => onFCatChange(k)}
            className={cn(
              'tnum rounded-lg px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
              fCat === k ? 'bg-blue-600 text-white' : 'bg-white/[0.05] text-slate-300 hover:bg-white/[0.1]',
            )}
          >
            {CAT_LABELS[k] || k} <span className="opacity-70">{n}</span>
          </button>
        ))}
      </div>

      <div className="h-4 w-px bg-white/10 hidden sm:block" />

      {/* 分辨率单选（对齐发现页偏好规格） */}
      <div className="flex flex-wrap items-center gap-1">
        {(
          [
            ['any', '不限'],
            ['4K', '4K'],
            ['1080P', '1080P'],
          ] as const
        ).map(([val, lbl]) => (
          <button
            key={val}
            type="button"
            onClick={() => onResFilterChange(val)}
            className={cn(
              'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
              resFilter === val
                ? 'border-blue-400/45 bg-blue-500/20 text-blue-200'
                : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
            )}
          >
            {lbl}
          </button>
        ))}
      </div>

      <div className="h-4 w-px bg-white/10 hidden sm:block" />

      {/* 画质/规格多选 */}
      {(
        [
          ['HDR', specHdr, onToggleHdr],
          ['DV', specDv, onToggleDv],
          ['REMUX', specRemux, onToggleRemux],
          ['60fps', specFps60, onToggleFps60],
        ] as const
      ).map(([lbl, on, toggle]) => (
        <button
          key={lbl}
          type="button"
          onClick={toggle}
          className={cn(
            'rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer',
            on
              ? 'border-violet-400/45 bg-violet-500/20 text-violet-200'
              : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
          )}
        >
          {lbl}
        </button>
      ))}

      <div className="h-4 w-px bg-white/10 hidden sm:block" />

      <button
        type="button"
        onClick={onToggleOnlyFree}
        className={cn(
          'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
          onlyFree
            ? 'border-amber-400/45 bg-amber-500/20 text-amber-200'
            : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
        )}
      >
        {onlyFree ? '✓ 免费' : '免费'}
      </button>
      <button
        type="button"
        onClick={onToggleOnlySub}
        className={cn(
          'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
          onlySub
            ? 'border-emerald-400/45 bg-emerald-500/20 text-emerald-200'
            : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
        )}
      >
        {onlySub ? '✓ 中字' : '中字'}
      </button>
      <button
        type="button"
        onClick={onToggleOnlyUnowned}
        className={cn(
          'rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
          onlyUnowned
            ? 'border-sky-400/45 bg-sky-500/20 text-sky-200'
            : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
        )}
      >
        只看未下
      </button>

      {srcList.length > 1 && (
        <select
          value={fSrc}
          onChange={(e) => onFSrcChange(e.target.value)}
          className="h-7 rounded-lg border border-white/[0.09] bg-[#111520] px-2 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
        >
          <option value="">全部站点 ({srcList.length})</option>
          {srcList.map(([s, n]) => (
            <option key={s} value={s}>
              {s} ({n})
            </option>
          ))}
        </select>
      )}

      <div className="ml-auto flex items-center gap-2">
        <Input
          value={refine}
          onChange={(e) => onRefineChange(e.target.value)}
          placeholder="结果内过滤…"
          className="h-8 w-36 sm:w-44 text-xs rounded-lg"
        />
        <select
          value={sortBy}
          onChange={(e) => onSortByChange(e.target.value as 'score' | 'sub' | 'seeders' | 'size')}
          className="h-8 rounded-lg border border-white/[0.09] bg-[#111520] px-2.5 text-xs text-slate-200 focus:border-blue-500 focus:outline-none"
        >
          <option value="score">综合匹配</option>
          <option value="sub">中字优先</option>
          <option value="seeders">做种最多</option>
          <option value="size">体积最大</option>
        </select>
        <Button size="xs" variant={batchMode ? 'default' : 'secondary'} className="h-8" onClick={onToggleBatchMode}>
          <CheckSquare className="h-3.5 w-3.5" />
          {batchMode ? '完成' : '批量选择'}
        </Button>
      </div>
    </section>
  )
}
