import type { SearchRow } from '@/lib/api'
import {
  extractRowResTag,
  facetLabelOf,
  formatEpRanges,
  parseTitleSeasonRange,
  rowMatchesFacet,
} from '@/lib/episodeIntent'

export type SmartPickRes = 'any' | '4K' | '1080P'

export interface SmartPickPrefs {
  res: SmartPickRes
  extras: string[] // built-in ('HDR'|'DV'|'REMUX'|'60fps'|'free'|'sub') or custom ('kw:<label>')
  customTags: string[] // user-defined tag labels persisted in localStorage
  autoPushExact: boolean
  /** Selected source IDs for SmartPick (e.g. ['mteam']); empty array means "all non-adult sources". */
  sources: string[]
}

export interface SmartPickContext {
  title: string
  original?: string
  year?: string
  kind: 'movie' | 'tv'
  season?: number | null
  epRng?: [number, number] | null
}

export type SmartPickTier = 'exact' | 'close' | 'fallback'

export interface SmartPickCandidate {
  row: SearchRow
  rankScore: number
  tier: SmartPickTier
  matchedTags: string[]
  missingTags: string[]
  badgeText: string
  resTag: '4K' | '1080P' | 'OTHER'
  hitEpText?: string
  suspectFake?: boolean
}

const STORAGE_KEY = 'finder.smartPickPrefs.v2'

export const DEFAULT_SMART_PICK_PREFS: SmartPickPrefs = {
  res: 'any',
  extras: ['sub'],
  customTags: [],
  autoPushExact: false,
  sources: ['mteam'],
}

export function customTagId(label: string): string {
  return `kw:${label.trim()}`
}

export function smartTagLabel(id: string): string {
  if (id.startsWith('kw:')) return id.slice(3)
  return facetLabelOf(id)
}

export function loadSmartPickPrefs(): SmartPickPrefs {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null')
    if (raw && typeof raw === 'object') {
      const res: SmartPickRes =
        raw.res === '4K' || raw.res === '1080P' || raw.res === 'any' ? raw.res : 'any'
      const extras = Array.isArray(raw.extras) ? raw.extras.map(String) : ['sub']
      const customTags: string[] = Array.isArray(raw.customTags)
        ? Array.from(new Set<string>(raw.customTags.map((x: unknown) => String(x || '').trim()).filter(Boolean)))
        : []
      const sources: string[] = Array.isArray(raw.sources)
        ? Array.from(new Set<string>(raw.sources.map((x: unknown) => String(x || '').trim()).filter(Boolean)))
        : ['mteam']
      return { res, extras, customTags, autoPushExact: Boolean(raw.autoPushExact), sources }
    }
  } catch {
    // ignore
  }
  return { ...DEFAULT_SMART_PICK_PREFS }
}

export function saveSmartPickPrefs(prefs: SmartPickPrefs): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs))
  } catch {
    // ignore
  }
}

export function activeTagsOfPrefs(prefs: SmartPickPrefs): string[] {
  const out: string[] = []
  if (prefs.res !== 'any') out.push(prefs.res)
  for (const e of prefs.extras) {
    if (!out.includes(e)) out.push(e)
  }
  return out
}

export function smartPickSummaryLabel(prefs: SmartPickPrefs): string {
  const tags = activeTagsOfPrefs(prefs)
  if (!tags.length) return '按做种优先'
  return tags.map(smartTagLabel).join(' · ')
}

function rowMatchesSmartTag(row: SearchRow, tagId: string): boolean {
  if (tagId.startsWith('kw:')) {
    const kw = tagId.slice(3).trim().toLowerCase()
    if (!kw) return true
    const hay = `${row.title || ''} ${row.small_descr || ''} ${row.source || ''}`.toLowerCase()
    return hay.includes(kw)
  }
  return rowMatchesFacet(row, tagId)
}

const JUNK_RE = /\b(?:hdcam|camrip|cam|hdts|telesync|telecine|tsrip|trailer|teaser|sample|ost|soundtrack)\b|枪版|预告片/i
const YEAR_RE = /\b(19[5-9]\d|20[0-3]\d)\b/g
const REMUX_OR_DISC_RE = /\b(?:remux|bdmv|blu-?ray\s*iso|complete\.?uhd|complete\.?bluray)\b/i

const TAG_WEIGHTS: Record<string, number> = {
  '4K': 42,
  '1080P': 42,
  free: 24,
  sub: 22,
  HDR: 16,
  DV: 16,
  REMUX: 16,
  '60fps': 14,
}

function extractYears(title: string): number[] {
  const out: number[] = []
  YEAR_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = YEAR_RE.exec(title)) !== null) {
    out.push(Number(m[1]))
  }
  return out
}

/**
 * Score, filter, deduplicate, and rank the closest Top N candidates for a Discover item.
 * Within the same spec closeness tier, higher seeder counts always rank first.
 */
export function rankSmartPickTop5(
  rows: SearchRow[],
  ctx: SmartPickContext,
  prefs: SmartPickPrefs,
  limit = 5,
): SmartPickCandidate[] {
  if (!rows.length) return []
  const wantTags = activeTagsOfPrefs(prefs)
  const wantYear = ctx.year && /^\d{4}$/.test(ctx.year) ? Number(ctx.year) : null
  const wantRemux = prefs.extras.includes('REMUX')
  const epRng = ctx.kind === 'tv' ? ctx.epRng || null : null

  const scored: SmartPickCandidate[] = []

  for (const r of rows) {
    const title = r.title || ''
    if (!title) continue
    if (JUNK_RE.test(title)) continue
    // Relevance floor: r.score is 0..1; drop unrelated rows (e.g. "Toy Story 5" when searching "复仇者联盟5")
    if (typeof r.score === 'number' && r.score < 0.42) continue

    // Movie year guard: penalize or skip clear year mismatch (> 1 year off)
    let yearAdj = 0
    if (ctx.kind === 'movie' && wantYear != null) {
      const yrs = extractYears(title)
      if (yrs.length > 0) {
        const minDiff = Math.min(...yrs.map((y) => Math.abs(y - wantYear)))
        if (minDiff === 0) yearAdj = 12
        else if (minDiff === 1) yearAdj = 4
        else continue
      }
    }

    // TV season & episode-range scoring
    let seasonAdj = 0
    let hitEpText: string | undefined
    if (ctx.kind === 'tv') {
      if (ctx.season != null && ctx.season > 0) {
        const sr = parseTitleSeasonRange(title, r.season)
        if (sr) {
          if (ctx.season >= sr.sLo && ctx.season <= sr.sHi) {
            seasonAdj += sr.sLo === sr.sHi ? 22 : 14
          } else if (!(epRng && epRng[0] >= 100)) {
            seasonAdj -= 45
          }
        }
      }

      if (epRng) {
        const [wantLo, wantHi] = epRng
        const wantSpan = wantHi - wantLo + 1
        const a = r.hit_lo ?? r.ep_start
        const b = r.hit_hi ?? r.ep_end ?? a
        if (a != null && b != null) {
          const ovLo = Math.max(wantLo, a)
          const ovHi = Math.min(wantHi, b)
          if (ovLo <= ovHi) {
            const cov = ovHi - ovLo + 1
            const ratio = cov / Math.max(1, wantSpan)
            seasonAdj += ratio >= 1 ? 48 : 22 + ratio * 20
            hitEpText = ovLo === ovHi ? `含 E${ovLo}` : `含 E${ovLo}–${ovHi}`
          } else {
            seasonAdj -= 55 // Episode numbers present but do NOT overlap target range
          }
        } else {
          // Full season pack without explicit ep numbers may contain the target episode
          seasonAdj += 4
        }
      } else {
        // Default "全集 / 整季" mode: prefer full season pack over single episode
        const isSingleEp = r.ep_start != null && (r.ep_end == null || r.ep_end === r.ep_start)
        if (!isSingleEp) seasonAdj += 12
      }
    }

    const matchedTags: string[] = []
    const missingTags: string[] = []
    let tagScore = 0
    for (const tag of wantTags) {
      if (rowMatchesSmartTag(r, tag)) {
        matchedTags.push(tag)
        tagScore += TAG_WEIGHTS[tag] || 18
      } else {
        missingTags.push(tag)
      }
    }

    const resTag = extractRowResTag(r)
    const resMatched = prefs.res === 'any' || matchedTags.includes(prefs.res)

    let tier: SmartPickTier
    let badgeText: string
    if (wantTags.length === 0) {
      tier = 'exact'
      badgeText = resTag !== 'OTHER' ? `做种优选 · ${resTag}` : '做种优选'
    } else if (missingTags.length === 0) {
      tier = 'exact'
      badgeText = '完美匹配'
    } else if (resMatched) {
      tier = 'close'
      badgeText = `缺 ${missingTags.map(smartTagLabel).join('·')}`
    } else {
      tier = 'fallback'
      const resHint = resTag !== 'OTHER' ? `仅 ${resTag}` : '非目标分辨率'
      const otherMiss = missingTags.filter((t) => t !== '4K' && t !== '1080P')
      badgeText =
        otherMiss.length > 0
          ? `${resHint} · 缺${otherMiss.map(smartTagLabel).join('·')}`
          : resHint
    }

    // Seeders priority: strong logarithmic boost + dead-torrent penalty
    const seeders = Number(r.seeders || 0)
    const seederScore = seeders <= 0 ? -65 : Math.log10(seeders + 1) * 20

    // Mild oversized-remux guard when user did NOT request REMUX + fake-torrent size sanity check
    const sizeGb = Number(r.size_bytes || 0) / 1_073_741_824
    const isRemuxOrDisc = REMUX_OR_DISC_RE.test(title)
    const suspectFake =
      ctx.kind === 'movie' &&
      sizeGb > 0 &&
      ((isRemuxOrDisc && sizeGb < 12) || (resTag === '4K' && sizeGb < 3))

    let sizeAdj = 0
    if (suspectFake) {
      sizeAdj = -80
      tier = 'fallback'
      badgeText = '疑似假种'
    } else if (!wantRemux && ctx.kind === 'movie' && sizeGb > 65 && isRemuxOrDisc) {
      sizeAdj = -10
    } else if (ctx.kind === 'movie' && sizeGb > 0 && sizeGb < 0.6) {
      sizeAdj = -20
    }

    const relScore = Math.min(25, Math.max(0, Number(r.score || 0) * 25))
    const rankScore = tagScore + seederScore + yearAdj + seasonAdj + sizeAdj + relScore

    scored.push({
      row: r,
      rankScore,
      tier,
      matchedTags,
      missingTags,
      badgeText,
      resTag,
      hitEpText,
      suspectFake,
    })
  }

  scored.sort(
    (a, b) =>
      b.rankScore - a.rankScore ||
      (b.row.seeders || 0) - (a.row.seeders || 0) ||
      (b.row.score || 0) - (a.row.score || 0),
  )

  const picked: SmartPickCandidate[] = []
  const seenKeys = new Set<string>()
  const isDup = (c: SmartPickCandidate): boolean => {
    const h = (c.row.info_hash || '').trim().toLowerCase()
    if (h && seenKeys.has(`h:${h}`)) return true
    const u = (c.row.url || '').trim()
    if (u && seenKeys.has(`u:${u}`)) return true
    const sz = Number(c.row.size_bytes || 0)
    if (sz > 100_000_000) {
      for (const p of picked) {
        const psz = Number(p.row.size_bytes || 0)
        if (
          psz > 100_000_000 &&
          p.resTag === c.resTag &&
          Boolean(p.row.free) === Boolean(c.row.free) &&
          Math.abs(sz - psz) / Math.max(sz, psz) < 0.01
        ) {
          return true
        }
      }
    }
    return false
  }

  const markSeen = (c: SmartPickCandidate) => {
    const h = (c.row.info_hash || '').trim().toLowerCase()
    if (h) seenKeys.add(`h:${h}`)
    const u = (c.row.url || '').trim()
    if (u) seenKeys.add(`u:${u}`)
  }

  for (const c of scored) {
    if (picked.length >= limit) break
    if (isDup(c)) continue
    if (
      limit >= 5 &&
      picked.length === limit - 1 &&
      picked.every((p) => p.tier !== 'exact' && p.resTag === picked[0].resTag)
    ) {
      const alt = scored.find(
        (x) =>
          !isDup(x) &&
          x.resTag !== picked[0].resTag &&
          (x.row.seeders || 0) > 0 &&
          (x.matchedTags.includes('free') || x.matchedTags.includes('sub')),
      )
      if (alt) {
        picked.push(alt)
        markSeen(alt)
        break
      }
    }
    picked.push(c)
    markSeen(c)
  }

  return picked
}

export interface TvFullCoverCombo {
  rows: SearchRow[]
  coveredEps: number
  rangeText: string
  totalBytes: number
  packCount: number
  singleCount: number
}

/**
 * Build a deduplicated minimal set-cover combo covering ALL available episodes
 * of a TV show (e.g. E01-E146 full pack + E147..E169 latest singles, ZERO duplicates).
 * Respects user's spec preferences first, then fills any remaining episodes with best seeders.
 */
export function buildTvFullCoverCombo(
  rows: SearchRow[],
  ctx: SmartPickContext,
  prefs: SmartPickPrefs,
): TvFullCoverCombo | null {
  if (ctx.kind !== 'tv' || !rows.length) return null
  const wantTags = activeTagsOfPrefs(prefs)
  const epRng = ctx.epRng || null

  type Item = {
    row: SearchRow
    lo: number
    hi: number
    span: number
    tagHits: number
    seeders: number
    score: number
  }
  const cands: Item[] = []

  for (const r of rows) {
    const title = r.title || ''
    if (!title || JUNK_RE.test(title)) continue
    if (ctx.season != null && ctx.season > 0) {
      const sr = parseTitleSeasonRange(title, r.season)
      if (sr && !(ctx.season >= sr.sLo && ctx.season <= sr.sHi)) {
        if (!(epRng && epRng[0] >= 100)) continue
      }
    }
    const a = r.hit_lo ?? r.ep_start
    const b = r.hit_hi ?? r.ep_end ?? a
    if (a == null || b == null || b < a || b - a > 2000) continue
    let lo = a
    let hi = b
    if (epRng) {
      lo = Math.max(epRng[0], a)
      hi = Math.min(epRng[1], b)
      if (lo > hi) continue
    }
    let tagHits = 0
    for (const tag of wantTags) {
      if (rowMatchesSmartTag(r, tag)) tagHits++
    }
    cands.push({
      row: r,
      lo,
      hi,
      span: hi - lo + 1,
      tagHits,
      seeders: Number(r.seeders || 0),
      score: Number(r.score || 0),
    })
  }

  if (!cands.length) return null

  // Rank: active seeders > matched spec tags > larger pack span > seeders > relevance score
  cands.sort((x, y) => {
    const xAlive = x.seeders > 0 ? 1 : 0
    const yAlive = y.seeders > 0 ? 1 : 0
    if (yAlive !== xAlive) return yAlive - xAlive
    if (y.tagHits !== x.tagHits) return y.tagHits - x.tagHits
    if (y.span !== x.span) return y.span - x.span
    if (y.seeders !== x.seeders) return y.seeders - x.seeders
    return y.score - x.score
  })

  const covered = new Set<number>()
  const picked: SearchRow[] = []
  let totalBytes = 0
  let packCount = 0
  let singleCount = 0

  for (const item of cands) {
    let addsNew = false
    for (let ep = item.lo; ep <= item.hi; ep++) {
      if (!covered.has(ep)) {
        addsNew = true
        break
      }
    }
    if (!addsNew) continue
    picked.push(item.row)
    totalBytes += Number(item.row.size_bytes || 0)
    if (item.span > 1) packCount++
    else singleCount++
    for (let ep = item.lo; ep <= item.hi; ep++) covered.add(ep)
  }

  if (!picked.length) return null
  return {
    rows: picked,
    coveredEps: covered.size,
    rangeText: formatEpRanges(Array.from(covered), 4),
    totalBytes,
    packCount,
    singleCount,
  }
}
