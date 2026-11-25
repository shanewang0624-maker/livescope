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
