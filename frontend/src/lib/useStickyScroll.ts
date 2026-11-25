import { useCallback, useEffect, useRef, useState } from 'react'
import type { VirtuosoHandle } from 'react-virtuoso'

export interface StickyScroll {
  listRef: React.RefObject<VirtuosoHandle>
  atBottom: boolean
  unread: number
  onAtBottomChange: (atBottom: boolean) => void
  scrollToBottom: () => void
  /** 有新内容时 Virtuoso 是否应该自动吸底 */
  followOutput: 'auto' | false
}

/**
 * 智能吸底：
 * - 停在底部时，新内容自动滚到底；
 * - 用户向上翻看历史时立刻暂停自动滚动，并累计「未读」条数；
 * - 回到底部（手动滚到底或点胶囊）后未读清零。
 */
export function useStickyScroll(total: number): StickyScroll {
  const listRef = useRef<VirtuosoHandle>(null)
  const [atBottom, setAtBottom] = useState(true)
  const [unread, setUnread] = useState(0)
  const lastTotal = useRef(total)
  const atBottomRef = useRef(true)

  useEffect(() => {
    const delta = total - lastTotal.current
    lastTotal.current = total
    if (delta <= 0) {
      // 列表被截断（超过上限后丢弃旧数据）时不需要累计
      if (total === 0) setUnread(0)
      return
    }
    if (!atBottomRef.current) setUnread((n) => n + delta)
  }, [total])

  const onAtBottomChange = useCallback((next: boolean) => {
    atBottomRef.current = next
    setAtBottom(next)
    if (next) setUnread(0)
  }, [])

  const scrollToBottom = useCallback(() => {
    // 用瞬时定位而不是 smooth：高频流下 smooth 永远追不上新内容，
    // 会一直停在半路，导致 atBottom 状态反复抖动。
    listRef.current?.scrollToIndex({ index: 'LAST', align: 'end', behavior: 'auto' })
    atBottomRef.current = true
    setAtBottom(true)
    setUnread(0)
    // 补一次：点击瞬间仍在到达的新消息可能又把列表顶起来
    window.setTimeout(() => {
      listRef.current?.scrollToIndex({ index: 'LAST', align: 'end', behavior: 'auto' })
    }, 120)
  }, [])

  return {
    listRef,
    atBottom,
    unread,
    onAtBottomChange,
    scrollToBottom,
    followOutput: atBottom ? 'auto' : false,
  }
}
