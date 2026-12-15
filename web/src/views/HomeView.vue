<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { api, type Job, type Storage } from '../api'
import { fileSize, sourceLabel, stageLabel, timeAgo } from '../format'

const router = useRouter()
const mode = ref<'link' | 'file'>('link')
const url = ref('')
const file = ref<File | null>(null)
const count = ref(6)
const maxLen = ref(60)
const submitting = ref(false)
const uploadProgress = ref<number | null>(null)
const error = ref<string | null>(null)
const recent = ref<Job[]>([])
const dragging = ref(false)
const storage = ref<Storage | null>(null)
const cleanupDays = ref(7)
const cleaning = ref(false)
const deletingId = ref<string | null>(null)
const libraryMessage = ref<string | null>(null)
const libraryError = ref<string | null>(null)

const urlLooksValid = computed(() => /^https?:\/\/\S+\.\S+/.test(url.value.trim()))
const canSubmit = computed(
  () => !submitting.value && (mode.value === 'link' ? urlLooksValid.value : file.value !== null),
)

async function loadLibrary(): Promise<void> {
  try {
    ;[recent.value, storage.value] = await Promise.all([api.listJobs(30), api.storage()])
  } catch {
    // The list is a nice-to-have; the form still works if this fails.
  }
}

onMounted(loadLibrary)

const isActive = (j: Job) => j.status === 'queued' || j.status === 'running'

async function deleteJob(j: Job): Promise<void> {
  const question = isActive(j)
    ? 'This video is still being processed. Delete it anyway?'
    : `Delete this video and its ${j.n} clips? This can't be undone.`
  if (!confirm(question)) return
  deletingId.value = j.id
  libraryError.value = null
  libraryMessage.value = null
  try {
    await api.deleteJob(j.id, isActive(j))
    libraryMessage.value = j.size_bytes ? `Deleted, freed ${fileSize(j.size_bytes)}.` : 'Deleted.'
    await loadLibrary()
  } catch (e) {
    libraryError.value = e instanceof Error ? e.message : String(e)
  } finally {
    deletingId.value = null
  }
}

async function cleanup(): Promise<void> {
  const when = cleanupDays.value === 0 ? 'all finished videos' : `videos older than ${cleanupDays.value} days`
  const msg =
    `Delete ${when} and their clips? Videos still being processed are kept.\n\n` +
    'Leftover files of the same age are removed too: folders from command-line runs and uploads no video uses.'
  if (!confirm(msg)) return
  cleaning.value = true
  libraryError.value = null
  libraryMessage.value = null
  try {
    const r = await api.cleanup(cleanupDays.value)
    const parts = []
    if (r.deleted_jobs) parts.push(`${r.deleted_jobs} video${r.deleted_jobs === 1 ? '' : 's'}`)
    if (r.deleted_leftovers) parts.push(`${r.deleted_leftovers} leftover file${r.deleted_leftovers === 1 ? '' : 's'}`)
    libraryMessage.value = parts.length
      ? `Deleted ${parts.join(' and ')}, freed ${fileSize(r.freed_bytes)}.`
      : 'Nothing to delete.'
    await loadLibrary()
  } catch (e) {
    libraryError.value = e instanceof Error ? e.message : String(e)
  } finally {
    cleaning.value = false
  }
}

function pickFile(e: Event): void {
  const input = e.target as HTMLInputElement
  file.value = input.files?.[0] ?? null
  error.value = null
}

function dropFile(e: DragEvent): void {
  dragging.value = false
  const f = e.dataTransfer?.files?.[0]
  if (f) {
    file.value = f
    error.value = null
  }
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return
  submitting.value = true
  error.value = null
  try {
    const opts = { n: count.value, maxLen: maxLen.value }
    const job =
      mode.value === 'link'
        ? await api.createJob(url.value.trim(), opts)
        : await api.uploadJob(file.value!, opts, (p) => (uploadProgress.value = p))
    await router.push({ name: 'job', params: { id: job.id } })
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    submitting.value = false
    uploadProgress.value = null
  }
}

const statusStyle: Record<Job['status'], string> = {
  queued: 'bg-slate-100 text-slate-700',
  running: 'bg-indigo-100 text-indigo-700',
  done: 'bg-emerald-100 text-emerald-700',
  failed: 'bg-rose-100 text-rose-700',
}
</script>

<template>
  <section class="mx-auto max-w-2xl">
    <h1 class="text-3xl font-bold tracking-tight sm:text-4xl">Turn a long video into short clips</h1>
    <p class="mt-2 text-lg text-slate-600">
      Paste a link or upload a video. ClipForge finds the best moments, frames the speaker for
      vertical video and adds captions.
    </p>

    <form class="mt-8 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm" @submit.prevent="submit">
      <div class="mb-5 inline-flex rounded-lg bg-slate-100 p-1" role="tablist">
        <button
          v-for="m in (['link', 'file'] as const)"
          :key="m"
          type="button"
          role="tab"
          :aria-selected="mode === m"
          class="rounded-md px-4 py-1.5 text-sm font-medium transition"
          :class="mode === m ? 'bg-white shadow text-slate-900' : 'text-slate-600 hover:text-slate-900'"
          @click="mode = m; error = null"
        >
          {{ m === 'link' ? 'Paste a link' : 'Upload a file' }}
        </button>
      </div>

      <div v-if="mode === 'link'">
        <label for="url" class="block text-sm font-medium text-slate-700">Video link</label>
        <input
          id="url"
          v-model="url"
          type="url"
          inputmode="url"
          autocomplete="off"
          placeholder="https://www.youtube.com/watch?v=..."
          class="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2.5 text-base focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200 focus:outline-none"
        />
        <p class="mt-1 text-sm text-slate-500">YouTube and most video sites work.</p>
      </div>

      <label
        v-else
        class="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-8 text-center transition"
        :class="dragging ? 'border-indigo-500 bg-indigo-50' : 'border-slate-300 hover:border-slate-400'"
        @dragover.prevent="dragging = true"
        @dragleave.prevent="dragging = false"
        @drop.prevent="dropFile"
      >
        <input type="file" accept="video/*" class="sr-only" @change="pickFile" />
        <template v-if="file">
          <span class="font-medium text-slate-900">{{ file.name }}</span>
          <span class="text-sm text-slate-500">{{ fileSize(file.size) }} · click to choose another</span>
        </template>
        <template v-else>
          <span class="font-medium text-slate-900">Drop a video here, or click to choose one</span>
          <span class="text-sm text-slate-500">MP4, MOV, MKV, WebM</span>
        </template>
      </label>

      <div class="mt-6 grid gap-5 sm:grid-cols-2">
        <div>
          <label for="count" class="flex justify-between text-sm font-medium text-slate-700">
            How many clips <span class="text-slate-900">{{ count }}</span>
          </label>
          <input id="count" v-model.number="count" type="range" min="1" max="10" class="mt-2 w-full accent-indigo-600" />
        </div>
        <div>
          <label for="maxlen" class="block text-sm font-medium text-slate-700">Longest clip</label>
          <select
            id="maxlen"
            v-model.number="maxLen"
            class="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 focus:border-indigo-500 focus:outline-none"
          >
            <option :value="30">30 seconds</option>
            <option :value="45">45 seconds</option>
            <option :value="60">60 seconds</option>
            <option :value="90">90 seconds</option>
          </select>
        </div>
      </div>

      <p v-if="error" class="mt-5 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700" role="alert">
        {{ error }}
      </p>

      <div v-if="uploadProgress !== null" class="mt-5">
        <div class="h-2 overflow-hidden rounded-full bg-slate-100">
          <div class="h-full bg-indigo-600 transition-all" :style="{ width: `${uploadProgress * 100}%` }" />
        </div>
        <p class="mt-1 text-sm text-slate-500">Uploading… {{ Math.round(uploadProgress * 100) }}%</p>
      </div>

      <button
        type="submit"
        :disabled="!canSubmit"
        class="mt-6 w-full rounded-lg bg-indigo-600 px-4 py-3 text-base font-semibold text-white transition hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-slate-300"
      >
        {{ submitting ? (mode === 'file' ? 'Uploading…' : 'Starting…') : 'Make my clips' }}
      </button>
      <p class="mt-2 text-center text-sm text-slate-500">
        Usually takes 3–6 minutes for a 20-minute video.
      </p>
    </form>

    <div v-if="recent.length || storage?.total_bytes" class="mt-10">
      <div class="flex items-baseline justify-between">
        <h2 class="text-sm font-semibold tracking-wide text-slate-500 uppercase">Your videos</h2>
        <span v-if="storage" class="text-sm text-slate-500">
          {{ fileSize(storage.total_bytes) }} used
          <template v-if="storage.leftover_bytes">
            ({{ fileSize(storage.leftover_bytes) }} in leftover files)
          </template>
        </span>
      </div>

      <ul v-if="recent.length" class="mt-3 divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white">
        <li v-for="j in recent" :key="j.id" class="flex items-center hover:bg-slate-50">
          <RouterLink
            :to="{ name: 'job', params: { id: j.id } }"
            class="flex min-w-0 flex-1 items-center justify-between gap-3 py-3 pl-4"
          >
            <span class="min-w-0">
              <span class="block truncate text-sm font-medium text-slate-900">{{ sourceLabel(j.source) }}</span>
              <span class="text-xs text-slate-500">
                {{ timeAgo(j.created_at) }} · {{ j.status === 'running' ? stageLabel(j.stage) : `${j.n} clips` }}
                <template v-if="j.size_bytes"> · {{ fileSize(j.size_bytes) }}</template>
              </span>
            </span>
            <span class="shrink-0 rounded-full px-2 py-0.5 text-xs font-medium" :class="statusStyle[j.status]">
              {{ j.status }}
            </span>
          </RouterLink>
          <button
            type="button"
            :disabled="deletingId === j.id"
            :aria-label="`Delete ${sourceLabel(j.source)}`"
            title="Delete this video and its clips"
            class="mx-2 shrink-0 rounded-lg p-2 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50"
            @click="deleteJob(j)"
          >
            <svg viewBox="0 0 20 20" fill="currentColor" class="h-5 w-5" aria-hidden="true">
              <path
                fill-rule="evenodd"
                d="M8.75 1A2.75 2.75 0 0 0 6 3.75v.443c-.795.077-1.584.176-2.365.298a.75.75 0 1 0 .23 1.482l.149-.022.841 10.518A2.75 2.75 0 0 0 7.596 19h4.807a2.75 2.75 0 0 0 2.742-2.53l.841-10.52.149.023a.75.75 0 0 0 .23-1.482A41 41 0 0 0 14 4.193V3.75A2.75 2.75 0 0 0 11.25 1h-2.5ZM10 4c.84 0 1.673.025 2.5.075V3.75c0-.69-.56-1.25-1.25-1.25h-2.5c-.69 0-1.25.56-1.25 1.25v.325C8.327 4.025 9.16 4 10 4ZM8.58 7.72a.75.75 0 0 0-1.5.06l.3 7.5a.75.75 0 1 0 1.5-.06l-.3-7.5Zm4.34.06a.75.75 0 1 0-1.5-.06l-.3 7.5a.75.75 0 1 0 1.5.06l.3-7.5Z"
                clip-rule="evenodd"
              />
            </svg>
          </button>
        </li>
      </ul>
      <p v-if="storage && storage.job_count > recent.length" class="mt-2 text-xs text-slate-500">
        Showing the newest {{ recent.length }} of {{ storage.job_count }}.
      </p>

      <div class="mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-3">
        <label for="cleanup-days" class="text-sm text-slate-700">Free up space: delete videos older than</label>
        <select
          id="cleanup-days"
          v-model.number="cleanupDays"
          class="rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm focus:border-indigo-500 focus:outline-none"
        >
          <option :value="1">1 day</option>
          <option :value="7">7 days</option>
          <option :value="30">30 days</option>
          <option :value="0">any age (all)</option>
        </select>
        <button
          type="button"
          :disabled="cleaning"
          class="ml-auto rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-700 hover:border-rose-300 hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50"
          @click="cleanup"
        >
          {{ cleaning ? 'Deleting…' : 'Clean up' }}
        </button>
      </div>
      <p v-if="libraryMessage" class="mt-2 text-sm text-emerald-700" role="status">{{ libraryMessage }}</p>
      <p v-if="libraryError" class="mt-2 text-sm text-rose-700" role="alert">{{ libraryError }}</p>
    </div>
  </section>
</template>
