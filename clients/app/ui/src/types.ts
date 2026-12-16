export type Lang = 'en' | 'nl'
export type ModeName = 'dry-run' | 'background' | 'guide' | 'drive'
export type TaskState = 'running' | 'done' | 'stopped' | 'failed'

export interface TaskInfo {
  id: number
  text: string
  mode: ModeName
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
  code: 'drive_gated' | 'busy' | 'empty' | 'backend' | 'brain' | 'generic'
  detail: string | null
}
