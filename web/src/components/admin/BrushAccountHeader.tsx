import { Flame, Gauge, KeyRound, Pause, Play, Settings2 } from 'lucide-react'
import { type BrushStatusResp, type MteamAccountResp } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { TRAFFIC_UNITS, type TrafficUnit, fmtTrafficUnit } from './BrushSpeedChart'

export interface BrushAccountHeaderProps {
  st?: BrushStatusResp
  enabled: boolean
  acc: MteamAccountResp | null
  trafficUnit: TrafficUnit
  onSelectUnit: (u: TrafficUnit) => void
  onCycleUnit: () => void
  showCfg: boolean
  showQbTune: boolean
  onToggleEnabled: () => void
  togglePending: boolean
  onToggleCfg: () => void
  onToggleQbTune: () => void
  dailyUploadLimitGb: string
  onDailyUploadLimitChange: (val: string) => void
  cfgDirty: boolean
  saveCfgPending: boolean
  onSaveCfg: () => void
  loginCode: string
  onLoginCodeChange: (val: string) => void
  loginPending: boolean
  codePending: boolean
  onLoginNow: () => void
  onSubmitCode: (code: string) => void
}

export function BrushAccountHeader({
  st,
  enabled,
  acc,
  trafficUnit,
  onSelectUnit,
  onCycleUnit,
  showCfg,
  showQbTune,
  onToggleEnabled,
  togglePending,
  onToggleCfg,
  onToggleQbTune,
  dailyUploadLimitGb,
  onDailyUploadLimitChange,
  cfgDirty,
  saveCfgPending,
  onSaveCfg,
  loginCode,
  onLoginCodeChange,
  loginPending,
  codePending,
  onLoginNow,
  onSubmitCode,
}: BrushAccountHeaderProps) {
  const qb = st?.qb

  return (
    <div className="grid grid-cols-1 gap-3.5 xl:grid-cols-[minmax(0,3.6fr)_minmax(0,6.4fr)_minmax(0,2fr)]">
      {/* 1. Engine Control Card */}
      <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/80 p-4 flex flex-col justify-between gap-3">
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
              <Flame className={cn('h-4 w-4', enabled ? 'text-amber-400' : 'text-slate-500')} />
              自动刷流引擎
            </span>
            <div className="flex items-center gap-1.5">
              {st?.config?.brush_mode === 'archive' && <Badge variant="primary">刷流并入库</Badge>}
              <Badge variant={enabled ? 'ok' : 'muted'}>{enabled ? '自动运行中' : '已暂停'}</Badge>
            </div>
          </div>
          <p className="text-[11px] leading-relaxed text-slate-400">
            {enabled
              ? st?.config?.brush_mode === 'archive'
                ? `刷流并入库模式：自动抢首发免费种（并发 ${st?.config?.max_active ?? 2} 个），下完后立即按分区默认位置同盘零拷贝入库，qB 继续做种，盘满前自动暂停拉新。`
                : st?.config?.recycle_goal === 'bonus'
                  ? `刷时魔模式：专捞 ${st?.config?.bonus_min_seeders ?? 50}~${st?.config?.bonus_max_seeders ?? 500} 人免费老种（并发 ${st?.config?.max_active ?? 2} 个），下完 0 上传永久保种，满盘后自动停手养老不删种。`
                  : `刷上传模式：自动抢首发免费热种（并发 ${st?.config?.max_active ?? 2} 个，下完转做种不占名额），红海低速自动换血，保种满 ${st?.config?.keep_hours ?? 24}h 自动清理。`
              : `已暂停未完成下载${st?.paused_count ? `（${st.paused_count} 个）` : ''}，已下完的种子继续做种上传，不影响分享率。`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            size="xs"
            className="flex-1 min-w-[104px] whitespace-nowrap"
            variant={enabled ? 'secondary' : 'default'}
            disabled={togglePending}
            onClick={onToggleEnabled}
          >
            {enabled ? <Pause className="h-3.5 w-3.5 shrink-0" /> : <Play className="h-3.5 w-3.5 shrink-0" />}
            {enabled ? '暂停自动刷流' : '开启自动刷流'}
          </Button>
          <Button
            size="xs"
            className="shrink-0 whitespace-nowrap"
            variant={showCfg ? 'secondary' : 'ghost'}
            onClick={onToggleCfg}
          >
            <Settings2 className="h-3.5 w-3.5 shrink-0" />
            策略
          </Button>
          <Button
            size="xs"
            className="shrink-0 whitespace-nowrap"
            variant={showQbTune ? 'secondary' : 'ghost'}
            title="体检并一键优化 qBittorrent 家宽刷流参数（上传算法/槽位/连接数/磁盘I/O）"
            onClick={onToggleQbTune}
          >
            <Gauge className="h-3.5 w-3.5 shrink-0" />
            qB 体检
          </Button>
        </div>
      </div>

      {/* 2. M-Team Site Account + Local Cumulative Traffic */}
      <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/80 p-4 flex flex-col justify-between gap-3">
        <div className="flex items-center justify-between gap-2 text-xs text-slate-400">
          <span className="font-medium text-slate-200">
            {acc ? `M-Team 账号 · ${acc.username || '已连接'}` : '本机 qB 累计流量'}
          </span>
          <div
            className="inline-flex rounded-lg border border-white/[0.08] bg-black/40 p-0.5 text-[10px]"
            title="切换流量显示单位（TB / GB / MB）"
          >
            {TRAFFIC_UNITS.map((u) => (
              <button
                key={u}
                type="button"
                onClick={() => onSelectUnit(u)}
                className={cn(
                  'rounded-md px-1.5 py-0.5 font-semibold transition-all cursor-pointer',
                  trafficUnit === u ? 'bg-blue-500/25 text-blue-300' : 'text-slate-500 hover:text-slate-200',
                )}
              >
                {u}
              </button>
            ))}
          </div>
        </div>

        {acc ? (() => {
          const realHourly =
            acc.bonus_per_hour != null && Number.isFinite(Number(acc.bonus_per_hour))
              ? Number(acc.bonus_per_hour)
              : null
          const displayHourly = realHourly ?? Number(st?.bonus_summary?.hourly ?? 0)
          const displayDaily =
            realHourly != null ? Math.round(realHourly * 24) : Number(st?.bonus_summary?.daily ?? 0)
          return (
            <div className="grid grid-cols-2 items-start gap-x-3 gap-y-2.5 sm:grid-cols-5">
              <button type="button" onClick={onCycleUnit} className="text-left cursor-pointer group">
                <div className="text-[11px] text-slate-500">站内分享率</div>
                <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-emerald-300">
                  {Number(acc.ratio || 0).toFixed(2)}
                </div>
              </button>
              <button type="button" onClick={onCycleUnit} className="text-left cursor-pointer group">
                <div className="text-[11px] text-slate-500">站内总上传</div>
                <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-white group-hover:text-blue-300">
                  {fmtTrafficUnit(acc.uploaded, trafficUnit)}
                </div>
              </button>
              <button type="button" onClick={onCycleUnit} className="text-left cursor-pointer group">
                <div className="text-[11px] text-slate-500">站内总下载</div>
                <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-white group-hover:text-sky-300">
                  {fmtTrafficUnit(acc.downloaded, trafficUnit)}
                </div>
              </button>
              <div>
                <div className="text-[11px] text-slate-500">魔力值</div>
                <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-amber-300">
                  {Math.round(acc.bonus || 0).toLocaleString()}
                </div>
              </div>
              <div
                title={
                  realHourly != null
                    ? `M-Team 站方实时每小时魔力产出（全机 ${st?.bonus_summary?.seeding_count ?? 0} 做种）`
                    : `按全机 ${st?.bonus_summary?.seeding_count ?? 0} 做种计算（站方接口暂未返回）`
                }
              >
                <div className="text-[11px] text-slate-500">当前时魔</div>
                <div className="tnum mt-1 text-base font-bold leading-tight whitespace-nowrap text-violet-300">
                  +{displayHourly.toFixed(1)}
                  <span className="ml-0.5 text-[11px] font-normal text-violet-300/80">/h</span>
                </div>
                <div className="tnum mt-0.5 text-[10px] text-slate-400 whitespace-nowrap">
                  ≈ +{displayDaily.toLocaleString()}/天
                </div>
              </div>
            </div>
          )
        })() : (
          <button type="button" onClick={onCycleUnit} className="text-left cursor-pointer group">
            <div className="tnum text-lg font-bold text-white group-hover:text-blue-300">
              ↑ {fmtTrafficUnit(qb?.alltime_ul, trafficUnit)}
            </div>
            <div className="tnum mt-0.5 text-xs text-slate-400">
              ↓ {fmtTrafficUnit(qb?.alltime_dl, trafficUnit)} · 本次 ↑ {fmtTrafficUnit(qb?.session_ul, trafficUnit)}
            </div>
          </button>
        )}

        {/* Compact frameless single-row Daily Upload Cap (driven by local qB, always visible even if M-Team JWT expired) */}
        <div className="space-y-2 border-t border-white/[0.06] pt-2.5">
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 text-[11px]">
            <div
              className="flex flex-wrap items-center gap-1.5 min-w-0"
              title="按 24 小时自然日（00:00 重置）统计本机 qB 全机上传；达标后自动将上传限速压至 1 KB/s（保持做种不掉时魔），次日 00:00 自动恢复（0 = 不限）"
            >
              <span className="font-medium text-slate-200 whitespace-nowrap">每日上传上限</span>
              <span className="tnum text-slate-400 whitespace-nowrap">
                今日已传 <strong className="text-emerald-300">{Number(st?.daily_ul?.today_gb ?? 0).toFixed(1)} GB</strong>
                {Number(dailyUploadLimitGb) > 0 ? ` / ${Number(dailyUploadLimitGb)} GB` : ''}
              </span>
              <span
                className="inline-flex h-4 w-4 items-center justify-center rounded-full border border-white/15 text-[10px] text-slate-400 cursor-help"
                aria-label="自然日 00:00 重置，达标自动压至 1 KB/s 保时魔，0 = 不限"
              >
                ?
              </span>
              {st?.daily_ul?.capped && <Badge variant="warn">1 KB/s 保护中</Badge>}
            </div>
            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              <div className="inline-flex items-center gap-1">
                <Input
                  type="number"
                  min={0}
                  max={100000}
                  value={dailyUploadLimitGb}
                  onChange={(e) => onDailyUploadLimitChange(e.target.value)}
                  placeholder="0"
                  className="tnum h-7 w-16 px-2 text-[11px]"
                />
                <span className="text-[10px] text-slate-500">GB</span>
              </div>
              {[0, 100, 200].map((gb) => (
                <button
                  key={gb}
                  type="button"
                  onClick={() => onDailyUploadLimitChange(String(gb))}
                  className={cn(
                    'h-7 rounded-md border px-2 text-[11px] tnum cursor-pointer transition-colors',
                    Number(dailyUploadLimitGb) === gb
                      ? 'border-blue-400/40 bg-blue-500/20 text-blue-200'
                      : 'border-white/[0.07] bg-white/[0.03] text-slate-400 hover:text-white',
                  )}
                >
                  {gb === 0 ? '不限' : `${gb}G`}
                </button>
              ))}
              {cfgDirty && (
                <button
                  type="button"
                  onClick={onSaveCfg}
                  disabled={saveCfgPending}
                  className="h-7 rounded-md bg-blue-600 px-2.5 text-[11px] font-medium text-white hover:bg-blue-500 cursor-pointer"
                >
                  {saveCfgPending ? '保存中…' : '保存'}
                </button>
              )}
            </div>
          </div>

          {acc && (
            <div className="tnum flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.05] pt-2 text-[11px] text-slate-400">
              <span>
                本机累计 ↑ {fmtTrafficUnit(qb?.alltime_ul, trafficUnit)} / ↓ {fmtTrafficUnit(qb?.alltime_dl, trafficUnit)}
              </span>
              <span>本次开机 ↑ {fmtTrafficUnit(qb?.session_ul, trafficUnit)}</span>
              <span>全机做种 {st?.bonus_summary?.seeding_count ?? 0}</span>
              {acc.ts ? (
                <span className="text-slate-500">
                  读取于 {new Date(acc.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false })}
                </span>
              ) : null}
            </div>
          )}
        </div>
      </div>

      {/* 3. M-Team Keepalive Login Card */}
      <div className="rounded-xl border border-white/[0.08] bg-[#0B0E16]/80 p-3.5 flex flex-col justify-between gap-2.5">
        <div className="flex items-center justify-between gap-1.5 text-xs text-slate-400">
          <span className="font-medium text-slate-200 truncate">馒头防删号保活</span>
          <KeyRound className="h-3.5 w-3.5 shrink-0 text-blue-400" />
        </div>
        <div className="space-y-0.5 text-[11px]">
          <div className="text-slate-300 truncate" title={st?.mteam_login?.user || ''}>
            {st?.mteam_login?.user ? `账号：${st.mteam_login.user}` : '未配置自动保活账号'}
          </div>
          {st?.mteam_login?.last_ok ? (
            <div className="text-emerald-400/90 truncate" title={`上次成功：${st.mteam_login.last_ok}`}>
              上次：{st.mteam_login.last_ok}
            </div>
          ) : st?.mteam_login?.last_error ? (
            <div className="text-amber-300 truncate" title={st.mteam_login.last_error}>
              {st.mteam_login.last_error}
            </div>
          ) : (
            <div className="text-slate-500 truncate">每日自动登录防删号</div>
          )}
        </div>

        {st?.mteam_login?.need_code ? (
          <div className="flex items-center gap-1.5">
            <Input
              value={loginCode}
              onChange={(e) => onLoginCodeChange(e.target.value)}
              placeholder="6位邮箱验证码"
              maxLength={6}
              className="tnum h-7 text-xs"
            />
            <Button
              size="xs"
              disabled={codePending || loginCode.trim().length < 6}
              onClick={() => onSubmitCode(loginCode.trim())}
            >
              提交
            </Button>
          </div>
        ) : (
          <Button
            size="xs"
            variant="secondary"
            disabled={loginPending || st?.mteam_login?.busy || !st?.mteam_login?.configured}
            onClick={onLoginNow}
          >
            {loginPending || st?.mteam_login?.busy ? '登录中…' : '立即保活登录'}
          </Button>
        )}
      </div>
    </div>
  )
}
