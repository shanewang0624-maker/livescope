import { useState } from 'react'
import { ChevronsLeft, ChevronsRight, Plus, RefreshCw } from 'lucide-react'
import type { Room } from '../mocks/feed'

interface Props {
  rooms: Room[]
  activeId: string
  onSelect: (id: string) => void
  onToggle: (id: string) => void
  collapsed: boolean
  onToggleCollapse: () => void
}

export default function RoomList({ rooms, activeId, onSelect, onToggle, collapsed, onToggleCollapse }: Props) {
  const [query, setQuery] = useState('')
  const shown = rooms.filter((r) => !query || r.name.toLowerCase().includes(query.toLowerCase()))
  const liveCount = rooms.filter((r) => r.live).length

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
          <button type="button" className="titlebar-btn h-6 w-6" title="刷新全部">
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
          >
            <Plus size={11} strokeWidth={2} />
          </button>
        </div>
      </div>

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
          <div className="px-3 py-10 text-center text-xs text-ink-muted">没有匹配的账号</div>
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
