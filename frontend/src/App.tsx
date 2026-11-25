import { useCallback, useEffect, useState } from 'react'
import Titlebar, { NAV, type PageKey } from './components/Titlebar'
import RoomList from './components/RoomList'
import Monitor from './pages/Monitor'
import Placeholder from './pages/Placeholder'
import { desktop, waitForShell, type AppInfo } from './lib/desktop'
import { MOCK_ROOMS, type Room } from './mocks/feed'

const pathToPage = (path: string): PageKey => {
  const hit = NAV.find((n) => n.path === path)
  if (hit) return hit.key
  const bySegment = NAV.find((n) => n.path !== '/' && path.startsWith(n.path))
  return bySegment?.key ?? 'monitor'
}

export default function App() {
  const [page, setPage] = useState<PageKey>(() => pathToPage(window.location.pathname))
  const [rooms, setRooms] = useState<Room[]>(MOCK_ROOMS)
  const [activeRoom, setActiveRoom] = useState<string>(MOCK_ROOMS[0].id)
  const [serviceOk, setServiceOk] = useState(false)
  const [info, setInfo] = useState<AppInfo | null>(null)
  const [desktopReady, setDesktopReady] = useState(false)

  // 启动：健康检查 → 桌面壳信息 → 桌面能力可用性
  useEffect(() => {
    let alive = true
    const boot = async () => {
      try {
        const res = await fetch('/api/health')
        if (alive) setServiceOk(res.ok)
      } catch {
        if (alive) setServiceOk(false)
      }

      const appInfo = await desktop.getAppInfo()
      if (alive && appInfo) setInfo(appInfo)

      const shell = await waitForShell(2500)
      if (alive) setDesktopReady(shell)
    }
    void boot()
    return () => {
      alive = false
    }
  }, [])

  // 极简路由：pushState + popstate，不引 router（Phase 0 只需 SPA fallback 可验证）
  const navigate = useCallback((next: PageKey) => {
    const target = NAV.find((n) => n.key === next)!
    if (window.location.pathname !== target.path) {
      window.history.pushState({ page: next }, '', target.path)
    }
    setPage(next)
  }, [])

  useEffect(() => {
    const onPop = () => setPage(pathToPage(window.location.pathname))
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  const current = rooms.find((r) => r.id === activeRoom) ?? rooms[0]

  return (
    <div className="flex h-full flex-col bg-canvas text-ink">
      <Titlebar
        page={page}
        onNavigate={navigate}
        serviceOk={serviceOk}
        desktopReady={desktopReady}
        version={info?.version ?? '0.1.0'}
      />

      {/* 首启动旧数据探测提示：只读，克制，不打断 */}
      {info?.legacy_data_detected && page === 'monitor' && (
        <div className="mx-3 mt-2.5">
          <div className="status-strip">
            <span className="state-dot" style={{ color: 'var(--state-warn)' }}>检测到旧版数据</span>
            <span className="text-ink-muted">
              已只读识别到 {info.legacy_paths.length} 处历史路径，未做任何移动或删除。
            </span>
            <span className="ml-auto font-mono text-2xs text-ink-muted">
              {info.legacy_paths[0]}
            </span>
          </div>
        </div>
      )}

      <div className="flex min-h-0 flex-1 gap-2.5 px-3 pb-3 pt-2.5">
        {/* 左：直播间列表（主屏与监控室共用，其他页隐藏） */}
        {(page === 'monitor' || page === 'room') && (
          <RoomList rooms={rooms} activeId={activeRoom} onSelect={setActiveRoom} onToggle={onToggleMonitor(setRooms)} />
        )}

        <main className="flex min-w-0 flex-1 flex-col">
          {page === 'monitor' && <Monitor room={current} />}
          {page === 'room' && <Placeholder title="监控室" desc="多路并列监看，Phase 2 接入。" />}
          {page === 'history' && <Placeholder title="历史直播" desc="历史归档与复盘，Phase 3 接入。" />}
          {page === 'agent' && <Placeholder title="内容 Agent" desc="话术生成与内容工作流，Phase 4 接入。" />}
          {page === 'health' && <Placeholder title="运行健康" desc="采集健康度与资源占用，Phase 4 接入。" />}
          {page === 'settings' && <Placeholder title="设置" desc="采集参数、授权与更新，Phase 2 接入。" />}
        </main>
      </div>
    </div>
  )
}

function onToggleMonitor(setRooms: React.Dispatch<React.SetStateAction<Room[]>>) {
  return (id: string) =>
    setRooms((prev) => prev.map((r) => (r.id === id ? { ...r, monitored: !r.monitored } : r)))
}
