<script setup lang="ts">
import { computed, ref } from 'vue'
import { clipPreviewUrl, clipVideoUrl, type Clip } from '../api'
import { useJobStore } from '../stores/jobs'
import { formatDuration, formatTime } from '../format'
import TrimEditor from './TrimEditor.vue'

const props = defineProps<{ clip: Clip }>()
const editing = ref(false)
const store = useJobStore()
const deleting = ref(false)
const deleteError = ref<string | null>(null)

async function remove(): Promise<void> {
  if (!confirm(`Delete "${props.clip.title}"? This can't be undone.`)) return
  deleting.value = true
  deleteError.value = null
  try {
    await store.removeClip(props.clip)
  } catch (e) {
    deleteError.value = e instanceof Error ? e.message : String(e)
    deleting.value = false
  }
}

const src = computed(() => clipVideoUrl(props.clip))
const previewSrc = computed(() => clipPreviewUrl(props.clip))
const rendering = computed(() => props.clip.status === 'queued' || props.clip.status === 'rendering')
const downloadName = computed(
  () => `${props.clip.title.replace(/[^\w\- ]+/g, '').trim().replace(/\s+/g, '-') || 'clip'}.mp4`,
)
const scoreStyle = computed(() =>
  props.clip.score >= 80
    ? 'bg-emerald-100 text-emerald-800'
    : props.clip.score >= 60
      ? 'bg-amber-100 text-amber-800'
      : 'bg-slate-100 text-slate-700',
)
</script>

<template>
  <article class="flex flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
    <div class="relative aspect-[9/16] bg-slate-900">
      <video
        v-if="src && !rendering"
        :key="src"
        :src="previewSrc!"
        controls
        playsinline
        preload="metadata"
        class="h-full w-full object-contain"
      />
      <div v-else class="absolute inset-0 flex flex-col items-center justify-center gap-3 text-slate-200">
        <template v-if="rendering">
          <span class="h-8 w-8 animate-spin rounded-full border-4 border-slate-500 border-t-white" />
          <span class="text-sm">Updating this clip…</span>
        </template>
        <span v-else class="px-6 text-center text-sm">
          {{ clip.status === 'failed' ? "This clip couldn't be updated." : 'Video not available' }}
        </span>
      </div>
      <span class="absolute top-3 left-3 rounded-full px-2 py-0.5 text-xs font-semibold" :class="scoreStyle" title="How likely this clip is to do well, 0-100">
        {{ Math.round(clip.score) }}
      </span>
    </div>

    <div class="flex flex-1 flex-col p-4">
      <h3 class="font-semibold leading-snug">{{ clip.title }}</h3>
      <p class="mt-1 text-sm text-slate-500">
        {{ formatDuration(clip.duration) }} · from {{ formatTime(clip.start) }}
      </p>
      <p class="mt-2 text-sm text-slate-600">{{ clip.reason }}</p>
      <p v-if="clip.status === 'failed' && clip.error" class="mt-2 text-xs text-rose-600">{{ clip.error }}</p>

      <div class="mt-auto flex gap-2 pt-4">
        <a
          v-if="src && !rendering"
          :href="src"
          :download="downloadName"
          class="flex-1 rounded-lg bg-indigo-600 px-3 py-2 text-center text-sm font-semibold text-white hover:bg-indigo-700"
        >
          Download
        </a>
        <button
          type="button"
          :disabled="rendering"
          class="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-50 disabled:opacity-50"
          @click="editing = !editing"
        >
          {{ editing ? 'Close' : 'Adjust timing' }}
        </button>
      </div>

      <TrimEditor v-if="editing && !rendering" :clip="clip" class="mt-4" @saved="editing = false" />

      <button
        type="button"
        :disabled="rendering || deleting"
        class="mt-3 self-center text-sm text-slate-500 hover:text-rose-600 disabled:opacity-50"
        @click="remove"
      >
        {{ deleting ? 'Deleting…' : 'Delete clip' }}
      </button>
      <p v-if="deleteError" class="mt-1 text-center text-xs text-rose-600">{{ deleteError }}</p>
    </div>
  </article>
</template>
