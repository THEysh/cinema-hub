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

export interface ApiFetchInit extends RequestInit {
  /** Timeout in milliseconds (default 30000; pass 0 to disable). */
  timeoutMs?: number
}

const DEFAULT_API_TIMEOUT_MS = 30_000

export async function apiFetch<T = unknown>(
  path: string,
  init: ApiFetchInit = {},
): Promise<T> {
  const { timeoutMs = DEFAULT_API_TIMEOUT_MS, signal: userSignal, ...restInit } = init
  const headers = new Headers(restInit.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  const tok = getAuthToken()
  if (tok && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${tok}`)
  }

  let controller: AbortController | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let timedOut = false
  let effectiveSignal: AbortSignal | undefined = userSignal ?? undefined

  if (timeoutMs > 0) {
    controller = new AbortController()
    const onUserAbort = () => controller?.abort()
    if (userSignal) {
      if (userSignal.aborted) {
        controller.abort()
      } else {
        userSignal.addEventListener('abort', onUserAbort, { once: true })
      }
    }
    timer = setTimeout(() => {
      timedOut = true
      controller?.abort()
    }, timeoutMs)
    effectiveSignal = controller.signal
  }

  let res: Response
  try {
    res = await fetch(apiUrl(path), {
      credentials: 'same-origin',
      ...restInit,
      headers,
      signal: effectiveSignal,
    })
  } catch (err) {
    if (timedOut) {
      throw new ApiError('请求超时，请检查网络或稍后重试', 408)
    }
    throw err
  } finally {
    if (timer !== null) clearTimeout(timer)
  }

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
  init: ApiFetchInit = {},
): Promise<T> {
  const headers = new Headers(init.headers)
  if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  return apiFetch<T>(path, {
    ...init,
    method: 'POST',
    headers,
    body: body === undefined ? '{}' : JSON.stringify(body),
  })
}

export async function apiPatch<T = unknown>(
  path: string,
  body?: unknown,
  init: ApiFetchInit = {},
): Promise<T> {
  const headers = new Headers(init.headers)
  if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  return apiFetch<T>(path, {
    ...init,
    method: 'PATCH',
    headers,
    body: body === undefined ? '{}' : JSON.stringify(body),
  })
}

export async function apiDelete<T = unknown>(
  path: string,
  init: ApiFetchInit = {},
): Promise<T> {
  return apiFetch<T>(path, { ...init, method: 'DELETE' })
}
