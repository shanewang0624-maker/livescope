import { useCallback, useEffect, useRef, useState } from 'react'
import { Panel, PanelGroup, PanelResizeHandle, type ImperativePanelHandle } from 'react-resizable-panels'
import { Activity, ExternalLink, Loader2, Radio } from 'lucide-react'
import SpeechPanel from '../components/SpeechPanel'
import ProductPanel from '../components/ProductPanel'
import DanmakuPanel from '../components/DanmakuPanel'
import { useLiveFeed } from '../lib/useLiveFeed'
import { roomsApi, type RoomDTO, type SpeechDetail } from '../lib/api'
import type { Room } from '../mocks/feed'

const DEFAULT_LAYOUT = [40, 30, 30]
const STRESS_RATE = 50
const STRESS_SECONDS = 30

interface Props {
  room: RoomDTO
  onRoomPatched?: (room: RoomDTO) => void
}

export default function Monitor({ room, onRoomPatched }: Props) {
  const [stressLeft, setStressLeft] = useState(0)
  const [opening, setOpening] = useState(false)
  const [loginOpen, setLoginOpen] = useState(false)
  const [notice, setNotice] = useState('')
  const [audio, setAudio] = useState<SpeechDetail | null>(null)
  const stress = stressLeft > 0

  const { chats, speech, products, room: liveRoom, connected } = useLiveFeed({
    roomId: room.id,
    mock: stress,
    rate: stress ? STRESS_RATE : 25,
    speechEvery: stress ? 0 : 40,
  })

  // 直播状态以推送为准，推送还没来就用列表里的最后一次观测
  const live = liveRoom ? liveRoom.live : room.live
  const online = liveRoom ? liveRoom.online : room.online
  const title = liveRoom?.title || room.title
  const name = liveRoom?.name || room.name
  const status = liveRoom?.status || room.status

  const p1 = useRef<ImperativePanelHandle>(null)
  const p2 = useRef<ImperativePanelHandle>(null)
  const p3 = useRef<ImperativePanelHandle>(null)

  const resetLayout = useCallback(() => {
    p1.current?.resize(DEFAULT_LAYOUT[0])
    p2.current?.resize(DEFAULT_LAYOUT[1])
    p3.current?.resize(DEFAULT_LAYOUT[2])
  }, [])

  // 压测倒计时
  useEffect(() => {
    if (stressLeft <= 0) return
    const t = window.setTimeout(() => setStressLeft((s) => s - 1), 1000)
    return () => window.clearTimeout(t)
  }, [stressLeft])

  // 提示条 4 秒自动消失
  useEffect(() => {
    if (!notice) return
    const t = window.setTimeout(() => setNotice(''), 4000)
    return () => window.clearTimeout(t)
  }, [notice])

  // 音频采集状态（话术面板右上角指示灯）：录音断了要比「永远识别中」更早暴露
  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const res = await roomsApi.detail(room.id)
        if (alive) setAudio(res.room.speech_detail ?? null)
      } catch {
        /* 拉不到就保持上一次状态，不制造噪声 */
      }
    }
    tick()
    const timer = window.setInterval(tick, 10_000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [room.id])

  const openRoom = useCallback(async () => {
    setOpening(true)
    setNotice('')
    try {
      const res = await roomsApi.open(room.id)
      setNotice(res.message || (res.navigated ? '已在浏览器中打开直播间' : '已打开抖音浏览器'))
      setLoginOpen(true)
      if (res.ok && onRoomPatched) onRoomPatched(room)
    } catch (err) {
      setNotice(err instanceof Error ? err.message : '打开直播间失败')
    } finally {
      setOpening(false)
    }
  }, [room, onRoomPatched])

  const statusText =
    status === 'live' ? '直播中' : status === 'offline' ? '未开播' : status === 'blocked' ? '需人工验证' : status === 'error' ? '采集异常' : '检测中'
  const statusColor =
    status === 'live'
      ? 'var(--state-live)'
      : status === 'blocked' || status === 'error'
        ? 'var(--state-warn)'
        : 'var(--text-muted)'

  return (
    <div className="flex h-full min-h-0 flex-col gap-2.5">
      {/* 房间头部 */}
      <section className="panel shrink-0">
        <div className="flex items-center gap-2.5 px-3.5 py-2">
          {room.avatar ? (
            <img
              src={room.avatar}
              alt=""
              referrerPolicy="no-referrer"
              className="h-7 w-7 shrink-0 rounded-full border border-line object-cover"
            />
          ) : (
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-line bg-subtle text-[11px] font-semibold text-ink">
              {name.slice(0, 1)}
            </span>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="truncate text-[13px] font-semibold text-ink">{name}</h1>
              <span className="state-dot shrink-0 text-2xs" style={{ color: statusColor }}>
                {statusText}
              </span>
            </div>
            <div className="mt-0.5 flex items-center gap-2 text-2xs text-ink-muted">
              <span className="truncate">{title || '—'}</span>
              {live && <span className="tnum shrink-0">· {online.toLocaleString()} 人在线</span>}
            </div>
          </div>

          <div className="ml-auto flex shrink-0 items-center gap-1.5">
            {notice && (
              <span className="max-w-[320px] truncate rounded-sm border border-line px-2 py-1 text-2xs text-ink-secondary">
                {notice}
              </span>
            )}
            <span className="inline-flex h-6 items-center gap-1.5 rounded-sm border border-line px-2 text-2xs text-ink-secondary">
              <Radio
                size={11}
                strokeWidth={1.6}
                style={{ color: connected ? 'var(--state-live)' : 'var(--state-warn)' }}
              />
              {connected ? '实时流已连接' : stress ? '压测流' : '连接中'}
            </span>
            <button
              type="button"
              onClick={() => setStressLeft((s) => (s > 0 ? 0 : STRESS_SECONDS))}
              title={`以 ${STRESS_RATE} 条/秒推送 ${STRESS_SECONDS} 秒，验证虚拟列表与吸底`}
              className="inline-flex h-6 items-center gap-1 rounded-sm border px-2 text-2xs transition-colors"
              style={
                stress
                  ? { borderColor: 'var(--accent)', color: 'var(--accent)', background: 'rgba(77,163,255,.10)' }
                  : { borderColor: 'var(--border-default)', color: 'var(--text-secondary)' }
              }
            >
              <Activity size={11} strokeWidth={1.7} />
              <span className="tnum">{stress ? `压测 ${stressLeft}s` : `压测 ${STRESS_RATE}/s`}</span>
            </button>
            <button
              type="button"
              onClick={openRoom}
              disabled={opening}
              className="inline-flex h-6 items-center gap-1 rounded-sm border border-line bg-subtle px-2 text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink disabled:opacity-60"
            >
              {opening ? <Loader2 size={11} strokeWidth={1.6} className="animate-spin" /> : <ExternalLink size={11} strokeWidth={1.6} />}
              打开直播间
            </button>
          </div>
        </div>
      </section>

      {/* 需要人工介入时的提示条：抖音验证 / 采集异常 */}
      {(status === 'blocked' || status === 'error') && (
        <section className="shrink-0">
          <div className="status-strip !py-1">
            <span className="state-dot shrink-0" style={{ color: 'var(--state-warn)' }}>
              {status === 'blocked' ? '需人工验证' : '采集异常'}
            </span>
            <span className="min-w-0 truncate text-ink-secondary">
              {status === 'blocked'
                ? '抖音要求完成安全验证：点「打开浏览器」在弹出的窗口里拖滑块或扫码，完成后无需其它操作'
                : room.error || '采集暂时失败，稍后自动重试'}
            </span>
            <button
              type="button"
              onClick={async () => {
                setNotice('正在收尾…')
                try {
                  const res = await roomsApi.loginDone(room.id)
                  setNotice(res.has_login ? '已拿到登录态，正在重新采集…' : '未检测到抖音登录态，请再确认一次扫码/验证')
                  if (res.has_login) setLoginOpen(false)
                } catch {
                  setNotice('收尾失败，请重试')
                }
              }}
              className="ml-auto inline-flex h-5 shrink-0 items-center rounded-sm border border-line-strong bg-subtle px-1.5 text-2xs text-ink transition-colors hover:bg-white/[0.06]"
              title="在浏览器里扫完码/拖完滑块后点这里"
            >
              {loginOpen ? '我已登录完成' : '登录完成'}
            </button>
            <button
              type="button"
              onClick={openRoom}
              disabled={opening}
              className="inline-flex h-5 shrink-0 items-center rounded-sm border border-line px-1.5 text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink disabled:opacity-60"
            >
              打开浏览器
            </button>
            <button
              type="button"
              onClick={async () => {
                setNotice('正在尝试同步旧版登录态…')
                try {
                  const res = await fetch('/api/profile/bootstrap', { method: 'POST' })
                  const data = (await res.json()) as { ok: boolean; message?: string; error?: string }
                  setNotice(data.message || data.error || (data.ok ? '登录态已同步' : '登录态同步未完成'))
                } catch {
                  setNotice('登录态同步请求失败')
                }
              }}
              className="inline-flex h-5 shrink-0 items-center rounded-sm border border-line px-1.5 text-2xs text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
              title="旧版里暂停监控并关掉浏览器窗口后，点这里把登录态搬过来"
            >
              同步旧版登录态
            </button>
          </div>
        </section>
      )}

      {/* 三栏 4 : 3 : 3 */}
      <PanelGroup direction="horizontal" autoSaveId="livescope-main-columns" className="min-h-0 flex-1">
        <Panel ref={p1} defaultSize={DEFAULT_LAYOUT[0]} minSize={26} className="min-w-0">
          <SpeechPanel lines={speech} audioState={audio?.audio_state} audioError={audio?.error} />
        </Panel>
        <ResizeBar onReset={resetLayout} />
        <Panel ref={p2} defaultSize={DEFAULT_LAYOUT[1]} minSize={20} className="min-w-0">
          <ProductPanel products={products} live={live} updatedAt={products ? Date.now() : undefined} />
        </Panel>
        <ResizeBar onReset={resetLayout} />
        <Panel ref={p3} defaultSize={DEFAULT_LAYOUT[2]} minSize={20} className="min-w-0">
          <DanmakuPanel messages={chats} />
        </Panel>
      </PanelGroup>
    </div>
  )
}

/**
 * 1px 细线 + 6px 隐形热区；hover / 拖拽提亮为 2px 主色；双击复位 4:3:3。
 * 拖拽期间禁用全局文本选中，避免整页被刷蓝。
 */
function ResizeBar({ onReset }: { onReset: () => void }) {
  const lock = useCallback((on: boolean) => {
    document.body.style.userSelect = on ? 'none' : ''
    document.body.style.cursor = on ? 'col-resize' : ''
  }, [])

  useEffect(() => {
    const release = () => lock(false)
    window.addEventListener('pointerup', release)
    window.addEventListener('blur', release)
    return () => {
      window.removeEventListener('pointerup', release)
      window.removeEventListener('blur', release)
      lock(false)
    }
  }, [lock])

  return (
    <PanelResizeHandle
      onDoubleClick={onReset}
      onPointerDown={() => lock(true)}
      title="双击复位 4:3:3"
      className="group relative w-1.5 shrink-0 cursor-col-resize outline-none"
    >
      <span className="absolute inset-y-2 left-1/2 w-px -translate-x-1/2 bg-line transition-all duration-150 group-hover:w-0.5 group-hover:bg-accent group-data-[resize-handle-state=drag]:w-0.5 group-data-[resize-handle-state=drag]:bg-accent" />
    </PanelResizeHandle>
  )
}

/**
 * RoomList 用的 `Room` 与后端 DTO 结构兼容（只多不少），
 * 这里显式导出一次类型桥，避免两套类型各自漂移。
 */
export type RoomLike = Room
