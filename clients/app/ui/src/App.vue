<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api as realApi, asAppError, type Api } from './api'
import AskBox from './components/AskBox.vue'
import BrainLine from './components/BrainLine.vue'
import KeysPanel from './components/KeysPanel.vue'
import ModeSwitch from './components/ModeSwitch.vue'
import ScopePicker from './components/ScopePicker.vue'
import TaskList from './components/TaskList.vue'
import { langFromLocale, setLang, t } from './i18n'
import type { BrainStatus, ModeName, TaskInfo } from './types'

// The API is injectable so the tests run without Tauri.
const props = withDefaults(defineProps<{ api?: Api }>(), { api: () => realApi })

const modes = ref<ModeName[]>(['dry-run', 'background', 'guide', 'drive'])
const gated = ref<ModeName[]>(['drive'])
const mode = ref<ModeName>('dry-run')
const tasks = ref<TaskInfo[]>([])
const brain = ref<BrainStatus>({ state: 'checking' })
const error = ref<{ key: string; detail: string | null } | null>(null)
const showKeys = ref(false)
const scope = ref<'screen' | 'app'>('screen')
const appName = ref('')
const unlisten: Array<() => void> = []

function upsert(task: TaskInfo) {
  const i = tasks.value.findIndex((x) => x.id === task.id)
  if (i >= 0) tasks.value[i] = task
  else tasks.value.push(task)
}

async function ask(text: string) {
  error.value = null
  // Background mode acts inside one app: the app must be chosen first.
  if (mode.value === 'background' && !(scope.value === 'app' && appName.value)) {
    error.value = { key: 'error.pick_app', detail: null }
    return
  }
  try {
    await props.api.ask(text, mode.value, scope.value === 'app' && appName.value ? appName.value : null)
  } catch (e) {
    const err = asAppError(e)
    error.value = { key: 'error.' + err.code, detail: err.detail }
  }
}

async function retry() {
  brain.value = { state: 'checking' }
  brain.value = await props.api.brainStatus(true)
}

onMounted(async () => {
  unlisten.push(await props.api.onTask(upsert), await props.api.onBrain((s) => (brain.value = s)))
  // The webview's language is the OS display language (also on Windows).
  const boot = await props.api.boot(navigator.language)
  setLang(boot.lang ?? langFromLocale(navigator.language))
  modes.value = boot.modes
  gated.value = boot.gated
  brain.value = boot.brain
  tasks.value = await props.api.listTasks()
})
onBeforeUnmount(() => unlisten.forEach((f) => f()))
</script>

<template>
  <main class="app">
    <header>
      <h1>{{ t('app.name') }}</h1>
      <button type="button" @click="showKeys = !showKeys">{{ t('keys.title') }}</button>
    </header>
    <AskBox @submit="ask" />
    <p v-if="error" class="error" role="alert">
      {{ t(error.key) }}<template v-if="error.detail"> <small>{{ error.detail }}</small></template>
    </p>
    <ModeSwitch v-model="mode" :modes="modes" :gated="gated" />
    <ScopePicker v-model:scope="scope" v-model:app="appName" :api="props.api" />
    <KeysPanel v-if="showKeys" :api="props.api" />
    <TaskList :tasks="tasks" @stop="(id) => props.api.stopTask(id)" />
    <BrainLine :status="brain" @retry="retry" />
    <p class="privacy">{{ t('privacy.note') }}</p>
  </main>
</template>
