import { Panel, PanelGroup, PanelResizeHandle } from 'react-resizable-panels'
import { ExternalLink, Radio } from 'lucide-react'
import SpeechPanel from '../components/SpeechPanel'
import ProductPanel from '../components/ProductPanel'
import DanmakuPanel from '../components/DanmakuPanel'
import { useLiveFeed } from '../lib/useLiveFeed'
import type { Room } from '../mocks/feed'

export default function Monitor({ room }: { room: Room }) {
  const { chats, speech, connected } = useLiveFeed()

  return (
    <div className="flex h-full min-h-0 flex-col gap-2.5">
      {/* 房间头部 */}
      <section className="panel shrink-0">
        <div className="flex items-center gap-2.5 px-3.5 py-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-full border border-line bg-subtle text-xs font-semibold text-ink">
            {room.name.slice(0, 1)}
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="truncate text-[13px] font-semibold text-ink">{room.name}</h1>
              <span
                className="state-dot text-2xs"
                style={{ color: room.live ? 'var(--state-live)' : 'var(--text-muted)' }}
              >
                {room.live ? '直播中' : '未开播'}
              </span>
            </div>
            <div className="mt-0.5 flex items-center gap-2 text-2xs text-ink-muted">
              <span className="truncate">{room.title}</span>
              {room.live && <span className="tnum">· {room.online.toLocaleString()} 人在线</span>}
            </div>
          </div>

          <div className="ml-auto flex items-center gap-1.5">
            <span className="inline-flex h-6 items-center gap-1.5 rounded-sm border border-line px-2 text-2xs text-ink-secondary">
              <Radio size={11} strokeWidth={1.6} style={{ color: connected ? 'var(--state-live)' : 'var(--state-warn)' }} />
              {connected ? 'SSE 已连接' : '本地兜底模式'}
            </span>
            <button
              type="button"
              className="inline-flex h-6 items-center gap-1 rounded-sm border border-line bg-subtle px-2 text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink"
            >
              <ExternalLink size={11} strokeWidth={1.6} /> 打开直播间
            </button>
          </div>
        </div>
      </section>

      {/* 三栏 4 : 3 : 3 */}
      <PanelGroup direction="horizontal" autoSaveId="livescope-main-columns" className="min-h-0 flex-1">
        <Panel defaultSize={40} minSize={26} className="min-w-0">
          <SpeechPanel lines={speech} />
        </Panel>
        <ResizeBar />
        <Panel defaultSize={30} minSize={20} className="min-w-0">
          <ProductPanel />
        </Panel>
        <ResizeBar />
        <Panel defaultSize={30} minSize={20} className="min-w-0">
          <DanmakuPanel messages={chats} />
        </Panel>
      </PanelGroup>
    </div>
  )
}

/** 1px 细线手柄，hover / 拖拽时提亮为 2px 主色 */
function ResizeBar() {
  return (
    <PanelResizeHandle className="group relative mx-1 w-2 shrink-0 outline-none">
      <span className="absolute inset-y-3 left-1/2 w-px -translate-x-1/2 bg-line transition-all duration-150 group-hover:w-0.5 group-hover:bg-accent group-data-[resize-handle-state=drag]:w-0.5 group-data-[resize-handle-state=drag]:bg-accent" />
    </PanelResizeHandle>
  )
}
