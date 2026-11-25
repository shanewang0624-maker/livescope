import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowUpCircle, Download, RotateCw, ShieldCheck, X } from 'lucide-react'
import { formatBytes, updateApi, type DownloadProgress, type UpdateCheck } from '../lib/api'

interface Props {
  check: UpdateCheck
  /** 用户点了「稍后」，本次会话内不再主动展开 */
  onDismiss?: () => void
}

/**
 * 顶栏更新胶囊 + 浮层。
 *
 * 刻意不做强阻断弹窗：用户可能正在盯一场直播，弹窗会直接打断工作。
 * 胶囊只在顶栏点亮，点开才展开详情与进度。
 */
export default function UpdatePill({ check, onDismiss }: Props) {
  const [open, setOpen] = useState(false)
  const [progress, setProgress] = useState<DownloadProgress | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [applying, setApplying] = useState(false)
  const timer = useRef<number | null>(null)

  const stopPolling = useCallback(() => {
    if (timer.current) {
      window.clearInterval(timer.current)
      timer.current = null
    }
  }, [])

  const poll = useCallback(async () => {
    try {
      const next = await updateApi.progress()
      setProgress(next)
      if (next.status === 'ready' || next.status === 'error') {
        stopPolling()
        if (next.status === 'error') setError(next.error)
        setBusy(false)
      }
    } catch {
      /* 轮询失败不打断用户 */
    }
  }, [stopPolling])

  const startPolling = useCallback(() => {
    if (timer.current) return
    timer.current = window.setInterval(() => void poll(), 400)
  }, [poll])

  useEffect(() => {
    // 打开浮层时同步一次已有进度（例如之前已下完）
    if (open) void poll()
    return stopPolling
  }, [open, poll, stopPolling])

  useEffect(() => () => stopPolling(), [stopPolling])

  // 强制更新提醒条通过自定义事件把浮层顶开（避免把更新状态提升到 App）
  useEffect(() => {
    const open_ = () => setOpen(true)
    window.addEventListener('livescope:open-update', open_)
    return () => window.removeEventListener('livescope:open-update', open_)
  }, [])

  const download = async () => {
    setBusy(true)
    setError('')
    try {
      const state = await updateApi.download()
      setProgress(state)
      if (state.status === 'error') {
        setError(state.error)
        setBusy(false)
        return
      }
      startPolling()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '下载失败')
      setBusy(false)
    }
  }

  const apply = async () => {
    setApplying(true)
    setError('')
    try {
      await updateApi.apply()
      // 主进程即将退出，界面会随窗口关闭；这里只做提示
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '更新失败')
      setApplying(false)
    }
  }

  if (!check.update_available) return null

  const version = check.manifest?.version ?? check.latest
  const ready = progress?.status === 'ready'
  const downloading = progress?.status === 'downloading' || progress?.status === 'verifying'
  const percent = progress?.percent ?? 0

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex h-control items-center gap-1.5 rounded-full border border-line-strong bg-elevated px-2.5 text-[11px] text-ink transition-colors hover:border-accent-line"
        title={`新版本 v${version} 可用`}
      >
        <ArrowUpCircle size={12} strokeWidth={1.8} style={{ color: 'var(--accent)' }} />
        <span className="tnum">v{version}</span>
        <span className="text-ink-muted">可更新</span>
      </button>

      {open && (
        <div className="app-no-drag absolute right-0 top-[calc(100%+8px)] z-40 w-[340px] overflow-hidden rounded-md border border-line-strong bg-surface shadow-[0_18px_48px_rgba(0,0,0,.55)]">
          <div className="flex items-center gap-2 border-b border-line-subtle px-3.5 py-2.5">
            <h4 className="text-[12.5px] font-semibold text-ink">发现新版本 v{version}</h4>
            <span className="tnum rounded-sm border border-line px-1.5 py-px text-[9.5px] text-ink-muted">
              {check.current} → {version}
            </span>
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                onDismiss?.()
              }}
              aria-label="关闭"
              className="ml-auto inline-flex h-5 w-5 items-center justify-center rounded-sm text-ink-muted hover:bg-white/[0.06] hover:text-ink"
            >
              <X size={12} strokeWidth={1.9} />
            </button>
          </div>

          <div className="px-3.5 py-3">
            <p className="whitespace-pre-line text-xs leading-[1.75] text-ink-secondary">
              {check.manifest?.release_notes || '本次更新未附带说明。'}
            </p>

            {/* 打消升级顾虑：用户最怕的是「更新完要重新激活/重新扫码」 */}
            <p className="mt-2 flex items-start gap-1.5 text-[10.5px] leading-[1.6] text-ink-muted">
              <ShieldCheck size={11} strokeWidth={1.7} className="mt-[2px] shrink-0" />
              更新仅替换程序文件，您的授权码与抖音登录态将完整保留
            </p>

            {progress?.total ? (
              <p className="tnum mt-2 text-2xs text-ink-muted">
                安装包 {formatBytes(progress.total)}
                {downloading && progress.speed ? ` · ${formatBytes(progress.speed)}/s` : ''}
              </p>
            ) : null}

            {(downloading || ready) && (
              <div className="mt-2.5">
                <div className="h-[3px] overflow-hidden rounded-full bg-white/[0.08]">
                  <div
                    className="h-full rounded-full transition-[width] duration-200"
                    style={{
                      width: `${ready ? 100 : percent}%`,
                      background: ready ? 'var(--state-live)' : 'var(--accent)',
                    }}
                  />
                </div>
                <p className="tnum mt-1.5 text-2xs text-ink-muted">
                  {progress?.status === 'verifying'
                    ? '正在校验 SHA256…'
                    : ready
                      ? '已下载并通过 SHA256 校验'
                      : `下载中 ${percent}%`}
                </p>
              </div>
            )}

            {error && (
              <p className="mt-2 rounded-sm px-2 py-1.5 text-2xs" style={{ background: 'var(--state-error-bg)', color: 'var(--state-error)' }}>
                {error}
              </p>
            )}

            {applying ? (
              <p className="mt-3 text-2xs text-ink-muted">正在重启并替换文件，窗口会自动关闭…</p>
            ) : (
              <div className="mt-3 flex items-center gap-2">
                {!ready && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void download()}
                    className="inline-flex h-7 flex-1 items-center justify-center gap-1.5 rounded-sm border border-line bg-elevated text-[11.5px] text-ink transition-colors hover:border-line-strong disabled:opacity-50"
                  >
                    <Download size={12} strokeWidth={1.8} />
                    {busy ? '准备中…' : downloading ? '下载中…' : '下载更新'}
                  </button>
                )}
                <button
                  type="button"
                  disabled={!ready}
                  onClick={() => void apply()}
                  title={ready ? '关闭窗口并替换为新版本' : '安装包下载并校验完成后可重启更新'}
                  className={
                    ready
                      ? 'inline-flex h-7 flex-1 items-center justify-center gap-1.5 rounded-sm bg-ink text-[11.5px] font-medium text-canvas transition-opacity hover:opacity-90'
                      : 'inline-flex h-7 flex-1 cursor-not-allowed items-center justify-center gap-1.5 rounded-sm border border-line-subtle bg-transparent text-[11.5px] font-medium text-ink-muted opacity-60'
                  }
                >
                  <RotateCw size={12} strokeWidth={1.9} />
                  立即重启更新
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
