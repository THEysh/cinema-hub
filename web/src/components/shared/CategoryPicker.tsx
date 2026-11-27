import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FolderPlus, Plus } from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

export const BASE_KINDS = [
  { key: 'movies', label: '电影 (movies)' },
  { key: 'tv', label: '剧集 (tv)' },
  { key: 'adult', label: '成人 (adult)' },
  { key: 'music', label: '音乐 (music)' },
  { key: 'books', label: '图书 (books)' },
  { key: 'other', label: '其他 (other)' },
] as const

interface CategoryPickerProps {
  value: string
  onChange: (catPath: string) => void
  allowAuto?: boolean
  autoLabel?: string
  compact?: boolean
  className?: string
}

export function CategoryPicker({
  value,
  onChange,
  allowAuto = false,
  autoLabel = '智能推荐分类',
  compact = false,
  className,
}: CategoryPickerProps) {
  const qc = useQueryClient()
  const [creating, setCreating] = useState(false)
  const [parent, setParent] = useState('tv')
  const [subName, setSubName] = useState('')

  const catQ = useQuery({
    queryKey: ['categories'],
    queryFn: api.categories,
    staleTime: 120_000,
  })

  const createMut = useMutation({
    mutationFn: () => {
      const cleanSub = subName.trim().replace(/^\/+|\/+$/g, '')
      const full = `${parent}/${cleanSub}`
      return api.createCategory(full)
    },
    onSuccess: (res) => {
      if (!res.ok) return toast.error(res.error || '创建路径失败')
      toast.success(res.message || `已创建目录分类「${res.cat}」`)
      qc.invalidateQueries({ queryKey: ['categories'] })
      if (res.cat) onChange(res.cat)
      setSubName('')
      setCreating(false)
    },
    onError: (err: Error) => toast.error(err.message || '创建路径失败'),
  })

  const items = catQ.data?.items || []
  const userCats = items.filter((it) => it.user && it.cat.includes('/'))
  const presetCats = items.filter((it) => !it.user && it.cat.includes('/'))
  const allParentChoices = [
    ...BASE_KINDS.map((b) => ({ val: b.key, label: b.label })),
    ...userCats.map((u) => ({ val: u.cat, label: u.cat })),
    ...presetCats.map((p) => ({ val: p.cat, label: p.cat })),
  ]

  return (
    <div className={cn('space-y-2', className)}>
      <div className="flex items-center gap-1.5">
        <select
          value={value}
          onChange={(e) => onChange(e.target.value)}
          className={cn(
            'flex-1 min-w-0 rounded-xl border border-white/[0.1] bg-[#0B0F19] px-3 text-slate-100 focus:border-blue-500 focus:outline-none',
            compact ? 'h-8 text-xs' : 'h-10 text-sm',
          )}
        >
          {allowAuto && <option value="__auto__">{autoLabel}</option>}
          <optgroup label="基础大类（推荐）">
            {BASE_KINDS.map((b) => (
              <option key={b.key} value={b.key}>
                {b.label}
              </option>
            ))}
          </optgroup>
          {userCats.length > 0 && (
            <optgroup label="自建目录分类">
              {userCats.map((it) => (
                <option key={it.cat} value={it.cat}>
                  {it.cat}
                </option>
              ))}
            </optgroup>
          )}
          {presetCats.length > 0 && (
            <optgroup label="预置细分分类（首次下载自动建目录）">
              {presetCats.map((it) => (
                <option key={it.cat} value={it.cat}>
                  {it.cat}
                </option>
              ))}
            </optgroup>
          )}
        </select>

        <Button
          type="button"
          variant={creating ? 'secondary' : 'outline'}
          size={compact ? 'xs' : 'sm'}
          onClick={() => setCreating((v) => !v)}
          title="自定义新建一个下载与媒体库子目录"
          className="shrink-0"
        >
          <FolderPlus className="h-3.5 w-3.5" />
          <span className={compact ? 'hidden sm:inline' : ''}>新建路径</span>
        </Button>
      </div>

      {creating && (
        <div className="rounded-xl border border-blue-500/30 bg-blue-500/[0.06] p-3 space-y-2.5">
          <div className="text-[11px] text-blue-200">
            新建自定义分类目录（会自动同步注册到下载区、媒体库与 qBittorrent）
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              value={parent}
              onChange={(e) => setParent(e.target.value)}
              className="h-8 rounded-lg border border-white/[0.12] bg-[#0A0E17] px-2 text-xs text-slate-200 focus:border-blue-500 focus:outline-none max-w-[160px]"
            >
              {allParentChoices.map((p) => (
                <option key={p.val} value={p.val}>
                  {p.label}
                </option>
              ))}
            </select>
            <span className="text-slate-500 text-xs">/</span>
            <Input
              value={subName}
              onChange={(e) => setSubName(e.target.value)}
              placeholder="子目录名，如 经典收藏"
              className="h-8 flex-1 min-w-[120px] text-xs rounded-lg"
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault()
                  if (subName.trim()) createMut.mutate()
                }
              }}
            />
            <Button
              type="button"
              size="xs"
              disabled={createMut.isPending || !subName.trim()}
              onClick={() => createMut.mutate()}
            >
              <Plus className="h-3 w-3" />
              {createMut.isPending ? '创建中' : '创建'}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
