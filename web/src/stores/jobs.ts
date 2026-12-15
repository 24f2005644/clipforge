import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, ApiError, type Clip, type Job } from '../api'

const POLL_MS = 2000

export const useJobStore = defineStore('jobs', () => {
  const job = ref<Job | null>(null)
  const error = ref<string | null>(null)
  const notFound = ref(false)
  let timer: ReturnType<typeof setTimeout> | null = null
  let watching: string | null = null

  const clipsByScore = computed<Clip[]>(() =>
    [...(job.value?.clips ?? [])].sort((a, b) => b.score - a.score),
  )

  /** Keep polling while the job runs or any clip is being re-rendered. */
  const busy = computed(() => {
    const j = job.value
    if (!j) return true
    if (j.status === 'queued' || j.status === 'running') return true
    return j.clips.some((c) => c.status === 'queued' || c.status === 'rendering')
  })

  async function refresh(): Promise<void> {
    if (!watching) return
    const id = watching
    try {
      const fresh = await api.getJob(id)
      if (watching !== id) return // navigated away meanwhile
      job.value = fresh
      error.value = null
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        notFound.value = true
        stop()
        return
      }
      // Transient (server restarting, network blip): show it, keep trying.
      error.value = e instanceof Error ? e.message : String(e)
    }
    schedule()
  }

  function schedule(): void {
    if (timer) clearTimeout(timer)
    timer = watching && busy.value ? setTimeout(refresh, POLL_MS) : null
  }

  function watch(id: string): void {
    stop()
    job.value = null
    notFound.value = false
    error.value = null
    watching = id
    void refresh()
  }

  function stop(): void {
    if (timer) clearTimeout(timer)
    timer = null
    watching = null
  }

  async function trim(clip: Clip, start: number, end: number): Promise<void> {
    const updated = await api.trimClip(clip.id, start, end)
    if (job.value) {
      job.value.clips = job.value.clips.map((c) => (c.id === updated.id ? updated : c))
    }
    schedule() // the clip is now "queued": resume polling until it's ready
  }

  async function removeClip(clip: Clip): Promise<void> {
    await api.deleteClip(clip.id)
    if (job.value) job.value.clips = job.value.clips.filter((c) => c.id !== clip.id)
  }

  /** Asks the server to delete the whole job; `force` for one that is still running. */
  async function removeJob(force: boolean): Promise<void> {
    if (!job.value) return
    const id = job.value.id
    stop()
    try {
      await api.deleteJob(id, force)
    } catch (e) {
      watch(id) // still there: keep showing it
      throw e
    }
    job.value = null
  }

  return { job, error, notFound, clipsByScore, busy, watch, stop, trim, removeClip, removeJob }
})
