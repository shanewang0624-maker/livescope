import { useEffect, useState } from 'react'
import { Minus, Moon, Square, Sun, X, Copy } from 'lucide-react'
import { desktop } from '../lib/desktop'
import type { LicenseStatus } from '../lib/api'

export type PageKey = 'monitor' | 'room' | 'history' | 'agent' | 'health' | 'settings'

export const NAV: { key: PageKey; label: string; path: string }[] = [
  { key: 'monitor', label: '直播间', path: '/' },
  { key: 'room', label: '监控室', path: '/command' },
  { key: 'history', label: '历史直播', path: '/history' },
  { key: 'agent', label: '内容 Agent', path: '/content-agent' },
  { key: 'health', label: '运行健康', path: '/health' },
  { key: 'settings', label: '设置', path: '/settings' },
]

interface Props {
  page: PageKey
  onNavigate: (page: PageKey) => void
  serviceOk: boolean
  desktopReady: boolean
  version: string
  license?: LicenseStatus | null
  updateSlot?: React.ReactNode
}

/** 授权状态文案：Pro · 剩余 365 天 / 永久授权 / 开发模式 */
function licenseLabel(status?: LicenseStatus | null): { text: string; color: string } | null {
  if (!status) return null
  if (status.dev_mode) return { text: 'DEV', color: 'var(--state-warn)' }
  if (!status.valid) return { text: '未授权', color: 'var(--state-error)' }
  const plan = status.plan === 'lifetime' ? '永久' : status.plan.toUpperCase()
  if (status.expire_at && status.days_left !== null) {
    return { text: `${plan} · 剩余 ${status.days_left} 天`, color: 'var(--state-live)' }
  }
  return { text: plan, color: 'var(--state-live)' }
}

export default function Titlebar({
  page,
  onNavigate,
  serviceOk,
  desktopReady,
  version,
  license,
  updateSlot,
}: Props) {
  const [theme, setTheme] = useState<'dark' | 'light'>(
    () => (document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'),
  )

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem('livescope-theme', theme)
    } catch {
      /* 隐私模式下忽略 */
    }
  }, [theme])

  return (
    <header className="app-drag flex h-topbar shrink-0 items-center gap-3 border-b border-line bg-canvas px-3">
      {/* 品牌 */}
      <div className="flex items-center gap-2 pl-1">
        <BrandMark />
        <span className="text-[13.5px] font-semibold tracking-tight text-ink">观播台</span>
        <span className="rounded-sm border border-line px-1.5 py-[3px] font-mono text-[9.5px] leading-none tracking-wider text-ink-muted">
          v{version}
        </span>
      </div>

      {/* 分段导航 */}
      <nav className="segmented ml-2" aria-label="主导航">
        {NAV.map((item) => (
          <button
            key={item.key}
            type="button"
            aria-current={page === item.key ? 'page' : undefined}
            onClick={() => onNavigate(item.key)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <div className="ml-auto flex items-center gap-2">
        {updateSlot}

        {/* 授权状态 */}
        {license && (
          <span
            className="inline-flex h-control items-center gap-1.5 rounded-sm border border-line px-2 text-[11px]"
            title={license.expire_at ? `到期：${license.expire_at.slice(0, 10)}` : license.reason || '永久授权'}
            style={{ color: licenseLabel(license)?.color }}
          >
            <i className="h-1.5 w-1.5 rounded-full" style={{ background: 'currentColor' }} />
            <span className="text-ink-secondary">{licenseLabel(license)?.text}</span>
          </span>
        )}

        {/* 服务状态 */}
        <span className="inline-flex h-control items-center gap-1.5 rounded-sm border border-line px-2 text-[11px] text-ink-secondary">
          <i
            className="h-1.5 w-1.5 rounded-full"
            style={{ background: serviceOk ? 'var(--state-live)' : 'var(--state-error)' }}
          />
          {serviceOk ? '本地服务已连接' : '服务未连接'}
        </span>

        <span className="h-4 w-px bg-line" />

        <button
          type="button"
          className="titlebar-btn"
          title={theme === 'dark' ? '切换到浅色模式' : '切换到深色模式'}
          aria-label={theme === 'dark' ? '切换到浅色模式' : '切换到深色模式'}
          onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
        >
          {theme === 'dark' ? <Sun size={13} strokeWidth={1.6} /> : <Moon size={13} strokeWidth={1.6} />}
        </button>

        <button type="button" className="titlebar-btn" title="AI 连接">
          <Copy size={13} strokeWidth={1.6} />
        </button>

        {/* 窗口控制：仅在桌面壳内显示 */}
        {desktopReady && (
          <>
            <span className="h-4 w-px bg-line" />
            <div className="flex items-center">
              <button type="button" className="titlebar-btn" onClick={() => desktop.minimize()} aria-label="最小化">
                <Minus size={14} strokeWidth={1.6} />
              </button>
              <button
                type="button"
                className="titlebar-btn"
                onClick={() => desktop.toggleMaximize()}
                aria-label="最大化"
              >
                <Square size={11} strokeWidth={1.6} />
              </button>
              <button type="button" className="titlebar-btn close" onClick={() => desktop.close()} aria-label="关闭">
                <X size={14} strokeWidth={1.6} />
              </button>
            </div>
          </>
        )}
      </div>
    </header>
  )
}

function BrandMark() {
  return (
    <span className="flex h-[22px] w-[22px] items-center justify-center gap-[2px] rounded-sm bg-ink">
      {[8, 15, 11, 6].map((h, i) => (
        <i key={i} className="block w-[2px] rounded-[1px] bg-canvas" style={{ height: h }} />
      ))}
    </span>
  )
}
