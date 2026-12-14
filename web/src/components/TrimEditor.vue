<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Clip } from '../api'
import { formatDuration, formatTime } from '../format'
import { useJobStore } from '../stores/jobs'

const props = defineProps<{ clip: Clip }>()
const emit = defineEmits<{ saved: [] }>()
const store = useJobStore()

const STEP = 0.5
const MIN_LEN = 3
const MAX_LEN = 180

const start = ref(props.clip.start)
const end = ref(props.clip.end)
const saving = ref(false)
const error = ref<string | null>(null)

watch(() => [props.clip.start, props.clip.end], ([s, e]) => {
  start.value = s!
  end.value = e!
})

const round = (x: number) => Math.round(x * 100) / 100
const length = computed(() => end.value - start.value)
const changed = computed(() => start.value !== props.clip.start || end.value !== props.clip.end)
const problem = computed(() => {
  if (start.value < 0) return "The clip can't start before the video does."
  if (length.value < MIN_LEN) return `Clips must be at least ${MIN_LEN} seconds.`
  if (length.value > MAX_LEN) return `Clips can be at most ${MAX_LEN} seconds.`
  return null
})

function nudge(which: 'start' | 'end', delta: number): void {
  error.value = null
  if (which === 'start') start.value = Math.max(0, round(start.value + delta))
  else end.value = round(end.value + delta)
}

function reset(): void {
  start.value = props.clip.start
  end.value = props.clip.end
  error.value = null
}

async function save(): Promise<void> {
  if (!changed.value || problem.value) return
  saving.value = true
  error.value = null
  try {
    await store.trim(props.clip, start.value, end.value)
    emit('saved')
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="rounded-xl bg-slate-50 p-3">
    <div v-for="which in (['start', 'end'] as const)" :key="which" class="flex items-center justify-between gap-2 py-1">
      <span class="w-12 text-sm font-medium text-slate-700">{{ which === 'start' ? 'Starts' : 'Ends' }}</span>
      <div class="flex items-center gap-1">
        <button
          type="button"
          class="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100"
          :aria-label="`${which} half a second earlier`"
          @click="nudge(which, -STEP)"
        >
          −0.5s
        </button>
        <span class="w-16 text-center font-mono text-sm tabular-nums">
          {{ formatTime(which === 'start' ? start : end) }}
        </span>
        <button
          type="button"
          class="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100"
          :aria-label="`${which} half a second later`"
          @click="nudge(which, STEP)"
        >
          +0.5s
        </button>
      </div>
    </div>

    <p class="mt-1 text-xs text-slate-500">Length: {{ formatDuration(length) }}</p>
    <p v-if="problem || error" class="mt-2 text-xs text-rose-600">{{ problem || error }}</p>

    <div class="mt-3 flex gap-2">
      <button
        type="button"
        :disabled="!changed || !!problem || saving"
        class="flex-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-slate-300"
        @click="save"
      >
        {{ saving ? 'Saving…' : 'Update clip' }}
      </button>
      <button
        type="button"
        :disabled="!changed || saving"
        class="rounded-lg px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-200 disabled:opacity-40"
        @click="reset"
      >
        Reset
      </button>
    </div>
  </div>
</template>
