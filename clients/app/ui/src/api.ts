// The only place the webview talks to Rust. The capability file allows
// exactly these commands and the two event listeners; nothing else.
import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'
import type { AppEntry, AppError, Boot, BrainStatus, OverlayModel, TaskInfo } from './types'

export const api = {
  boot: (locale: string) => invoke<Boot>('boot', { locale }),
  ask: (text: string, mode: string, appName?: string | null) =>
    invoke<number>('ask', { text, mode, appName: appName ?? null }),
  listApps: () => invoke<AppEntry[]>('list_apps'),
  confirmAnswer: (confirmId: string, approved: boolean) => invoke<void>('confirm_answer', { confirmId, approved }),
  overlayModel: () => invoke<OverlayModel>('overlay_model'),
  stopTask: (id: number) => invoke<boolean>('stop_task', { id }),
  listTasks: () => invoke<TaskInfo[]>('list_tasks'),
  brainStatus: (retry: boolean) => invoke<BrainStatus>('brain_status', { retry }),
  keyStatus: () => invoke<Record<string, boolean>>('key_status'),
  keySet: (name: string, value: string) => invoke<void>('key_set', { name, value }),
  keyRemove: (name: string) => invoke<void>('key_remove', { name }),
  onTask: (f: (t: TaskInfo) => void): Promise<UnlistenFn> => listen<TaskInfo>('task-changed', (e) => f(e.payload)),
  onOverlay: (f: (m: OverlayModel) => void): Promise<UnlistenFn> =>
    listen<OverlayModel>('overlay-model', (e) => f(e.payload)),
  onBrain: (f: (s: BrainStatus) => void): Promise<UnlistenFn> =>
    listen<BrainStatus>('brain-status', (e) => f(e.payload)),
}

export type Api = typeof api

export function asAppError(e: unknown): AppError {
  if (e && typeof e === 'object' && 'code' in e) return e as AppError
  return { code: 'generic', detail: typeof e === 'string' ? e : null }
}
