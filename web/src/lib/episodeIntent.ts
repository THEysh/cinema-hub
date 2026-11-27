/**
 * Search intent (season + episode range) parser and torrent filename matcher.
 */

export interface SearchIntent {
  wantSeason: number | null
  wantRng: [number, number] | null
}

export interface SeasonRange {
  sLo: number
  sHi: number
}

export interface FileEpInfo {
  season: number | null
  epLo: number | null
  epHi: number | null
}

function isLikelyYear(n: number): boolean {
  return n >= 1900 && n <= 2100
}

/**
 * Extract user's intended season (e.g. "s22", "第22季") and episode range (e.g. "1000-1030")
 * from search query + backend SSE `want_eps`.
 */
export function parseSearchIntent(
  query: string,
  backendWantRng?: [number, number] | null,
): SearchIntent {
  const q = (query || '').trim()
  let wantSeason: number | null = null

  const sm1 = q.match(/(?:^|[\s._\[【(])(?:s|season\s*)0*(\d{1,2})(?=$|[\s._\]】)eE-])/i)
  const sm2 = q.match(/第\s*0*(\d{1,2})\s*季/)
  if (sm1) wantSeason = Number(sm1[1])
  else if (sm2) wantSeason = Number(sm2[1])

  let wantRng: [number, number] | null = backendWantRng ? [backendWantRng[0], backendWantRng[1]] : null
  if (!wantRng) {
    const rm = q.match(/(?:^|[\s._\[【(第eE])0*(\d{1,4})\s*[-–~至到]\s*(?:[eE])?0*(\d{1,4})(?:[\s集话話\]】)]|$)/)
    if (rm) {
      const a = Number(rm[1])
      const b = Number(rm[2])
      if (!(isLikelyYear(a) && isLikelyYear(b)) && a >= 0 && b >= a && b - a <= 2000) {
        wantRng = [a, b]
      }
    }
  }
  return { wantSeason, wantRng }
}

/**
 * Parse season or multi-season range from a torrent title (e.g. "S01-S22", "S22", "第22季").
 */
export function parseTitleSeasonRange(
  title: string,
  fallbackSeason?: number | null,
): SeasonRange | null {
  const t = title || ''
  // Multi-season range: S01-S22 / S01~S22 / S1-22 / Season 1-22
  const mRange = t.match(/\bS0*(\d{1,2})\s*[-–~]\s*S?0*(\d{1,2})\b/i)
  if (mRange) {
    const a = Number(mRange[1])
    const b = Number(mRange[2])
    if (a > 0 && b >= a && b <= 60) return { sLo: a, sHi: b }
  }
  const mSingle = t.match(/\bS0*(\d{1,2})(?:\b|E\d)/i) || t.match(/第\s*0*(\d{1,2})\s*季/)
  if (mSingle) {
    const s = Number(mSingle[1])
    if (s > 0 && s <= 60) return { sLo: s, sHi: s }
  }
  if (fallbackSeason != null && fallbackSeason > 0) {
    return { sLo: fallbackSeason, sHi: fallbackSeason }
  }
  return null
}

/**
 * Parse season & episode number(s) from a file path inside a torrent.
 * Handles S22E1005, E0001-E0010, [1005], 第1005集, "- 1005", etc.
 */
export function parseFileEpisode(filePath: string): FileEpInfo {
  const norm = (filePath || '').replace(/\\/g, '/')
  const parts = norm.split('/')
  const fname = parts[parts.length - 1] || ''
  const dirPart = parts.slice(0, -1).join('/')

  // Strip extension & known tech tokens that look like numbers (1080p, 2160p, x264, x265, 10bit, AAC2.0)
  const cleanName = fname
    .replace(/\.[a-z0-9]{2,5}$/i, '')
    .replace(/\b(2160p|1080[pi]|720p|480p|4k|x264|x265|h\.?264|h\.?265|10bit|8bit|aac2\.0|ddp?5\.1|ddp?2\.0|dts-?hd|5\.1|7\.1|2\.0)\b/gi, ' ')

  let season: number | null = null
  // 1) SxxExxx(-Exxx)
  const mSE = cleanName.match(/\bS0*(\d{1,2})[\s._-]*E0*(\d{1,4})(?:\s*[-–~]\s*E?0*(\d{1,4}))?/i)
  if (mSE) {
    const a = Number(mSE[2])
    const b = mSE[3] ? Number(mSE[3]) : a
    return { season: Number(mSE[1]), epLo: Math.min(a, b), epHi: Math.max(a, b) }
  }

  // Extract season from filename or parent folder
  const mDirS = (cleanName + ' ' + dirPart).match(/(?:\bS|Season[\s._-]*)0*(\d{1,2})\b/i)
    || (cleanName + ' ' + dirPart).match(/第\s*0*(\d{1,2})\s*季/)
  if (mDirS) season = Number(mDirS[1])

  // 2) E1005 / EP1005 / EP.1005
  const mE = cleanName.match(/(?:^|[\s._\[【(-])(?:EP|E)[\s._-]*0*(\d{1,4})(?:\s*[-–~]\s*(?:EP|E)?0*(\d{1,4}))?(?=$|[\s._\]】)vV-])/i)
  if (mE) {
    const a = Number(mE[1])
    const b = mE[2] ? Number(mE[2]) : a
    if (!isLikelyYear(a)) return { season, epLo: Math.min(a, b), epHi: Math.max(a, b) }
  }

  // 3) 第1005集 / 第1005话
  const mCjk = cleanName.match(/第\s*0*(\d{1,4})(?:\s*[-–~]\s*0*(\d{1,4}))?\s*[集话話回]/)
  if (mCjk) {
    const a = Number(mCjk[1])
    const b = mCjk[2] ? Number(mCjk[2]) : a
    return { season, epLo: Math.min(a, b), epHi: Math.max(a, b) }
  }

  // 4) [1005] / 【1005】 / [1005v2] / [1000-1010]
  const mBr = cleanName.match(/[\[【]0*(\d{1,4})(?:v\d)?(?:\s*[-–~]\s*0*(\d{1,4}))?[\]】]/i)
  if (mBr) {
    const a = Number(mBr[1])
    const b = mBr[2] ? Number(mBr[2]) : a
    if (!isLikelyYear(a) && !isLikelyYear(b)) return { season, epLo: Math.min(a, b), epHi: Math.max(a, b) }
  }

  // 5) " - 1005 " / "_1005_" / trailing " 1005"
  const mDash = cleanName.match(/(?:[\s_-]+|^)0*(\d{2,4})(?:v\d)?(?=$|[\s._\[【(-])/i)
  if (mDash) {
    const a = Number(mDash[1])
    if (!isLikelyYear(a)) return { season, epLo: a, epHi: a }
  }

  return { season, epLo: null, epHi: null }
}

const MEDIA_OR_SUB_RE = /\.(mkv|mp4|avi|wmv|mov|ts|m2ts|flv|webm|rmvb|iso|srt|ass|ssa|vtt|sub|idx|sup)$/i

/**
 * Determine if a torrent file matches the user's search intent (wantSeason and/or wantRng).
 */
export function fileMatchesIntent(filePath: string, intent?: SearchIntent | null): boolean {
  if (!intent || (intent.wantSeason == null && intent.wantRng == null)) return false
  if (!MEDIA_OR_SUB_RE.test(filePath)) return false

  const info = parseFileEpisode(filePath)

  // If user specified an episode range (e.g. 1000-1030):
  if (intent.wantRng) {
    const [lo, hi] = intent.wantRng
    if (info.epLo == null || info.epHi == null) return false
    const overlapsEp = info.epLo <= hi && info.epHi >= lo
    if (!overlapsEp) return false
    // If user ALSO specified season and file explicitly carries a *different* season:
    // For absolute-numbered anime (ep >= 100 like One Piece E1000), episode match still wins if season matches OR if season isn't contradictory.
    // For seasonal numbering (ep < 100), strictly enforce matching season when file has season!
    if (intent.wantSeason != null && info.season != null && info.season !== intent.wantSeason) {
      if (lo < 100) return false
    }
    return true
  }

  // Only season specified (e.g. "海贼王 s22"):
  if (intent.wantSeason != null) {
    return info.season === intent.wantSeason
  }
  return false
}
