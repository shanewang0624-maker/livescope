import { useCallback, useEffect, useState } from 'react'
import { X } from 'lucide-react'
import Titlebar, { NAV, type PageKey } from './components/Titlebar'
import RoomList from './components/RoomList'
import Monitor from './pages/Monitor'
import Placeholder from './pages/Placeholder'
import LicenseGate from './components/LicenseGate'
import UpdatePill from './components/UpdatePill'
import { desktop, fitViewport, waitForShell, type AppInfo } from './lib/desktop'
import { licenseApi, roomsApi, updateApi, type LicenseStatus, type RoomDTO, type UpdateCheck } from './lib/api'

export const DESIGN_W = 1440
export const DESIGN_H = 900

const pathToPage = (path: string): PageKey => {
  const hit = NAV.find((n) => n.path === path)
  if (hit) return hit.key
  const bySegment = NAV.find((n) => n.path !== '/' && path.startsWith(n.path))
  return bySegment?.key ?? 'monitor'
}

export default function App() {
  const [page, setPage] = useState<PageKey>(() => pathToPage(window.location.pathname))
  const [rooms, setRooms] = useState<RoomDTO[]>([])
  const [activeRoom, setActiveRoom] = useState<string>('')
  const [serviceOk, setServiceOk] = useState(false)
  const [info, setInfo] = useState<AppInfo | null>(null)
  const [desktopReady, setDesktopReady] = useState(false)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  // 旧数据提示条：仅本会话可收起，不触碰旧数据
  const [legacyHidden, setLegacyHidden] = useState(false)
  const [license, setLicense] = useState<LicenseStatus | null>(null)
  const [update, setUpdate] = useState<UpdateCheck | null>(null)

  // 房间列表：拉取 + 5 秒轮询（在线人数/开播状态由后端监控器持续刷新）
  const loadRooms = useCallback(async () => {
    try {
      const res = await roomsApi.list()
      const list = res.rooms ?? []
      setRooms(list)
      setActiveRoom((cur) => (cur && list.some((r) => r.id === cur) ? cur : (list[0]?.id ?? '')))
    } catch {
      /* 后端未就绪：保持当前列表，不闪空 */
    }
  }, [])

  useEffect(() => {
    void loadRooms()
    const timer = window.setInterval(() => void loadRooms(), 5000)
    return () => window.clearInterval(timer)
  }, [loadRooms])

  // 启动：健康检查 → 视口校准 → 壳信息 → 桌面能力可用性
  useEffect(() => {
    let alive = true
    const boot = async () => {
      try {
        const res = await fetch('/api/health')
        if (alive) setServiceOk(res.ok)
      } catch {
        if (alive) setServiceOk(false)
      }

      // 授权状态：拿到就渲染，未激活立刻上锁（不等窗口校准）
      try {
        const status = await licenseApi.status()
        if (alive) setLicense(status)
      } catch {
        /* 后端不可用时保持 null，不误判为未授权 */
      }

      const shell = await waitForShell(2500)
      if (!alive) return
      setDesktopReady(shell)

      const appInfo = await desktop.getAppInfo()
      if (!alive) return
      if (appInfo) setInfo(appInfo)

      // 尺子先调准：把窗口对齐到 1440×900 CSS 视口（首启动 / 缩放变化时各一次）
      if (shell) {
        await fitViewport(DESIGN_W, DESIGN_H, appInfo?.version ?? '0')
      }
    }
    void boot()
    return () => {
      alive = false
    }
  }, [])

  // 更新检查：延后 4 秒再发，绝不和首屏抢带宽；失败静默
  useEffect(() => {
    let alive = true
    const timer = window.setTimeout(async () => {
      try {
        const result = await updateApi.check()
        if (alive && result.update_available) setUpdate(result)
      } catch {
        /* 断网 / 未配置更新源：静默 */
      }
    }, 4000)
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [])

  // 极简路由：pushState + popstate，不引 router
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
  const showLegacy = !!info?.legacy_data_detected && !legacyHidden && page === 'monitor'
  const locked = license !== null && !license.valid

  // 开启/暂停监控：后端是唯一事实来源，改完立刻回读
  const toggleMonitor = useCallback(
    async (id: string) => {
      const room = rooms.find((r) => r.id === id)
      if (!room) return
      setRooms((prev) => prev.map((r) => (r.id === id ? { ...r, monitored: !r.monitored } : r)))
      try {
        await roomsApi.monitor(id, !room.monitored)
      } catch {
        /* 失败时下一轮轮询会纠正乐观更新 */
      }
      void loadRooms()
    },
    [rooms, loadRooms],
  )

  const addRoom = useCallback(
    async (url: string, name: string): Promise<string | null> => {
      try {
        const res = await roomsApi.add(url, name)
        await loadRooms()
        if (res.room?.id) setActiveRoom(res.room.id)
        // 添加即开监控，省一步点击
        try {
          await roomsApi.monitor(res.room.id, true)
        } catch {
          /* 容量上限等错误在上一步已拦过，这里静默 */
        }
        void loadRooms()
        return null
      } catch (err) {
        return err instanceof Error ? err.message : '添加失败'
      }
    },
    [loadRooms],
  )

  return (
    <div className="flex h-full flex-col bg-canvas text-ink">
      <Titlebar
        page={page}
        onNavigate={navigate}
        serviceOk={serviceOk}
        desktopReady={desktopReady}
        version={info?.version ?? '0.1.0'}
        license={license}
        updateSlot={update ? <UpdatePill check={update} /> : null}
      />

      {/* 强制更新提醒条：远端 min_required_version 高于当前版本时不可收起 */}
      {update?.forced && (
        <div className="px-3 pt-2.5">
          <div className="status-strip !py-1" style={{ borderColor: 'var(--state-warn)' }}>
            <span className="state-dot shrink-0" style={{ color: 'var(--state-warn)' }}>
              需要更新
            </span>
            <span className="min-w-0 truncate text-ink-secondary">
              当前 v{update.current} 已低于最低支持版本 v{update.manifest?.version || update.latest}，
              请先完成更新再继续使用（数据与授权不受影响）
            </span>
            <button
              type="button"
              onClick={() => window.dispatchEvent(new CustomEvent('livescope:open-update'))}
              className="ml-auto inline-flex h-5 shrink-0 items-center rounded-sm border border-line-strong bg-subtle px-1.5 text-2xs text-ink transition-colors hover:bg-white/[0.06]"
            >
              去更新
            </button>
          </div>
        </div>
      )}

      {/* 首启动旧数据探测提示：只读、克制、可收起 */}
      <div
        className="grid overflow-hidden transition-[grid-template-rows,opacity] duration-200 ease-out"
        style={{ gridTemplateRows: showLegacy ? '1fr' : '0fr', opacity: showLegacy ? 1 : 0 }}
      >
        <div className="min-h-0">
          <div className="mx-3 mt-2.5">
            <div className="status-strip !py-1">
              <span className="state-dot shrink-0" style={{ color: 'var(--state-warn)' }}>
                旧版数据
              </span>
              <span className="min-w-0 truncate text-ink-secondary">
                已只读识别到 {info?.legacy_paths.length ?? 0} 处历史路径，未做任何移动或删除
              </span>
              <span className="ml-auto hidden min-w-0 shrink truncate font-mono text-2xs text-ink-muted xl:block">
                {info?.legacy_paths[0]}
              </span>
              <button
                type="button"
                onClick={() => setLegacyHidden(true)}
                aria-label="收起提示"
                title="收起提示（不改动旧数据）"
                className="-mr-1 ml-1 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-sm text-ink-muted transition-colors hover:bg-white/[0.06] hover:text-ink"
              >
                <X size={12} strokeWidth={1.8} />
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="flex min-h-0 flex-1 gap-2.5 px-3 pb-3 pt-2.5">
        {/* 左：直播间列表（主屏与监控室共用，其他页隐藏） */}
        {(page === 'monitor' || page === 'room') && (
          <RoomList
            rooms={rooms}
            activeId={activeRoom}
            onSelect={setActiveRoom}
            onToggle={(id) => void toggleMonitor(id)}
            collapsed={sidebarCollapsed}
            onToggleCollapse={() => setSidebarCollapsed((v) => !v)}
            onAdd={addRoom}
            onRefresh={() => void loadRooms()}
          />
        )}

        <main className="flex min-w-0 flex-1 flex-col">
          {page === 'monitor' &&
            (current ? (
              <Monitor
                key={current.id}
                room={current}
                onRoomPatched={() => void loadRooms()}
              />
            ) : (
              <EmptyMonitor onAdd={() => void loadRooms()} />
            ))}
          {page === 'room' && <Placeholder title="监控室" desc="多路并列监看，Phase 2 接入。" />}
          {page === 'history' && <Placeholder title="历史直播" desc="历史归档与复盘，Phase 3 接入。" />}
          {page === 'agent' && <Placeholder title="内容 Agent" desc="话术生成与内容工作流，Phase 4 接入。" />}
          {page === 'health' && <Placeholder title="运行健康" desc="采集健康度与资源占用，Phase 4 接入。" />}
          {page === 'settings' && <Placeholder title="设置" desc="采集参数、授权与更新，Phase 3 接入。" />}
        </main>
      </div>

      {/* 未激活 / 已过期：整屏上锁，激活成功后原地解锁 */}
      {locked && license && (
        <LicenseGate
          status={license}
          onActivated={(next) => {
            setLicense(next)
            setServiceOk(true)
          }}
        />
      )}
    </div>
  )
}

/** 空态：没有直播间时不要摆一个假的监控台 */
function EmptyMonitor({ onAdd }: { onAdd: () => void }) {
  return (
    <div className="panel flex h-full flex-col items-center justify-center gap-3">
      <div className="text-[13px] font-medium text-ink">还没有添加直播间</div>
      <div className="max-w-[380px] text-center text-2xs leading-relaxed text-ink-muted">
        在左侧点「+」粘贴抖音直播间链接（形如 live.douyin.com/123456789），
        添加后会自动开始采集：直播间信息、实时弹幕、小黄车与实时话术。
      </div>
      <button
        type="button"
        onClick={onAdd}
        className="inline-flex h-7 items-center rounded-sm border border-line-strong bg-subtle px-3 text-2xs text-ink transition-colors hover:bg-white/[0.06]"
      >
        刷新列表
      </button>
    </div>
  )
}
