import { useEffect, useRef, useState } from 'react'
import { makeChat, makeSpeech, type ChatMessage, type Product, type SpeechLine } from '../mocks/feed'

export interface RoomLive {
  id: string
  name: string
  title: string
  live: boolean
  online: number
  monitored: boolean
  status: string
  avatar?: string
  started_at?: string
}

interface Feed {
  chats: ChatMessage[]
  speech: SpeechLine[]
  products: Product[] | null
  room: RoomLive | null
  connected: boolean
}

export interface FeedOptions {
  /** 订阅哪个直播间；为空则退化为压测流（Phase 0 的 /api/mock/stream） */
  roomId?: string
  /** 强制走压测流（设置页「压测」开关用） */
  mock?: boolean
  /** 压测弹幕速率（条/秒） */
  rate?: number
  /** 压测时每多少条弹幕插一段话术，0 = 不说话术 */
  speechEvery?: number
}

const MAX_CHAT = 4000
const MAX_SPEECH = 800

/**
 * 实时流：真实引擎走 `/api/stream?room=<rid>`，压测走 `/api/mock/stream`。
 *
 * 两条路径对组件暴露的契约完全一致（`type: "batch"` 的 payload），
 * 因此 DanmakuPanel / SpeechPanel / ProductPanel 不需要知道数据来源。
 *
 * 性能底线：弹幕高频到达时不做「一条一个 setState」，
 * 统一进缓冲队列，由 rAF 每帧合并刷一次。
 */
export function useLiveFeed({ roomId, mock = false, rate = 25, speechEvery = 40 }: FeedOptions = {}): Feed {
  const [chats, setChats] = useState<ChatMessage[]>([])
  const [speech, setSpeech] = useState<SpeechLine[]>([])
  const [products, setProducts] = useState<Product[] | null>(null)
  const [room, setRoom] = useState<RoomLive | null>(null)
  const [connected, setConnected] = useState(false)

  const chatBuf = useRef<ChatMessage[]>([])
  const speechBuf = useRef<SpeechLine[]>([])
  const rafRef = useRef<number | null>(null)

  const useMock = mock || !roomId

  useEffect(() => {
    let alive = true
    let es: EventSource | null = null
    let localTimer: number | null = null
    let guardTimer: number | null = null

    // 切房间：先清空，避免上一间的弹幕残留在新房间里
    setChats([])
    setSpeech([])
    setProducts(null)
    chatBuf.current = []
    speechBuf.current = []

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
      // 真实房间连不上时不做假数据：宁可空着，也不让用户以为在监控
      if (fellBack || !alive || !useMock) return
      fellBack = true
      setConnected(false)
      const tickMs = 100
      const burst = Math.max(1, Math.round((rate * tickMs) / 1000))
      localTimer = window.setInterval(() => {
        for (let i = 0; i < burst; i++) push(makeChat(), 'chat')
        if (speechEvery > 0 && Math.random() < burst / speechEvery) push(makeSpeech(), 'speech')
      }, tickMs)
      if (speechEvery > 0) window.setTimeout(() => alive && push(makeSpeech(), 'speech'), 500)
    }

    try {
      const url = useMock
        ? `/api/mock/stream?rate=${rate}&speech=${speechEvery}`
        : `/api/stream?room=${encodeURIComponent(roomId!)}`
      es = new EventSource(url)
      es.onopen = () => {
        if (alive) setConnected(true)
      }
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data) as
            | { type: 'chat'; payload: ChatMessage }
            | { type: 'speech'; payload: SpeechLine }
            | {
                type: 'batch'
                payload: {
                  chats?: ChatMessage[]
                  speech?: SpeechLine[]
                  products?: Product[]
                  room?: RoomLive
                }
              }

          if (data.type === 'chat') push(data.payload, 'chat')
          else if (data.type === 'speech') push(data.payload, 'speech')
          else if (data.type === 'batch') {
            const p = data.payload
            p.chats?.forEach((c) => push(c, 'chat'))
            p.speech?.forEach((s) => push(s, 'speech'))
            if (p.products) setProducts(p.products)
            if (p.room) setRoom(p.room)
          }
        } catch {
          /* 单条解析失败不影响流 */
        }
      }
      es.onerror = () => {
        es?.close()
        es = null
        setConnected(false)
        startLocal()
      }
      guardTimer = window.setTimeout(() => {
        if (alive && es && es.readyState !== EventSource.OPEN) {
          setConnected(false)
          startLocal()
        }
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
      rafRef.current = null
    }
  }, [roomId, useMock, rate, speechEvery])

  return { chats, speech, products, room, connected }
}
