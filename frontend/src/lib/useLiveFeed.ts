import { useEffect, useRef, useState } from 'react'
import { makeChat, makeSpeech, type ChatMessage, type SpeechLine } from '../mocks/feed'

interface Feed {
  chats: ChatMessage[]
  speech: SpeechLine[]
  connected: boolean
}

export interface FeedOptions {
  /** 弹幕速率（条/秒），压测用 50 */
  rate?: number
  /** 每多少条弹幕插一段话术，0 = 不说话术 */
  speechEvery?: number
}

const MAX_CHAT = 4000
const MAX_SPEECH = 800

/**
 * 实时流：优先连后端 SSE（/api/mock/stream），连不上则退化为本地定时器。
 * 两条路径对组件暴露的契约完全一致，Phase 1 换真实引擎时组件不用改。
 *
 * 性能底线：弹幕高频到达时不做「一条一个 setState」，
 * 统一进缓冲队列，由 rAF 每帧合并刷一次。
 */
export function useLiveFeed({ rate = 25, speechEvery = 40 }: FeedOptions = {}): Feed {
  const [chats, setChats] = useState<ChatMessage[]>([])
  const [speech, setSpeech] = useState<SpeechLine[]>([])
  const [connected, setConnected] = useState(false)

  const chatBuf = useRef<ChatMessage[]>([])
  const speechBuf = useRef<SpeechLine[]>([])
  const rafRef = useRef<number | null>(null)

  useEffect(() => {
    let alive = true
    let es: EventSource | null = null
    let localTimer: number | null = null
    let guardTimer: number | null = null

    const flush = () => {
      rafRef.current = null
      if (chatBuf.current.length) {
        const batch = chatBuf.current
        chatBuf.current = []
        setChats((prev) => {
          const next = prev.concat(batch)
          return next.length > MAX_CHAT ? next.slice(next.length - MAX_CHAT) : next
        })
      }
      if (speechBuf.current.length) {
        const batch = speechBuf.current
        speechBuf.current = []
        setSpeech((prev) => {
          const next = prev.concat(batch)
          return next.length > MAX_SPEECH ? next.slice(next.length - MAX_SPEECH) : next
        })
      }
    }

    const schedule = () => {
      if (rafRef.current === null) rafRef.current = requestAnimationFrame(flush)
    }

    const push = (item: ChatMessage | SpeechLine, kind: 'chat' | 'speech') => {
      if (kind === 'chat') chatBuf.current.push(item as ChatMessage)
      else speechBuf.current.push(item as SpeechLine)
      schedule()
    }

    // ── 1. 先试 SSE ──
    let fellBack = false
    const startLocal = () => {
      if (fellBack || !alive) return
      fellBack = true
      setConnected(false)
      // 本地兜底：按 rate 折算成每 tick 的条数
      const tickMs = 100
      const burst = Math.max(1, Math.round((rate * tickMs) / 1000))
      localTimer = window.setInterval(() => {
        for (let i = 0; i < burst; i++) push(makeChat(), 'chat')
        if (speechEvery > 0 && Math.random() < burst / speechEvery) push(makeSpeech(), 'speech')
      }, tickMs)
      if (speechEvery > 0) window.setTimeout(() => alive && push(makeSpeech(), 'speech'), 500)
    }

    try {
      const url = `/api/mock/stream?rate=${rate}&speech=${speechEvery}`
      es = new EventSource(url)
      es.onopen = () => {
        if (alive) setConnected(true)
      }
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data) as
            | { type: 'chat'; payload: ChatMessage }
            | { type: 'speech'; payload: SpeechLine }
            | { type: 'batch'; payload: { chats?: ChatMessage[]; speech?: SpeechLine[] } }

          if (data.type === 'chat') push(data.payload, 'chat')
          else if (data.type === 'speech') push(data.payload, 'speech')
          else if (data.type === 'batch') {
            data.payload.chats?.forEach((c) => push(c, 'chat'))
            data.payload.speech?.forEach((s) => push(s, 'speech'))
          }
        } catch {
          /* 单条解析失败不影响流 */
        }
      }
      es.onerror = () => {
        es?.close()
        es = null
        startLocal()
      }
      guardTimer = window.setTimeout(() => {
        if (alive && es && es.readyState !== EventSource.OPEN) startLocal()
      }, 3000)
    } catch {
      startLocal()
    }

    return () => {
      alive = false
      es?.close()
      if (localTimer) window.clearInterval(localTimer)
      if (guardTimer) window.clearTimeout(guardTimer)
      if (rafRef.current) cancelAnimationFrame(rafRef.current)
    }
  }, [rate, speechEvery])

  return { chats, speech, connected }
}
