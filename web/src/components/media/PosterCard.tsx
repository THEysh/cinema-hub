import { memo, useState } from 'react'
import { Check, Film, Star } from 'lucide-react'
import { posterUrl, type TmdbItem } from '@/lib/api'
import { useOwnedStatus } from '@/lib/ownedStatus'
import { cn } from '@/lib/utils'

interface PosterCardProps {
  item: TmdbItem
  rank?: number
  onClick: (item: TmdbItem) => void
  className?: string
}

export const PosterCard = memo(function PosterCard({ item, rank, onClick, className }: PosterCardProps) {
  const [imgErr, setImgErr] = useState(false)
  const { matchMedia } = useOwnedStatus()
  const owned = matchMedia(item.id, item.kind, item.in_lib)
  const src = item.poster ? posterUrl(item.poster, 'w342') : ''

  return (
    <button
      type="button"
      onClick={() => onClick(item)}
      className={cn(
        'group flex flex-col text-left focus:outline-none cursor-pointer',
        className,
      )}
    >
      <div className="relative aspect-[2/3] w-full overflow-hidden rounded-xl border border-white/[0.08] bg-[#131826] shadow-lg shadow-black/40 transition-all duration-300 group-hover:-translate-y-1 group-hover:border-blue-400/40 group-hover:shadow-xl group-hover:shadow-blue-950/40">
        {src && !imgErr ? (
          <img
            src={src}
            alt={item.title}
            loading="lazy"
            decoding="async"
            onError={() => setImgErr(true)}
            className="h-full w-full object-cover transition-transform duration-500 ease-out group-hover:scale-105"
          />
        ) : (
          <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-[#161C2C] to-[#0E121B] p-3 text-center text-slate-500">
            <Film className="h-7 w-7 opacity-40" />
            <span className="line-clamp-2 text-[11px]">{item.title}</span>
          </div>
        )}

        {/* Bottom cinematic gradient */}
        <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/85 via-black/30 to-transparent" />

        {/* Rank badge */}
        {rank != null && (
          <span
            className={cn(
              'tnum absolute left-2 top-2 flex h-6 min-w-6 items-center justify-center rounded-lg px-1.5 text-xs font-bold backdrop-blur-md shadow',
              rank === 1
                ? 'bg-amber-400/90 text-slate-950'
                : rank === 2
                  ? 'bg-slate-200/90 text-slate-950'
                  : rank === 3
                    ? 'bg-amber-700/90 text-amber-50'
                    : 'bg-black/65 text-slate-200 border border-white/10',
            )}
          >
            {rank}
          </span>
        )}

        {/* In library pill */}
        {owned && (
          <span className="absolute right-2 top-2 inline-flex items-center gap-0.5 rounded-md bg-emerald-500/90 px-1.5 py-0.5 text-[10px] font-semibold text-slate-950 shadow backdrop-blur-sm">
            <Check className="h-3 w-3 stroke-[2.5]" />
            已在库
          </span>
        )}

        {/* Bottom overlay tags */}
        <div className="absolute inset-x-2 bottom-2 flex items-center justify-between gap-1 text-[11px]">
          <span className="rounded bg-black/60 px-1.5 py-0.5 text-[10px] font-medium text-slate-200 backdrop-blur-sm border border-white/10">
            {item.kind === 'tv' ? '剧集' : '电影'}
          </span>
          {item.vote != null && item.vote > 0 && (
            <span className="tnum inline-flex items-center gap-0.5 font-semibold text-amber-300 drop-shadow">
              <Star className="h-3 w-3 fill-amber-400 text-amber-400" />
              {Number(item.vote).toFixed(1)}
            </span>
          )}
        </div>
      </div>

      <div className="mt-2 px-0.5">
        <p className="truncate text-[13px] font-medium text-slate-100 transition-colors group-hover:text-blue-300">
          {item.title || '未命名'}
        </p>
        <p className="tnum mt-0.5 text-[11px] text-slate-500">
          {item.year || '—'}
        </p>
      </div>
    </button>
  )
})
