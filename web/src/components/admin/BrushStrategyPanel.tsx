import { ChevronDown, ChevronUp, Settings2, ShieldCheck, Sparkles, X } from 'lucide-react'
import { type BrushStatusResp } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'

export interface BrushStrategyPanelProps {
  st?: BrushStatusResp
  brushMode: 'recycle' | 'archive'
  recycleGoal: 'upload' | 'bonus'
  modes: string[]
  maxActive: string
  quotaRatio: string
  quotaPreviewGb: number
  sizeMin: string
  sizeMax: string
  keepHours: string
  minShareRatio: string
  defaultDisk: string
  diskList: Array<{ id: string; label?: string; free_gb: number }>
  showAdvCfg: boolean
  bonusMinSeeders: string
  bonusMaxSeeders: string
  bonusMinAgeDays: string
  proxyGuard: boolean
  uploadPrioEnabled: boolean
  autoReannounce: boolean
  upProtectDl: boolean
  fastEvictStale: boolean
  savePending: boolean
  onSelectGoal: (goal: 'upload' | 'bonus') => void
  onToggleMode: (m: 'normal' | 'adult') => void
  onMaxActiveChange: (val: string) => void
  onQuotaRatioChange: (val: string) => void
  onSizeMinChange: (val: string) => void
  onSizeMaxChange: (val: string) => void
  onKeepHoursChange: (val: string) => void
  onMinShareRatioChange: (val: string) => void
  onDefaultDiskChange: (val: string) => void
  onToggleAdvCfg: () => void
  onBonusMinSeedersChange: (val: string) => void
  onBonusMaxSeedersChange: (val: string) => void
  onBonusMinAgeDaysChange: (val: string) => void
  onProxyGuardChange: (val: boolean) => void
  onUploadPrioChange: (val: boolean) => void
  onAutoReannounceChange: (val: boolean) => void
  onUpProtectDlChange: (val: boolean) => void
  onFastEvictStaleChange: (val: boolean) => void
  onCancel: () => void
  onSave: () => void
}

export function BrushStrategyPanel({
  st,
  brushMode,
  recycleGoal,
  modes,
  maxActive,
  quotaRatio,
  quotaPreviewGb,
  sizeMin,
  sizeMax,
  keepHours,
  minShareRatio,
  defaultDisk,
  diskList,
  showAdvCfg,
  bonusMinSeeders,
  bonusMaxSeeders,
  bonusMinAgeDays,
  proxyGuard,
  uploadPrioEnabled,
  autoReannounce,
  upProtectDl,
  fastEvictStale,
  savePending,
  onSelectGoal,
  onToggleMode,
  onMaxActiveChange,
  onQuotaRatioChange,
  onSizeMinChange,
  onSizeMaxChange,
  onKeepHoursChange,
  onMinShareRatioChange,
  onDefaultDiskChange,
  onToggleAdvCfg,
  onBonusMinSeedersChange,
  onBonusMaxSeedersChange,
  onBonusMinAgeDaysChange,
  onProxyGuardChange,
  onUploadPrioChange,
  onAutoReannounceChange,
  onUpProtectDlChange,
  onFastEvictStaleChange,
  onCancel,
  onSave,
}: BrushStrategyPanelProps) {
  const isBonusMode = recycleGoal === 'bonus'
  const smartList = isBonusMode
    ? [proxyGuard, uploadPrioEnabled, autoReannounce, upProtectDl]
    : [proxyGuard, uploadPrioEnabled, autoReannounce, upProtectDl, fastEvictStale]
  const smartOnCount = smartList.filter(Boolean).length
  const smartTotal = smartList.length

  return (
    <div className="rounded-xl border border-blue-500/30 bg-blue-500/[0.04] p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-blue-400" />
          <span className="text-xs font-semibold text-blue-200">刷流策略设置</span>
          <span className="text-[11px] text-slate-400">（仅需调这几项，其余防封/死种/免费止损由引擎自动托管）</span>
        </div>
        <button type="button" onClick={onCancel} className="text-slate-400 hover:text-white cursor-pointer">
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Single-Layer Brush Mode Switcher: Upload vs Bonus */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-xs">
          <span className="font-medium text-slate-200">选择刷流模式</span>
          <span className="text-[11px] text-slate-400">
            全部严格 100% 免费 + 5 分钟免费止损，刷流专区与片库隔离（遇到喜欢的点「保留」即可入库）
          </span>
        </div>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {(
            [
              {
                id: 'upload',
                title: '刷上传（追新热种）',
                badge: '拉分享率',
                desc: '专追刚发布的免费热门新种抢上传流量；满保种时长、低上传或龟速占槽时自动循环换血腾空间',
              },
              {
                id: 'bonus',
                title: '刷时魔（挂魔力养老）',
                badge: '高魔力',
                desc: '专捞免费冷门老种赚每小时魔力；0 上传绝不删，未满磁盘配额持续加种，满盘后按下方策略执行',
              },
            ] as const
          ).map((opt) => {
            const active = recycleGoal === opt.id
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => onSelectGoal(opt.id)}
                className={cn(
                  'rounded-xl border px-3 py-2.5 text-left transition-colors cursor-pointer',
                  active
                    ? opt.id === 'bonus'
                      ? 'border-amber-400/50 bg-amber-500/15 ring-1 ring-amber-400/30'
                      : 'border-blue-400/50 bg-blue-500/15 ring-1 ring-blue-400/30'
                    : 'border-white/[0.08] bg-[#0B0E16]/70 hover:border-white/20',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">{opt.title}</span>
                  <Badge variant={active ? (opt.id === 'bonus' ? 'warn' : 'primary') : 'muted'}>
                    {opt.badge}
                  </Badge>
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-slate-400">{opt.desc}</p>
              </button>
            )
          })}
        </div>
      </div>

      {/* 6 Clean Controls */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 text-xs">
        <div className="space-y-1.5">
          <span className="text-slate-300">刷流分区</span>
          <div className="flex gap-2">
            {(
              [
                { id: 'normal', label: '综合区' },
                { id: 'adult', label: '成人区（大体积）' },
              ] as const
            ).map((m) => {
              const active = modes.includes(m.id)
              return (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => onToggleMode(m.id)}
                  className={cn(
                    'flex-1 whitespace-nowrap rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                    active
                      ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                      : 'border-white/[0.08] bg-[#0B0E16]/70 text-slate-400 hover:text-slate-200',
                  )}
                >
                  {m.label}
                </button>
              )
            })}
          </div>
        </div>

        <label className="space-y-1">
          <span className="flex items-center justify-between text-slate-300">
            <span>同时下载并发 (1~10)</span>
            <span className="text-[10px] text-slate-500">
              {brushMode === 'archive' ? '下完自动入库不占名额' : '下完转做种不占名额'}
            </span>
          </span>
          <Input
            type="number"
            min={1}
            max={10}
            value={maxActive}
            onChange={(e) => onMaxActiveChange(e.target.value)}
            className="tnum h-8 text-xs"
          />
        </label>

        <label className="space-y-1">
          <span className="flex items-center justify-between text-slate-300">
            <span>{brushMode === 'archive' ? '在途刷流配额占比 (5%~80%)' : '磁盘配额占比 (5%~80%)'}</span>
            {quotaPreviewGb > 0 && (
              <span className="tnum text-[10px] text-amber-300">≈ {quotaPreviewGb.toFixed(0)} GB</span>
            )}
          </span>
          <Input
            type="number"
            min={5}
            max={80}
            value={quotaRatio}
            onChange={(e) => onQuotaRatioChange(e.target.value)}
            className="tnum h-8 text-xs"
          />
        </label>

        <div className="space-y-1">
          <span className="text-slate-300">单种体积范围 (GB)</span>
          <div className="flex items-center gap-1.5">
            <Input
              type="number"
              min={1}
              value={sizeMin}
              onChange={(e) => onSizeMinChange(e.target.value)}
              className="tnum h-8 text-xs"
            />
            <span className="text-slate-500">~</span>
            <Input
              type="number"
              min={5}
              value={sizeMax}
              onChange={(e) => onSizeMaxChange(e.target.value)}
              className="tnum h-8 text-xs"
            />
          </div>
        </div>

        <div className="space-y-1">
          <span className="flex items-center justify-between text-slate-300">
            <span>{recycleGoal === 'bonus' ? '满盘后行为' : '保种满多久自动删 (小时)'}</span>
            <span
              className="text-[11px] text-slate-400"
              title="站内分享率低于此值时拦截 M-Team 收费种下载防封号（默认 0.30，0 = 关闭）"
            >
              低分享率保号
            </span>
          </span>
          <div className="flex items-center gap-1.5">
            {recycleGoal === 'bonus' ? (
              <div className="flex h-8 flex-1 items-center rounded-lg border border-amber-400/30 bg-amber-500/10 px-2.5 text-[11px] font-medium text-amber-200 truncate">
                满配额自动停手养老
              </div>
            ) : (
              <>
                <Input
                  type="number"
                  min={1}
                  max={720}
                  value={keepHours}
                  onChange={(e) => onKeepHoursChange(e.target.value)}
                  className="tnum h-8 w-16 text-xs"
                />
                {[12, 24].map((h) => (
                  <button
                    key={h}
                    type="button"
                    onClick={() => onKeepHoursChange(String(h))}
                    className={cn(
                      'rounded-md border px-2 py-1 text-[11px] tnum cursor-pointer',
                      Number(keepHours) === h
                        ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                        : 'border-white/[0.07] bg-white/[0.03] text-slate-400 hover:text-white',
                    )}
                  >
                    {h}h
                  </button>
                ))}
              </>
            )}
            <Input
              type="number"
              step="0.05"
              min={0}
              max={5}
              value={minShareRatio}
              onChange={(e) => onMinShareRatioChange(e.target.value)}
              className="tnum ml-auto h-8 w-20 text-xs"
              title="站内分享率低于该值时禁止下载 M-Team 收费资源（默认 0.30，0 = 关闭；免费种与刷流永远放行）"
            />
          </div>
        </div>

        <label className="space-y-1">
          <span className="text-slate-300">刷流存盘</span>
          <select
            value={defaultDisk}
            onChange={(e) => onDefaultDiskChange(e.target.value)}
            className="h-8 w-full rounded-lg border border-white/[0.1] bg-[#0B0E16] px-2 text-xs text-slate-100 outline-none focus:border-blue-500/60"
          >
            <option value="auto">自动挑盘</option>
            {diskList.map((d) => (
              <option key={d.id} value={d.id}>
                {d.label || d.id.toUpperCase()} ({d.free_gb.toFixed(0)}G)
              </option>
            ))}
          </select>
        </label>
      </div>

      {/* Collapsible Advanced Engine Guardrails (mode-aware so upload & bonus never conflict) */}
      <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/70 overflow-hidden text-xs">
        <button
          type="button"
          onClick={onToggleAdvCfg}
          className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left hover:bg-white/[0.03] transition-colors cursor-pointer"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Settings2 className="h-3.5 w-3.5 text-slate-400" />
            <span className="font-medium text-slate-200">高级参数与智能护栏</span>
            <Badge variant={smartOnCount >= smartTotal - 1 ? 'ok' : 'muted'}>
              已启用 {smartOnCount}/{smartTotal} 项智能优化
            </Badge>
            {st?.up_protect_dl?.mode === 'protecting' && (
              <Badge variant="primary">{st.up_protect_dl.summary}</Badge>
            )}
          </div>
          <span className="inline-flex items-center gap-1 text-[11px] text-slate-400 shrink-0">
            {showAdvCfg ? '收起' : '展开微调'}
            {showAdvCfg ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </span>
        </button>

        {showAdvCfg && (
          <div className="border-t border-white/[0.06] px-3.5 py-3 space-y-3">
            {isBonusMode && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <span className="text-slate-300">时魔做种人数范围 (默认 50~500 人)</span>
                  <div className="flex items-center gap-1.5">
                    <Input
                      type="number"
                      min={1}
                      max={1000}
                      value={bonusMinSeeders}
                      onChange={(e) => onBonusMinSeedersChange(e.target.value)}
                      className="tnum h-8 text-xs"
                      title="最小做种人数（避开孤种/慢速陷阱）"
                    />
                    <span className="text-slate-500">~</span>
                    <Input
                      type="number"
                      min={1}
                      max={2000}
                      value={bonusMaxSeeders}
                      onChange={(e) => onBonusMaxSeedersChange(e.target.value)}
                      className="tnum h-8 text-xs"
                      title="最大做种人数上限"
                    />
                  </div>
                </div>
                <label className="space-y-1">
                  <span className="text-slate-300">时魔老种门槛 (最小发布天数)</span>
                  <Input
                    type="number"
                    min={0}
                    max={365}
                    value={bonusMinAgeDays}
                    onChange={(e) => onBonusMinAgeDaysChange(e.target.value)}
                    className="tnum h-8 text-xs"
                  />
                </label>
              </div>
            )}

            <div className="space-y-2 border-t border-white/[0.06] pt-2.5">
              <label className="flex items-center justify-between gap-3 cursor-pointer">
                <div>
                  <div className="text-slate-200">代理出口自动保护（推荐国内家宽开启）</div>
                  <div className="text-[11px] text-slate-400">
                    检测到馒头 Tracker 走了非国内代理 IP 时自动暂停防风控，恢复直连后自动继续
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={proxyGuard}
                  onChange={(e) => onProxyGuardChange(e.target.checked)}
                  className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                />
              </label>

              <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                <div>
                  <div className="text-slate-200">刷流上传优先调度</div>
                  <div className="text-[11px] text-slate-400">
                    上行带宽紧张（≥75%）时优先保障刷流与高需求种，空闲时自动恢复全员不限速
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={uploadPrioEnabled}
                  onChange={(e) => onUploadPrioChange(e.target.checked)}
                  className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                />
              </label>

              <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                <div>
                  <div className="text-slate-200">首发 90s 与低速下载安全补汇报（Reannounce）</div>
                  <div className="text-[11px] text-slate-400">
                    新种首发连入 Peer 偏少或下载持续低速（每 20 分钟最多 1 次）时自动刷新 Peer 列表
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={autoReannounce}
                  onChange={(e) => onAutoReannounceChange(e.target.checked)}
                  className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                />
              </label>

              <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                <div>
                  <div className="text-slate-200">保上传下行自适应让路</div>
                  <div className="text-[11px] text-slate-400">
                    总上传高负载（≥65%）时给在途新种温和软限速，防机械盘卡顿与上行 ACK 拥塞
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={upProtectDl}
                  onChange={(e) => onUpProtectDlChange(e.target.checked)}
                  className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                />
              </label>

              {isBonusMode ? (
                <div className="flex items-start gap-2 border-t border-white/[0.05] pt-2.5 text-[11px] text-emerald-300/90">
                  <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  <span>
                    刷时魔专属护栏已自动托管：下载期 15 分钟无源 / 30 分钟断源自动放弃并拉黑 7 天防复抓，下完转做种后 0 上传永久保种。
                  </span>
                </div>
              ) : (
                <label className="flex items-center justify-between gap-3 border-t border-white/[0.05] pt-2 cursor-pointer">
                  <div>
                    <div className="text-slate-200">无 Peer 提前换血与下载期红海/龟速止损</div>
                    <div className="text-[11px] text-slate-400">
                      做种无下载者持续 10 分钟，或下载中沦为红海 / 长期龟速（&lt;500 KB/s）持续 15 分钟自动腾槽拉新
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    checked={fastEvictStale}
                    onChange={(e) => onFastEvictStaleChange(e.target.checked)}
                    className="h-4 w-4 accent-blue-500 cursor-pointer shrink-0"
                  />
                </label>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-1">
        <Button size="xs" variant="ghost" onClick={onCancel}>
          取消
        </Button>
        <Button size="xs" disabled={savePending} onClick={onSave}>
          {savePending ? '保存中…' : '保存策略'}
        </Button>
      </div>
    </div>
  )
}
