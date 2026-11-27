import { create } from 'zustand'

interface AppState {
  downloadsOpen: boolean
  setDownloadsOpen: (open: boolean) => void
  toggleDownloads: () => void
  globalQuery: string
  setGlobalQuery: (q: string) => void
}

export const useAppStore = create<AppState>((set) => ({
  downloadsOpen: false,
  setDownloadsOpen: (open) => set({ downloadsOpen: open }),
  toggleDownloads: () => set((s) => ({ downloadsOpen: !s.downloadsOpen })),
  globalQuery: '',
  setGlobalQuery: (q) => set({ globalQuery: q }),
}))
