<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import ClipCard from '../components/ClipCard.vue'
import { useJobStore } from '../stores/jobs'
import { formatDuration, sourceLabel, stageLabel } from '../format'

const props = defineProps<{ id: string }>()
const router = useRouter()
const store = useJobStore()
const { job, error, notFound, clipsByScore } = storeToRefs(store)

watch(() => props.id, (id) => store.watch(id), { immediate: true })
onUnmounted(() => store.stop())

// Elapsed time ticks every second while the job runs.
const now = ref(Date.now())
const ticker = setInterval(() => (now.value = Date.now()), 1000)
onUnmounted(() => clearInterval(ticker))

const elapsed = computed(() => {
  if (!job.value) return ''
  const start = new Date(job.value.created_at.endsWith('Z') ? job.value.created_at : job.value.created_at + 'Z')
  return formatDuration(Math.max(0, (now.value - start.getTime()) / 1000))
})
const running = computed(() => job.value?.status === 'queued' || job.value?.status === 'running')
const percent = computed(() => Math.round((job.value?.progress ?? 0) * 100))

const deleting = ref(false)
const deleteError = ref<string | null>(null)

async function deleteJob(): Promise<void> {
  const question = running.value
    ? 'This video is still being processed. Stop following it and delete it with all its clips?'
    : 'Delete this video and all of its clips? This can\'t be undone.'
  if (!confirm(question)) return
  deleting.value = true
  deleteError.value = null
  try {
    await store.removeJob(store.busy)
    await router.push('/')
  } catch (e) {
    deleteError.value = e instanceof Error ? e.message : String(e)
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div>
    <RouterLink to="/" class="text-sm text-indigo-600 hover:underline">← Make more clips</RouterLink>

    <div v-if="notFound" class="mt-8 rounded-xl border border-slate-200 bg-white p-8 text-center">
      <p class="text-lg font-medium">This job doesn't exist.</p>
      <RouterLink to="/" class="mt-3 inline-block text-indigo-600 hover:underline">Start a new one</RouterLink>
    </div>

    <p v-else-if="!job" class="mt-8 text-slate-500">Loading…</p>

    <template v-else>
      <div class="mt-3 flex items-center justify-between gap-4">
        <h1 class="min-w-0 truncate text-2xl font-bold" :title="job.source">{{ sourceLabel(job.source) }}</h1>
        <button
          type="button"
          :disabled="deleting"
          class="shrink-0 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:border-rose-300 hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50"
          @click="deleteJob"
        >
          {{ deleting ? 'Deleting…' : 'Delete video' }}
        </button>
      </div>
      <p v-if="deleteError" class="mt-2 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700" role="alert">
        {{ deleteError }}
      </p>

      <p v-if="error" class="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">
        {{ error }} Retrying…
      </p>

      <!-- Progress -->
      <section v-if="running" class="mt-6 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <div class="flex items-baseline justify-between">
          <p class="text-lg font-medium">{{ stageLabel(job.stage) }}…</p>
          <p class="text-sm text-slate-500">{{ elapsed }}</p>
        </div>
        <div class="mt-3 h-3 overflow-hidden rounded-full bg-slate-100" role="progressbar" :aria-valuenow="percent" aria-valuemin="0" aria-valuemax="100">
          <div class="h-full rounded-full bg-indigo-600 transition-all duration-700" :style="{ width: `${Math.max(percent, 3)}%` }" />
        </div>
        <p class="mt-3 text-sm text-slate-500">
          {{ percent }}% · You can leave this page open; it updates by itself.
        </p>
      </section>

      <!-- Failure -->
      <section v-else-if="job.status === 'failed'" class="mt-6 rounded-2xl border border-rose-200 bg-rose-50 p-6">
        <p class="text-lg font-medium text-rose-800">Something went wrong while making your clips.</p>
        <p class="mt-2 font-mono text-sm break-words text-rose-700">{{ job.error }}</p>
        <RouterLink to="/" class="mt-4 inline-block rounded-lg bg-white px-4 py-2 text-sm font-medium text-rose-700 shadow-sm hover:bg-rose-100">
          Try again
        </RouterLink>
      </section>

      <!-- Clips -->
      <section v-else class="mt-6">
        <p class="text-slate-600">
          {{ clipsByScore.length }} clips, best first. Play one, download it, or adjust where it starts and ends.
        </p>
        <div class="mt-5 grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
          <ClipCard v-for="clip in clipsByScore" :key="clip.id" :clip="clip" />
        </div>
      </section>
    </template>
  </div>
</template>
