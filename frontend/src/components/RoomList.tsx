import { useState } from 'react'
import { ChevronsLeft, ChevronsRight, Loader2, Plus, RefreshCw, X } from 'lucide-react'
import type { Room } from '../mocks/feed'

interface Props {
  rooms: Room[]
  activeId: string
  onSelect: (id: string) => void
  onToggle: (id: string) => void
  collapsed: boolean
  onToggleCollapse: () => void
  /** 添加直播间：成功返回 null，失败返回错误文案 */
  onAdd?: (url: string, name: string) => Promise<string | null>
  onRefresh?: () => void
}

export default function RoomList({
  rooms,
  activeId,
  onSelect,
  onToggle,
  collapsed,
  onToggleCollapse,
  onAdd,
  onRefresh,
}: Props) {
  const [query, setQuery] = useState('')
  const [adding, setAdding] = useState(false)
  const [url, setUrl] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const shown = rooms.filter((r) => !query || r.name.toLowerCase().includes(query.toLowerCase()))
  const liveCount = rooms.filter((r) => r.live).length

  const submit = async () => {
    if (!onAdd) return
    const value = url.trim()
    if (!value) {
      setError('请粘贴抖音直播间链接')
      return
    }
    setBusy(true)
    setError('')
    const message = await onAdd(value, name.trim())
    setBusy(false)
    if (message) {
      setError(message)
      return
    }
    setAdding(false)
    setUrl('')
    setName('')
  }

  if (collapsed) {
    return (
      <aside className="panel flex w-[58px] shrink-0 flex-col items-center overflow-hidden py-1.5">
        <button type="button" className="titlebar-btn h-7 w-7" title="展开列表" onClick={onToggleCollapse}>
          <ChevronsRight size={13} strokeWidth={1.7} />
        </button>
        <div className="mt-2 flex min-h-0 flex-1 flex-col items-center gap-1.5 overflow-y-auto px-1">
          {shown.map((room) => {
            const active = room.id === activeId
            return (
              <button
                key={room.id}
                type="button"
                onClick={() => onSelect(room.id)}
                title={room.name}
                className="relative flex h-9 w-9 shrink-0 items-center justify-center rounded-md transition-colors hover:bg-white/[0.05]"
                style={active ? { background: 'var(--bg-elevated)' } : undefined}
              >
                {active && (
                  <i className="absolute -left-1 top-1/2 h-5 w-[2px] -translate-y-1/2 rounded-full bg-ink" />
                )}
                <Avatar room={room} size={28} />
              </button>
            )
          })}
        </div>
        <span className="tnum mt-1.5 text-[10px] text-ink-muted">{liveCount} 在播</span>
      </aside>
    )
  }

  return (
    <aside className="panel flex w-[256px] shrink-0 flex-col overflow-hidden">
      <div className="panel-head">
        <div className="flex min-w-0 items-center gap-1.5">
          <h2 className="text-[12.5px] font-semibold text-ink">直播间</h2>
          <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs leading-relaxed text-ink-secondary">
            {rooms.length}
          </span>
          <span className="state-dot shrink-0 text-2xs" style={{ color: 'var(--state-live)' }}>
            {liveCount} 在播
          </span>
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            className="titlebar-btn h-6 w-6"
            title="刷新全部（重新读取房间列表）"
            onClick={onRefresh}
          >
            <RefreshCw size={12} strokeWidth={1.6} />
          </button>
          <button type="button" className="titlebar-btn h-6 w-6" title="收起列表" onClick={onToggleCollapse}>
            <ChevronsLeft size={13} strokeWidth={1.7} />
          </button>
        </div>
      </div>

      <div className="px-2.5 pb-1.5 pt-2">
        <div className="flex items-center gap-1.5">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="筛选账号"
            className="h-6 min-w-0 flex-1 rounded-sm border border-line bg-subtle px-2 text-2xs text-ink outline-none transition-colors placeholder:text-ink-muted focus:border-line-strong"
          />
          <button
            type="button"
            className="inline-flex h-6 shrink-0 items-center gap-1 rounded-sm border border-line px-1.5 text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink"
            title="添加直播间"
            onClick={() => {
              setAdding(true)
              setError('')
            }}
          >
            <Plus size={11} strokeWidth={2} />
          </button>
        </div>
      </div>

      {/* 添加直播间：粘贴 live.douyin.com 链接即可，不需要登录态导出 */}
      {adding && (
        <div className="mx-2.5 mb-1.5 rounded-sm border border-line bg-elevated p-2">
          <div className="mb-1.5 flex items-center gap-1">
            <span className="text-2xs font-medium text-ink">添加直播间</span>
            <button
              type="button"
              onClick={() => setAdding(false)}
              className="ml-auto inline-flex h-4 w-4 items-center justify-center rounded-sm text-ink-muted hover:text-ink"
              aria-label="关闭"
            >
              <X size={11} strokeWidth={2} />
            </button>
          </div>
          <input
            autoFocus
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void submit()
            }}
            placeholder="https://live.douyin.com/123456789"
            className="h-6 w-full rounded-sm border border-line bg-subtle px-2 text-2xs text-ink outline-none placeholder:text-ink-muted focus:border-line-strong"
          />
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void submit()
            }}
            placeholder="备注名（可留空，自动取主播昵称）"
            className="mt-1.5 h-6 w-full rounded-sm border border-line bg-subtle px-2 text-2xs text-ink outline-none placeholder:text-ink-muted focus:border-line-strong"
          />
          {error && <div className="mt-1.5 text-[10px] leading-snug text-warn">{error}</div>}
          <div className="mt-1.5 flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => void submit()}
              disabled={busy}
              className="inline-flex h-6 items-center gap-1 rounded-sm border border-line-strong bg-subtle px-2 text-2xs text-ink transition-colors hover:bg-white/[0.06] disabled:opacity-60"
            >
              {busy && <Loader2 size={10} strokeWidth={2} className="animate-spin" />}
              添加并开始监控
            </button>
            <span className="text-[10px] leading-snug text-ink-muted">首次采集约 20–40 秒</span>
          </div>
        </div>
      )}

      <div className="scroll-soft min-h-0 flex-1 overflow-y-auto pb-1">
        {shown.map((room) => {
          const active = room.id === activeId
          return (
            <div
              key={room.id}
              role="button"
              tabIndex={0}
              onClick={() => onSelect(room.id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') onSelect(room.id)
              }}
              className="group relative flex w-full cursor-pointer items-center gap-2.5 rounded-sm px-2.5 py-2 text-left transition-colors hover:bg-white/[0.035] focus-visible:bg-white/[0.035] focus-visible:outline-none"
              style={active ? { background: 'var(--bg-elevated)' } : undefined}
            >
              {active && (
                <i className="absolute left-0 top-1/2 h-6 w-[2px] -translate-y-1/2 rounded-r-full bg-ink" />
              )}
              <Avatar room={room} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="min-w-0 truncate text-[12.5px] font-medium text-ink">{room.name}</span>
                  <span
                    className="h-[5px] w-[5px] shrink-0 rounded-full"
                    style={{
                      background: room.live ? 'var(--state-live)' : 'var(--text-muted)',
                      opacity: room.live ? 1 : 0.55,
                    }}
                  />
                  {room.live && (
                    <span className="tnum ml-auto shrink-0 text-[10px] text-ink-muted">
                      {formatOnline(room.online)}
                    </span>
                  )}
                </div>
                <div className="mt-0.5 truncate text-2xs text-ink-muted">{room.title}</div>
              </div>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  onToggle(room.id)
                }}
                title={room.monitored ? '暂停监控' : '开启监控'}
                className="absolute right-1.5 top-1/2 hidden h-5 -translate-y-1/2 items-center gap-1 rounded-sm bg-elevated px-1.5 text-[10px] transition-colors hover:text-ink group-hover:flex"
                style={{ color: room.monitored ? 'var(--text-muted)' : 'var(--state-warn)' }}
              >
                {room.monitored ? '监控中' : '已暂停'}
              </button>
            </div>
          )
        })}
        {shown.length === 0 && (
          <div className="px-3 py-10 text-center text-xs leading-relaxed text-ink-muted">
            {rooms.length === 0 ? (
              <>
                还没有直播间
                <br />
                <span className="text-[10.5px]">点右上角 + 粘贴抖音直播间链接</span>
              </>
            ) : (
              '没有匹配的账号'
            )}
          </div>
        )}
      </div>
    </aside>
  )
}

function formatOnline(n: number): string {
  return n >= 10000 ? `${(n / 10000).toFixed(1)}万` : n.toLocaleString()
}

function Avatar({ room, size = 30 }: { room: Room; size?: number }) {
  return (
    <span
      className="flex shrink-0 items-center justify-center rounded-full text-xs font-semibold"
      style={{
        width: size,
        height: size,
        background: `oklch(0.32 0.045 ${room.avatarHue})`,
        color: `oklch(0.88 0.06 ${room.avatarHue})`,
        fontSize: size <= 28 ? 11 : 12,
      }}
    >
      {room.name.slice(0, 1)}
    </span>
  )
}
