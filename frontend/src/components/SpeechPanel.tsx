import { Virtuoso } from 'react-virtuoso'
import { Copy, Download } from 'lucide-react'
import { fmtTime, type SpeechLine } from '../mocks/feed'

export default function SpeechPanel({ lines }: { lines: SpeechLine[] }) {
  return (
    <section className="panel flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-head">
        <h3 className="text-[13px] font-semibold text-ink">实时话术</h3>
        <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
          {lines.length}
        </span>
        <span className="state-dot ml-1 text-2xs" style={{ color: 'var(--state-live)' }}>
          识别中
        </span>
        <div className="ml-auto flex items-center gap-1">
          <button type="button" className="titlebar-btn h-6 w-6" title="复制">
            <Copy size={12} strokeWidth={1.6} />
          </button>
          <button type="button" className="titlebar-btn h-6 w-6" title="导出">
            <Download size={12} strokeWidth={1.6} />
          </button>
        </div>
      </div>

      <div className="min-h-0 flex-1">
        {lines.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-ink-muted">
            等待主播开播…
          </div>
        ) : (
          <Virtuoso
            data={lines}
            followOutput="auto"
            increaseViewportBy={{ top: 200, bottom: 400 }}
            itemContent={(_, line) => (
              <div
                className="grid grid-cols-[56px_minmax(0,1fr)] border-b border-line-subtle px-3 py-[11px] transition-colors hover:bg-white/[0.025]"
                style={{ gridTemplateColumns: '56px minmax(0,1fr)' }}
              >
                <time className="tnum pt-0.5 text-xs text-ink-muted">{fmtTime(line.ts)}</time>
                <p className="text-[13px] leading-[1.72] text-ink">{line.text}</p>
              </div>
            )}
          />
        )}
      </div>

      <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
        <span>本地转写 · 延迟约 1.2s</span>
        <span className="tnum">共 {lines.length} 段</span>
      </div>
    </section>
  )
}
