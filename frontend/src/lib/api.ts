/**
 * 后端 API 客户端（授权 / 更新）。
 *
 * 所有请求都是同源 → 无需 CORS；CSP 里 connect-src 'self' 已放行。
 */

async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  const data = (await res.json().catch(() => ({}))) as T & { error?: string }
  if (!res.ok) {
    throw new Error((data as { error?: string })?.error || `HTTP ${res.status}`)
  }
  return data
}

// ── 授权 ──────────────────────────────────────────────────────────────
export interface LicenseStatus {
  valid: boolean
  plan: string
  machine_code: string
  reason: string
  issued_to: string
  expire_at: string | null
  days_left: number | null
  dev_mode: boolean
  clock_warning: string
  source: string
  version?: string
}

export const licenseApi = {
  status: () => getJson<LicenseStatus & { ok: boolean }>('/api/license/status'),
  activate: async (token: string): Promise<LicenseStatus> => {
    // 激活失败用 400 + error 返回，这里要读出 body 而不是抛裸 HTTP 错误
    const res = await fetch('/api/license/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    })
    const data = (await res.json().catch(() => ({}))) as LicenseStatus & { error?: string }
    if (!res.ok || !data.valid) {
      throw new Error(data.error || data.reason || `HTTP ${res.status}`)
    }
    return data
  },
}

// ── 更新 ──────────────────────────────────────────────────────────────
export interface UpdateManifest {
  version: string
  release_notes: string
  download_url: string
  sha256: string
  min_required_version: string
  size: number
}

export interface UpdateCheck {
  update_available: boolean
  forced: boolean
  current: string
  latest: string
  error: string
  source?: string
  manifest?: UpdateManifest
}

export interface DownloadProgress {
  status: 'idle' | 'downloading' | 'verifying' | 'ready' | 'error'
  version: string
  total: number
  received: number
  percent: number
  speed: number
  error: string
  sha_ok: boolean
  path: string
}

export const updateApi = {
  check: () => getJson<UpdateCheck>('/api/update/check'),
  download: () => getJson<DownloadProgress & { ok: boolean }>('/api/update/download', { method: 'POST' }),
  progress: () => getJson<DownloadProgress>('/api/update/progress'),
  apply: () => getJson<{ ok: boolean; error?: string }>('/api/update/apply', { method: 'POST' }),
}

export function formatBytes(n: number): string {
  if (!n) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = n
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i += 1
  }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${units[i]}`
}

// ── 真实引擎：房间 ────────────────────────────────────────────────────
export interface RoomDTO {
  id: string
  name: string
  title: string
  live: boolean
  online: number
  avatarHue: number
  monitored: boolean
  status: string
  url: string
  avatar: string
  chat: boolean
  speech: boolean
  error: string
  last_success: string
  /** 仅单房间详情（GET /api/rooms/{id}）返回：ASR 采集明细 */
  speech_detail?: SpeechDetail
}

/** 音频采集/转写状态。audio_state: recording / error / idle */
export interface SpeechDetail {
  audio_state?: string
  audio_bytes?: number
  audio_write_age_seconds?: number | null
  chunk_seconds?: number
  worker_count?: number
  error?: string | null
  counts?: Record<string, number>
}

export const roomsApi = {
  list: () => getJson<{ ok: boolean; rooms: RoomDTO[] }>('/api/rooms'),
  add: (url: string, name = '') =>
    getJson<{ ok: boolean; room: RoomDTO }>('/api/rooms', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, name }),
    }),
  remove: (id: string) => getJson<{ ok: boolean }>(`/api/rooms/${id}`, { method: 'DELETE' }),
  monitor: (id: string, enabled: boolean) =>
    getJson<{ ok: boolean; room: RoomDTO }>(`/api/rooms/${id}/monitor`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }),
  open: (id: string) =>
    getJson<{ ok: boolean; message?: string; error?: string; navigated?: boolean }>(
      `/api/rooms/${id}/open`,
      { method: 'POST' },
    ),
  loginDone: (id: string) =>
    getJson<{ ok: boolean; has_login?: boolean; error?: string }>(`/api/rooms/${id}/login/done`, {
      method: 'POST',
    }),
  detail: (id: string) => getJson<{ ok: boolean; room: RoomDTO }>(`/api/rooms/${id}`),
}

// ── 历史场次与商品归档 ────────────────────────────────────────────────
export interface ArchiveSession {
  id: string
  room_id: string
  name: string
  first_seen: string
  last_seen: string
  transcript_count: number
  video_count: number
  product_count: number
}

export interface ArchivedProduct {
  broadcast_id?: string
  product_id: string
  name: string
  price: string
  original_price?: string
  image_url: string
  product_url?: string
  first_seen?: string
  last_seen?: string
}

export const archiveApi = {
  list: (rid?: string) =>
    getJson<{ items: ArchiveSession[] }>(
      `/api/archives${rid ? `?rid=${encodeURIComponent(rid)}` : ''}`,
    ),
  products: (sid: string) =>
    getJson<{ items: ArchivedProduct[]; result?: string }>(
      `/api/archives/${encodeURIComponent(sid)}/products`,
    ),
  media: (broadcastIds: string[]) =>
    getJson<{ broadcast_ids: string[]; images: Record<string, string> }>(
      `/api/rooms/_/product-media?broadcast_ids=${encodeURIComponent(broadcastIds.join(','))}`,
    ),
  exportUrl: (rid: string, broadcastId: string) =>
    `/api/rooms/${encodeURIComponent(rid)}/products/export.xlsx?broadcast_id=${encodeURIComponent(broadcastId)}`,
}

export interface EngineStatus {
  started: boolean
  uptime: number
  rooms: number
  monitor_responsive: boolean
  chat_workers: number
  hub: { chats: number; speech: number; rooms: number; dropped: number; batches: number }
  speech: { engine?: string; responsive?: boolean; workers?: number }
  profile: { action: string; message: string }
  error?: string
}

export const engineApi = {
  status: () => getJson<EngineStatus & { ok: boolean }>('/api/engine'),
}
