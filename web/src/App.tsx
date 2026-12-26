import { lazy, Suspense } from 'react'
import { HashRouter, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { Toaster } from 'sonner'
import { AppShell } from '@/components/layout/AppShell'
import { PushQueuePanel } from '@/components/shared/PushQueuePanel'
import { TierProvider } from '@/components/shared/TierProvider'

const DiscoverPage = lazy(() => import('@/pages/DiscoverPage').then((m) => ({ default: m.DiscoverPage })))
const SearchPage = lazy(() => import('@/pages/SearchPage').then((m) => ({ default: m.SearchPage })))
const SubscriptionsPage = lazy(() =>
  import('@/pages/SubscriptionsPage').then((m) => ({ default: m.SubscriptionsPage })),
)
const LibraryPage = lazy(() => import('@/pages/LibraryPage').then((m) => ({ default: m.LibraryPage })))
const StreamPage = lazy(() => import('@/pages/StreamPage').then((m) => ({ default: m.StreamPage })))
const AdminPage = lazy(() => import('@/pages/AdminPage').then((m) => ({ default: m.AdminPage })))

function RouteFallback() {
  return (
    <div className="flex items-center justify-center gap-2 py-20 text-xs text-slate-400">
      <Loader2 className="h-4 w-4 animate-spin text-blue-400" />
      正在加载页面…
    </div>
  )
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
})

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <TierProvider>
        <HashRouter>
          <Suspense fallback={<RouteFallback />}>
            <Routes>
              <Route element={<AppShell />}>
                <Route index element={<Navigate to="/discover" replace />} />
                <Route path="/discover" element={<DiscoverPage />} />
                <Route path="/search" element={<SearchPage />} />
                <Route path="/subscriptions" element={<SubscriptionsPage />} />
                <Route path="/library" element={<LibraryPage />} />
                <Route path="/stream" element={<StreamPage />} />
                <Route path="/admin" element={<AdminPage />} />
                <Route path="*" element={<Navigate to="/discover" replace />} />
              </Route>
            </Routes>
          </Suspense>
        </HashRouter>
        <PushQueuePanel />
      </TierProvider>
      <Toaster
        theme="dark"
        position="bottom-right"
        toastOptions={{
          style: {
            background: '#151A28',
            border: '1px solid rgba(255,255,255,0.1)',
            color: '#EEF2F9',
          },
        }}
      />
    </QueryClientProvider>
  )
}
export default App
