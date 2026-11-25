import { useEffect, useRef, useState } from 'react'
import { Virtuoso } from 'react-virtuoso'
import { Copy, Download } from 'lucide-react'
import { fmtTime, type SpeechLine } from '../mocks/feed'
import { useStickyScroll } from '../lib/useStickyScroll'
import NewItemsPill from './NewItemsPill'

export default function SpeechPanel({
  lines,
  audioState,
  audioError,
}: {
  lines: SpeechLine[]
  audioState?: string
  audioError?: string | null
}) {
  const broken = audioState === 'error'
  const label = broken ? '录音中断' : audioState === 'recording' ? '识别中' : '准备中'
  const tone = broken ? 'var(--state-warn)' : audioState === 'recording' ? 'var(--state-live)' : 'var(--text-muted)'
  // 取真实滚动容器；不要用 Virtuoso 的 scrollerRef prop（会顶掉内部滚动引用）
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const [scroller, setScroller] = useState<HTMLElement | null>(null)
  useEffect(() => {
    if (scroller) return
    const node = wrapRef.current?.querySelector('div.scroll-soft') as HTMLElement | null
    if (node) setScroller(node)
  }, [scroller, lines.length])
  const sticky = useStickyScroll(lines.length, scroller)

  return (
    <section className="panel flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-head">
        <h3 className="text-[13px] font-semibold text-ink">实时话术</h3>
        <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
          {lines.length}
        </span>
        <span
          className="state-dot ml-1 text-2xs"
          style={{ color: tone }}
          title={broken ? audioError || '音频采集中断，正在自动重试' : undefined}
        >
          {label}
        </span>
        <div className="ml-auto flex items-center gap-0.5">
          <button type="button" className="titlebar-btn h-6 w-6" title="复制">
            <Copy size={12} strokeWidth={1.6} />
          </button>
          <button type="button" className="titlebar-btn h-6 w-6" title="导出">
            <Download size={12} strokeWidth={1.6} />
          </button>
        </div>
      </div>

      <div ref={wrapRef} className="relative min-h-0 flex-1">
        {lines.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-ink-muted">等待主播开播…</div>
        ) : (
          <Virtuoso
            ref={sticky.listRef}
            data={lines}
            followOutput={sticky.followOutput}
            atBottomStateChange={sticky.onAtBottomChange}
            atBottomThreshold={24}
            increaseViewportBy={{ top: 200, bottom: 400 }}
            className="scroll-soft"
            components={{ Footer: () => <div className="h-3" /> }}
            itemContent={(_, line) => (
              <div className="flex gap-3 px-3 py-2.5 transition-colors hover:bg-white/[0.022]">
                <time className="tnum w-[38px] shrink-0 pt-[3px] text-[10.5px] leading-none text-ink-muted">
                  {fmtTime(line.ts)}
                </time>
                <p className="min-w-0 flex-1 text-[13px] leading-[1.72] text-ink">{line.text}</p>
              </div>
            )}
          />
        )}
        <NewItemsPill unread={sticky.unread} onClick={sticky.scrollToBottom} label="段新话术" />
      </div>

      <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
        <span>本地转写 · 延迟约 1.2s</span>
        <span className="tnum">共 {lines.length} 段</span>
      </div>
    </section>
  )
}
