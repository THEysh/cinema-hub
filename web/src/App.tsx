import { HashRouter, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Toaster } from 'sonner'
import { AppShell } from '@/components/layout/AppShell'
import { PushQueuePanel } from '@/components/shared/PushQueuePanel'
import { DiscoverPage } from '@/pages/DiscoverPage'
import { SearchPage } from '@/pages/SearchPage'
import { SubscriptionsPage } from '@/pages/SubscriptionsPage'
import { LibraryPage } from '@/pages/LibraryPage'
import { AdminPage } from '@/pages/AdminPage'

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
      <HashRouter>
        <Routes>
          <Route element={<AppShell />}>
            <Route index element={<Navigate to="/discover" replace />} />
            <Route path="/discover" element={<DiscoverPage />} />
            <Route path="/search" element={<SearchPage />} />
            <Route path="/subscriptions" element={<SubscriptionsPage />} />
            <Route path="/library" element={<LibraryPage />} />
            <Route path="/admin" element={<AdminPage />} />
            <Route path="*" element={<Navigate to="/discover" replace />} />
          </Route>
        </Routes>
      </HashRouter>
      <PushQueuePanel />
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
