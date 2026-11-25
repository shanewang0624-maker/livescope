import { useEffect, useRef, useState } from 'react'
import { Check, Copy, KeyRound, ShieldCheck } from 'lucide-react'
import { licenseApi, type LicenseStatus } from '../lib/api'

interface Props {
  status: LicenseStatus
  onActivated: (status: LicenseStatus) => void
}

/**
 * 未激活 / 已过期时的拦截模态。
 *
 * 设计取向：不吓人、不营销，像一个"仪器上锁"的状态面板 ——
 * 左侧是机器码（要发给发行方），右侧是授权码输入。
 */
export default function LicenseGate({ status, onActivated }: Props) {
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const inputRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    inputRef.current?.focus()
  }, [])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(status.machine_code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      setError('复制失败，请手动选中机器码')
    }
  }

  const activate = async () => {
    const value = token.trim()
    if (!value) {
      setError('请粘贴授权码')
      return
    }
    setBusy(true)
    setError('')
    try {
      const next = await licenseApi.activate(value)
      onActivated(next)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '激活失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-canvas/85 p-4 backdrop-blur-[2px]">
      <div className="w-[520px] overflow-hidden rounded-lg border border-line-strong bg-surface shadow-[0_24px_80px_rgba(0,0,0,.6)]">
        {/* 头部 */}
        <div className="flex items-center gap-2.5 border-b border-line-subtle px-5 py-3.5">
          <span className="flex h-[26px] w-[26px] items-center justify-center gap-[2px] rounded-sm bg-ink">
            {[9, 17, 13, 7].map((h, i) => (
              <i key={i} className="block w-[2px] rounded-[1px] bg-canvas" style={{ height: h }} />
            ))}
          </span>
          <div className="min-w-0">
            <h2 className="text-[14px] font-semibold leading-tight text-ink">激活观播台</h2>
            <p className="mt-0.5 text-2xs text-ink-muted">
              {status.source === 'expired' ? '授权已到期，请续期后重新激活' : '本机尚未获得有效授权'}
            </p>
          </div>
          <span className="state-dot ml-auto" style={{ color: 'var(--state-warn)' }}>
            未授权
          </span>
        </div>

        <div className="space-y-3 px-5 py-3.5">
          {/* 机器码 */}
          <div>
            <label className="mb-1.5 block text-2xs font-medium uppercase tracking-wider text-ink-muted">
              本机机器码
            </label>
            <div className="flex items-stretch gap-2">
              <div className="flex min-w-0 flex-1 items-center rounded-sm border border-line bg-elevated px-3 py-2 font-mono text-[13px] tracking-[0.14em] text-ink">
                {status.machine_code}
              </div>
              <button
                type="button"
                onClick={copy}
                className="inline-flex h-control shrink-0 items-center gap-1.5 self-center rounded-sm border border-line bg-elevated px-2.5 text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink"
              >
                {copied ? <Check size={11} strokeWidth={2} /> : <Copy size={11} strokeWidth={1.7} />}
                {copied ? '已复制' : '复制'}
              </button>
            </div>
            <p className="mt-1 text-2xs leading-[1.6] text-ink-muted">
              把机器码发给发行方换取授权码。它由系统 GUID 与硬件信息推导，不含个人数据。
            </p>
          </div>

          {/* 授权码 */}
          <div>
            <label className="mb-1.5 block text-2xs font-medium uppercase tracking-wider text-ink-muted">
              授权码
            </label>
            <textarea
              ref={inputRef}
              value={token}
              onChange={(e) => {
                setToken(e.target.value)
                setError('')
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void activate()
              }}
              rows={3}
              spellCheck={false}
              placeholder="粘贴发行方提供的授权码（形如 eyJ… . tQQ…），Ctrl+Enter 直接激活"
              className="w-full resize-none rounded-sm border border-line bg-elevated px-3 py-2 font-mono text-[11px] leading-[1.6] text-ink outline-none transition-colors placeholder:text-ink-muted/70 focus:border-accent-line"
            />
          </div>

          {error && (
            <div
              className="flex items-start gap-2 rounded-sm border border-line px-2.5 py-2 text-xs"
              style={{ borderLeft: '2px solid var(--state-error)', background: 'var(--state-error-bg)' }}
            >
              <span className="leading-[1.6] text-ink">{error}</span>
            </div>
          )}

          <button
            type="button"
            disabled={busy}
            onClick={() => void activate()}
            className="inline-flex h-9 w-full items-center justify-center gap-2 rounded-sm bg-ink text-[13px] font-medium text-canvas transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            <KeyRound size={13} strokeWidth={1.8} />
            {busy ? '校验中…' : '激活'}
          </button>

          <div className="flex items-center gap-1.5 text-2xs text-ink-muted">
            <ShieldCheck size={12} strokeWidth={1.6} />
            Ed25519 离线验签，不上传任何数据，断网可用
          </div>

          {/* 操作路径：把「下一步做什么」直接摆在弹窗里，不用去翻文档 */}
          <ol className="space-y-1 rounded-sm border border-line-subtle bg-elevated/60 px-3 py-2 text-2xs leading-[1.7] text-ink-secondary">
            <li>1. 复制上方机器码</li>
            <li>2. 联系发行方获取授权码（一机一码）</li>
            <li>3. 粘贴激活 —— 更新软件不会丢失授权</li>
          </ol>

          <p className="text-center text-[10.5px] leading-[1.6] text-ink-muted/80">
            仅供个人学习与内部测试，严禁商业用途及二次分发
          </p>
        </div>
      </div>
    </div>
  )
}
