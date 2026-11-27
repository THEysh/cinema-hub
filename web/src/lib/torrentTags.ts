export interface ParsedTorrentTags {
  res?: '4K' | '1080p' | '720p'
  hdr?: 'DV' | 'HDR10+' | 'HDR'
  codec?: 'HEVC' | 'AV1' | 'AVC'
  bit10?: boolean
  source?: 'REMUX' | 'BluRay' | 'WEB-DL'
  audio?: 'Atmos' | 'TrueHD' | 'DTS-HD'
}

export function parseTorrentTags(title: string): ParsedTorrentTags {
  const t = title || ''
  const tags: ParsedTorrentTags = {}

  if (/\b(2160p|4k|uhd)\b/i.test(t)) tags.res = '4K'
  else if (/\b1080[pi]\b/i.test(t)) tags.res = '1080p'
  else if (/\b720p\b/i.test(t)) tags.res = '720p'

  if (/\b(dovi|dolby[\s._-]*vision|dv)\b/i.test(t)) tags.hdr = 'DV'
  else if (/hdr10\+/i.test(t)) tags.hdr = 'HDR10+'
  else if (/\bhdr(10|[\s._-]*vivid)?\b/i.test(t)) tags.hdr = 'HDR'

  if (/\b(hevc|h\.?265|x265)\b/i.test(t)) tags.codec = 'HEVC'
  else if (/\bav1\b/i.test(t)) tags.codec = 'AV1'
  else if (/\b(h\.?264|x264|avc)\b/i.test(t)) tags.codec = 'AVC'

  if (/\b10[\s._-]*bit\b/i.test(t)) tags.bit10 = true

  if (/\bremux\b/i.test(t)) tags.source = 'REMUX'
  else if (/\b(blu-?ray|bdrip|bdmv)\b/i.test(t)) tags.source = 'BluRay'
  else if (/\b(web-?dl|webrip)\b/i.test(t)) tags.source = 'WEB-DL'

  if (/\batmos\b/i.test(t)) tags.audio = 'Atmos'
  else if (/\btruehd\b/i.test(t)) tags.audio = 'TrueHD'
  else if (/\bdts[\s._-]*hd\b/i.test(t)) tags.audio = 'DTS-HD'

  return tags
}
