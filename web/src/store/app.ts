import { create } from 'zustand'

export interface RatioGuardBlock {
  ratio: number
  minRatio: number
  title?: string
  error?: string
}

interface AppState {
  downloadsOpen: boolean
  setDownloadsOpen: (open: boolean) => void
  toggleDownloads: () => void
  globalQuery: string
  setGlobalQuery: (q: string) => void
  ratioGuardBlock: RatioGuardBlock | null
  setRatioGuardBlock: (b: RatioGuardBlock | null) => void
}

export const useAppStore = create<AppState>((set) => ({
  downloadsOpen: false,
  setDownloadsOpen: (open) => set({ downloadsOpen: open }),
  toggleDownloads: () => set((s) => ({ downloadsOpen: !s.downloadsOpen })),
  globalQuery: '',
  setGlobalQuery: (q) => set({ globalQuery: q }),
  ratioGuardBlock: null,
  setRatioGuardBlock: (b) => set({ ratioGuardBlock: b }),
}))
