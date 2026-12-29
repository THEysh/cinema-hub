import { HashRouter, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Toaster } from 'sonner'
import { AppShell } from '@/components/layout/AppShell'
import { ErrorBoundary, lazyWithRetry } from '@/components/shared/ErrorBoundary'
import { PushQueuePanel } from '@/components/shared/PushQueuePanel'
import { TierProvider } from '@/components/shared/TierProvider'
import { OwnedStatusProvider } from '@/lib/ownedStatus'

const DiscoverPage = lazyWithRetry(() => import('@/pages/DiscoverPage').then((m) => ({ default: m.DiscoverPage })))
const SearchPage = lazyWithRetry(() => import('@/pages/SearchPage').then((m) => ({ default: m.SearchPage })))
const SubscriptionsPage = lazyWithRetry(() =>
  import('@/pages/SubscriptionsPage').then((m) => ({ default: m.SubscriptionsPage })),
)
const LibraryPage = lazyWithRetry(() => import('@/pages/LibraryPage').then((m) => ({ default: m.LibraryPage })))
const StreamPage = lazyWithRetry(() => import('@/pages/StreamPage').then((m) => ({ default: m.StreamPage })))
const AdminPage = lazyWithRetry(() => import('@/pages/AdminPage').then((m) => ({ default: m.AdminPage })))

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
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <TierProvider>
          <OwnedStatusProvider>
            <HashRouter>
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
            </HashRouter>
            <PushQueuePanel />
          </OwnedStatusProvider>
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
    </ErrorBoundary>
  )
}
export default App
