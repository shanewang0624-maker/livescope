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
