/**
 * Core HTTP transport & auth helpers for Cinema Hub API client.
 * Shared across domain API modules (`cards.ts`, `qbImport.ts`, `api.ts`).
 */

const LS_BASE = 'finder.v2.baseUrl'
const LS_TOKEN = 'finder.v2.token'

export function getApiBase(): string {
  try {
    return (localStorage.getItem(LS_BASE) || '').replace(/\/+$/, '')
  } catch {
    return ''
  }
}

export function setApiBase(url: string) {
  try {
    const clean = url.trim().replace(/\/+$/, '')
    if (clean) localStorage.setItem(LS_BASE, clean)
    else localStorage.removeItem(LS_BASE)
  } catch {
    // ignore
  }
}

export function getAuthToken(): string {
  try {
    return localStorage.getItem(LS_TOKEN) || ''
  } catch {
    return ''
  }
}

export function apiUrl(path: string): string {
  const base = getApiBase()
  const p = path.startsWith('/') ? path : `/${path}`
  return `${base}${p}`
}

export class ApiError extends Error {
  status: number
  data: unknown
  constructor(message: string, status: number, data?: unknown) {
    super(message)
    this.status = status
    this.data = data
  }
}

export async function apiFetch<T = unknown>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  const tok = getAuthToken()
  if (tok && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${tok}`)
  }

  const res = await fetch(apiUrl(path), {
    credentials: 'same-origin',
    ...init,
    headers,
  })

  if (res.status === 401) {
    // Redirect to existing server login page on Web
    if (!getApiBase() && typeof window !== 'undefined') {
      window.location.href = '/login'
    }
    throw new ApiError('未登录或登录已过期', 401)
  }

  const ct = res.headers.get('content-type') || ''
  let data: unknown
  if (res.status === 204) {
    data = null
  } else if (ct.includes('application/json')) {
    const raw = await res.text()
    try {
      data = raw ? JSON.parse(raw) : null
    } catch {
      throw new ApiError(`响应 JSON 解析失败 (${res.status})`, res.status, raw)
    }
  } else {
    data = await res.text()
  }

  if (!res.ok) {
    let msg = `请求失败 (${res.status})`
    if (typeof data === 'object' && data) {
      const obj = data as { error?: unknown; msg?: unknown; message?: unknown }
      const raw = obj.error || obj.msg || obj.message
      if (raw) msg = String(raw)
    }
    throw new ApiError(msg, res.status, data)
  }

  return data as T
}

export async function apiPost<T = unknown>(
  path: string,
  body?: unknown,
): Promise<T> {
  return apiFetch<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? '{}' : JSON.stringify(body),
  })
}

export async function apiPatch<T = unknown>(
  path: string,
  body?: unknown,
): Promise<T> {
  return apiFetch<T>(path, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? '{}' : JSON.stringify(body),
  })
}

export async function apiDelete<T = unknown>(path: string): Promise<T> {
  return apiFetch<T>(path, { method: 'DELETE' })
}
