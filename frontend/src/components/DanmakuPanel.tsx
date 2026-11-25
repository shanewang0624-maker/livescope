import { Virtuoso } from 'react-virtuoso'
import { fmtTime, type ChatMessage } from '../mocks/feed'

export default function DanmakuPanel({ messages }: { messages: ChatMessage[] }) {
  return (
    <section className="panel flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-head">
        <h3 className="text-[13px] font-semibold text-ink">实时弹幕</h3>
        <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
          {messages.length}
        </span>
        <span className="ml-auto text-2xs text-ink-muted">虚拟列表 · rAF 合批</span>
      </div>

      <div className="min-h-0 flex-1">
        {messages.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-ink-muted">
            暂无弹幕
          </div>
        ) : (
          <Virtuoso
            data={messages}
            followOutput="auto"
            increaseViewportBy={{ top: 200, bottom: 600 }}
            itemContent={(_, m) => (
              <div className="flex items-start gap-2 px-2.5 py-[5px] text-xs leading-[1.55] transition-colors hover:bg-white/[0.025]">
                <strong className="shrink-0 font-medium text-ink-secondary">{m.user}</strong>
                <p className="min-w-0 flex-1 text-ink">{m.text}</p>
                <time className="tnum ml-auto shrink-0 pt-px text-2xs text-ink-muted">{fmtTime(m.ts)}</time>
              </div>
            )}
          />
        )}
      </div>

      <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
        <span>全场分析</span>
        <span className="tnum">{messages.length} 条</span>
      </div>
    </section>
  )
}
