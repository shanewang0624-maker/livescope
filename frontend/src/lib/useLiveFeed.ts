import { useEffect, useRef, useState } from 'react'
import { makeChat, makeSpeech, type ChatMessage, type SpeechLine } from '../mocks/feed'

interface Feed {
  chats: ChatMessage[]
  speech: SpeechLine[]
  connected: boolean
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
export function useLiveFeed(): Feed {
  const [chats, setChats] = useState<ChatMessage[]>([])
  const [speech, setSpeech] = useState<SpeechLine[]>([])
  const [connected, setConnected] = useState(false)

  const chatBuf = useRef<ChatMessage[]>([])
  const speechBuf = useRef<SpeechLine[]>([])
  const rafRef = useRef<number | null>(null)
  const esRef = useRef<EventSource | null>(null)
  const localTimer = useRef<number | null>(null)

  useEffect(() => {
    let alive = true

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
      // 本地兜底：话术 4s 一条，弹幕 40–220ms 一条（压测虚拟列表）
      localTimer.current = window.setInterval(() => {
        push(makeSpeech(), 'speech')
        const burst = 1 + Math.floor(Math.random() * 3)
        for (let i = 0; i < burst; i++) push(makeChat(), 'chat')
      }, 220)
      window.setTimeout(() => {
        if (alive && !esRef.current) push(makeSpeech(), 'speech')
      }, 600)
    }

    try {
      const es = new EventSource('/api/mock/stream')
      esRef.current = es
      es.onopen = () => {
        if (!alive) return
        setConnected(true)
      }
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data) as
            | { type: 'chat'; payload: Omit<ChatMessage, 'id'> & { id: number } }
            | { type: 'speech'; payload: SpeechLine }
            | { type: 'batch'; payload: { chats?: ChatMessage[]; speech?: SpeechLine[] } }

          if (data.type === 'chat') push(data.payload as ChatMessage, 'chat')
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
        es.close()
        esRef.current = null
        startLocal()
      }
      // 3s 内没 open 也走兜底
      window.setTimeout(() => {
        if (alive && esRef.current && esRef.current.readyState !== EventSource.OPEN) startLocal()
      }, 3000)
    } catch {
      startLocal()
    }

    return () => {
      alive = false
      esRef.current?.close()
      esRef.current = null
      if (localTimer.current) window.clearInterval(localTimer.current)
      if (rafRef.current) cancelAnimationFrame(rafRef.current)
    }
  }, [])

  return { chats, speech, connected }
}
