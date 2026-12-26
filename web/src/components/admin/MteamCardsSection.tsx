import { useEffect, useMemo, useRef, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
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
  Square,
  StopCircle,
  Tag,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  api,
  type MteamCardInventoryRow,
  type MteamCardMarketRow,
} from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ModalShell } from '@/components/ui/ModalShell'
import { ConfirmDialog } from '@/components/shared/ConfirmDialog'

const RARITIES = [
  { id: '', label: '全部' },
  { id: 'N', label: 'N 卡' },
  { id: 'R', label: 'R 卡' },
  { id: 'SR', label: 'SR 卡' },
  { id: 'SSR', label: 'SSR 卡' },
  { id: 'UR', label: 'UR 卡' },
] as const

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

type CardConfirmState =
  | {
      kind: 'sell'
      cardId: number
      rarity: string
      filmName: string
      netPrice: number
      pricingLabel: string
    }
  | {
      kind: 'batch_sell'
      items: Array<{
        cardId: number
        netPrice?: number
        pricingMode: 'fixed' | 'rarity_floor'
        filmId: string
        rarity: string
        provenance: string
        name: string
      }>
      modeDesc: string
      highRareCount: number
      highRareList: string[]
    }
  | {
      kind: 'buy'
      filmId: string
      rarity: string
      provenance: string
      filmName: string
      price: number
    }
  | {
      kind: 'cancel'
      orderId: number
      filmName: string
      price: number
    }
  | {
      kind: 'batch_reprice'
      orders: Array<{
        orderId: number
        cardId: number
        filmId: string
        rarity: string
        price: number
        targetPrice: number
        name: string
      }>
      undercut: number
      modeDesc: string
    }

export function MteamCardsSection() {
  const qc = useQueryClient()
  const [view, setView] = useState<'inventory' | 'market' | 'orders'>('inventory')
  const [rarity, setRarity] = useState<string>('')
  const [keyword, setKeyword] = useState('')
  const [onlyTradeable, setOnlyTradeable] = useState(true)
  const [page, setPage] = useState(1)
  const [marketSort, setMarketSort] = useState<string>('')

  // Per-card optional custom price override (留空则按同类别当前市场最低价挂卖)
  const [sellPrices, setSellPrices] = useState<Record<number, string>>({})
  // Selected cardIds for batch sell
  const [selectedIds, setSelectedIds] = useState<Record<number, true>>({})
  // Optional unified fixed override for batch sell
  const [batchFixedPrice, setBatchFixedPrice] = useState('')
  // Undercut below rarity floor for one-click sell (默认 0)
  const [sellUndercut, setSellUndercut] = useState('0')
  // Undercut below rarity floor for one-click reprice on open sell orders (默认 0)
  const [repriceUndercut, setRepriceUndercut] = useState('0')
  // Orderbook modal target
  const [obTarget, setObTarget] = useState<OrderbookTarget | null>(null)
  const [obTradePrice, setObTradePrice] = useState('')
  // Unified dark ConfirmDialog state (replaces all native window.confirm calls)
  const [confirmAct, setConfirmAct] = useState<CardConfirmState | null>(null)
  // Manual refresh triggers backend force=1 to bypass server TTL cache
  const forceMapRef = useRef<Record<string, boolean>>({})
  const takeForce = (key: string) => {
    const v = Boolean(forceMapRef.current[key])
    if (v) delete forceMapRef.current[key]
    return v
  }

  const overviewQ = useQuery({
    queryKey: ['mteam-cards-overview'],
    queryFn: () => api.mteamCardsOverview(takeForce('overview')),
    staleTime: 20_000,
    retry: false,
  })

  const rarityFloorQ = useQuery({
    queryKey: ['mteam-cards-rarity-floors'],
    queryFn: () => api.mteamCardsRarityFloors(takeForce('rarity')),
    enabled: view === 'inventory' || view === 'orders',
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
        force: takeForce('inventory'),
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
        force: takeForce('market'),
      }),
    enabled: view === 'market',
    staleTime: 20_000,
    retry: false,
  })

  const ordersQ = useQuery({
    queryKey: ['mteam-cards-orders', page],
    queryFn: () => api.mteamCardsMyOrders(page, 50, takeForce('orders')),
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

  const batchQ = useQuery({
    queryKey: ['mteam-cards-batch'],
    queryFn: api.mteamCardsBatchStatus,
    refetchInterval: (query) => {
      const st = query.state.data?.batch?.state || overviewQ.data?.batch?.state
      return st === 'running' ? 2000 : false
    },
    staleTime: 2000,
  })

  const batchJob = batchQ.data?.batch || overviewQ.data?.batch
  const prevBatchStateRef = useRef<string | undefined>(undefined)
  useEffect(() => {
    const cur = batchJob?.state
    if (prevBatchStateRef.current === 'running' && cur && cur !== 'running') {
      forceMapRef.current.overview = true
      forceMapRef.current.inventory = true
      forceMapRef.current.orders = true
      forceMapRef.current.market = true
      forceMapRef.current.rarity = true
      void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-inventory'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-orders'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-market'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-rarity-floors'] })
    }
    prevBatchStateRef.current = cur
  }, [batchJob?.state, qc])
  const rarityMap = rarityFloorQ.data?.rarities || {}

  const refreshCurrent = (includeRarity = true, forceBackend = false) => {
    if (forceBackend) {
      forceMapRef.current.overview = true
      forceMapRef.current.inventory = true
      forceMapRef.current.market = true
      forceMapRef.current.orders = true
      if (includeRarity) forceMapRef.current.rarity = true
    }
    void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
    void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
    if (view === 'inventory') {
      void qc.invalidateQueries({ queryKey: ['mteam-cards-inventory'] })
      if (includeRarity) {
        void qc.invalidateQueries({ queryKey: ['mteam-cards-rarity-floors'] })
      }
    }
    if (view === 'market') void qc.invalidateQueries({ queryKey: ['mteam-cards-market'] })
    if (view === 'orders') {
      void qc.invalidateQueries({ queryKey: ['mteam-cards-orders'] })
      if (includeRarity) {
        void qc.invalidateQueries({ queryKey: ['mteam-cards-rarity-floors'] })
      }
    }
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
    mutationFn: (payload: {
      items: Array<{
        cardId: number
        netPrice?: number
        pricingMode?: 'fixed' | 'rarity_floor'
        undercut?: number
        filmId?: string
        rarity?: string
        provenance?: string
        name?: string
      }>
      undercut: number
    }) => api.mteamCardsSellBatch(payload.items, payload.undercut),
    onSuccess: (r) => {
      toast.success(r.msg || '已启动安全串行批量挂卖')
      setSelectedIds({})
      void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
    },
    onError: (e: Error) => toast.error(e.message || '启动批量挂卖失败'),
  })

  const repriceBatchMut = useMutation({
    mutationFn: (payload: {
      orders: Array<{
        orderId: number
        cardId?: number
        filmId?: string
        rarity?: string
        price?: number
        targetPrice?: number
        name?: string
      }>
      undercut: number
    }) => api.mteamCardsRepriceBatch(payload.orders, payload.undercut),
    onSuccess: (r) => {
      toast.success(r.msg || '已启动一键降价')
      void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
      void qc.invalidateQueries({ queryKey: ['mteam-cards-orders'] })
    },
    onError: (e: Error) => toast.error(e.message || '启动一键降价失败'),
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

  const sellUndercutNum = Math.max(0, Math.round(Number(sellUndercut) || 0))
  const repriceUndercutNum = Math.max(0, Math.round(Number(repriceUndercut) || 0))

  const openSellOrders = useMemo(
    () =>
      orderRows.filter((o) => {
        const st = o.status.toLowerCase()
        return o.side === 'sell' && (st === 'open' || st === 'active')
      }),
    [orderRows],
  )

  const needRepriceOrders = useMemo(() => {
    const out: Array<{
      orderId: number
      cardId: number
      filmId: string
      rarity: string
      price: number
      targetPrice: number
      name: string
    }> = []
    for (const o of openSellOrders) {
      const floor = rarityMap[o.rarity]?.floorAsk || 0
      if (floor < 1) continue
      const target = Math.max(1, floor - repriceUndercutNum)
      if (o.price > target) {
        out.push({
          orderId: o.orderId,
          cardId: o.cardId,
          filmId: o.filmId,
          rarity: o.rarity,
          price: o.price,
          targetPrice: target,
          name: `${o.rarity} · ${o.filmName}`,
        })
      }
    }
    return out
  }, [openSellOrders, rarityMap, repriceUndercutNum])

  // 站方 /market/sell 接收卖家到手净价（加收 5% 交易手续费后成为市场挂牌价）
  const askToNetPrice = (ask: number) => Math.max(1, Math.floor((ask * 100) / 105))

  const handleSmartSingleSell = (row: MteamCardInventoryRow) => {
    const manual = Math.round(Number(sellPrices[row.cardId] || 0))
    if (manual >= 1) {
      setConfirmAct({
        kind: 'sell',
        cardId: row.cardId,
        rarity: row.rarity,
        filmName: row.filmName,
        netPrice: manual,
        pricingLabel: '自定义净价',
      })
      return
    }

    const rInfo = rarityMap[row.rarity]
    if (!rInfo?.floorAsk) {
      toast.warning(`当前市场暂无「${row.rarity} 卡」在售挂单，请手动输入售价或先点「刷新行情」`)
      return
    }
    const targetAsk = Math.max(1, rInfo.floorAsk - sellUndercutNum)
    const netPrice = askToNetPrice(targetAsk)
    setConfirmAct({
      kind: 'sell',
      cardId: row.cardId,
      rarity: row.rarity,
      filmName: row.filmName,
      netPrice,
      pricingLabel:
        sellUndercutNum > 0
          ? `目标挂牌价 ${targetAsk.toLocaleString()}（最低价 -${sellUndercutNum}，扣 5% 手续费后净价 ${netPrice.toLocaleString()}）`
          : `目标挂牌价 ${targetAsk.toLocaleString()}（扣 5% 手续费后净价 ${netPrice.toLocaleString()}）`,
    })
  }

  const handleBatchSell = () => {
    if (selectedList.length === 0) return
    const fixedOverride = Math.round(Number(batchFixedPrice || 0))
    const items: Array<{
      cardId: number
      netPrice?: number
      pricingMode: 'fixed' | 'rarity_floor'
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
      } else {
        const floor = rarityMap[r.rarity]?.floorAsk || 0
        if (floor < 1) {
          toast.warning(`「${r.rarity} 卡」地板价尚未加载或市场无挂单，请先刷新行情或填写自定义售价`)
          return
        }
        const targetAsk = Math.max(1, floor - sellUndercutNum)
        items.push({
          cardId: r.cardId,
          netPrice: askToNetPrice(targetAsk),
          pricingMode: 'rarity_floor',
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
        : sellUndercutNum > 0
          ? `按各稀有度当前最低价减 ${sellUndercutNum.toLocaleString()} 魔力`
          : '按各稀有度当前市场在售最低价（地板价）'
    const highRareFloor = items.filter(
      (it) => it.pricingMode === 'rarity_floor' && ['SR', 'SSR', 'UR'].includes(it.rarity),
    )
    setConfirmAct({
      kind: 'batch_sell',
      items,
      modeDesc,
      highRareCount: highRareFloor.length,
      highRareList: Array.from(new Set(highRareFloor.map((x) => x.rarity))),
    })
  }

  const isRefreshing =
    overviewQ.isFetching ||
    (view === 'inventory' && invQ.isFetching) ||
    (view === 'market' && mktQ.isFetching) ||
    (view === 'orders' && ordersQ.isFetching)

  const errMsg =
    overviewQ.data?.ok === false
      ? overviewQ.data.error
      : overviewQ.error instanceof Error
        ? overviewQ.error.message
        : view === 'inventory' && invQ.data?.ok === false
          ? invQ.data.error
          : view === 'inventory' && invQ.error instanceof Error
            ? invQ.error.message
            : view === 'market' && mktQ.data?.ok === false
              ? mktQ.data.error
              : view === 'market' && mktQ.error instanceof Error
                ? mktQ.error.message
                : view === 'orders' && ordersQ.data?.ok === false
                  ? ordersQ.data.error
                  : view === 'orders' && ordersQ.error instanceof Error
                    ? ordersQ.error.message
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
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-x-4 gap-y-2 text-xs">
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
          <Button size="sm" variant="secondary" disabled={isRefreshing} onClick={() => refreshCurrent(true, true)}>
            <RefreshCw className={cn('h-3.5 w-3.5', isRefreshing && 'animate-spin')} />
            {isRefreshing ? '刷新中…' : '刷新行情'}
          </Button>
        </div>
      </div>

      {/* Batch Sell / Reprice Live Progress Banner */}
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
                  ? `正在安全串行${batchJob.job_type === 'reprice' ? '一键降价' : '挂卖'}（${batchJob.done}/${batchJob.total}）：${batchJob.current}`
                  : batchJob.state === 'stopped'
                    ? `已手动停止${batchJob.job_type === 'reprice' ? '一键降价' : '批量挂卖'}（已完成 ${batchJob.done}/${batchJob.total}）`
                    : batchJob.state === 'error'
                      ? batchJob.error || '批量任务已熔断停止'
                      : `${batchJob.job_type === 'reprice' ? '一键降价' : '批量挂卖'}完成：成功 ${batchJob.ok_count} 笔，失败 ${batchJob.fail_count} 笔`}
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
          <div className="flex max-w-full overflow-x-auto no-scrollbar rounded-xl border border-white/[0.08] bg-[#0B0E16] p-1 text-xs">
            {(
              [
                { id: 'inventory', label: '我的背包 · 一键卖卡', icon: Layers },
                { id: 'market', label: '市场行情 · 查价', icon: BarChart3 },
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
                    'inline-flex shrink-0 whitespace-nowrap items-center gap-1.5 rounded-lg px-3 py-2 sm:py-1.5 font-semibold transition-colors cursor-pointer',
                    view === t.id ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-slate-200',
                  )}
                >
                  <Icon className="h-3.5 w-3.5 shrink-0" />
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

        {/* One-Click Sell Floor Price Bar & Batch Actions (Inventory View) */}
        {view === 'inventory' && (
          <div className="rounded-xl border border-emerald-500/20 bg-emerald-500/[0.04] p-3.5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-200">
                <Tag className="h-3.5 w-3.5 text-emerald-400" />
                一键卖卡 · 同类别当前最低价（地板价）
              </span>
              <span className="text-[11px] text-slate-400">行内手填净价优先用手动价，留空默认按下方同类别地板价挂卖</span>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2 text-[11px] tnum">
                {rarityFloorQ.isLoading ? (
                  <span className="text-slate-500">正在读取各稀有度地板价…</span>
                ) : (
                  (['N', 'R', 'SR', 'SSR', 'UR'] as const).map((r) => {
                    const info = rarityMap[r]
                    const target = info?.floorAsk ? Math.max(1, info.floorAsk - sellUndercutNum) : 0
                    return (
                      <span
                        key={r}
                        className="rounded-lg border border-white/[0.08] bg-[#0B0E16]/80 px-2.5 py-1 text-slate-300"
                      >
                        {r} 卡最低：
                        <strong className="text-emerald-300">
                          {info?.floorAsk ? info.floorAsk.toLocaleString() : '无挂单'}
                        </strong>
                        {info?.floorAsk && sellUndercutNum > 0 ? (
                          <span className="ml-1 text-amber-300">→ {target.toLocaleString()}</span>
                        ) : null}
                      </span>
                    )
                  })
                )}
              </div>

              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="text-slate-400">比最低价少</span>
                <Input
                  type="number"
                  min={0}
                  step={10}
                  value={sellUndercut}
                  onChange={(e) => setSellUndercut(e.target.value)}
                  className="h-7 w-20 text-xs tnum"
                  title="所有按最低价挂卖的卡自动减少该魔力值（默认 0）"
                />
                <span className="text-slate-400">魔力</span>
                {[0, 10, 50, 100].map((v) => (
                  <button
                    key={v}
                    type="button"
                    onClick={() => setSellUndercut(String(v))}
                    className={cn(
                      'rounded-md border px-1.5 py-0.5 text-[10px] tnum transition-colors cursor-pointer',
                      sellUndercutNum === v
                        ? 'border-emerald-400/45 bg-emerald-500/20 text-emerald-200'
                        : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                    )}
                  >
                    {v === 0 ? '原价' : `-${v}`}
                  </button>
                ))}
              </div>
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
                      : sellUndercutNum > 0
                        ? `按最低价 -${sellUndercutNum} 批量卖 (${selectedList.length})`
                        : `按类别最低价批量卖 (${selectedList.length})`}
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
                  const rFloor = rarityMap[row.rarity]?.floorAsk ?? null
                  const manualVal = Math.round(Number(sellPrices[row.cardId] || 0))

                  const btnLabel =
                    manualVal >= 1
                      ? `按 ${manualVal} 卖`
                      : rFloor
                        ? `按 ${rFloor} 一键卖`
                        : '无在售挂单'

                  return (
                    <div
                      key={row.cardId}
                      className={cn(
                        'flex flex-col gap-2.5 rounded-xl border px-3 py-2.5 text-xs sm:flex-row sm:items-center sm:justify-between sm:gap-3',
                        checked
                          ? 'border-blue-500/40 bg-blue-500/[0.08]'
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
                          </div>
                          <div className="text-[10px] text-slate-500 tnum break-all">
                            编号 {row.serial || `#${row.cardId}`} · ID {row.cardId} · 获得于 {row.createdDate}
                          </div>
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
                          placeholder={rFloor ? `默认 ${rFloor}` : '手动净价'}
                          className="h-7 w-24 text-xs tnum"
                        />
                        <Button
                          size="xs"
                          disabled={row.locked || sellMut.isPending}
                          onClick={() => handleSmartSingleSell(row)}
                        >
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
          <div className="space-y-3">
            {/* One-Click Reprice Bar for Open Sell Orders */}
            {openSellOrders.length > 0 && (
              <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.05] p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-amber-200">
                    <Tag className="h-3.5 w-3.5 text-amber-400" />
                    挂单中一键降价 · 同类别当前最低价
                  </span>
                  <span className="text-[11px] text-slate-400">
                    仅对高于目标价的在售挂单执行「撤单 → 降价重挂」，已是最优价的自动跳过
                  </span>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] tnum">
                    {rarityFloorQ.isLoading ? (
                      <span className="text-slate-500">正在读取各稀有度地板价…</span>
                    ) : (
                      (['N', 'R', 'SR', 'SSR', 'UR'] as const).map((r) => {
                        const info = rarityMap[r]
                        const target = info?.floorAsk ? Math.max(1, info.floorAsk - repriceUndercutNum) : 0
                        return (
                          <span
                            key={r}
                            className="rounded-lg border border-white/[0.08] bg-[#0B0E16]/80 px-2 py-0.5 text-slate-300"
                          >
                            {r}：
                            <strong className="text-emerald-300">
                              {info?.floorAsk ? info.floorAsk.toLocaleString() : '-'}
                            </strong>
                            {info?.floorAsk && repriceUndercutNum > 0 ? (
                              <span className="ml-1 text-amber-300">→ {target.toLocaleString()}</span>
                            ) : null}
                          </span>
                        )
                      })
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="text-slate-400">比最低价少</span>
                    <Input
                      type="number"
                      min={0}
                      step={10}
                      value={repriceUndercut}
                      onChange={(e) => setRepriceUndercut(e.target.value)}
                      className="h-7 w-20 text-xs tnum"
                      title="降价目标为：同类别当前最低价 - 该魔力值（默认 0）"
                    />
                    <span className="text-slate-400">魔力</span>
                    {[0, 10, 50, 100].map((v) => (
                      <button
                        key={v}
                        type="button"
                        onClick={() => setRepriceUndercut(String(v))}
                        className={cn(
                          'rounded-md border px-1.5 py-0.5 text-[10px] tnum transition-colors cursor-pointer',
                          repriceUndercutNum === v
                            ? 'border-amber-400/45 bg-amber-500/20 text-amber-200'
                            : 'border-white/[0.08] bg-white/[0.03] text-slate-400 hover:text-slate-200',
                        )}
                      >
                        {v === 0 ? '原价' : `-${v}`}
                      </button>
                    ))}
                    <Button
                      size="xs"
                      disabled={
                        needRepriceOrders.length === 0 ||
                        repriceBatchMut.isPending ||
                        batchJob?.state === 'running'
                      }
                      onClick={() =>
                        setConfirmAct({
                          kind: 'batch_reprice',
                          orders: needRepriceOrders,
                          undercut: repriceUndercutNum,
                          modeDesc:
                            repriceUndercutNum > 0
                              ? `同类别当前最低价减 ${repriceUndercutNum.toLocaleString()} 魔力`
                              : '同类别当前最低价（地板价）',
                        })
                      }
                    >
                      <Tag className="h-3 w-3" />
                      {needRepriceOrders.length > 0
                        ? `一键降价 (${needRepriceOrders.length} 笔)`
                        : '全部已是最优价'}
                    </Button>
                  </div>
                </div>
              </div>
            )}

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
                  const floorAsk = rarityMap[o.rarity]?.floorAsk || 0
                  const targetP = floorAsk > 0 ? Math.max(1, floorAsk - repriceUndercutNum) : 0
                  const canReprice = isOpen && o.side === 'sell' && targetP > 0 && o.price > targetP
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
                          {isOpen && o.side === 'sell' && targetP > 0 && (
                            o.price > targetP ? (
                              <Badge variant="warn" className="tnum">
                                高于目标价 +{(o.price - targetP).toLocaleString()}
                              </Badge>
                            ) : (
                              <Badge variant="ok">已是最优价</Badge>
                            )
                          )}
                        </div>
                        <div className="text-[11px] text-slate-400 tnum">
                          单价 <strong className="text-amber-300">{o.price}</strong> × {o.qty} · 创建 {o.createdDate}
                          {o.filledAt ? ` · 成交 ${o.filledAt}` : ''}
                        </div>
                      </div>
                      {isOpen && (
                        <div className="flex justify-end gap-1.5 border-t border-white/[0.05] pt-2 sm:border-t-0 sm:pt-0 sm:shrink-0">
                          {canReprice && (
                            <Button
                              size="xs"
                              variant="secondary"
                              disabled={repriceBatchMut.isPending || batchJob?.state === 'running'}
                              onClick={() =>
                                setConfirmAct({
                                  kind: 'batch_reprice',
                                  orders: [
                                    {
                                      orderId: o.orderId,
                                      cardId: o.cardId,
                                      filmId: o.filmId,
                                      rarity: o.rarity,
                                      price: o.price,
                                      targetPrice: targetP,
                                      name: `${o.rarity} · ${o.filmName}`,
                                    },
                                  ],
                                  undercut: repriceUndercutNum,
                                  modeDesc:
                                    repriceUndercutNum > 0
                                      ? `${o.rarity} 卡最低价 ${floorAsk.toLocaleString()} - ${repriceUndercutNum} = ${targetP.toLocaleString()}`
                                      : `${o.rarity} 卡当前最低价 ${targetP.toLocaleString()}`,
                                })
                              }
                            >
                              降价 → {targetP.toLocaleString()}
                            </Button>
                          )}
                          <Button
                            size="xs"
                            variant="danger"
                            disabled={cancelMut.isPending}
                            onClick={() =>
                              setConfirmAct({
                                kind: 'cancel',
                                orderId: o.orderId,
                                filmName: o.filmName,
                                price: o.price,
                              })
                            }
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

      {/* Single-Card Live Orderbook Modal (unified ModalShell) */}
      <ModalShell
        open={Boolean(obTarget)}
        onOpenChange={(v) => {
          if (!v) setObTarget(null)
        }}
        maxWidthClass="md:max-w-lg"
      >
        {obTarget && (
          <>
            <DialogPrimitive.Title className="sr-only">
              {obTarget.rarity} · {obTarget.filmName} 实时盘口
            </DialogPrimitive.Title>
            <DialogPrimitive.Description className="sr-only">
              实时盘口深度（卖单 / 买单 / 快捷交易）
            </DialogPrimitive.Description>

            <div className="h-1 w-full bg-gradient-to-r from-blue-500/70 via-blue-400/30 to-transparent" />

            <div className="flex items-start justify-between gap-3 px-5 pt-5 pb-3">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <Badge variant={rarityBadgeVariant(obTarget.rarity)}>{obTarget.rarity}</Badge>
                  <h3 className="truncate text-base font-semibold text-white">{obTarget.filmName}</h3>
                </div>
                <p className="mt-0.5 text-xs text-slate-400">
                  实时盘口深度（卖单 / 买单 / 快捷下单）
                </p>
              </div>
              <button
                type="button"
                onClick={() => setObTarget(null)}
                aria-label="关闭"
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white/[0.06] text-slate-300 hover:bg-white/[0.12] hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto px-5 pb-4">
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
                  <div className="rounded-2xl border border-white/[0.06] bg-[#0B0E16] p-3.5 space-y-1.5">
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

                  <div className="rounded-2xl border border-white/[0.06] bg-[#0B0E16] p-3.5 space-y-1.5">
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
            </div>

            {/* Quick Trade Footer inside Orderbook */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] bg-black/20 px-5 py-3.5">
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
                      setConfirmAct({
                        kind: 'sell',
                        cardId: obTarget.cardId!,
                        rarity: obTarget.rarity,
                        filmName: obTarget.filmName,
                        netPrice: p,
                        pricingLabel: '盘口自定义净价',
                      })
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
                      setConfirmAct({
                        kind: 'buy',
                        filmId: obTarget.filmId,
                        rarity: obTarget.rarity,
                        provenance: obTarget.provenance,
                        filmName: obTarget.filmName,
                        price: p,
                      })
                    }}
                  >
                    确认买入
                  </Button>
                )}
              </div>
            </div>
          </>
        )}
      </ModalShell>

      {/* Unified Dark Cinema ConfirmDialog (replaces all native browser confirm dialogs) */}
      <ConfirmDialog
        open={Boolean(confirmAct)}
        onOpenChange={(v) => {
          if (!v) setConfirmAct(null)
        }}
        tone={
          confirmAct?.kind === 'cancel'
            ? 'danger'
            : confirmAct?.kind === 'batch_sell' && confirmAct.highRareCount > 0
              ? 'warn'
              : 'default'
        }
        icon={
          confirmAct?.kind === 'cancel' ? (
            <AlertTriangle className="h-5 w-5 text-red-400" />
          ) : confirmAct?.kind === 'batch_sell' && confirmAct.highRareCount > 0 ? (
            <AlertTriangle className="h-5 w-5 text-amber-400" />
          ) : confirmAct?.kind === 'buy' ? (
            <ShoppingBag className="h-5 w-5 text-blue-400" />
          ) : (
            <Tag className="h-5 w-5 text-blue-400" />
          )
        }
        title={
          confirmAct?.kind === 'sell'
            ? '确认挂卖卡片'
            : confirmAct?.kind === 'batch_sell'
              ? '确认启动批量挂卖'
              : confirmAct?.kind === 'batch_reprice'
                ? '确认一键降价重挂'
                : confirmAct?.kind === 'buy'
                  ? '确认买入卡片'
                  : '确认撤销挂单'
        }
        description={
          confirmAct?.kind === 'sell'
            ? `将按「${confirmAct.pricingLabel}」提交挂单`
            : confirmAct?.kind === 'batch_sell'
              ? '后端将以每笔 3.5 秒安全串行节流执行，遇限流自动熔断'
              : confirmAct?.kind === 'batch_reprice'
                ? '将先撤单再按目标价安全串行重挂，遇限流自动退避重试'
                : confirmAct?.kind === 'buy'
                  ? '提交后将按指定价格向市场发起买入'
                  : '撤单后该挂单将立即从市场下架'
        }
        confirmLabel={
          confirmAct?.kind === 'sell'
            ? '确认挂卖'
            : confirmAct?.kind === 'batch_sell'
              ? `开始挂卖 (${confirmAct.items.length} 张)`
              : confirmAct?.kind === 'batch_reprice'
                ? `开始降价 (${confirmAct.orders.length} 笔)`
                : confirmAct?.kind === 'buy'
                  ? '确认买入'
                  : '确认撤单'
        }
        pending={
          sellMut.isPending ||
          batchSellMut.isPending ||
          repriceBatchMut.isPending ||
          buyMut.isPending ||
          cancelMut.isPending
        }
        onConfirm={() => {
          if (!confirmAct) return
          if (confirmAct.kind === 'sell') {
            sellMut.mutate(
              { cardId: confirmAct.cardId, netPrice: confirmAct.netPrice },
              { onSettled: () => setConfirmAct(null) },
            )
          } else if (confirmAct.kind === 'batch_sell') {
            batchSellMut.mutate(
              { items: confirmAct.items, undercut: sellUndercutNum },
              { onSettled: () => setConfirmAct(null) },
            )
          } else if (confirmAct.kind === 'batch_reprice') {
            repriceBatchMut.mutate(
              { orders: confirmAct.orders, undercut: confirmAct.undercut },
              { onSettled: () => setConfirmAct(null) },
            )
          } else if (confirmAct.kind === 'buy') {
            buyMut.mutate(
              {
                filmId: confirmAct.filmId,
                rarity: confirmAct.rarity,
                provenance: confirmAct.provenance,
                price: confirmAct.price,
              },
              { onSettled: () => setConfirmAct(null) },
            )
          } else if (confirmAct.kind === 'cancel') {
            cancelMut.mutate(confirmAct.orderId, { onSettled: () => setConfirmAct(null) })
          }
        }}
      >
        {confirmAct?.kind === 'sell' && (
          <div className="rounded-2xl border border-white/[0.08] bg-[#0B0E16] p-3.5 space-y-2 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">卡片</span>
              <span className="flex items-center gap-1.5 font-medium text-slate-100">
                <Badge variant={rarityBadgeVariant(confirmAct.rarity)}>{confirmAct.rarity}</Badge>
                {confirmAct.filmName}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">挂卖净价</span>
              <span className="tnum text-sm font-semibold text-amber-300">
                {confirmAct.netPrice.toLocaleString()}
              </span>
            </div>
          </div>
        )}

        {confirmAct?.kind === 'batch_sell' && (
          <div className="space-y-2.5 text-xs">
            <div className="rounded-2xl border border-white/[0.08] bg-[#0B0E16] p-3.5 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">挂卖数量</span>
                <span className="tnum font-semibold text-white">{confirmAct.items.length} 张</span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">定价方式</span>
                <span className="text-right font-medium text-amber-300">{confirmAct.modeDesc}</span>
              </div>
            </div>
            {confirmAct.highRareCount > 0 && (
              <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 text-[11px] leading-relaxed text-amber-200">
                注意：本批次包含 <strong>{confirmAct.highRareCount}</strong> 张高稀有度卡（
                {confirmAct.highRareList.join(' / ')}），将按该稀有度全市场最低地板价挂卖，建议核对无误后再继续。
              </div>
            )}
          </div>
        )}

        {confirmAct?.kind === 'batch_reprice' && (
          <div className="rounded-2xl border border-white/[0.08] bg-[#0B0E16] p-3.5 space-y-2 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">待降价挂单</span>
              <span className="tnum font-semibold text-white">{confirmAct.orders.length} 笔</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">目标定价</span>
              <span className="text-right font-medium text-amber-300">{confirmAct.modeDesc}</span>
            </div>
          </div>
        )}

        {confirmAct?.kind === 'buy' && (
          <div className="rounded-2xl border border-white/[0.08] bg-[#0B0E16] p-3.5 space-y-2 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">卡片</span>
              <span className="flex items-center gap-1.5 font-medium text-slate-100">
                <Badge variant={rarityBadgeVariant(confirmAct.rarity)}>{confirmAct.rarity}</Badge>
                {confirmAct.filmName}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">买入单价</span>
              <span className="tnum text-sm font-semibold text-emerald-300">
                {confirmAct.price.toLocaleString()}
              </span>
            </div>
          </div>
        )}

        {confirmAct?.kind === 'cancel' && (
          <div className="rounded-2xl border border-white/[0.08] bg-[#0B0E16] p-3.5 space-y-2 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">挂单编号</span>
              <span className="tnum font-medium text-slate-200">#{confirmAct.orderId}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">卡片</span>
              <span className="font-medium text-slate-100">{confirmAct.filmName}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-400">挂单价</span>
              <span className="tnum font-semibold text-amber-300">{confirmAct.price.toLocaleString()}</span>
            </div>
          </div>
        )}
      </ConfirmDialog>
    </div>
  )
}
