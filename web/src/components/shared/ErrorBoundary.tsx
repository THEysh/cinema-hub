import { Component, lazy, type ComponentType, type ErrorInfo, type ReactNode } from 'react'
import { AlertTriangle, RefreshCw, RotateCcw } from 'lucide-react'
import { Button } from '@/components/ui/button'

const CHUNK_RELOAD_KEY = 'cinema-hub:chunk-reload-ts'
const CHUNK_RELOAD_COOLDOWN_MS = 15_000

export function isChunkLoadError(err: unknown): boolean {
  const msg = String((err as Error)?.message || err || '')
  return (
    /Failed to fetch dynamically imported module/i.test(msg) ||
    /Importing a module script failed/i.test(msg) ||
    /Loading chunk [\w-]+ failed/i.test(msg) ||
    /ChunkLoadError/i.test(msg) ||
    /error loading dynamically imported module/i.test(msg)
  )
}

/**
 * Trigger at most one hard reload within 15s when stale hashed JS chunks 404
 * after a server upgrade (prevents infinite reload loops when offline).
 */
export function reloadOnceForStaleChunk(): boolean {
  try {
    const now = Date.now()
    const prev = Number(sessionStorage.getItem(CHUNK_RELOAD_KEY) || '0')
    if (now - prev < CHUNK_RELOAD_COOLDOWN_MS) {
      return false
    }
    sessionStorage.setItem(CHUNK_RELOAD_KEY, String(now))
    window.location.reload()
    return true
  } catch {
    return false
  }
}

/**
 * Drop-in replacement for React.lazy() that transparently recovers from stale
 * Vite chunk hashes after a version update instead of crashing to a blank screen.
 */
export function lazyWithRetry<T extends ComponentType<any>>(
  factory: () => Promise<{ default: T }>,
) {
  return lazy(async () => {
    try {
      return await factory()
    } catch (err) {
      if (isChunkLoadError(err) && reloadOnceForStaleChunk()) {
        // Keep Suspense fallback visible while browser reloads
        return await new Promise<{ default: T }>(() => {})
      }
      throw err
    }
  })
}

interface ErrorBoundaryProps {
  children: ReactNode
  resetKey?: string
  compact?: boolean
}

interface ErrorBoundaryState {
  error: Error | null
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    if (isChunkLoadError(error)) {
      reloadOnceForStaleChunk()
    }
    console.error('[CinemaHub ErrorBoundary]', error, info.componentStack)
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null })
    }
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    const stale = isChunkLoadError(error)
    return (
      <div
        className={
          this.props.compact
            ? 'mx-auto my-10 max-w-lg rounded-2xl border border-white/[0.1] bg-[#111520]/95 p-6 text-center shadow-2xl'
            : 'flex min-h-dvh items-center justify-center bg-[#090B10] p-4'
        }
      >
        <div
          className={
            this.props.compact
              ? 'space-y-4'
              : 'w-full max-w-md space-y-4 rounded-2xl border border-white/[0.1] bg-[#111520] p-6 text-center shadow-2xl'
          }
        >
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl border border-amber-500/30 bg-amber-500/10 text-amber-400">
            <AlertTriangle className="h-6 w-6" />
          </div>
          <div className="space-y-1.5">
            <h2 className="text-base font-semibold text-white">
              {stale ? '检测到服务端已更新版本' : '页面渲染遇到异常'}
            </h2>
            <p className="text-xs leading-relaxed text-slate-400">
              {stale
                ? '旧页面的脚本缓存已过期，点击下方刷新即可立即加载最新版本。'
                : '可能是网络瞬断或缓存状态过期引起，重试或刷新页面即可恢复。'}
            </p>
          </div>
          {error.message && (
            <pre className="max-h-24 overflow-auto rounded-xl border border-white/[0.06] bg-black/35 px-3 py-2 text-left font-mono text-[11px] text-slate-400 whitespace-pre-wrap break-all">
              {error.message}
            </pre>
          )}
          <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
            {this.props.compact && !stale && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => this.setState({ error: null })}
              >
                <RotateCcw className="h-3.5 w-3.5" />
                重试当前页
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              onClick={() => window.location.reload()}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              立即刷新页面
            </Button>
          </div>
        </div>
      </div>
    )
  }
}
