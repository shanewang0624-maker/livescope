import { useState } from 'react'
import { Plus, RefreshCw } from 'lucide-react'
import type { Room } from '../mocks/feed'

interface Props {
  rooms: Room[]
  activeId: string
  onSelect: (id: string) => void
  onToggle: (id: string) => void
}

export default function RoomList({ rooms, activeId, onSelect, onToggle }: Props) {
  const [query, setQuery] = useState('')
  const shown = rooms.filter((r) => !query || r.name.toLowerCase().includes(query.toLowerCase()))
  const liveCount = rooms.filter((r) => r.live).length

  return (
    <aside className="panel flex w-[286px] shrink-0 flex-col overflow-hidden">
      <div className="panel-head">
        <div className="flex items-center gap-1.5">
          <h2 className="text-[12.5px] font-semibold text-ink">直播间</h2>
          <span className="tnum rounded-sm border border-line bg-subtle px-1.5 py-px text-2xs leading-relaxed text-ink-secondary">
            {rooms.length}
          </span>
          <span className="state-dot text-2xs" style={{ color: 'var(--state-live)' }}>
            {liveCount} 在播
          </span>
        </div>
        <div className="ml-auto flex items-center gap-1">
          <button type="button" className="titlebar-btn h-6 w-6" title="刷新全部">
            <RefreshCw size={12} strokeWidth={1.6} />
          </button>
          <button
            type="button"
            className="inline-flex h-6 items-center gap-1 rounded-sm border border-line bg-subtle px-2 text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink"
          >
            <Plus size={11} strokeWidth={2} /> 添加
          </button>
        </div>
      </div>

      <div className="border-b border-line-subtle px-3 py-2">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="筛选账号"
          className="h-6 w-full rounded-sm border border-line bg-subtle px-2 text-2xs text-ink outline-none placeholder:text-ink-muted focus:border-accent-line"
        />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {shown.map((room) => {
          const active = room.id === activeId
          return (
            <button
              key={room.id}
              type="button"
              onClick={() => onSelect(room.id)}
              className="flex w-full items-center gap-2.5 border-b border-line-subtle px-3 py-2.5 text-left transition-colors"
              style={active ? { background: 'var(--bg-elevated)', boxShadow: 'inset 2px 0 var(--accent)' } : undefined}
              onMouseEnter={(e) => {
                if (!active) e.currentTarget.style.background = 'rgba(255,255,255,.03)'
              }}
              onMouseLeave={(e) => {
                if (!active) e.currentTarget.style.background = 'transparent'
              }}
            >
              <Avatar room={room} />
              <div className="min-w-0 flex-1">
                <div className="truncate text-[12.5px] font-semibold text-ink">{room.name}</div>
                <div className="mt-0.5 flex items-center gap-1.5">
                  <span
                    className="state-dot text-2xs"
                    style={{ color: room.live ? 'var(--state-live)' : 'var(--text-muted)' }}
                  >
                    {room.live ? '直播中' : '未开播'}
                  </span>
                  {room.live && (
                    <span className="tnum text-2xs text-ink-secondary">
                      · {room.online.toLocaleString()} 人在线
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
                className="shrink-0 rounded-sm px-1.5 py-1 text-2xs transition-colors hover:bg-subtle"
                style={{ color: room.monitored ? 'var(--text-muted)' : 'var(--state-warn)' }}
              >
                <span className="flex items-center gap-1">
                  <i
                    className="h-[5px] w-[5px] rounded-full"
                    style={{
                      background: room.monitored ? 'var(--state-live)' : 'var(--state-warn)',
                      opacity: room.monitored ? 0.55 : 1,
                    }}
                  />
                  {room.monitored ? '监控中' : '已暂停'}
                </span>
              </button>
            </button>
          )
        })}
        {shown.length === 0 && (
          <div className="px-3 py-10 text-center text-xs text-ink-muted">没有匹配的账号</div>
        )}
      </div>
    </aside>
  )
}

function Avatar({ room }: { room: Room }) {
  return (
    <span
      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-line text-xs font-semibold"
      style={{
        background: `oklch(0.32 0.045 ${room.avatarHue})`,
        color: `oklch(0.86 0.06 ${room.avatarHue})`,
      }}
    >
      {room.name.slice(0, 1)}
    </span>
  )
}
