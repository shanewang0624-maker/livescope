import { useEffect, useRef, useState } from 'react'
import { Virtuoso } from 'react-virtuoso'
import { fmtTime, type ChatMessage } from '../mocks/feed'
import { useStickyScroll } from '../lib/useStickyScroll'
import NewItemsPill from './NewItemsPill'

export default function DanmakuPanel({ messages }: { messages: ChatMessage[] }) {
  // 需要 Virtuoso 真实的滚动容器才能区分「用户上翻」和「被新内容顶起来」。
  // 不能用 Virtuoso 的 scrollerRef prop —— 它会顶掉内部滚动引用，直接让 followOutput 失效。
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const [scroller, setScroller] = useState<HTMLElement | null>(null)
  useEffect(() => {
    if (scroller) return
    const node = wrapRef.current?.querySelector('div.scroll-soft') as HTMLElement | null
    if (node) setScroller(node)
  }, [scroller, messages.length])
  const sticky = useStickyScroll(messages.length, scroller)

  return (
    <section className="panel flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-head">
        <h3 className="text-[13px] font-semibold text-ink">实时弹幕</h3>
        <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
          {messages.length}
        </span>
        <span className="ml-auto text-2xs text-ink-muted">
          {sticky.paused ? '已暂停吸底' : '跟随最新'}
        </span>
      </div>

      <div
        ref={wrapRef}
        className="relative min-h-0 flex-1"
        data-scroller={scroller ? '1' : '0'}
        data-sticky={sticky.paused ? 'paused' : 'follow'}
      >
        {messages.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-ink-muted">暂无弹幕</div>
        ) : (
          <Virtuoso
            ref={sticky.listRef}
            data={messages}
            followOutput={sticky.followOutput}
            atBottomStateChange={sticky.onAtBottomChange}
            atBottomThreshold={24}
            increaseViewportBy={{ top: 200, bottom: 600 }}
            className="scroll-soft"
            // 尾部留白：Virtuoso 触底判定会留下十几像素残差，
            // 有这段空白垫着，被切掉的只会是留白，最后一条弹幕始终完整可读。
            components={{ Footer: () => <div className="h-3.5" /> }}
            itemContent={(_, m) => (
              <div className="flex items-start gap-2 px-2.5 py-[5px] transition-colors hover:bg-white/[0.025]">
                {/* 用户名与正文行内流式排版：换行时不会把正文挤成孤字 */}
                <p className="min-w-0 flex-1 text-xs leading-[1.6] text-ink">
                  <strong className="mr-1.5 font-medium text-ink-secondary">{m.user}</strong>
                  <span>{m.text}</span>
                </p>
                <time className="tnum shrink-0 pt-[3px] text-[10px] leading-none text-ink-muted">
                  {fmtTime(m.ts)}
                </time>
              </div>
            )}
          />
        )}
        <NewItemsPill unread={sticky.unread} onClick={sticky.scrollToBottom} />
      </div>

      <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
        <span>全场分析</span>
        <span className="tnum">{messages.length} 条</span>
      </div>
    </section>
  )
}
