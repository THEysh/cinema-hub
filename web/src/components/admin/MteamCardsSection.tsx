import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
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

const RARITIES = [
  { id: '', label: '全部' },
  { id: 'N', label: 'N 卡' },
  { id: 'R', label: 'R 卡' },
  { id: 'SR', label: 'SR 卡' },
  { id: 'SSR', label: 'SSR 卡' },
] as const

function rarityBadgeVariant(r: string): 'muted' | 'primary' | 'ok' | 'warn' {
  const u = (r || '').toUpperCase()
  if (u === 'SSR') return 'warn'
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

  // Per-card custom sell price inputs (cardId -> price string)
  const [sellPrices, setSellPrices] = useState<Record<number, string>>({})
  // Selected cardIds for batch sell
  const [selectedIds, setSelectedIds] = useState<Record<number, true>>({})
  // Unified fixed price for batch sell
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

  const refreshCurrent = () => {
    void qc.invalidateQueries({ queryKey: ['mteam-cards-overview'] })
    void qc.invalidateQueries({ queryKey: ['mteam-cards-batch'] })
    if (view === 'inventory') void qc.invalidateQueries({ queryKey: ['mteam-cards-inventory'] })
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
      refreshCurrent()
      if (obTarget?.cardId === vars.cardId) setObTarget(null)
    },
    onError: (e: Error) => toast.error(e.message || '挂卖失败'),
  })

  const batchSellMut = useMutation({
    mutationFn: (items: Array<{ cardId: number; netPrice: number; name?: string }>) =>
      api.mteamCardsSellBatch(items),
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
    if (cnt === 0) toast.info(keepOnePerFilm ? '本页没有可多出的重复卡（每种已保留 1 张）' : '本页没有可交易卡片')
    else toast.success(`已勾选 ${cnt} 张可交易卡片`)
  }

  const openOrderbook = (t: OrderbookTarget) => {
    setObTarget(t)
    setObTradePrice(t.cardId ? sellPrices[t.cardId] || '' : '')
  }

  const handleSingleSell = (row: MteamCardInventoryRow) => {
    const p = Math.round(Number(sellPrices[row.cardId] || 0))
    if (!Number.isFinite(p) || p < 1) {
      toast.error('请先在右侧输入框填写正整数售价（或点「查盘口」参考市价）')
      return
    }
    if (!window.confirm(`确认挂卖【${row.rarity} · ${row.filmName}】？\n净价：${p} 宝石/魔力`)) return
    sellMut.mutate({ cardId: row.cardId, netPrice: p })
  }

  const handleBatchSell = () => {
    if (selectedList.length === 0) return
    const fixed = Math.round(Number(batchFixedPrice || 0))
    const items: Array<{ cardId: number; netPrice: number; name: string }> = []
    for (const r of selectedList) {
      const rowPrice = Math.round(Number(sellPrices[r.cardId] || 0))
      const price = rowPrice >= 1 ? rowPrice : fixed
      if (price < 1) {
        toast.error(`「${r.filmName}」未填售价，请填写「统一售价」或逐行填价`)
        return
      }
      items.push({ cardId: r.cardId, netPrice: price, name: `${r.rarity} · ${r.filmName}` })
    }
    const totalAmt = items.reduce((acc, x) => acc + x.netPrice, 0)
    if (
      !window.confirm(
        `确认启动安全串行批量挂卖？\n共 ${items.length} 张卡片 · 预计总净价 ${totalAmt.toLocaleString()}\n（后端以每笔 2 秒节流执行，遇限流自动熔断）`,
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
          <Button size="sm" variant="secondary" onClick={refreshCurrent}>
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
                      : `批量挂卖完成：成功 ${batchJob.ok_count} 张，失败 ${batchJob.fail_count} 张`}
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
        </div>
      )}

      {errMsg && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-200">
          {errMsg}
        </div>
      )}

      {/* Sub-view Tabs + Filters */}
      <div className="rounded-2xl border border-white/[0.08] bg-[#111520] p-4 space-y-3">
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

        {/* Inventory Batch Sell Action Bar */}
        {view === 'inventory' && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.06] bg-[#0B0E16]/80 px-3 py-2 text-xs">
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
                <span className="text-slate-400">统一售价（行内未填时生效）：</span>
                <Input
                  type="number"
                  min={1}
                  value={batchFixedPrice}
                  onChange={(e) => setBatchFixedPrice(e.target.value)}
                  placeholder="如 3989"
                  className="h-7 w-24 text-xs tnum"
                />
                <Button
                  size="xs"
                  disabled={batchSellMut.isPending || batchJob?.state === 'running'}
                  onClick={handleBatchSell}
                >
                  <Tag className="h-3 w-3" />
                  批量一键挂卖 ({selectedList.length} 张)
                </Button>
              </div>
            )}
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
          <div className="overflow-x-auto">
            {invQ.isLoading ? (
              <div className="flex items-center gap-2 py-8 justify-center text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在加载背包卡片…
              </div>
            ) : invRows.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-500">当前筛选条件下背包暂无卡片</div>
            ) : (
              <div className="space-y-2">
                {invRows.map((row) => {
                  const checked = Boolean(selectedIds[row.cardId])
                  return (
                    <div
                      key={row.cardId}
                      className={cn(
                        'flex flex-wrap items-center justify-between gap-3 rounded-xl border px-3 py-2.5 text-xs',
                        checked
                          ? 'border-blue-500/40 bg-blue-500/[0.08]'
                          : 'border-white/[0.06] bg-[#0B0E16]/70',
                      )}
                    >
                      <div className="flex items-center gap-3 min-w-0 flex-1">
                        <button
                          type="button"
                          disabled={row.locked}
                          onClick={() => toggleSelect(row.cardId)}
                          className="text-slate-400 hover:text-white disabled:opacity-30 cursor-pointer"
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
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant={rarityBadgeVariant(row.rarity)}>{row.rarity}</Badge>
                            <span className="font-semibold text-slate-100 truncate">{row.filmName}</span>
                            {row.title && <span className="text-[11px] text-slate-400">· {row.title}</span>}
                            {row.year && <span className="text-[10px] text-slate-500">({row.year})</span>}
                            {row.locked && (
                              <Badge variant="warn">
                                <Lock className="mr-1 h-2.5 w-2.5" />
                                锁至 {row.tradeLockUntil.slice(5, 16)}
                              </Badge>
                            )}
                          </div>
                          <div className="mt-0.5 text-[10px] text-slate-500 tnum">
                            编号 {row.serial || `#${row.cardId}`} · ID {row.cardId} · 获得于 {row.createdDate}
                          </div>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 shrink-0">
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
                          查盘口/市价
                        </Button>
                        <Input
                          type="number"
                          min={1}
                          disabled={row.locked}
                          value={sellPrices[row.cardId] || ''}
                          onChange={(e) => setSellPrices((p) => ({ ...p, [row.cardId]: e.target.value }))}
                          placeholder="输入净价"
                          className="h-7 w-24 text-xs tnum"
                        />
                        <Button
                          size="xs"
                          disabled={row.locked || sellMut.isPending}
                          onClick={() => handleSingleSell(row)}
                        >
                          一键卖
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
          <div className="space-y-2">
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
                  className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-[#0B0E16]/70 px-3 py-2.5 text-xs"
                >
                  <div className="flex items-center gap-3 min-w-0 flex-1">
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
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={rarityBadgeVariant(row.rarity)}>{row.rarity}</Badge>
                        <span className="font-semibold text-slate-100 truncate">{row.filmName}</span>
                        {row.title && <span className="text-[11px] text-slate-400">· {row.title}</span>}
                        {row.year && <span className="text-[10px] text-slate-500">({row.year})</span>}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-3 text-[11px] tnum text-slate-400">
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
              ))
            )}
          </div>
        )}

        {/* View 3: My Orders */}
        {view === 'orders' && (
          <div className="space-y-2">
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
                    className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-[#0B0E16]/70 px-3 py-2.5 text-xs"
                  >
                    <div className="space-y-0.5 min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={o.side === 'sell' ? 'warn' : 'primary'}>
                          {o.side === 'sell' ? '卖出' : '买入'}
                        </Badge>
                        <Badge variant={rarityBadgeVariant(o.rarity)}>{o.rarity}</Badge>
                        <span className="font-semibold text-slate-100">{o.filmName}</span>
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
                  placeholder={
                    obQ.data?.lowestAsk
                      ? `参考卖一 ${obQ.data.lowestAsk}`
                      : '输入价格'
                  }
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
