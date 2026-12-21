import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  ArrowUpDown,
  BarChart3,
  CheckSquare,
  Coins,
  Layers,
  Loader2,
  Lock,
  RefreshCw,
  Search,
  ShoppingBag,
  Sparkles,
  Square,
  StopCircle,
  Tag,
  TrendingDown,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  type MteamCardInventoryRow,
  type MteamCardMarketRow,
  type MteamCardQuoteResp,
} from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'

const RARITIES = [
  { id: '', label: '全部' },
  { id: 'N', label: 'N 卡' },
  { id: 'R', label: 'R 卡' },
  { id: 'SR', label: 'SR 卡' },
  { id: 'SSR', label: 'SSR 卡' },
  { id: 'UR', label: 'UR 卡' },
] as const

type SellPricingMode = 'rarity_floor' | 'rarity_avg5' | 'card_min_trade'

function rarityBadgeVariant(r: string): 'muted' | 'primary' | 'ok' | 'warn' {
  const u = (r || '').toUpperCase()
  if (u === 'UR' || u === 'SSR') return 'warn'
  if (u === 'SR') return 'primary'
  if (u === 'R') return 'ok'
  return 'muted'
}

interface OrderbookTarget {
  filmId: string
  rarity: string
  provenance: string
  filmName: string
  title?: string
  cardId?: number
}

export function MteamCardsSection() {
  const qc = useQueryClient()
  const [view, setView] = useState<'inventory' | 'market' | 'orders'>('inventory')
  const [rarity, setRarity] = useState<string>('')
  const [keyword, setKeyword] = useState('')
  const [onlyTradeable, setOnlyTradeable] = useState(true)
  const [page, setPage] = useState(1)
  const [marketSort, setMarketSort] = useState<string>('')

  // 一键卖卡定价模式：
  // 1) rarity_floor: 按同类别（N/R/SR/SSR/UR）当前市场在售最低价（地板价）卖（默认，最贴合真实市价）
  // 2) rarity_avg5: 按同类别市场最近 5 笔成交均价卖
  // 3) card_min_trade: 按该卡片自身最近成交的最低价卖（无成交记录则清晰提示）
  const [sellMode, setSellMode] = useState<SellPricingMode>('rarity_floor')

  // Per-card optional custom price override (留空则按上方所选模式自动定价)
  const [sellPrices, setSellPrices] = useState<Record<number, string>>({})
  // Per-card cached recent trade quotes (key = `${filmId}:${rarity}:${provenance}`)
  const [cardQuotes, setCardQuotes] = useState<Record<string, MteamCardQuoteResp>>({})
  const [quotingCardId, setQuotingCardId] = useState<number | null>(null)
  // Selected cardIds for batch sell
  const [selectedIds, setSelectedIds] = useState<Record<number, true>>({})
  // Optional unified fixed override for batch sell
  const [batchFixedPrice, setBatchFixedPrice] = useState('')
  // Orderbook modal target
  const [obTarget, setObTarget] = useState<OrderbookTarget | null>(null)
  const [obTradePrice, setObTradePrice] = useState('')

  const overviewQ = useQuery({
    queryKey: ['mteam-cards-overview'],
    queryFn: () => api.mteamCardsOverview(false),
    staleTime: 20_000,
    retry: false,
  })

  const rarityAvgQ = useQuery({
    queryKey: ['mteam-cards-rarity-avg'],
    queryFn: () => api.mteamCardsRarityAvg(false),
    enabled: view === 'inventory',
    staleTime: 120_000,
    retry: false,
  })

  const invQ = useQuery({
    queryKey: ['mteam-cards-inventory', page, rarity, keyword.trim(), onlyTradeable],
    queryFn: () =>
      api.mteamCardsInventory({
        page,
        size: 50,
        rarity,
        keyword: keyword.trim(),
        only_tradeable: onlyTradeable,
      }),
    enabled: view === 'inventory',
    staleTime: 10_000,
    retry: false,
  })

  const mktQ = useQuery({
    queryKey: ['mteam-cards-market', page, rarity, keyword.trim(), marketSort],
    queryFn: () =>
      api.mteamCardsMarket({
        page,
        size: 50,
        rarity,
        keyword: keyword.trim(),
        sort: marketSort,
      }),
    enabled: view === 'market',
    staleTime: 20_000,
    retry: false,
  })

  const ordersQ = useQuery({
    queryKey: ['mteam-cards-orders', page],
    queryFn: () => api.mteamCardsMyOrders(page, 50),
    enabled: view === 'orders',
    staleTime: 10_000,
    retry: false,
  })

  const obQ = useQuery({
    queryKey: ['mteam-cards-ob', obTarget?.filmId, obTarget?.rarity, obTarget?.provenance],
    queryFn: () =>
      api.mteamCardsOrderbook(obTarget!.filmId, obTarget!.rarity, obTarget!.provenance || 'real', true),
    enabled: Boolean(obTarget),
    staleTime: 5_000,
    retry: false,
  })

  const batchRunning = overviewQ.data?.batch?.state === 'running'
  const batchQ = useQuery({
    queryKey: ['mteam-cards-batch'],
    queryFn: api.mteamCardsBatchStatus,
    refetchInterval: batchRunning ? 2000 : false,
    staleTime: 2000,
  })

  const batchJob = batchQ.data?.batch || overviewQ.data?.batch
  const rarityMap = rarityAvgQ.data?.rarities || {}

  const refreshCurrent = (includeRarity = true) => {
    void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
    void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
    if (view === 'inventory') {
      void qc.invalidateQueries({ queryKey: ['mteam-cards-inventory'] })
      if (includeRarity) {
        void qc.invalidateQueries({ queryKey: ['mteam-cards-rarity-avg'] })
      }
      setCardQuotes({})
    }
    if (view === 'market') void qc.invalidateQueries({ queryKey: ['mteam-cards-market'] })
    if (view === 'orders') void qc.invalidateQueries({ queryKey: ['mteam-cards-orders'] })
  }

  const sellMut = useMutation({
    mutationFn: ({ cardId, netPrice }: { cardId: number; netPrice: number }) =>
      api.mteamCardsSell(cardId, netPrice),
    onSuccess: (r, vars) => {
      toast.success(r.msg || `挂卖成功（净价 ${vars.netPrice}）`)
      setSelectedIds((prev) => {
        const next = { ...prev }
        delete next[vars.cardId]
        return next
      })
      refreshCurrent(false)
      if (obTarget?.cardId === vars.cardId) setObTarget(null)
    },
    onError: (e: Error) => toast.error(e.message || '挂卖失败'),
  })

  const batchSellMut = useMutation({
    mutationFn: (
      items: Array<{
        cardId: number
        netPrice?: number
        pricingMode?: 'fixed' | 'rarity_floor' | 'rarity_avg5' | 'card_min_trade'
        filmId?: string
        rarity?: string
        provenance?: string
        name?: string
      }>,
    ) => api.mteamCardsSellBatch(items),
    onSuccess: (r) => {
      toast.success(r.msg || '已启动安全串行批量挂卖')
      setSelectedIds({})
      void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
    },
    onError: (e: Error) => toast.error(e.message || '启动批量挂卖失败'),
  })

  const stopBatchMut = useMutation({
    mutationFn: api.mteamCardsBatchStop,
    onSuccess: (r) => {
      toast.info(r.msg || '已请求停止剩余任务')
      void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
    },
    onError: (e: Error) => toast.error(e.message || '停止失败'),
  })

  const buyMut = useMutation({
    mutationFn: (body: { filmId: string; rarity: string; provenance?: string; price: number }) =>
      api.mteamCardsBuy(body),
    onSuccess: (r) => {
      toast.success(r.msg || '买入成功')
      setObTarget(null)
      refreshCurrent()
    },
    onError: (e: Error) => toast.error(e.message || '买入失败'),
  })

  const cancelMut = useMutation({
    mutationFn: (orderId: number) => api.mteamCardsCancel(orderId),
    onSuccess: (r) => {
      toast.success(r.msg || '已撤单')
      refreshCurrent()
    },
    onError: (e: Error) => toast.error(e.message || '撤单失败'),
  })

  const invRows = invQ.data?.rows || []
  const mktRows = mktQ.data?.rows || []
  const orderRows = ordersQ.data?.rows || []

  const selectedList = useMemo(
    () => invRows.filter((r) => selectedIds[r.cardId] && !r.locked),
    [invRows, selectedIds],
  )

  const toggleSelect = (cardId: number) => {
    setSelectedIds((prev) => {
      const next = { ...prev }
      if (next[cardId]) delete next[cardId]
      else next[cardId] = true
      return next
    })
  }

  const selectAllTradeableOnPage = (keepOnePerFilm: boolean) => {
    const next: Record<number, true> = {}
    const seenFilm = new Set<string>()
    for (const r of invRows) {
      if (r.locked) continue
      if (keepOnePerFilm) {
        const key = `${r.filmId}:${r.rarity}`
        if (!seenFilm.has(key)) {
          seenFilm.add(key)
          continue
        }
      }
      next[r.cardId] = true
    }
    setSelectedIds(next)
    const cnt = Object.keys(next).length
    if (cnt === 0) toast.info(keepOnePerFilm ? '本页没有多余重复卡（每种已保留 1 张）' : '本页没有可交易卡片')
    else toast.success(`已勾选 ${cnt} 张可交易卡片`)
  }

  const openOrderbook = (t: OrderbookTarget) => {
    setObTarget(t)
    setObTradePrice(t.cardId ? sellPrices[t.cardId] || '' : '')
  }

  const fetchCardQuote = async (row: MteamCardInventoryRow): Promise<MteamCardQuoteResp | null> => {
    const qk = `${row.filmId}:${row.rarity}:${row.provenance}`
    if (cardQuotes[qk]) return cardQuotes[qk]
    setQuotingCardId(row.cardId)
    try {
      const q = await api.mteamCardsQuote(row.filmId, row.rarity, row.provenance)
      setCardQuotes((prev) => ({ ...prev, [qk]: q }))
      return q
    } catch (e) {
      toast.error((e as Error).message || '查询该卡成交记录失败')
      return null
    } finally {
      setQuotingCardId(null)
    }
  }

  const handleSmartSingleSell = async (row: MteamCardInventoryRow) => {
    const manual = Math.round(Number(sellPrices[row.cardId] || 0))
    if (manual >= 1) {
      if (!window.confirm(`确认按自定义净价挂卖【${row.rarity} · ${row.filmName}】？\n净价：${manual.toLocaleString()}`)) {
        return
      }
      sellMut.mutate({ cardId: row.cardId, netPrice: manual })
      return
    }

    if (sellMode === 'rarity_floor') {
      const rInfo = rarityMap[row.rarity]
      if (!rInfo?.floorAsk) {
        toast.warning(`当前市场暂无「${row.rarity} 卡」在售挂单，请切换其他模式或手动输入售价`)
        return
      }
      const p = rInfo.floorAsk
      if (
        !window.confirm(
          `确认按「${row.rarity} 卡当前在售最低价（地板价）」挂卖？\n卡片：${row.rarity} · ${row.filmName}\n净价：${p.toLocaleString()}${rInfo.avg ? `（对比：同类别近 ${rInfo.count} 笔成交均价 ${rInfo.avg.toLocaleString()}）` : ''}`,
        )
      ) {
        return
      }
      sellMut.mutate({ cardId: row.cardId, netPrice: p })
      return
    }

    if (sellMode === 'rarity_avg5') {
      const rInfo = rarityMap[row.rarity]
      if (!rInfo?.hasTrades || !rInfo.avg) {
        toast.warning(`当前市场暂无「${row.rarity} 卡」最近成交记录，请手动输入售价或先点「刷新行情」`)
        return
      }
      const p = rInfo.avg
      if (
        !window.confirm(
          `确认按「${row.rarity} 卡近 ${rInfo.count} 笔成交均价」挂卖？\n卡片：${row.rarity} · ${row.filmName}\n净价：${p.toLocaleString()}（参考成交：${rInfo.prices.join(' / ')}）`,
        )
      ) {
        return
      }
      sellMut.mutate({ cardId: row.cardId, netPrice: p })
      return
    }

    // Mode 2: card_min_trade（本卡最近成交最低价）
    const q = await fetchCardQuote(row)
    if (!q) return
    if (!q.hasTrades || !q.minPrice) {
      toast.warning(`「${row.filmName} (${row.rarity})」暂无最近成交记录！请切换上方「同稀有度近 5 笔均价」模式或手动输入售价`)
      return
    }
    const p = q.minPrice
    if (
      !window.confirm(
        `确认按「本卡最近 ${q.count} 笔成交最低价」挂卖？\n卡片：${row.rarity} · ${row.filmName}\n净价：${p.toLocaleString()}（本卡近 ${q.count} 笔最低 ${q.minPrice} / 均价 ${q.avgPrice ?? '-'}）`,
      )
    ) {
      return
    }
    sellMut.mutate({ cardId: row.cardId, netPrice: p })
  }

  const handleBatchSell = () => {
    if (selectedList.length === 0) return
    const fixedOverride = Math.round(Number(batchFixedPrice || 0))
    const items: Array<{
      cardId: number
      netPrice?: number
      pricingMode: 'fixed' | 'rarity_floor' | 'rarity_avg5' | 'card_min_trade'
      filmId: string
      rarity: string
      provenance: string
      name: string
    }> = []

    for (const r of selectedList) {
      const rowPrice = Math.round(Number(sellPrices[r.cardId] || 0))
      if (rowPrice >= 1) {
        items.push({
          cardId: r.cardId,
          netPrice: rowPrice,
          pricingMode: 'fixed',
          filmId: r.filmId,
          rarity: r.rarity,
          provenance: r.provenance,
          name: `${r.rarity} · ${r.filmName}`,
        })
      } else if (fixedOverride >= 1) {
        items.push({
          cardId: r.cardId,
          netPrice: fixedOverride,
          pricingMode: 'fixed',
          filmId: r.filmId,
          rarity: r.rarity,
          provenance: r.provenance,
          name: `${r.rarity} · ${r.filmName}`,
        })
      } else if (sellMode === 'rarity_floor') {
        const floor = rarityMap[r.rarity]?.floorAsk || 0
        items.push({
          cardId: r.cardId,
          netPrice: floor,
          pricingMode: 'rarity_floor',
          filmId: r.filmId,
          rarity: r.rarity,
          provenance: r.provenance,
          name: `${r.rarity} · ${r.filmName}`,
        })
      } else if (sellMode === 'rarity_avg5') {
        const avg = rarityMap[r.rarity]?.avg || 0
        items.push({
          cardId: r.cardId,
          netPrice: avg,
          pricingMode: 'rarity_avg5',
          filmId: r.filmId,
          rarity: r.rarity,
          provenance: r.provenance,
          name: `${r.rarity} · ${r.filmName}`,
        })
      } else {
        items.push({
          cardId: r.cardId,
          netPrice: 0,
          pricingMode: 'card_min_trade',
          filmId: r.filmId,
          rarity: r.rarity,
          provenance: r.provenance,
          name: `${r.rarity} · ${r.filmName}`,
        })
      }
    }

    const modeDesc =
      fixedOverride >= 1
        ? `统一自定义售价 ${fixedOverride.toLocaleString()}`
        : sellMode === 'rarity_floor'
          ? '按各稀有度当前市场在售最低价（地板价）'
          : sellMode === 'rarity_avg5'
            ? '按各稀有度市场最近 5 笔成交均价'
            : '按每张卡自身最近成交最低价（无成交记录的卡将自动跳过并提示）'

    if (
      !window.confirm(
        `确认启动安全串行批量挂卖？\n共 ${items.length} 张卡片\n定价方式：${modeDesc}\n（后端以每笔 2 秒安全节流执行，遇限流自动熔断）`,
      )
    ) {
      return
    }
    batchSellMut.mutate(items)
  }

  const errMsg =
    overviewQ.data?.ok === false
      ? overviewQ.data.error
      : view === 'inventory' && invQ.data?.ok === false
        ? invQ.data.error
        : view === 'market' && mktQ.data?.ok === false
          ? mktQ.data.error
          : view === 'orders' && ordersQ.data?.ok === false
            ? ordersQ.data.error
            : ''

  return (
    <div className="space-y-4">
      {/* Top Overview Bar */}
      <div className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 flex flex-wrap items-center justify-between gap-4">
        <div className="flex flex-wrap items-center gap-5">
          <div>
            <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
              <Coins className="h-3.5 w-3.5 text-amber-400" />
              卡市余额
            </div>
            <div className="mt-0.5 text-lg font-bold text-amber-300 tnum">
              {(overviewQ.data?.balance ?? 0).toLocaleString()}
            </div>
          </div>
          <div className="h-8 w-px bg-white/[0.08] hidden sm:block" />
          <div className="grid grid-cols-3 gap-4 text-xs">
            <div>
              <div className="text-[10px] text-slate-500">市场挂单数</div>
              <div className="tnum font-semibold text-slate-200">
                {(overviewQ.data?.stats?.open_orders ?? 0).toLocaleString()}
              </div>
            </div>
            <div>
              <div className="text-[10px] text-slate-500">24h 成交笔数</div>
              <div className="tnum font-semibold text-emerald-300">
                {(overviewQ.data?.stats?.vol_24h ?? 0).toLocaleString()}
              </div>
            </div>
            <div>
              <div className="text-[10px] text-slate-500">24h 成交额</div>
              <div className="tnum font-semibold text-sky-300">
                {(overviewQ.data?.stats?.vol_24h_amount ?? 0).toLocaleString()}
              </div>
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="ok">复用 M-Team API Key · 免额外配置</Badge>
          <Button size="sm" variant="secondary" onClick={() => refreshCurrent(true)}>
            <RefreshCw className="h-3.5 w-3.5" />
            刷新行情
          </Button>
        </div>
      </div>

      {/* Batch Sell Live Progress Banner */}
      {batchJob && batchJob.state !== 'idle' && (
        <div
          className={cn(
            'rounded-2xl border px-4 py-3 text-xs space-y-2',
            batchJob.state === 'running'
              ? 'border-blue-500/35 bg-blue-500/10 text-blue-100'
              : batchJob.state === 'error'
                ? 'border-red-500/35 bg-red-500/10 text-red-200'
                : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200',
          )}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {batchJob.state === 'running' && <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-400" />}
              <span className="font-semibold">
                {batchJob.state === 'running'
                  ? `正在安全串行挂卖（${batchJob.done}/${batchJob.total}）：${batchJob.current}`
                  : batchJob.state === 'stopped'
                    ? `已手动停止批量挂卖（已完成 ${batchJob.done}/${batchJob.total}）`
                    : batchJob.state === 'error'
                      ? batchJob.error || '批量挂卖已熔断停止'
                      : `批量挂卖完成：成功 ${batchJob.ok_count} 张，跳过/失败 ${batchJob.fail_count} 张`}
              </span>
            </div>
            {batchJob.state === 'running' && (
              <Button size="xs" variant="danger" disabled={stopBatchMut.isPending} onClick={() => stopBatchMut.mutate()}>
                <StopCircle className="h-3 w-3" />
                停止剩余
              </Button>
            )}
          </div>
          {batchJob.total > 0 && (
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-black/30">
              <div
                className="h-full bg-blue-400 transition-all"
                style={{ width: `${Math.min(100, Math.round((batchJob.done / batchJob.total) * 100))}%` }}
              />
            </div>
          )}
          {batchJob.results && batchJob.results.some((x) => !x.ok) && (
            <div className="rounded-lg bg-black/25 px-3 py-2 text-[11px] text-amber-200 space-y-0.5 max-h-24 overflow-y-auto">
              {batchJob.results
                .filter((x) => !x.ok)
                .map((x) => (
                  <div key={x.cardId}>
                    • {x.name || `#${x.cardId}`}：{x.error}
                  </div>
                ))}
            </div>
          )}
        </div>
      )}

      {errMsg && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-200">
          {errMsg}
        </div>
      )}

      {/* Sub-view Tabs + Filters */}
      <div className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex rounded-xl border border-white/[0.08] bg-[#0B0E16] p-1 text-xs">
            {(
              [
                { id: 'inventory', label: '我的背包 · 一键卖卡', icon: Layers },
                { id: 'market', label: '市场行情 · 按稀有度查价', icon: BarChart3 },
                { id: 'orders', label: '我的挂单与成交', icon: ShoppingBag },
              ] as const
            ).map((t) => {
              const Icon = t.icon
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => {
                    setView(t.id)
                    setPage(1)
                  }}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition-colors cursor-pointer',
                    view === t.id ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-slate-200',
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {t.label}
                </button>
              )
            })}
          </div>

          {view !== 'orders' && (
            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#0B0E16] p-0.5 text-xs">
                {RARITIES.map((r) => (
                  <button
                    key={r.id || 'all'}
                    type="button"
                    onClick={() => {
                      setRarity(r.id)
                      setPage(1)
                    }}
                    className={cn(
                      'rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer',
                      rarity === r.id ? 'bg-blue-500/25 text-blue-200' : 'text-slate-400 hover:text-white',
                    )}
                  >
                    {r.label}
                  </button>
                ))}
              </div>

              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                <Input
                  value={keyword}
                  onChange={(e) => {
                    setKeyword(e.target.value)
                    setPage(1)
                  }}
                  placeholder="搜影片名…"
                  className="h-8 w-40 pl-8 text-xs"
                />
              </div>

              {view === 'inventory' && (
                <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={onlyTradeable}
                    onChange={(e) => {
                      setOnlyTradeable(e.target.checked)
                      setPage(1)
                    }}
                    className="h-3.5 w-3.5 accent-blue-500"
                  />
                  仅看可交易
                </label>
              )}

              {view === 'market' && (
                <select
                  value={marketSort}
                  onChange={(e) => {
                    setMarketSort(e.target.value)
                    setPage(1)
                  }}
                  className="h-8 rounded-lg border border-white/[0.1] bg-[#0B0E16] px-2 text-xs text-slate-200 outline-none"
                >
                  <option value="">默认排序</option>
                  <option value="PRICE_ASC">最低卖价从低到高</option>
                  <option value="PRICE_DESC">最低卖价从高到低</option>
                  <option value="VOL_DESC">24h 成交量最高</option>
                </select>
              )}
            </div>
          )}
        </div>

        {/* Redesigned 2-Mode One-Click Sell Strategy Selector (Inventory View) */}
        {view === 'inventory' && (
          <div className="rounded-xl border border-blue-500/20 bg-blue-500/[0.04] p-3.5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold text-blue-200">一键卖卡定价模式（单张与批量通用）</span>
              <span className="text-[11px] text-slate-400">行内手动填了净价时优先用手动价，留空则按所选模式自动定价</span>
            </div>

            <div className="grid grid-cols-1 gap-2.5 lg:grid-cols-3">
              {/* Mode 1: Rarity Current Market Floor Ask */}
              <button
                type="button"
                onClick={() => setSellMode('rarity_floor')}
                className={cn(
                  'rounded-xl border px-3.5 py-2.5 text-left transition-all cursor-pointer space-y-1.5',
                  sellMode === 'rarity_floor'
                    ? 'border-emerald-400/60 bg-emerald-500/15 ring-1 ring-emerald-400/30'
                    : 'border-white/[0.08] bg-[#0B0E16]/75 hover:border-white/20',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
                    <Tag className="h-3.5 w-3.5 text-emerald-400" />
                    模式 1 · 同类别当前最低价
                  </span>
                  <Badge variant={sellMode === 'rarity_floor' ? 'ok' : 'muted'}>推荐</Badge>
                </div>
                <p className="text-[11px] leading-relaxed text-slate-400">
                  按该稀有度当前市场在售最低卖价（地板价）挂卖，紧贴实时行情不贱卖。
                </p>
                <div className="flex flex-wrap items-center gap-1.5 pt-0.5 text-[10px] tnum">
                  {rarityAvgQ.isLoading ? (
                    <span className="text-slate-500">正在读取各稀有度地板价…</span>
                  ) : (
                    (['N', 'R', 'SR', 'SSR', 'UR'] as const).map((r) => {
                      const info = rarityMap[r]
                      return (
                        <span
                          key={r}
                          className="rounded border border-white/[0.08] bg-black/35 px-1.5 py-0.5 text-slate-300"
                        >
                          {r}: <strong className="text-emerald-300">{info?.floorAsk ? info.floorAsk.toLocaleString() : '无挂单'}</strong>
                        </span>
                      )
                    })
                  )}
                </div>
              </button>

              {/* Mode 2: Rarity Recent 5 Trades Avg */}
              <button
                type="button"
                onClick={() => setSellMode('rarity_avg5')}
                className={cn(
                  'rounded-xl border px-3.5 py-2.5 text-left transition-all cursor-pointer space-y-1.5',
                  sellMode === 'rarity_avg5'
                    ? 'border-blue-400/60 bg-blue-500/15 ring-1 ring-blue-400/30'
                    : 'border-white/[0.08] bg-[#0B0E16]/75 hover:border-white/20',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
                    <Sparkles className="h-3.5 w-3.5 text-blue-400" />
                    模式 2 · 同类别近 5 笔成交均价
                  </span>
                  <Badge variant={sellMode === 'rarity_avg5' ? 'primary' : 'muted'}>按成交</Badge>
                </div>
                <p className="text-[11px] leading-relaxed text-slate-400">
                  按同稀有度市场最近 5 笔真实成交均价卖（若刚有人低价扫货，均价可能低于当前在售地板价）。
                </p>
                <div className="flex flex-wrap items-center gap-1.5 pt-0.5 text-[10px] tnum">
                  {rarityAvgQ.isLoading ? (
                    <span className="text-slate-500">正在读取近 5 笔均价…</span>
                  ) : (
                    (['N', 'R', 'SR', 'SSR', 'UR'] as const).map((r) => {
                      const info = rarityMap[r]
                      return (
                        <span
                          key={r}
                          className="rounded border border-white/[0.08] bg-black/35 px-1.5 py-0.5 text-slate-300"
                        >
                          {r}: <strong className="text-sky-300">{info?.avg ? info.avg.toLocaleString() : '无成交'}</strong>
                        </span>
                      )
                    })
                  )}
                </div>
              </button>

              {/* Mode 3: This Card's Recent Min Trade Price */}
              <button
                type="button"
                onClick={() => setSellMode('card_min_trade')}
                className={cn(
                  'rounded-xl border px-3.5 py-2.5 text-left transition-all cursor-pointer space-y-1.5',
                  sellMode === 'card_min_trade'
                    ? 'border-amber-400/60 bg-amber-500/15 ring-1 ring-amber-400/30'
                    : 'border-white/[0.08] bg-[#0B0E16]/75 hover:border-white/20',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
                    <TrendingDown className="h-3.5 w-3.5 text-amber-400" />
                    模式 3 · 本卡最近成交最低价
                  </span>
                  <Badge variant={sellMode === 'card_min_trade' ? 'warn' : 'muted'}>精准单卡</Badge>
                </div>
                <p className="text-[11px] leading-relaxed text-slate-400">
                  实时查该卡片自身最近成交并取最低成交价挂卖；若该卡暂无成交记录，界面直接高亮提醒且不会误挂单。
                </p>
              </button>
            </div>

            {/* Batch Select & Batch Sell Bar */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.07] pt-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <Button size="xs" variant="ghost" onClick={() => selectAllTradeableOnPage(true)}>
                  <CheckSquare className="h-3.5 w-3.5 text-emerald-400" />
                  全选多余卡（每种留 1 张）
                </Button>
                <Button size="xs" variant="ghost" onClick={() => selectAllTradeableOnPage(false)}>
                  全选本页可卖
                </Button>
                {selectedList.length > 0 && (
                  <Button size="xs" variant="ghost" onClick={() => setSelectedIds({})}>
                    清空选择 ({selectedList.length})
                  </Button>
                )}
              </div>
              {selectedList.length > 0 && (
                <div className="flex flex-wrap items-center gap-2">
                  <Input
                    type="number"
                    min={1}
                    value={batchFixedPrice}
                    onChange={(e) => setBatchFixedPrice(e.target.value)}
                    placeholder="可选：统一自定义价"
                    className="h-7 w-36 text-xs tnum"
                  />
                  <Button
                    size="xs"
                    disabled={batchSellMut.isPending || batchJob?.state === 'running'}
                    onClick={handleBatchSell}
                  >
                    <Tag className="h-3 w-3" />
                    {batchFixedPrice
                      ? `按 ${batchFixedPrice} 批量卖 (${selectedList.length})`
                      : sellMode === 'rarity_floor'
                        ? `按类别最低价批量卖 (${selectedList.length})`
                        : sellMode === 'rarity_avg5'
                          ? `按近 5 笔均价批量卖 (${selectedList.length})`
                          : `按本卡最低成交价批量卖 (${selectedList.length})`}
                  </Button>
                </div>
              )}
            </div>
          </div>
        )}

        {/* Market Price Summary Bar */}
        {view === 'market' && mktQ.data?.summary && (
          <div className="flex flex-wrap items-center gap-4 rounded-xl border border-white/[0.06] bg-[#0B0E16]/80 px-3 py-2 text-xs tnum">
            <span className="text-slate-400">
              当前筛选（{rarity ? `${rarity} 卡` : '全部稀有度'} · 本页 {mktRows.length} 种，总计 {mktQ.data.total} 种）：
            </span>
            <span>
              最低卖一：<strong className="text-emerald-300">{mktQ.data.summary.minAsk ?? '-'}</strong>
            </span>
            <span>
              本页均价：<strong className="text-sky-300">{mktQ.data.summary.avgAsk ?? '-'}</strong>
            </span>
            <span>
              最高卖一：<strong className="text-amber-300">{mktQ.data.summary.maxAsk ?? '-'}</strong>
            </span>
          </div>
        )}

        {/* View 1: Inventory Table */}
        {view === 'inventory' && (
          <div>
            {invQ.isLoading ? (
              <div className="flex items-center gap-2 py-8 justify-center text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在加载背包卡片…
              </div>
            ) : invRows.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-500">当前筛选条件下背包暂无卡片</div>
            ) : (
              <div className="space-y-2.5">
                {invRows.map((row) => {
                  const checked = Boolean(selectedIds[row.cardId])
                  const qk = `${row.filmId}:${row.rarity}:${row.provenance}`
                  const quote = cardQuotes[qk]
                  const rFloor = rarityMap[row.rarity]?.floorAsk ?? null
                  const rAvg = rarityMap[row.rarity]?.avg ?? null
                  const manualVal = Math.round(Number(sellPrices[row.cardId] || 0))
                  const isQuoting = quotingCardId === row.cardId
                  const noCardTrade = sellMode === 'card_min_trade' && quote && !quote.hasTrades

                  let btnLabel = '一键卖'
                  if (manualVal >= 1) {
                    btnLabel = `按 ${manualVal} 卖`
                  } else if (sellMode === 'rarity_floor') {
                    btnLabel = rFloor ? `按 ${rFloor} 一键卖` : '无在售挂单'
                  } else if (sellMode === 'rarity_avg5') {
                    btnLabel = rAvg ? `按 ${rAvg} 一键卖` : '无均价'
                  } else if (quote) {
                    btnLabel = quote.hasTrades && quote.minPrice ? `按 ${quote.minPrice} 一键卖` : '无成交记录'
                  } else {
                    btnLabel = '查最低成交并卖'
                  }

                  return (
                    <div
                      key={row.cardId}
                      className={cn(
                        'flex flex-col gap-2.5 rounded-xl border px-3 py-2.5 text-xs sm:flex-row sm:items-center sm:justify-between sm:gap-3',
                        checked
                          ? 'border-blue-500/40 bg-blue-500/[0.08]'
                          : noCardTrade
                            ? 'border-amber-500/35 bg-amber-500/[0.05]'
                            : 'border-white/[0.06] bg-[#0B0E16]/70',
                      )}
                    >
                      <div className="flex items-start gap-2.5 min-w-0 sm:flex-1 sm:items-center sm:gap-3">
                        <button
                          type="button"
                          disabled={row.locked}
                          onClick={() => toggleSelect(row.cardId)}
                          className="mt-1 sm:mt-0 text-slate-400 hover:text-white disabled:opacity-30 cursor-pointer shrink-0"
                        >
                          {checked ? <CheckSquare className="h-4 w-4 text-blue-400" /> : <Square className="h-4 w-4" />}
                        </button>
                        {row.poster ? (
                          <img
                            src={row.poster}
                            alt={row.filmName}
                            className="h-11 w-8 rounded object-cover shrink-0 bg-black/40"
                            loading="lazy"
                          />
                        ) : (
                          <div className="h-11 w-8 rounded bg-white/[0.05] shrink-0" />
                        )}
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant={rarityBadgeVariant(row.rarity)}>{row.rarity}</Badge>
                            <span className="font-semibold text-slate-100 break-words">{row.filmName}</span>
                            {row.title && <span className="text-[11px] text-slate-400">· {row.title}</span>}
                            {row.year && <span className="text-[10px] text-slate-500">({row.year})</span>}
                            {row.locked && (
                              <Badge variant="warn">
                                <Lock className="mr-1 h-2.5 w-2.5" />
                                锁至 {row.tradeLockUntil.slice(5, 16)}
                              </Badge>
                            )}
                            {sellMode === 'card_min_trade' && quote?.hasTrades && quote.minPrice && (
                              <Badge variant="ok">
                                近 {quote.count} 笔最低 {quote.minPrice}
                              </Badge>
                            )}
                          </div>
                          <div className="text-[10px] text-slate-500 tnum break-all">
                            编号 {row.serial || `#${row.cardId}`} · ID {row.cardId} · 获得于 {row.createdDate}
                          </div>
                          {noCardTrade && (
                            <div className="flex items-start gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[11px] leading-snug text-amber-200">
                              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-300" />
                              <span>该卡暂无成交记录，请切换上方「同类别当前最低价 / 均价」或手动填入售价</span>
                            </div>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-white/[0.05] pt-2 sm:border-t-0 sm:pt-0 sm:shrink-0">
                        <Button
                          size="xs"
                          variant="ghost"
                          onClick={() =>
                            openOrderbook({
                              filmId: row.filmId,
                              rarity: row.rarity,
                              provenance: row.provenance,
                              filmName: row.filmName,
                              title: row.title,
                              cardId: row.cardId,
                            })
                          }
                        >
                          <ArrowUpDown className="h-3 w-3" />
                          查盘口
                        </Button>
                        <Input
                          type="number"
                          min={1}
                          disabled={row.locked}
                          value={sellPrices[row.cardId] || ''}
                          onChange={(e) => setSellPrices((p) => ({ ...p, [row.cardId]: e.target.value }))}
                          placeholder={
                            sellMode === 'rarity_floor'
                              ? rFloor
                                ? `默认 ${rFloor}`
                                : '手动净价'
                              : sellMode === 'rarity_avg5'
                                ? rAvg
                                  ? `默认 ${rAvg}`
                                  : '手动净价'
                                : quote?.minPrice
                                  ? `默认 ${quote.minPrice}`
                                  : '留空自动查'
                          }
                          className="h-7 w-24 text-xs tnum"
                        />
                        <Button
                          size="xs"
                          variant={noCardTrade && manualVal < 1 ? 'secondary' : 'default'}
                          disabled={row.locked || sellMut.isPending || isQuoting}
                          onClick={() => void handleSmartSingleSell(row)}
                        >
                          {isQuoting && <Loader2 className="h-3 w-3 animate-spin" />}
                          {btnLabel}
                        </Button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}

        {/* View 2: Market Price List */}
        {view === 'market' && (
          <div className="space-y-2.5">
            {mktQ.isLoading ? (
              <div className="flex items-center gap-2 py-8 justify-center text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在拉取市场实时行情…
              </div>
            ) : mktRows.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-500">暂无匹配的市场挂单</div>
            ) : (
              mktRows.map((row: MteamCardMarketRow) => (
                <div
                  key={`${row.filmId}:${row.rarity}:${row.provenance}`}
                  className="flex flex-col gap-2.5 rounded-xl border border-white/[0.06] bg-[#0B0E16]/70 px-3 py-2.5 text-xs sm:flex-row sm:items-center sm:justify-between sm:gap-3"
                >
                  <div className="flex items-center gap-3 min-w-0 sm:flex-1">
                    {row.poster ? (
                      <img
                        src={row.poster}
                        alt={row.filmName}
                        className="h-11 w-8 rounded object-cover shrink-0 bg-black/40"
                        loading="lazy"
                      />
                    ) : (
                      <div className="h-11 w-8 rounded bg-white/[0.05] shrink-0" />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={rarityBadgeVariant(row.rarity)}>{row.rarity}</Badge>
                        <span className="font-semibold text-slate-100 break-words">{row.filmName}</span>
                        {row.title && <span className="text-[11px] text-slate-400">· {row.title}</span>}
                        {row.year && <span className="text-[10px] text-slate-500">({row.year})</span>}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] tnum text-slate-400">
                        <span>
                          卖一：<strong className="text-emerald-300">{row.lowestAsk ?? '无卖单'}</strong>
                        </span>
                        <span>
                          买一：<strong className="text-sky-300">{row.highestBid ?? '-'}</strong>
                        </span>
                        <span>最新成交：{row.last ?? '-'}</span>
                        <span>24h 成交：{row.vol24h}</span>
                      </div>
                    </div>
                  </div>
                  <div className="flex justify-end border-t border-white/[0.05] pt-2 sm:border-t-0 sm:pt-0 sm:shrink-0">
                    <Button
                      size="xs"
                      variant="secondary"
                      onClick={() =>
                        openOrderbook({
                          filmId: row.filmId,
                          rarity: row.rarity,
                          provenance: row.provenance,
                          filmName: row.filmName,
                          title: row.title,
                        })
                      }
                    >
                      <ArrowUpDown className="h-3 w-3" />
                      查盘口 / 买入
                    </Button>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* View 3: My Orders */}
        {view === 'orders' && (
          <div className="space-y-2.5">
            {ordersQ.isLoading ? (
              <div className="flex items-center gap-2 py-8 justify-center text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在加载我的挂单…
              </div>
            ) : orderRows.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-500">暂无挂单或成交记录</div>
            ) : (
              orderRows.map((o) => {
                const isOpen = o.status.toLowerCase() === 'open' || o.status.toLowerCase() === 'active'
                return (
                  <div
                    key={o.orderId}
                    className="flex flex-col gap-2 rounded-xl border border-white/[0.06] bg-[#0B0E16]/70 px-3 py-2.5 text-xs sm:flex-row sm:items-center sm:justify-between sm:gap-3"
                  >
                    <div className="space-y-0.5 min-w-0 sm:flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={o.side === 'sell' ? 'warn' : 'primary'}>
                          {o.side === 'sell' ? '卖出' : '买入'}
                        </Badge>
                        <Badge variant={rarityBadgeVariant(o.rarity)}>{o.rarity}</Badge>
                        <span className="font-semibold text-slate-100 break-words">{o.filmName}</span>
                        <Badge variant={isOpen ? 'primary' : o.status === 'filled' ? 'ok' : 'muted'}>
                          {o.status === 'filled' ? '已成交' : isOpen ? '挂单中' : o.status}
                        </Badge>
                      </div>
                      <div className="text-[11px] text-slate-400 tnum">
                        单价 <strong className="text-amber-300">{o.price}</strong> × {o.qty} · 创建 {o.createdDate}
                        {o.filledAt ? ` · 成交 ${o.filledAt}` : ''}
                      </div>
                    </div>
                    {isOpen && (
                      <div className="flex justify-end border-t border-white/[0.05] pt-2 sm:border-t-0 sm:pt-0 sm:shrink-0">
                        <Button
                          size="xs"
                          variant="danger"
                          disabled={cancelMut.isPending}
                          onClick={() => {
                            if (!window.confirm(`确认撤销挂单 #${o.orderId}（${o.filmName} · ${o.price}）？`)) return
                            cancelMut.mutate(o.orderId)
                          }}
                        >
                          撤单
                        </Button>
                      </div>
                    )}
                  </div>
                )
              })
            )}
          </div>
        )}

        {/* Pagination */}
        {(() => {
          const totalPages =
            view === 'inventory'
              ? invQ.data?.totalPages || 1
              : view === 'market'
                ? mktQ.data?.totalPages || 1
                : ordersQ.data?.totalPages || 1
          if (totalPages <= 1) return null
          return (
            <div className="flex items-center justify-end gap-2 pt-2 text-xs">
              <Button size="xs" variant="ghost" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
                上一页
              </Button>
              <span className="tnum text-slate-400">
                第 {page} / {totalPages} 页
              </span>
              <Button
                size="xs"
                variant="ghost"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                下一页
              </Button>
            </div>
          )
        })()}
      </div>

      {/* Single-Card Live Orderbook Modal */}
      {obTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
          <div className="w-full max-w-lg rounded-2xl border border-white/[0.1] bg-[#111520] p-5 shadow-2xl space-y-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="flex items-center gap-2">
                  <Badge variant={rarityBadgeVariant(obTarget.rarity)}>{obTarget.rarity}</Badge>
                  <h3 className="text-sm font-semibold text-white">{obTarget.filmName}</h3>
                </div>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  实时盘口深度（卖单 / 买单 / 近期成交）
                </p>
              </div>
              <button
                type="button"
                onClick={() => setObTarget(null)}
                className="text-slate-400 hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {obQ.isLoading ? (
              <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在查询实时盘口…
              </div>
            ) : !obQ.data?.ok ? (
              <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-200">
                {obQ.data?.error || '查询盘口失败'}
              </div>
            ) : (
              <div className="grid grid-cols-2 gap-3 text-xs">
                <div className="rounded-xl border border-white/[0.06] bg-[#0B0E16] p-3 space-y-1.5">
                  <div className="font-medium text-emerald-300">在售卖单（由低到高）</div>
                  {obQ.data.asks.length === 0 ? (
                    <div className="text-slate-500">暂无卖单</div>
                  ) : (
                    obQ.data.asks.slice(0, 6).map((a, idx) => (
                      <div key={idx} className="flex items-center justify-between tnum">
                        <button
                          type="button"
                          onClick={() => setObTradePrice(String(obTarget.cardId ? Math.max(1, a.price - 1) : a.price))}
                          className="text-emerald-300 hover:underline cursor-pointer"
                          title="点击填入此价格"
                        >
                          {a.price}
                        </button>
                        <span className="text-slate-400">× {a.qty}</span>
                      </div>
                    ))
                  )}
                </div>

                <div className="rounded-xl border border-white/[0.06] bg-[#0B0E16] p-3 space-y-1.5">
                  <div className="font-medium text-sky-300">求购买单（由高到低）</div>
                  {obQ.data.bids.length === 0 ? (
                    <div className="text-slate-500">暂无买单</div>
                  ) : (
                    obQ.data.bids.slice(0, 6).map((b, idx) => (
                      <div key={idx} className="flex items-center justify-between tnum">
                        <button
                          type="button"
                          onClick={() => setObTradePrice(String(b.price))}
                          className="text-sky-300 hover:underline cursor-pointer"
                          title="点击填入此价格"
                        >
                          {b.price}
                        </button>
                        <span className="text-slate-400">× {b.qty}</span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}

            {/* Quick Trade Footer inside Orderbook */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] pt-3">
              <div className="flex items-center gap-2">
                <Input
                  type="number"
                  min={1}
                  value={obTradePrice}
                  onChange={(e) => setObTradePrice(e.target.value)}
                  placeholder={obQ.data?.lowestAsk ? `参考卖一 ${obQ.data.lowestAsk}` : '输入价格'}
                  className="h-8 w-36 text-xs tnum"
                />
                {obQ.data?.lowestAsk && obTarget.cardId && (
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      const suggested = String(Math.max(1, (obQ.data?.lowestAsk || 2) - 1))
                      setObTradePrice(suggested)
                      setSellPrices((p) => ({ ...p, [obTarget.cardId!]: suggested }))
                    }}
                  >
                    填卖一 -1
                  </Button>
                )}
              </div>

              <div className="flex items-center gap-2">
                {obTarget.cardId ? (
                  <Button
                    size="sm"
                    disabled={sellMut.isPending}
                    onClick={() => {
                      const p = Math.round(Number(obTradePrice || 0))
                      if (p < 1) return toast.error('请填写正整数净价')
                      if (!window.confirm(`确认挂卖【${obTarget.rarity} · ${obTarget.filmName}】，净价 ${p}？`)) return
                      sellMut.mutate({ cardId: obTarget.cardId!, netPrice: p })
                    }}
                  >
                    一键挂卖此卡
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    disabled={buyMut.isPending}
                    onClick={() => {
                      const p = Math.round(Number(obTradePrice || obQ.data?.lowestAsk || 0))
                      if (p < 1) return toast.error('请填写买入价格')
                      if (!window.confirm(`确认以 ${p} 买入【${obTarget.rarity} · ${obTarget.filmName}】？`)) return
                      buyMut.mutate({
                        filmId: obTarget.filmId,
                        rarity: obTarget.rarity,
                        provenance: obTarget.provenance,
                        price: p,
                      })
                    }}
                  >
                    确认买入
                  </Button>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
