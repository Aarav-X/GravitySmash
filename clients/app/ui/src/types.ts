export type Lang = 'en' | 'nl'
export type ModeName = 'dry-run' | 'background' | 'guide' | 'drive'
export type TaskState = 'running' | 'done' | 'stopped' | 'failed'

export interface TaskInfo {
  id: number
  text: string
  mode: ModeName
  app?: string | null
  state: TaskState
  lines: string[]
  error: string | null
}

export type BrainStatus =
  | { state: 'connected' }
  | { state: 'started' }
  | { state: 'disconnected'; detail: string }
  | { state: 'checking' }

export interface Boot {
  lang: Lang
  fake: boolean
  modes: ModeName[]
  gated: ModeName[]
  backend: string
  brain: BrainStatus
}

/** A refusal from the Rust side: a stable code the UI translates. */
export interface AppError {
  code: 'drive_gated' | 'busy' | 'empty' | 'backend' | 'brain' | 'generic' | 'pick_app' | 'no_apps'
  detail: string | null
}

export interface AppEntry {
  name: string
  pid: number
}

export type CompanionState = 'idle' | 'listening' | 'thinking' | 'working' | 'paused' | 'error' | 'done'

/** A drawing in points on the overlay's display (origin top left). */
export type Drawing = { id: number } & (
  | { shape: 'circle'; x: number; y: number; r: number; label: string | null }
  | { shape: 'arrow'; x1: number; y1: number; x2: number; y2: number; label: string | null }
  | { shape: 'highlight'; x: number; y: number; w: number; h: number; label: string | null }
  | { shape: 'point'; x: number; y: number; label: string | null }
)

export interface ConfirmView {
  confirm_id: string
  summary: string
  countdown_s: number
}

export interface OverlayModel {
  state: CompanionState
  say: string | null
  drawings: Drawing[]
  confirm: ConfirmView | null
  error: string | null
  rev: number
}

export const emptyOverlay: OverlayModel = {
  state: 'idle', say: null, drawings: [], confirm: null, error: null, rev: 0,
}
