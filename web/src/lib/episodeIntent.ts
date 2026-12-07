/**
 * Search intent (season + episode range) parser and torrent filename matcher.
 */

export interface SearchIntent {
  wantSeason: number | null
  wantRng: [number, number] | null
  wantTags: string[]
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
const QUERY_TAG_PATTERNS: Array<{ id: string; re: RegExp }> = [
  { id: '4K', re: /(?:^|\s)(?:4k|2160p|uhd)(?=$|\s)/i },
  { id: '1080P', re: /(?:^|\s)1080p(?=$|\s)/i },
  { id: 'HDR', re: /(?:^|\s)(?:hdr10\+?|hdr)(?=$|\s)/i },
  { id: 'DV', re: /(?:^|\s)(?:dovi|dolby\s*vision|dv|杜比视界)(?=$|\s)/i },
  { id: '60fps', re: /(?:^|\s)60\s*fps(?=$|\s)/i },
  { id: 'REMUX', re: /(?:^|\s)remux(?=$|\s)/i },
  { id: 'free', re: /(?:^|\s)(?:免费|free)(?=$|\s)/i },
  { id: 'sub', re: /(?:^|\s)(?:中字|中文字幕|简繁|双语字幕)(?=$|\s)/i },
]

export function parseSearchIntent(
  query: string,
  backendWantRng?: [number, number] | null,
  backendWantTags?: string[] | null,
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

  const tagSet = new Set<string>(backendWantTags || [])
  for (const { id, re } of QUERY_TAG_PATTERNS) {
    if (re.test(q)) tagSet.add(id)
  }
  return { wantSeason, wantRng, wantTags: Array.from(tagSet) }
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

export interface GroupRowLike {
  url: string
  title: string
  small_descr?: string
  source?: string
  season?: number | null
  ep_start?: number | null
  ep_end?: number | null
  hit_lo?: number | null
  hit_hi?: number | null
  hit_ep?: boolean
  score?: number
  seeders?: number
  free?: boolean
  sub_zh?: boolean
  sub_label?: string
  size_bytes?: number
}

/**
 * Case-insensitive keyword matcher supporting BOTH full substring match
 * (e.g. "friDay WEB-DL AAC2.0 H.264-M") and multi-token AND match (e.g. "1080p friDay").
 */
export function matchesKeywordFilter(
  row: Pick<GroupRowLike, 'title' | 'small_descr' | 'source'>,
  rawQuery: string,
): boolean {
  const q = (rawQuery || '').trim().toLowerCase()
  if (!q) return true
  const hay = `${row.title || ''} ${row.small_descr || ''} ${row.source || ''}`.toLowerCase()
  if (hay.includes(q)) return true
  const tokens = q.split(/\s+/).filter(Boolean)
  return tokens.length > 1 && tokens.every((t) => hay.includes(t))
}

/**
 * Flexible group-level filter supporting:
 * 1. Single episode number: "2", "E02", "第2集"
 * 2. Episode range: "1-9", "E01-E09", "1~9集"
 * 3. Free-form keywords: "friDay WEB-DL AAC2.0 H.264-M", "Baha", "1080p friDay"
 */
export function filterGroupRows<T extends GroupRowLike>(rows: T[], rawQuery: string): T[] {
  const q = (rawQuery || '').trim()
  if (!q) return rows

  // 1) Pure episode number (e.g. "2", "E02", "第2集")
  const mSingle = q.match(/^(?:第\s*)?[eE]?0*(\d{1,4})\s*[集话話]?$/)
  if (mSingle) {
    const ep = Number(mSingle[1])
    if (!isLikelyYear(ep)) {
      return rows.filter((r) => {
        const a = r.hit_lo ?? r.ep_start
        const b = r.hit_hi ?? r.ep_end ?? a
        if (a != null && b != null) return ep >= a && ep <= b
        return matchesKeywordFilter(r, q)
      })
    }
  }

  // 2) Episode range (e.g. "1-9", "E01-E09", "1~9集")
  const mRange = q.match(/^(?:第\s*)?[eE]?0*(\d{1,4})\s*[-–~至到]\s*[eE]?0*(\d{1,4})\s*[集话話]?$/)
  if (mRange) {
    const lo = Number(mRange[1])
    const hi = Number(mRange[2])
    if (!(isLikelyYear(lo) && isLikelyYear(hi)) && hi >= lo && hi - lo <= 2000) {
      return rows.filter((r) => {
        const a = r.hit_lo ?? r.ep_start
        const b = r.hit_hi ?? r.ep_end ?? a
        if (a != null && b != null) return a <= hi && b >= lo
        return false
      })
    }
  }

  // 3) Flexible keyword filter (substring or multi-token AND)
  return rows.filter((r) => matchesKeywordFilter(r, q))
}

const KNOWN_VARIANT_TOKENS: Array<{ label: string; re: RegExp }> = [
  { label: 'friDay', re: /\bfriday\b/i },
  { label: 'Baha', re: /\bbaha\b/i },
  { label: 'LINETV', re: /\blinetv\b/i },
  { label: 'KKTV', re: /\bkktv\b/i },
  { label: 'MyVideo', re: /\bmyvideo\b/i },
  { label: 'Hami', re: /\bhami(?:video)?\b/i },
  { label: 'Viu', re: /\bviu\b/i },
  { label: 'B-Global', re: /\bb-?global\b/i },
  { label: 'Bilibili', re: /\bbilibili\b/i },
  { label: 'NF', re: /\b(?:nf|netflix)\b/i },
  { label: 'DSNP', re: /\bdsnp\b/i },
  { label: 'AMZN', re: /\bamzn\b/i },
  { label: 'ATVP', re: /\batvp\b/i },
  { label: 'CR', re: /\b(?:cr|crunchyroll)\b/i },
  { label: 'ABEMA', re: /\babema\b/i },
  { label: 'iQIYI', re: /\biqiyi\b/i },
  { label: 'WeTV', re: /\bwetv\b/i },
  { label: 'YouKu', re: /\byouku\b/i },
  { label: 'MGTV', re: /\bmgtv\b/i },
  { label: '4K', re: /\b(?:2160p|4k|uhd)\b/i },
  { label: '1080p', re: /\b1080[pi]\b/i },
]

/**
 * Auto-extract distinguishing release variant chips (e.g. friDay, Baha, LINETV, release groups)
 * that appear in >= 2 rows and strictly fewer than all rows in a ShowGroup.
 */
export function extractGroupVariantChips<T extends Pick<GroupRowLike, 'title'>>(
  rows: T[],
  maxChips = 8,
): Array<{ label: string; count: number }> {
  if (rows.length < 2) return []
  const counts = new Map<string, number>()

  for (const { label, re } of KNOWN_VARIANT_TOKENS) {
    let n = 0
    for (const r of rows) {
      if (re.test(r.title || '')) n++
    }
    if (n >= 2 && n < rows.length) counts.set(label, n)
  }

  // Also check trailing release group tags like "-MWeb", "-ADWeb", "-UBWEB"
  const grpCounts = new Map<string, { label: string; count: number }>()
  for (const r of rows) {
    const m = (r.title || '').trim().match(/-([A-Za-z][A-Za-z0-9@._]{1,18})$/)
    if (!m) continue
    const raw = m[1]
    const low = raw.toLowerCase()
    if (/^(dl|rip|mux|remux|hevc|avc|h264|h265|x264|x265|aac|ddp|ac3|hdr|dv|10bit)$/i.test(raw)) continue
    const cur = grpCounts.get(low)
    if (cur) cur.count++
    else grpCounts.set(low, { label: raw, count: 1 })
  }
  for (const { label, count } of grpCounts.values()) {
    if (count >= 2 && count < rows.length) {
      const exists = Array.from(counts.keys()).some((k) => k.toLowerCase() === label.toLowerCase())
      if (!exists) counts.set(label, count)
    }
  }

  return Array.from(counts.entries())
    .map(([label, count]) => ({ label, count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
    .slice(0, maxChips)
}

export interface FacetChip {
  id: string
  label: string
  category: 'res' | 'video' | 'attr' | 'group'
  count: number
}

const STATIC_FACET_RULES: Array<{
  id: string
  label: string
  category: 'res' | 'video' | 'attr'
  test: (r: GroupRowLike) => boolean
}> = [
  { id: '4K', label: '4K', category: 'res', test: (r) => /\b(?:2160p|4k|uhd)\b/i.test(r.title || '') },
  { id: '1080P', label: '1080P', category: 'res', test: (r) => /\b1080[pi]\b/i.test(r.title || '') },
  { id: 'HDR', label: 'HDR', category: 'video', test: (r) => /\b(?:hdr10\+?|hdr)\b/i.test(r.title || '') },
  { id: 'DV', label: 'DV', category: 'video', test: (r) => /\b(?:dovi|dolby\.?vision|dv)\b|杜比视界/i.test(r.title || '') },
  { id: '60fps', label: '60fps', category: 'video', test: (r) => /\b60\s*fps\b/i.test(r.title || '') },
  { id: 'REMUX', label: 'REMUX', category: 'video', test: (r) => /\bremux\b/i.test(r.title || '') },
  { id: 'WEB-DL', label: 'WEB-DL', category: 'video', test: (r) => /\bweb-?dl\b/i.test(r.title || '') },
  { id: 'free', label: '免费', category: 'attr', test: (r) => Boolean(r.free) },
  { id: 'sub', label: '中字', category: 'attr', test: (r) => Boolean(r.sub_zh || r.sub_label) },
]

const STATIC_FACET_MAP = new Map(STATIC_FACET_RULES.map((f) => [f.id, f]))

export function facetLabelOf(id: string): string {
  const s = STATIC_FACET_MAP.get(id)
  if (s) return s.label
  if (id.startsWith('grp:')) return id.slice(4)
  return id
}

export function rowMatchesFacet(row: GroupRowLike, facetId: string): boolean {
  const st = STATIC_FACET_MAP.get(facetId)
  if (st) return st.test(row)
  if (facetId.startsWith('grp:')) {
    const grp = facetId.slice(4).toLowerCase()
    return (row.title || '').toLowerCase().includes(grp)
  }
  return (row.title || '').toLowerCase().includes(facetId.toLowerCase())
}

export function rowMatchesAllFacets(row: GroupRowLike, selectedTags: string[]): boolean {
  if (!selectedTags || selectedTags.length === 0) return true
  return selectedTags.every((t) => rowMatchesFacet(row, t))
}

export function extractRowResTag(row: GroupRowLike): '4K' | '1080P' | 'OTHER' {
  const t = row.title || ''
  if (/\b(?:2160p|4k|uhd)\b/i.test(t)) return '4K'
  if (/\b1080[pi]\b/i.test(t)) return '1080P'
  return 'OTHER'
}

export function extractRowReleaseGroup(title: string): string {
  const m = (title || '').trim().match(/-([A-Za-z][A-Za-z0-9@._]{1,18})$/)
  if (!m) return ''
  const raw = m[1]
  if (/^(dl|rip|mux|remux|hevc|avc|h264|h265|x264|x265|aac|ddp|ac3|hdr|dv|10bit)$/i.test(raw)) return ''
  return raw.toLowerCase()
}

/**
 * Dynamically extract meaningful spec & release-group facet chips from a ShowGroup's rows.
 */
export function extractGroupFacets<T extends GroupRowLike>(rows: T[], maxGroups = 4): FacetChip[] {
  if (rows.length < 2) return []
  const chips: FacetChip[] = []

  for (const rule of STATIC_FACET_RULES) {
    let n = 0
    for (const r of rows) {
      if (rule.test(r)) n++
    }
    // Show resolution chips whenever present (>= 1); show other chips when >= 1 and distinguishing
    if (n >= 1 && (rule.category === 'res' || n < rows.length)) {
      chips.push({ id: rule.id, label: rule.label, category: rule.category, count: n })
    }
  }

  // Known streaming platforms + trailing release groups (distinguishing, >= 2 rows)
  const grpCounts = new Map<string, { label: string; count: number }>()
  for (const { label, re } of KNOWN_VARIANT_TOKENS) {
    if (label === '4K' || label === '1080p') continue
    let n = 0
    for (const r of rows) {
      if (re.test(r.title || '')) n++
    }
    if (n >= 2 && n < rows.length) grpCounts.set(label.toLowerCase(), { label, count: n })
  }
  for (const r of rows) {
    const m = (r.title || '').trim().match(/-([A-Za-z][A-Za-z0-9@._]{1,18})$/)
    if (!m) continue
    const raw = m[1]
    const low = raw.toLowerCase()
    if (/^(dl|rip|mux|remux|hevc|avc|h264|h265|x264|x265|aac|ddp|ac3|hdr|dv|10bit)$/i.test(raw)) continue
    const cur = grpCounts.get(low)
    if (cur) cur.count++
    else grpCounts.set(low, { label: raw, count: 1 })
  }
  const topGroups = Array.from(grpCounts.values())
    .filter((g) => g.count >= 2 && g.count < rows.length)
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
    .slice(0, maxGroups)
  for (const g of topGroups) {
    chips.push({ id: `grp:${g.label}`, label: g.label, category: 'group', count: g.count })
  }

  return chips
}

/**
 * Format sorted episode numbers into compact ranges: [185, 192, 193, 194] -> "E185, E192–194"
 */
export function formatEpRanges(eps: number[], maxSegments = 6): string {
  if (!eps.length) return ''
  const sorted = Array.from(new Set(eps)).sort((a, b) => a - b)
  const segs: string[] = []
  let start = sorted[0]
  let prev = sorted[0]
  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i] === prev + 1) {
      prev = sorted[i]
    } else {
      segs.push(start === prev ? `E${start}` : `E${start}–${prev}`)
      start = sorted[i]
      prev = sorted[i]
    }
  }
  segs.push(start === prev ? `E${start}` : `E${start}–${prev}`)
  if (segs.length <= maxSegments) return segs.join(', ')
  return `${segs.slice(0, maxSegments).join(', ')} 等 ${sorted.length} 集`
}

export interface IntentPickOptions {
  selectedTags?: string[]
  skipUrls?: Set<string>
}

export interface IntentPickResult {
  urls: string[]
  coveredEps: number
  dupSkipped: number
}

/**
 * Automatically pick (check) the best non-duplicate rows inside a ShowGroup
 * that match the user's search intent (wantSeason and/or wantRng) and selected facet tags.
 */
export function pickIntentRows<T extends GroupRowLike>(
  rows: T[],
  intent?: SearchIntent | null,
  opts?: IntentPickOptions,
): IntentPickResult {
  if (!intent || (intent.wantSeason == null && intent.wantRng == null) || rows.length === 0) {
    return { urls: [], coveredEps: 0, dupSkipped: 0 }
  }

  const selectedTags = opts?.selectedTags || []
  const skipUrls = opts?.skipUrls
  const want4k = selectedTags.includes('4K')
  const want1080 = selectedTags.includes('1080P')

  const matched: Array<{
    row: T
    lo: number | null
    hi: number | null
    overlap: number
    exactInRange: boolean
    resRank: number
    relGroup: string
  }> = []

  for (const r of rows) {
    if (skipUrls && skipUrls.has(r.url)) continue
    if (selectedTags.length > 0 && !rowMatchesAllFacets(r, selectedTags)) continue

    // 1) Season match check
    if (intent.wantSeason != null) {
      const sr = parseTitleSeasonRange(r.title, r.season)
      if (sr) {
        const hitSeason = intent.wantSeason >= sr.sLo && intent.wantSeason <= sr.sHi
        if (!hitSeason) {
          if (!(intent.wantRng && intent.wantRng[0] >= 100)) continue
        }
      } else if (!intent.wantRng) {
        continue
      }
    }

    // 2) Episode range match check
    const a = r.hit_lo ?? r.ep_start ?? null
    const b = r.hit_hi ?? r.ep_end ?? a
    const rt = extractRowResTag(r)
    const resRank = want1080
      ? rt === '1080P' ? 3 : rt === '4K' ? 2 : 1
      : want4k
        ? rt === '4K' ? 3 : rt === '1080P' ? 2 : 1
        : rt === '4K' ? 2 : rt === '1080P' ? 2 : 1
    const relGroup = extractRowReleaseGroup(r.title || '')

    if (intent.wantRng) {
      const [wantLo, wantHi] = intent.wantRng
      if (a == null || b == null) continue
      const ovLo = Math.max(wantLo, a)
      const ovHi = Math.min(wantHi, b)
      if (ovLo > ovHi) continue
      matched.push({
        row: r,
        lo: a,
        hi: b,
        overlap: ovHi - ovLo + 1,
        exactInRange: a >= wantLo && b <= wantHi,
        resRank,
        relGroup,
      })
    } else {
      matched.push({
        row: r,
        lo: a,
        hi: b,
        overlap: a != null && b != null ? b - a + 1 : 1,
        exactInRange: true,
        resRank,
        relGroup,
      })
    }
  }

  if (matched.length === 0) {
    return { urls: [], coveredEps: 0, dupSkipped: 0 }
  }

  // Count release-group frequency so consistent packs/singles from the dominant group rank higher
  const grpFreq = new Map<string, number>()
  for (const m of matched) {
    if (m.relGroup) grpFreq.set(m.relGroup, (grpFreq.get(m.relGroup) || 0) + 1)
  }

  // Greedy deduplicated cover for episode-range intent
  if (intent.wantRng && intent.wantRng[1] - intent.wantRng[0] <= 500) {
    const [wantLo, wantHi] = intent.wantRng
    const ranked = [...matched].sort((x, y) => {
      if (y.resRank !== x.resRank) return y.resRank - x.resRank
      if (x.exactInRange !== y.exactInRange) return x.exactInRange ? -1 : 1
      if (y.overlap !== x.overlap) return y.overlap - x.overlap
      const gy = y.relGroup ? grpFreq.get(y.relGroup) || 0 : 0
      const gx = x.relGroup ? grpFreq.get(x.relGroup) || 0 : 0
      if (gy !== gx) return gy - gx
      return (y.row.score || 0) - (x.row.score || 0) || (y.row.seeders || 0) - (x.row.seeders || 0)
    })
    const covered = new Set<number>()
    const picked: string[] = []
    for (const item of ranked) {
      const ovLo = Math.max(wantLo, item.lo!)
      const ovHi = Math.min(wantHi, item.hi!)
      let addsNew = false
      for (let ep = ovLo; ep <= ovHi; ep++) {
        if (!covered.has(ep)) {
          addsNew = true
          break
        }
      }
      if (!addsNew) continue
      picked.push(item.row.url)
      for (let ep = ovLo; ep <= ovHi; ep++) covered.add(ep)
    }
    return {
      urls: picked,
      coveredEps: covered.size,
      dupSkipped: Math.max(0, matched.length - picked.length),
    }
  }

  // Season-only (or very large range): true episode-level greedy set cover!
  // Always rank larger multi-episode packs (e.g. E01-E146) ahead of singles (e.g. E137),
  // and skip any single/sub-pack whose episodes are ALREADY completely covered by an earlier pick.
  const ranked = [...matched].sort((x, y) => {
    if (y.resRank !== x.resRank) return y.resRank - x.resRank
    if (y.overlap !== x.overlap) return y.overlap - x.overlap
    const gy = y.relGroup ? grpFreq.get(y.relGroup) || 0 : 0
    const gx = x.relGroup ? grpFreq.get(x.relGroup) || 0 : 0
    if (gy !== gx) return gy - gx
    return (y.row.score || 0) - (x.row.score || 0) || (y.row.seeders || 0) - (x.row.seeders || 0)
  })
  const picked: string[] = []
  const coveredSet = new Set<number>()
  let pickedUnlabeledPack = false
  for (const item of ranked) {
    if (item.lo != null && item.hi != null && item.hi >= item.lo && item.hi - item.lo <= 2000) {
      let addsNew = false
      for (let ep = item.lo; ep <= item.hi; ep++) {
        if (!coveredSet.has(ep)) {
          addsNew = true
          break
        }
      }
      if (!addsNew) continue
      picked.push(item.row.url)
      for (let ep = item.lo; ep <= item.hi; ep++) coveredSet.add(ep)
    } else {
      // Unlabeled full-season pack (no explicit ep numbers): pick at most 1 if nothing covers episodes yet
      if (pickedUnlabeledPack || coveredSet.size > 0) continue
      pickedUnlabeledPack = true
      picked.push(item.row.url)
    }
  }
  return {
    urls: picked,
    coveredEps: coveredSet.size,
    dupSkipped: Math.max(0, matched.length - picked.length),
  }
}

export interface FallbackFillResult {
  addedUrls: string[]
  tierByUrl: Record<string, string>
  filledEps: number
}

/**
 * Tiered relaxation fill: given current checked URLs that leave gaps in wantRng,
 * greedily fill ONLY the missing episodes using progressively relaxed specs:
 *   Tier 1: keep resolution tag (e.g. 4K), relax video/attr/group tags
 *   Tier 2: relax resolution to 1080P (if user wanted 4K)
 *   Tier 3: any available row in the group
 */
export function fillMissingWithFallback<T extends GroupRowLike>(
  allGroupRows: T[],
  intent: SearchIntent,
  checkedUrls: Record<string, boolean>,
  selectedTags: string[],
  skipUrls?: Set<string>,
): FallbackFillResult {
  if (!intent.wantRng || intent.wantRng[1] - intent.wantRng[0] > 500) {
    return { addedUrls: [], tierByUrl: {}, filledEps: 0 }
  }
  const [wantLo, wantHi] = intent.wantRng
  const covered = new Set<number>()
  for (const r of allGroupRows) {
    if (!checkedUrls[r.url]) continue
    const a = r.hit_lo ?? r.ep_start
    const b = r.hit_hi ?? r.ep_end ?? a
    if (a == null || b == null) continue
    const lo = Math.max(wantLo, a)
    const hi = Math.min(wantHi, b)
    for (let ep = lo; ep <= hi; ep++) covered.add(ep)
  }

  const missingSet = new Set<number>()
  for (let ep = wantLo; ep <= wantHi; ep++) {
    if (!covered.has(ep)) missingSet.add(ep)
  }
  if (missingSet.size === 0) {
    return { addedUrls: [], tierByUrl: {}, filledEps: 0 }
  }

  const resTag = selectedTags.find((t) => t === '4K' || t === '1080P')
  const tiers: Array<{ label: string; filter: (r: T) => boolean }> = []
  if (resTag && selectedTags.length > 1) {
    tiers.push({ label: `${resTag} 补齐`, filter: (r) => rowMatchesFacet(r, resTag) })
  }
  if (resTag !== '1080P') {
    tiers.push({ label: '1080P 补齐', filter: (r) => rowMatchesFacet(r, '1080P') })
  }
  tiers.push({ label: '其他源补齐', filter: () => true })

  const addedUrls: string[] = []
  const tierByUrl: Record<string, string> = {}
  let filledEps = 0

  for (const tier of tiers) {
    if (missingSet.size === 0) break
    const cands = allGroupRows
      .filter((r) => {
        if (checkedUrls[r.url] || tierByUrl[r.url]) return false
        if (skipUrls && skipUrls.has(r.url)) return false
        if (!tier.filter(r)) return false
        const a = r.hit_lo ?? r.ep_start
        const b = r.hit_hi ?? r.ep_end ?? a
        if (a == null || b == null) return false
        const lo = Math.max(wantLo, a)
        const hi = Math.min(wantHi, b)
        for (let ep = lo; ep <= hi; ep++) {
          if (missingSet.has(ep)) return true
        }
        return false
      })
      .sort((a, b) => {
        const countNew = (r: T) => {
          const lo = Math.max(wantLo, (r.hit_lo ?? r.ep_start)!)
          const hi = Math.min(wantHi, (r.hit_hi ?? r.ep_end ?? r.hit_lo ?? r.ep_start)!)
          let c = 0
          for (let ep = lo; ep <= hi; ep++) if (missingSet.has(ep)) c++
          return c
        }
        const d = countNew(b) - countNew(a)
        if (d !== 0) return d
        return (b.score || 0) - (a.score || 0) || (b.seeders || 0) - (a.seeders || 0)
      })

    for (const r of cands) {
      if (missingSet.size === 0) break
      const lo = Math.max(wantLo, (r.hit_lo ?? r.ep_start)!)
      const hi = Math.min(wantHi, (r.hit_hi ?? r.ep_end ?? r.hit_lo ?? r.ep_start)!)
      let adds = 0
      for (let ep = lo; ep <= hi; ep++) {
        if (missingSet.has(ep)) adds++
      }
      if (adds === 0) continue
      addedUrls.push(r.url)
      tierByUrl[r.url] = tier.label
      filledEps += adds
      for (let ep = lo; ep <= hi; ep++) missingSet.delete(ep)
    }
  }

  return { addedUrls, tierByUrl, filledEps }
}

export type EpGridState = 'primary' | 'fallback' | 'available' | 'none'

export interface SelectionCoverage {
  totalWant: number
  coveredCount: number
  primaryCount: number
  fallbackCount: number
  missingEps: number[]
  missingText: string
  availableMissingCount: number
  totalBytes: number
  epStates: Map<number, EpGridState>
  resBreakdown: { k4: number; p1080: number; other: number }
}

/**
 * Real-time 0ms calculation of how well the user's current checkedUrls cover wantRng.
 */
export function computeSelectionCoverage<T extends GroupRowLike>(
  allGroupRows: T[],
  checkedUrls: Record<string, boolean>,
  fallbackTierByUrl: Record<string, string>,
  wantRng: [number, number] | null,
): SelectionCoverage | null {
  if (!wantRng || wantRng[1] - wantRng[0] > 500) return null
  const [wantLo, wantHi] = wantRng
  const totalWant = wantHi - wantLo + 1

  const availableSet = new Set<number>()
  const primarySet = new Set<number>()
  const fallbackSet = new Set<number>()
  const epRes = new Map<number, '4K' | '1080P' | 'OTHER'>()
  let totalBytes = 0

  for (const r of allGroupRows) {
    const a = r.hit_lo ?? r.ep_start
    const b = r.hit_hi ?? r.ep_end ?? a
    const isChecked = Boolean(checkedUrls[r.url])
    if (isChecked) totalBytes += Number(r.size_bytes || 0)
    if (a == null || b == null) continue
    const lo = Math.max(wantLo, a)
    const hi = Math.min(wantHi, b)
    if (lo > hi) continue
    const isFb = Boolean(fallbackTierByUrl[r.url])
    const rt = extractRowResTag(r)
    for (let ep = lo; ep <= hi; ep++) {
      availableSet.add(ep)
      if (isChecked) {
        if (isFb) fallbackSet.add(ep)
        else primarySet.add(ep)
        const prev = epRes.get(ep)
        if (!prev || (rt === '4K' && prev !== '4K') || (rt === '1080P' && prev === 'OTHER')) {
          epRes.set(ep, rt)
        }
      }
    }
  }

  const epStates = new Map<number, EpGridState>()
  const missingEps: number[] = []
  let availableMissingCount = 0
  let primaryCount = 0
  let fallbackCount = 0
  const resBreakdown = { k4: 0, p1080: 0, other: 0 }

  for (let ep = wantLo; ep <= wantHi; ep++) {
    if (primarySet.has(ep)) {
      epStates.set(ep, 'primary')
      primaryCount++
    } else if (fallbackSet.has(ep)) {
      epStates.set(ep, 'fallback')
      fallbackCount++
    } else if (availableSet.has(ep)) {
      epStates.set(ep, 'available')
      missingEps.push(ep)
      availableMissingCount++
    } else {
      epStates.set(ep, 'none')
      missingEps.push(ep)
    }
    const rt = epRes.get(ep)
    if (rt === '4K') resBreakdown.k4++
    else if (rt === '1080P') resBreakdown.p1080++
    else if (rt === 'OTHER') resBreakdown.other++
  }

  return {
    totalWant,
    coveredCount: primaryCount + fallbackCount,
    primaryCount,
    fallbackCount,
    missingEps,
    missingText: formatEpRanges(missingEps),
    availableMissingCount,
    totalBytes,
    epStates,
    resBreakdown,
  }
}
