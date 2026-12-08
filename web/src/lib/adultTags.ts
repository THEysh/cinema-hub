import { parseTorrentTags } from '@/lib/torrentTags'

export type AdultMosaicTag = '无码破解' | '流出' | '无码' | '有码'

export interface ParsedAdultTags {
  /** 码别：无码破解 / 流出 / 无码 / 有码 */
  mosaic: AdultMosaicTag
  /** 是否属于无码/破解/流出（用于快捷筛选） */
  isUncensored: boolean
  /** 是否有中文字幕（文件名 -C/-UC/中字 或 同目录外挂字幕） */
  hasSub: boolean
  /** 分辨率标签（4K / 1080p / 720p） */
  res?: '4K' | '1080p' | '720p'
  /** 60fps / HDR 补充规格 */
  hdr?: string
  fps60?: boolean
}

// 匹配无码破解：-UC / -U 后缀、无码破解、破解、AI破解、restored、uncensored.leaked、4k-u
const CRACK_RE =
  /(?:[-_.[\s]uc(?=$|[-_.\]\s])|[-_.[\s]u(?=$|[-_.\]\s])|无码破解|無碼破解|ai破解|破解版?|降码|去码|restored|uncensored[\s._-]*leaked|leaked[\s._-]*uncensored|4k-u\b)/i

// 匹配流出
const LEAK_RE = /(?:无码流出|無碼流出|流出|\bleaked?\b)/i

// 匹配纯无码 / 无码片商 / 无码目录
const UNCENSORED_RE =
  /(?:无码|無碼|uncensored|\bfc2[-\s]*ppv|\bheyzo\b|\bcarib(?:beancom)?\b|\b1pondo\b|\b10musume\b|\bpacopacomama\b|\btokyo[-\s]*hot\b|\bskyhd\b|\bredhot\b|\bpondo\b)/i

// 匹配中字：-C / -UC 后缀、中字、软中、硬中、CHS/CHT、中文
const SUB_ZH_RE =
  /(?:[-_.[\s](?:uc|c)(?=$|[-_.\]\s])|中字|中文|国语|國語|简中|繁中|软中|硬中|字幕|\bchs\b|\bcht\b|\bzh\b|\bsub(?:bed)?\b)/i

const FPS60_RE = /\b60\s*fps\b/i

/**
 * 从本地成人影片的目录路径、文件夹名、视频文件名、外挂字幕状态中解析与搜片页一致的规格标签。
 */
export function parseAdultTags(opts: {
  rel?: string
  name?: string
  code?: string
  videos?: Array<{ name?: string; rel?: string; orig_names?: string[] }>
  origNames?: string[]
  hasSubFile?: boolean
}): ParsedAdultTags {
  const parts: string[] = []
  if (opts.rel) parts.push(opts.rel)
  if (opts.name) parts.push(opts.name)
  if (opts.code) parts.push(opts.code)
  for (const nm of opts.origNames || []) {
    if (nm) parts.push(nm)
  }
  for (const v of opts.videos || []) {
    if (v.name) parts.push(v.name)
    for (const nm of v.orig_names || []) {
      if (nm) parts.push(nm)
    }
  }
  const combined = parts.join(' ')

  let mosaic: AdultMosaicTag = '有码'
  if (CRACK_RE.test(combined)) {
    mosaic = '无码破解'
  } else if (LEAK_RE.test(combined)) {
    mosaic = '流出'
  } else if (UNCENSORED_RE.test(combined)) {
    mosaic = '无码'
  }

  const hasSub = Boolean(opts.hasSubFile) || SUB_ZH_RE.test(combined)

  // 分辨率与画质取所有视频名/文件夹名中最高的那个
  let res: '4K' | '1080p' | '720p' | undefined
  let hdr: string | undefined
  const resRank = (r?: string) => (r === '4K' ? 3 : r === '1080p' ? 2 : r === '720p' ? 1 : 0)
  for (const p of parts) {
    const t = parseTorrentTags(p)
    if (resRank(t.res) > resRank(res)) res = t.res
    if (!hdr && t.hdr) hdr = t.hdr
  }
  const fps60 = FPS60_RE.test(combined)

  return {
    mosaic,
    isUncensored: mosaic !== '有码',
    hasSub,
    res,
    hdr,
    fps60,
  }
}

/** 单个视频文件的轻量标签解析（供详情弹窗多文件行与目录浏览卡片复用）。 */
export function parseAdultVideoTags(name: string, rel?: string, origNames?: string[]): ParsedAdultTags {
  return parseAdultTags({ name, rel, origNames })
}
