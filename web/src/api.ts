// Typed client for the ClipForge API. All paths go through Vite's /api proxy.

export type JobStatus = 'queued' | 'running' | 'done' | 'failed'
export type ClipStatus = 'ready' | 'queued' | 'rendering' | 'failed'

export interface Clip {
  id: number
  job_id: string
  index: number
  start: number
  end: number
  duration: number
  title: string
  hook: string
  reason: string
  score: number
  status: ClipStatus
  error: string | null
  file_url: string | null
  updated_at: string
}

export interface Job {
  id: string
  source: string
  n: number
  max_len: number
  status: JobStatus
  stage: string | null
  progress: number
  error: string | null
  created_at: string
  updated_at: string
  size_bytes: number | null
  clips: Clip[]
}

export interface Storage {
  job_count: number
  jobs_bytes: number
  uploads_bytes: number
  total_bytes: number
  leftover_bytes: number
}

export interface CleanupResult {
  deleted_jobs: number
  deleted_leftovers: number
  freed_bytes: number
}

export interface JobOptions {
  n?: number
  maxLen?: number
}

const BASE = '/api'

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message)
  }
}

/** Turn FastAPI's `detail` (a string or a list of validation errors) into one sentence. */
function describe(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d: { msg?: string }) => (d.msg ?? '').replace(/^Value error, /, '')).join('; ')
  }
  if (status === 0 || status >= 502) return 'Cannot reach the ClipForge server. Is it running?'
  return `Request failed (${status})`
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(BASE + path, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    })
  } catch {
    throw new ApiError(describe(0, null), 0)
  }
  const body = await res.json().catch(() => null)
  if (!res.ok) throw new ApiError(describe(res.status, body), res.status)
  return body as T
}

export const api = {
  createJob(source: string, opts: JobOptions = {}): Promise<Job> {
    return request('/jobs', {
      method: 'POST',
      body: JSON.stringify({ source, n: opts.n, max_len: opts.maxLen }),
    })
  },

  /** Upload with progress (fetch can't report upload progress, XHR can). */
  uploadJob(file: File, opts: JobOptions, onProgress: (fraction: number) => void): Promise<Job> {
    return new Promise((resolve, reject) => {
      const form = new FormData()
      form.append('file', file)
      if (opts.n) form.append('n', String(opts.n))
      if (opts.maxLen) form.append('max_len', String(opts.maxLen))
      const xhr = new XMLHttpRequest()
      xhr.open('POST', `${BASE}/jobs/upload`)
      xhr.responseType = 'json'
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total)
      xhr.onload = () =>
        xhr.status >= 200 && xhr.status < 300
          ? resolve(xhr.response as Job)
          : reject(new ApiError(describe(xhr.status, xhr.response), xhr.status))
      xhr.onerror = () => reject(new ApiError(describe(0, null), 0))
      xhr.send(form)
    })
  },

  listJobs(limit = 10): Promise<Job[]> {
    return request(`/jobs?limit=${limit}`)
  },

  getJob(id: string): Promise<Job> {
    return request(`/jobs/${encodeURIComponent(id)}`)
  },

  trimClip(id: number, start: number, end: number): Promise<Clip> {
    return request(`/clips/${id}`, { method: 'PATCH', body: JSON.stringify({ start, end }) })
  },

  /** `force` also deletes a job that is still queued or running. */
  deleteJob(id: string, force = false): Promise<void> {
    return request(`/jobs/${encodeURIComponent(id)}${force ? '?force=true' : ''}`, { method: 'DELETE' })
  },

  deleteClip(id: number): Promise<void> {
    return request(`/clips/${id}`, { method: 'DELETE' })
  },

  cleanup(olderThanDays: number): Promise<CleanupResult> {
    return request('/jobs/cleanup', {
      method: 'POST',
      body: JSON.stringify({ older_than_days: olderThanDays }),
    })
  },

  storage(): Promise<Storage> {
    return request('/storage')
  },
}

/** Video URL that changes whenever the clip is re-rendered, so the browser doesn't show a stale copy. */
export function clipVideoUrl(clip: Clip): string | null {
  return clip.file_url ? `${BASE}${clip.file_url}?v=${encodeURIComponent(clip.updated_at)}` : null
}

/** Same video, starting half a second in: browsers then show a real frame as the preview. */
export function clipPreviewUrl(clip: Clip): string | null {
  const url = clipVideoUrl(clip)
  return url ? `${url}#t=0.5` : null
}
