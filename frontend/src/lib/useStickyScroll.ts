import { useCallback, useEffect, useRef, useState } from 'react'
import type { VirtuosoHandle } from 'react-virtuoso'

export interface StickyScroll {
  listRef: React.RefObject<VirtuosoHandle>
  atBottom: boolean
  /** 用户主动向上翻看历史 → 自动吸底被暂停 */
  paused: boolean
  unread: number
  onAtBottomChange: (atBottom: boolean) => void
  scrollToBottom: () => void
  /** 有新内容时 Virtuoso 是否应该自动吸底 */
  followOutput: 'auto' | false
}

/**
 * 智能吸底。
 *
 * 关键点：**用「用户意图」驱动，而不是「当前是否在底部」驱动**。
 * 高频流（50 条/秒）下，内容增长速度会超过自动滚动速度，
 * 底部的判定会瞬间变成 false —— 如果拿 atBottom 当开关，
 * 吸底就会在压测中被自己关掉。所以这里区分两种情况：
 *
 * - 用户滚轮/触控/键盘向上 → paused = true，立即停滚 + 计未读
 * - 仅仅是被新内容顶起来     → 保持跟随，下一帧自动追回底部
 */
export function useStickyScroll(total: number, scroller?: HTMLElement | null): StickyScroll {
  const listRef = useRef<VirtuosoHandle>(null)
  const [atBottom, setAtBottom] = useState(true)
  const [paused, setPaused] = useState(false)
  const [unread, setUnread] = useState(0)

  const lastTotal = useRef(total)
  const pausedRef = useRef(false)
  const atBottomRef = useRef(true)
  const didInit = useRef(false)

  const setPausedBoth = useCallback((next: boolean) => {
    pausedRef.current = next
    setPaused(next)
  }, [])

  // 首次拿到数据时强制落到最底部。
  // Virtuoso 的 followOutput 只对「已在底部」的列表生效，
  // 首帧如果渲染在顶部就永远不会自己追到底。
  // 注意：Virtuoso 与数据是同一次渲染挂载的，effect 执行时 listRef 还是 null，
  // 必须补几帧重试，否则这次吸底会静默失败。
  useEffect(() => {
    if (didInit.current || total === 0) return
    didInit.current = true
    const jump = () => listRef.current?.scrollToIndex({ index: 'LAST', align: 'end', behavior: 'auto' })
    jump()
    window.setTimeout(jump, 60)
    window.setTimeout(jump, 260)
  }, [total])

  useEffect(() => {
    const delta = total - lastTotal.current
    lastTotal.current = total
    if (delta <= 0) {
      if (total === 0) setUnread(0)
      return
    }
    if (pausedRef.current) setUnread((n) => n + delta)
  }, [total])

  // 只认「真实用户输入」来判断意图。
  // 不能靠 scrollTop 方向：虚拟列表在重排/回收行时会自己改 scrollTop，
  // 高频流下这种抖动会把吸底误判成「用户上翻」，于是自动跟随被莫名关掉。
  useEffect(() => {
    if (!scroller) return
    let lastTop = scroller.scrollTop
    let dragging = false // 正在拖滚动条（pointerdown 直接命中 scroller 元素）

    const atEnd = () => scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 24

    const onScroll = () => {
      const top = scroller.scrollTop
      if (dragging) {
        if (top < lastTop - 2) setPausedBoth(true)
        else if (atEnd() && top > lastTop + 2) {
          setPausedBoth(false)
          setUnread(0)
        }
      }
      lastTop = top
    }
    const onWheel = (e: WheelEvent) => {
      if (e.deltaY < 0) setPausedBoth(true)
      else if (e.deltaY > 0 && atEnd()) {
        setPausedBoth(false)
        setUnread(0)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (['ArrowUp', 'PageUp', 'Home'].includes(e.key)) setPausedBoth(true)
      else if (['ArrowDown', 'PageDown', 'End'].includes(e.key) && atEnd()) {
        setPausedBoth(false)
        setUnread(0)
      }
    }
    const onPointerDown = (e: PointerEvent) => {
      // 点滚动条时事件目标是 scroller 自身；点内容不会命中这里
      if (e.target === scroller) dragging = true
    }
    const onPointerUp = () => {
      dragging = false
    }
    const onTouchStart = () => setPausedBoth(true)

    scroller.addEventListener('scroll', onScroll, { passive: true })
    scroller.addEventListener('wheel', onWheel, { passive: true })
    scroller.addEventListener('pointerdown', onPointerDown, { passive: true })
    scroller.addEventListener('touchstart', onTouchStart, { passive: true })
    window.addEventListener('pointerup', onPointerUp)
    window.addEventListener('keydown', onKey)
    return () => {
      scroller.removeEventListener('scroll', onScroll)
      scroller.removeEventListener('wheel', onWheel)
      scroller.removeEventListener('pointerdown', onPointerDown)
      scroller.removeEventListener('touchstart', onTouchStart)
      window.removeEventListener('pointerup', onPointerUp)
      window.removeEventListener('keydown', onKey)
    }
  }, [scroller, setPausedBoth])

  const onAtBottomChange = useCallback((next: boolean) => {
    atBottomRef.current = next
    setAtBottom(next)
    // 注意：这里**不能**因为「触底」就解除暂停。
    // 高频流下用户上翻后 40ms 内就有一条新消息到达，缓冲期的自动滚动
    // 会把状态瞬间判回底部，暂停就形同虚设。解除暂停只认两种输入：
    // 用户自己下滑到底（scroll 处理器）或点胶囊（scrollToBottom）。
  }, [])

  const scrollToBottom = useCallback(() => {
    // 用瞬时定位而不是 smooth：高频流下 smooth 永远追不上新内容，
    // 会一直停在半路，导致状态反复抖动。
    listRef.current?.scrollToIndex({ index: 'LAST', align: 'end', behavior: 'auto' })
    atBottomRef.current = true
    setAtBottom(true)
    setPausedBoth(false)
    setUnread(0)
    // 补一次：点击瞬间仍在到达的新消息可能又把列表顶起来
    window.setTimeout(() => {
      listRef.current?.scrollToIndex({ index: 'LAST', align: 'end', behavior: 'auto' })
    }, 120)
  }, [setPausedBoth])

  return {
    listRef,
    atBottom,
    paused,
    unread,
    onAtBottomChange,
    scrollToBottom,
    followOutput: paused ? false : 'auto',
  }
}
