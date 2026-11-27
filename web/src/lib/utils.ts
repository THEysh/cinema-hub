import { type ClassValue, clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function fmtBytes(bytes?: number | null): string {
  const n = Number(bytes || 0)
  if (!Number.isFinite(n) || n <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = n
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2)} ${units[i]}`
}

export function fmtSpeed(bps?: number | null): string {
  const n = Number(bps || 0)
  if (!Number.isFinite(n) || n <= 0) return '0 B/s'
  return `${fmtBytes(n)}/s`
}

export function fmtEta(sec?: number | null): string {
  const s = Number(sec || 0)
  if (!Number.isFinite(s) || s <= 0 || s >= 8640000) return '—'
  if (s < 60) return `${Math.round(s)}秒`
  if (s < 3600) return `${Math.floor(s / 60)}分${Math.round(s % 60)}秒`
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return `${h}小时${m}分`
}

export const QB_STATE_LABEL: Record<string, string> = {
  uploading: '做种上传中',
  forcedUP: '强制做种',
  stalledUP: '做种空闲',
  queuedUP: '排队做种',
  pausedUP: '已暂停',
  stoppedUP: '已暂停',
  checkingUP: '校验中',
  checkingDL: '校验中',
  checkingResumeData: '读取进度',
  moving: '移动文件',
  downloading: '下载中',
  forcedDL: '强制下载',
  stalledDL: '等待连接',
  queuedDL: '排队下载',
  pausedDL: '已暂停',
  stoppedDL: '已暂停',
  metaDL: '获取元数据',
  allocating: '分配空间',
  missingFiles: '文件缺失',
  error: '任务出错',
}

export function qbStateLabel(state?: string): string {
  if (!state) return '未知'
  return QB_STATE_LABEL[state] || state
}
