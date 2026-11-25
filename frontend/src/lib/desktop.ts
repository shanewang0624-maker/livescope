/**
 * 桌面壳桥接层。
 *
 * 说明：pywebview 6 的 js_api 由 pywebview 自己的内置 HTTP 服务器托管，
 * 本项目用自带 aiohttp 托管前端，因此 window.pywebview 不会被注入。
 * 所以窗口控制统一走 backend 的 /api/window/*，浏览器调试时该接口返回 503，
 * 前端自动降级为 no-op。
 */

export interface AppInfo {
  name: string
  version: string
  data_dir: string
  platform: string
  desktop: boolean
  licensed: boolean
  plan: string
  legacy_data_detected: boolean
  legacy_paths: string[]
}

const FALLBACK_INFO: AppInfo = {
  name: '观播台 · LiveScope',
  version: '0.1.0-dev',
  data_dir: '(浏览器调试模式：未接入桌面壳)',
  platform: 'web',
  desktop: false,
  licensed: false,
  plan: 'dev',
  legacy_data_detected: false,
  legacy_paths: [],
}

async function post(action: string): Promise<Record<string, unknown> | null> {
  try {
    const res = await fetch(`/api/window/${action}`, { method: 'POST' })
    if (!res.ok) return null
    return (await res.json()) as Record<string, unknown>
  } catch {
    return null
  }
}

export const desktop = {
  minimize: async () => {
    await post('minimize')
  },
  toggleMaximize: async () => {
    const data = await post('maximize')
    return data?.maximized === true
  },
  close: async () => {
    await post('close')
  },
  getAppInfo: async (): Promise<AppInfo> => {
    try {
      const res = await fetch('/api/health')
      if (!res.ok) return FALLBACK_INFO
      const data = (await res.json()) as Partial<AppInfo> & { desktop?: boolean }
      return {
        ...FALLBACK_INFO,
        name: data.name ?? FALLBACK_INFO.name,
        version: data.version ?? FALLBACK_INFO.version,
        data_dir: data.data_dir ?? FALLBACK_INFO.data_dir,
        desktop: data.desktop === true,
        licensed: (data as { license?: { valid?: boolean } }).license?.valid === true,
        plan: (data as { license?: { plan?: string } }).license?.plan ?? FALLBACK_INFO.plan,
        legacy_data_detected: data.legacy_data_detected === true,
        legacy_paths: data.legacy_paths ?? [],
      }
    } catch {
      return FALLBACK_INFO
    }
  },
}

/** 桌面壳是否可用：以 /api/window/state 的 desktop 字段为准（最多等 timeout 毫秒）。 */
export async function waitForShell(timeout = 2500): Promise<boolean> {
  const started = Date.now()
  while (Date.now() - started < timeout) {
    try {
      const res = await fetch('/api/window/state')
      if (res.ok) {
        const data = (await res.json()) as { desktop?: boolean }
        if (data.desktop) return true
      }
    } catch {
      /* 服务尚未就绪，继续重试 */
    }
    await new Promise((r) => window.setTimeout(r, 120))
  }
  return false
}

export interface FitResult {
  ok: boolean
  dpr?: number
  requested_css?: [number, number]
  physical?: [number, number]
  css?: [number, number]
  work_area?: [number, number]
  clamped?: boolean
}

const FIT_MARKER = 'livescope-viewport-fit'

/**
 * 视口校准：把窗口调到 target 指定的 CSS 尺寸。
 *
 * 每个会话只校准一次（sessionStorage 打标）：用户手动拉伸窗口后，
 * 本次会话内不会被二次重置；重新启动则重新对齐到设计基准。
 */
export async function fitViewport(
  targetW = 1440,
  targetH = 900,
  version = '0',
  force = false,
): Promise<FitResult | null> {
  const dpr = Number(window.devicePixelRatio.toFixed(3)) || 1
  if (!force) {
    try {
      const raw = window.sessionStorage.getItem(FIT_MARKER)
      if (raw) {
        const prev = JSON.parse(raw) as { dpr?: number; v?: string }
        if (prev.dpr === dpr && prev.v === version) return null
      }
    } catch {
      /* 读不到就当作首次 */
    }
  }

  try {
    const res = await fetch('/api/window/fit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ target_w: targetW, target_h: targetH, dpr }),
    })
    if (!res.ok) return null
    const data = (await res.json()) as FitResult
    try {
      window.sessionStorage.setItem(FIT_MARKER, JSON.stringify({ dpr, v: version }))
    } catch {
      /* ignore */
    }
    return data
  } catch {
    return null
  }
}
