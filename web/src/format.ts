/** 75.25 -> "1:15.3" */
export function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds - m * 60
  return `${m}:${s.toFixed(1).padStart(4, '0')}`
}

/** 1_234_567 -> "1.2 MB" */
export function fileSize(bytes: number): string {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(bytes >= 1e8 ? 0 : 1)} MB`
  return `${Math.max(1, Math.round(bytes / 1e3))} KB`
}

/** 34.6 -> "35s", 75 -> "1m 15s" */
export function formatDuration(seconds: number): string {
  const total = Math.round(seconds)
  return total < 60 ? `${total}s` : `${Math.floor(total / 60)}m ${total % 60}s`
}

const STAGES: Record<string, string> = {
  starting: 'Getting started',
  ingest: 'Getting your video',
  transcribe: 'Listening to the video',
  highlights: 'Finding the best moments',
  cut: 'Cutting the clips',
  reframe: 'Framing the speaker for vertical video',
  captions: 'Adding captions',
  done: 'Done',
}

export function stageLabel(stage: string | null): string {
  return (stage && STAGES[stage]) || 'Waiting in line'
}

/** Uploaded files are stored under a random name; show something friendlier. */
export function sourceLabel(source: string): string {
  return /^https?:\/\//.test(source) ? source : 'Uploaded video'
}

export function timeAgo(iso: string): string {
  const then = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z').getTime()
  const mins = Math.round((Date.now() - then) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins} min ago`
  const hours = Math.round(mins / 60)
  return hours < 24 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`
}
