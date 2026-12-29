import { createContext, createElement, useCallback, useContext, useMemo, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type JobItem, type MetaItem, type SearchRow } from '@/lib/api'
import { useTier } from '@/components/shared/TierProvider'

export type OwnedKind =
  | 'downloading'
  | 'seeding'
  | 'in_lib'
  | 'missing_ep'
  | 'missing_season'
  | 'brushing'

export interface OwnedBadgeInfo {
  kind: OwnedKind
  label: string
  detail?: string
  exactSeed?: boolean
  progress?: number
}

export interface GroupOwnedInfo {
  libBadge?: { kind: 'in_lib' | 'missing_season'; label: string; detail?: string }
  seedBadge?: { kind: 'downloading' | 'seeding'; label: string; detail?: string }
}

const VIDEO_EXT_RE = /\.(?:mp4|mkv|avi|wmv|mov|ts|m2ts|flv|iso|rmvb|webm)$/i
const FC2_RE = /\bFC2[-_ ]?PPV[-_ ]?(\d{6,8})\b/i
const SITE_PREFIX_RE = /[a-z0-9.-]+\.(?:com|net|org|tv|cc|me|xyz|club|site|la|io)@/gi
const SUFFIX_RE = /(?:[-_ ](?:C|UC|U|4K|HD|FHD|CH|LEAK|LEAKED|UNCENSORED))+$/i
const DATED_RE = /^([A-Z0-9]{2,10})-(\d{6})-(\d{1,4})$/
const NORMAL_RE = /^([A-Z]{2,6})-?(\d{2,6})$/
const HYPHEN_CODE_RE = /(?<![A-Z0-9])([A-Z]{2,6})-(\d{2,5})(?![0-9])/g
const BAD_PREFIX = new Set([
  'HD', 'SD', 'BD', 'DVD', 'FHD', 'UHD', 'DL', 'ISO', 'VR', 'MKV', 'MP4',
  'HDR', 'SDR', 'DV', 'EP', 'OVA', 'OAD', 'SP', 'VOL', 'CH', 'PT',
  'DD', 'DDP', 'AAC', 'DTS', 'AC', 'FLAC', 'FPS', 'AVC', 'HEVC',
  'AV', 'VP', 'CD', 'DISC', 'PART', 'VER', 'REV', 'NO', 'ID',
  'TV', 'WEB', 'CAM', 'TS', 'TC', 'SCR', 'MP', 'RM', 'WMV', 'AVI', 'FLV', 'MOV',
])
const BTIH_RE = /xt=urn:btih:([0-9a-fA-F]{40}|[A-Z2-7]{32})/i
const MTEAM_URL_RE = /^mteam:(\d+)$/i
const RANGE_RE = /\b(\d{1,4})\s*[-–~]\s*(\d{1,4})\b/g

/**
 * Mirrors backend jav_meta.extract_code() for instant 0ms client-side matching.
 */
export function extractJavCode(text?: string | null): string | null {
  if (!text) return null
  let s = String(text).trim().replace(VIDEO_EXT_RE, '')
  const mFc2 = FC2_RE.exec(s)
  if (mFc2) return `FC2-PPV-${mFc2[1]}`

  s = s.replace(SITE_PREFIX_RE, ' ')
  s = s.replace(/[【】[\]()（）《》@]/g, ' ')
  const sTok = s.replace(/[._/]/g, '-')
  for (const rawTok of sTok.split(/\s+/)) {
    if (!rawTok) continue
    const tok = rawTok.toUpperCase().replace(SUFFIX_RE, '')
    const mDated = DATED_RE.exec(tok)
    if (mDated && /[A-Z]/.test(mDated[1])) {
      return `${mDated[1]}-${mDated[2]}-${mDated[3]}`
    }
    const mNorm = NORMAL_RE.exec(tok)
    if (mNorm) {
      const [, letters, digits] = mNorm
      if (!BAD_PREFIX.has(letters)) return `${letters}-${digits}`
    }
  }

  const upper = s.replace(/[._/]/g, ' ').toUpperCase()
  HYPHEN_CODE_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = HYPHEN_CODE_RE.exec(upper)) !== null) {
    const [, letters, digits] = m
    if (!BAD_PREFIX.has(letters)) return `${letters}-${digits}`
  }
  return null
}

function normTitle(s?: string | null): string {
  return String(s || '')
    .trim()
    .toLowerCase()
    .replace(/\s+/g, ' ')
}

function extractRanges(text: string): string[] {
  const out: string[] = []
  RANGE_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = RANGE_RE.exec(text)) !== null) {
    out.push(`${Number(m[1])}-${Number(m[2])}`)
  }
  return out
}

function extractRowHash(row: Partial<SearchRow>): string {
  const ih = String(row.info_hash || '').trim().toLowerCase()
  if (/^[0-9a-f]{40}$/.test(ih)) return ih
  const u = String(row.url || '')
  const m = BTIH_RE.exec(u)
  if (m && /^[0-9a-f]{40}$/i.test(m[1])) return m[1].toLowerCase()
  return ''
}

function extractSiteKey(row: Partial<SearchRow>): string {
  const k = String(row.key || '').trim().toLowerCase()
  if (k) return k
  const u = String(row.url || '').trim()
  const m = MTEAM_URL_RE.exec(u)
  if (m) return `mt:${m[1]}`
  return ''
}

function jobToBadge(j: JobItem, exactSeed = true): OwnedBadgeInfo {
  const cat = String(j.category || '').toLowerCase()
  if (cat === 'brush' || cat.startsWith('brush/')) {
    return { kind: 'brushing', label: '刷流中', detail: `刷流临时任务：${j.name}`, exactSeed }
  }
  const rawProg = typeof j.progress === 'number' ? j.progress : 0
  const pctNum = rawProg > 1 ? rawProg : rawProg * 100
  const isDone = Boolean(j.done) || pctNum >= 99.9 || /做种|seeding|up/i.test(String(j.state || ''))
  if (isDone) {
    return {
      kind: 'seeding',
      label: exactSeed ? '本种做种中' : '做种中',
      detail: `qB 正在做种：${j.name}`,
      exactSeed,
      progress: 100,
    }
  }
  const pct = Math.max(0, Math.min(99, Math.round(pctNum)))
  const raw = String(j.raw_state || j.state || '')
  const label =
    /queued|排队/i.test(raw) && pct === 0
      ? exactSeed
        ? '本种排队中'
        : '排队中'
      : exactSeed
        ? `本种下载中 ${pct}%`
        : `下载中 ${pct}%`
  return { kind: 'downloading', label, detail: `qB 下载任务：${j.name}`, exactSeed, progress: pct }
}

const KIND_PRIORITY: Record<OwnedKind, number> = {
  downloading: 6,
  seeding: 5,
  missing_ep: 4,
  missing_season: 3,
  in_lib: 2,
  brushing: 1,
}

function pickHigher(a: OwnedBadgeInfo | undefined, b: OwnedBadgeInfo): OwnedBadgeInfo {
  if (!a) return b
  if (b.exactSeed && !a.exactSeed && (b.kind === 'downloading' || b.kind === 'seeding')) return b
  if (a.exactSeed && !b.exactSeed && (a.kind === 'downloading' || a.kind === 'seeding')) return a
  return KIND_PRIORITY[b.kind] > KIND_PRIORITY[a.kind] ? b : a
}

export interface OwnedStatusApi {
  matchTorrent: (rowOrTitle: string | Partial<SearchRow>, meta?: Partial<MetaItem> | null) => OwnedBadgeInfo | null
  matchGroup: (
    rows: SearchRow[],
    repMeta?: Partial<MetaItem> | null,
    season?: number | null,
  ) => GroupOwnedInfo
  matchMedia: (
    tmdbId?: number | string | null,
    kind?: string | null,
    inLibFlag?: boolean,
  ) => OwnedBadgeInfo | null
}

const OwnedStatusContext = createContext<OwnedStatusApi | null>(null)

function useOwnedStatusStore(): OwnedStatusApi {
  const { adultAllowed } = useTier()
  const jobsQ = useQuery({
    queryKey: ['jobs'],
    queryFn: api.jobs,
    staleTime: 10_000,
  })
  const mapQ = useQuery({
    queryKey: ['owned-map'],
    queryFn: api.ownedMap,
    staleTime: 60_000,
  })
  const libQ = useQuery({
    queryKey: ['library'],
    queryFn: api.library,
    staleTime: 180_000,
  })
  const adultQ = useQuery({
    queryKey: ['adult-movies'],
    queryFn: api.adultMovies,
    enabled: adultAllowed,
    staleTime: 180_000,
  })

  const index = useMemo(() => {
    const qbByHash = new Map<string, OwnedBadgeInfo>()
    const qbByExactSize = new Map<number, OwnedBadgeInfo>()
    const qbByTitle = new Map<string, OwnedBadgeInfo>()
    const qbByJav = new Map<string, OwnedBadgeInfo>()
    const qbList: Array<{
      name: string
      nameLower: string
      sizeBytes: number
      subNames: string[]
      subRanges: Set<string>
      badge: OwnedBadgeInfo
    }> = []

    for (const j of jobsQ.data?.jobs || []) {
      const exactBadge = jobToBadge(j, true)
      const softBadge = jobToBadge(j, false)
      const h = String(j.hash || '').trim().toLowerCase()
      if (h) qbByHash.set(h, pickHigher(qbByHash.get(h), exactBadge))

      const sz = Number(j.size_bytes || 0)
      // > 10 MB exact byte-length fingerprint (M-Team API size_bytes == qB torrent size byte-for-byte!)
      if (sz > 10_000_000) {
        qbByExactSize.set(sz, pickHigher(qbByExactSize.get(sz), exactBadge))
      }

      const nt = normTitle(j.name)
      if (nt) qbByTitle.set(nt, pickHigher(qbByTitle.get(nt), exactBadge))

      const code = extractJavCode(j.name)
      if (code) qbByJav.set(code, pickHigher(qbByJav.get(code), softBadge))

      const subs = (j.sub_names || []).filter(Boolean)
      const subRanges = new Set<string>()
      for (const sn of subs) {
        for (const rg of extractRanges(sn)) subRanges.add(rg)
      }
      qbList.push({
        name: j.name || '',
        nameLower: nt,
        sizeBytes: sz,
        subNames: subs.map((s) => s.toLowerCase()),
        subRanges,
        badge: exactBadge,
      })
    }

    // Also ingest all completed/seeding torrents from /api/owned/map (since /api/jobs hides seeding items)
    for (const s of mapQ.data?.seeding || []) {
      const h = String(s.hash || '').trim().toLowerCase()
      const exactBadge: OwnedBadgeInfo = {
        kind: 'seeding',
        label: '已在做种',
        detail: `qB 已完成做种：${s.display_name || s.name || h}`,
        exactSeed: true,
      }
      const softBadge: OwnedBadgeInfo = { ...exactBadge, exactSeed: false }
      if (h) qbByHash.set(h, pickHigher(qbByHash.get(h), exactBadge))

      const sz = Number(s.size_bytes || 0)
      if (sz > 10_000_000) {
        qbByExactSize.set(sz, pickHigher(qbByExactSize.get(sz), exactBadge))
      }

      const nt = normTitle(s.name)
      if (nt) qbByTitle.set(nt, pickHigher(qbByTitle.get(nt), exactBadge))

      const code = extractJavCode(s.name) || extractJavCode(s.display_name)
      if (code) qbByJav.set(code, pickHigher(qbByJav.get(code), softBadge))

      const subs = s.display_name && s.display_name !== s.name ? [s.display_name] : []
      const subRanges = new Set<string>()
      for (const rg of extractRanges(s.name || '')) subRanges.add(rg)
      for (const sn of subs) {
        for (const rg of extractRanges(sn)) subRanges.add(rg)
      }
      qbList.push({
        name: s.name || '',
        nameLower: nt,
        sizeBytes: sz,
        subNames: subs.map((x) => x.toLowerCase()),
        subRanges,
        badge: exactBadge,
      })
    }

    const torrentMap = mapQ.data?.map || {}

    const adultByJav = new Map<string, { actor: string; count: number }>()
    for (const m of adultQ.data?.items || []) {
      const code = String(m.code || '').trim().toUpperCase()
      if (!code) continue
      adultByJav.set(code, {
        actor: (m.actresses || [])[0] || '',
        count: (m.videos || []).length || 1,
      })
    }

    const libByTmdb = new Map<
      string,
      { kind: string; title: string; seasons: Map<number, Set<number>>; totalEps: number }
    >()
    for (const g of libQ.data?.groups || []) {
      if (g.tmdb_id && g.tmk) {
        const sMap = new Map<number, Set<number>>()
        for (const s of g.seasons || []) {
          sMap.set(Number(s.season), new Set(s.eps || []))
        }
        if (sMap.size === 0 && (g.eps || []).length > 0) {
          sMap.set(1, new Set(g.eps || []))
        }
        libByTmdb.set(`${g.tmk}:${String(g.tmdb_id)}`, {
          kind: g.tmk,
          title: g.title || '',
          seasons: sMap,
          totalEps: g.n_eps || (g.eps || []).length || 0,
        })
      }
    }

    return { qbByHash, qbByExactSize, qbByTitle, qbByJav, qbList, torrentMap, adultByJav, libByTmdb }
  }, [jobsQ.data, mapQ.data, libQ.data, adultQ.data])

  const matchTorrent = useCallback((
    rowOrTitle: string | Partial<SearchRow>,
    meta?: Partial<MetaItem> | null,
  ): OwnedBadgeInfo | null => {
    const row: Partial<SearchRow> =
      typeof rowOrTitle === 'string' ? { title: rowOrTitle } : rowOrTitle
    const title = row.title || ''
    const smallDescr = row.small_descr || ''
    const sizeBytes = Number(row.size_bytes || 0)

    // --- Layer 1: Exact Seed Match (4 Tiers, 0 extra PT requests) ---
    // L1: info_hash
    const ih = extractRowHash(row)
    if (ih) {
      const hit = index.qbByHash.get(ih)
      if (hit) return hit
    }

    // L2: persisted site_key -> info_hash (e.g. mt:123456)
    const sk = extractSiteKey(row)
    if (sk) {
      const mappedHash = index.torrentMap[sk]
      if (mappedHash) {
        const hit = index.qbByHash.get(mappedHash)
        if (hit) return hit
      }
    }

    // L3: exact byte-length fingerprint (> 10MB, catches ALL historical & external torrents including 水果派 packs!)
    if (sizeBytes > 10_000_000) {
      const szHit = index.qbByExactSize.get(sizeBytes)
      if (szHit) return szHit
    }

    // L4: exact normalized torrent name
    const nt = normTitle(title)
    if (nt) {
      const tHit = index.qbByTitle.get(nt)
      if (tHit) return tHit
    }

    // L4b: smart pack fallback (name + range/subdir + close size)
    if (smallDescr || sizeBytes > 0) {
      const hay = `${title} ${smallDescr}`.toLowerCase()
      const rowRanges = extractRanges(hay)
      for (const q of index.qbList) {
        const nameHit = q.nameLower.length >= 4 && hay.includes(q.nameLower)
        const rangeHit = rowRanges.some((rg) => q.subRanges.has(rg))
        const subHit = q.subNames.some((sn) => sn.length >= 4 && hay.includes(sn))
        const sizeRatio =
          sizeBytes > 50_000_000 && q.sizeBytes > 50_000_000
            ? Math.abs(sizeBytes - q.sizeBytes) / Math.max(sizeBytes, q.sizeBytes)
            : 1
        const sizeClose = sizeRatio <= 0.015
        const sizeVeryClose = sizeRatio <= 0.005
        if ((nameHit && (rangeHit || subHit || sizeClose)) || (rangeHit && sizeVeryClose)) {
          return {
            ...q.badge,
            detail: `${q.badge.detail || q.name}${q.subNames[0] ? ` (${q.subNames[0]})` : ''}`,
          }
        }
      }
    }

    // --- Layer 2: Media / Work Level Match (Movie / TV Season & Episode / Adult JAV) ---
    let best: OwnedBadgeInfo | undefined

    const code = (meta?.jav_code || extractJavCode(title) || '').toUpperCase()
    if (code) {
      const qJav = index.qbByJav.get(code)
      if (qJav) {
        best = pickHigher(best, {
          ...qJav,
          label: qJav.kind === 'downloading' ? `同番号下载中` : `同番号做种中`,
          exactSeed: false,
        })
      }
      const aHit = index.adultByJav.get(code)
      if (aHit) {
        best = pickHigher(best, {
          kind: 'in_lib',
          label: `片库已有 ${code}`,
          detail: aHit.actor ? `成人片库已有 ${code}（${aHit.actor}）` : `成人片库已有 ${code}`,
          exactSeed: false,
        })
      }
    }

    if (meta?.tmdb_id != null) {
      const k = meta.kind === 'tv' || row.season != null ? 'tv' : 'movie'
      const libEntry = index.libByTmdb.get(`${k}:${String(meta.tmdb_id)}`)
      if (libEntry) {
        if (k === 'tv' && row.season != null) {
          const haveEps = libEntry.seasons.get(Number(row.season))
          if (!haveEps || haveEps.size === 0) {
            best = pickHigher(best, {
              kind: 'missing_season',
              label: `片库缺 S${String(row.season).padStart(2, '0')}`,
              detail: `片库有《${libEntry.title}》，但尚未收录第 ${row.season} 季`,
            })
          } else {
            const epLo = row.ep_start
            const epHi = row.ep_end ?? epLo
            let missingCount = 0
            if (epLo != null && epHi != null && epHi >= epLo) {
              const step = epHi - epLo > 200 ? Math.ceil((epHi - epLo) / 200) : 1
              for (let e = epLo; e <= epHi; e += step) {
                if (!haveEps.has(e)) missingCount++
              }
            }
            if (missingCount > 0) {
              best = pickHigher(best, {
                kind: 'missing_ep',
                label: `含缺失集 (${missingCount}${epHi != null && epLo != null && epHi - epLo > 200 ? '+' : ''})`,
                detail: `片库第 ${row.season} 季已有 ${haveEps.size} 集，该种含缺失内容`,
              })
            } else if (epLo == null && haveEps.size < 6) {
              // 全季合集包但片库该季仅有极少集数：提示已有部分，但不误标 in_lib 导致被「只看未下」误藏
              best = pickHigher(best, {
                kind: 'missing_ep',
                label: `库有 S${String(row.season).padStart(2, '0')} (${haveEps.size}集)`,
                detail: `片库第 ${row.season} 季仅收录 ${haveEps.size} 集，合集包可能含缺失集`,
              })
            } else {
              best = pickHigher(best, {
                kind: 'in_lib',
                label: `已有 S${String(row.season).padStart(2, '0')}`,
                detail: `片库已收录《${libEntry.title}》第 ${row.season} 季（${haveEps.size} 集）`,
              })
            }
          }
        } else if (k === 'tv' && row.ep_start != null) {
          // 无季号的剧集/长篇番：在所有已收录季中检查集号是否存在
          const epLo = row.ep_start
          const epHi = row.ep_end ?? epLo
          const allHave = new Set<number>()
          for (const eps of libEntry.seasons.values()) {
            for (const e of eps) allHave.add(e)
          }
          let missingCount = 0
          if (epHi >= epLo) {
            const step = epHi - epLo > 200 ? Math.ceil((epHi - epLo) / 200) : 1
            for (let e = epLo; e <= epHi; e += step) {
              if (!allHave.has(e)) missingCount++
            }
          }
          if (missingCount > 0) {
            best = pickHigher(best, {
              kind: 'missing_ep',
              label: `含缺失集 (${missingCount})`,
              detail: `片库已有《${libEntry.title}》共 ${allHave.size} 集，该种含缺失集`,
            })
          } else {
            best = pickHigher(best, {
              kind: 'in_lib',
              label: '片库已有',
              detail: `片库已收录《${libEntry.title}》对应集数`,
            })
          }
        } else {
          best = pickHigher(best, {
            kind: 'in_lib',
            label: '片库已有',
            detail: `片库已收录《${libEntry.title}》`,
          })
        }
      }
    }

    if (!best && meta?.in_lib) {
      best = { kind: 'in_lib', label: '片库已有' }
    }

    return best || null
  }, [index])

  const matchGroup = useCallback((
    rows: SearchRow[],
    repMeta?: Partial<MetaItem> | null,
    season?: number | null,
  ): GroupOwnedInfo => {
    const out: GroupOwnedInfo = {}

    // 1. Work / Season library status
    if (repMeta?.tmdb_id != null) {
      const k = repMeta.kind === 'tv' || season != null ? 'tv' : 'movie'
      const libEntry = index.libByTmdb.get(`${k}:${String(repMeta.tmdb_id)}`)
      if (libEntry) {
        if (k === 'tv' && season != null) {
          const haveEps = libEntry.seasons.get(Number(season))
          if (haveEps && haveEps.size > 0) {
            out.libBadge = {
              kind: 'in_lib',
              label: `片库已有 · ${haveEps.size} 集`,
              detail: `片库已收录第 ${season} 季共 ${haveEps.size} 集`,
            }
          } else {
            out.libBadge = {
              kind: 'missing_season',
              label: `片库缺第 ${season} 季`,
              detail: `片库有《${libEntry.title}》，但尚未收录第 ${season} 季`,
            }
          }
        } else {
          out.libBadge = { kind: 'in_lib', label: '片库已有' }
        }
      }
    } else if (repMeta?.in_lib) {
      out.libBadge = { kind: 'in_lib', label: '片库已有' }
    }

    // 2. Any exact seed active inside this group
    let dlCnt = 0
    let seedCnt = 0
    for (const r of rows) {
      const st = matchTorrent(r, repMeta)
      if (st?.exactSeed && st.kind === 'downloading') dlCnt++
      else if (st?.exactSeed && st.kind === 'seeding') seedCnt++
    }
    if (dlCnt > 0) {
      out.seedBadge = {
        kind: 'downloading',
        label: dlCnt > 1 ? `${dlCnt} 条下载中` : '本组下载中',
      }
    } else if (seedCnt > 0) {
      out.seedBadge = {
        kind: 'seeding',
        label: seedCnt > 1 ? `${seedCnt} 条做种中` : '本组做种中',
      }
    }

    return out
  }, [index, matchTorrent])

  const matchMedia = useCallback((
    tmdbId?: number | string | null,
    kind?: string | null,
    inLibFlag?: boolean,
  ): OwnedBadgeInfo | null => {
    if (inLibFlag) return { kind: 'in_lib', label: '已在片库' }
    if (tmdbId != null) {
      const k = kind === 'tv' ? 'tv' : 'movie'
      if (index.libByTmdb.has(`${k}:${String(tmdbId)}`)) {
        return { kind: 'in_lib', label: '已在片库' }
      }
    }
    return null
  }, [index])

  return useMemo(() => ({ matchTorrent, matchGroup, matchMedia }), [matchTorrent, matchGroup, matchMedia])
}

export function OwnedStatusProvider({ children }: { children: ReactNode }) {
  const value = useOwnedStatusStore()
  return createElement(OwnedStatusContext.Provider, { value }, children)
}

export function useOwnedStatus(): OwnedStatusApi {
  const ctx = useContext(OwnedStatusContext)
  if (!ctx) {
    throw new Error('useOwnedStatus must be used within OwnedStatusProvider')
  }
  return ctx
}
