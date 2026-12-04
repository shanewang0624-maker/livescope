import { useEffect, useMemo, useState } from 'react'
import { Download, PackageSearch } from 'lucide-react'
import { archiveApi, type ArchiveSession, type ArchivedProduct } from '../lib/api'

const fmtTime = (iso?: string) => {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 旧库不少行把原价存成 ¥0，这种不显示，免得变成「¥889 ¥0」。 */
const realOrigin = (value?: string) => {
  if (!value) return ''
  const num = value.replace(/[^\d.]/g, '')
  return num && Number(num) > 0 ? value : ''
}

export default function History() {
  const [sessions, setSessions] = useState<ArchiveSession[]>([])
  const [active, setActive] = useState('')
  const [products, setProducts] = useState<ArchivedProduct[]>([])
  const [media, setMedia] = useState<Record<string, string>>({})
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    archiveApi
      .list()
      .then((r) => {
        if (!alive) return
        const items = r.items ?? []
        setSessions(items)
        setActive((prev) => prev || items[0]?.id || '')
      })
      .catch((e: Error) => alive && setError(e.message))
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    if (!active) return
    let alive = true
    setLoading(true)
    setError('')
    setProducts([])
    setMedia({})
    archiveApi
      .products(active)
      .then(async (r) => {
        if (!alive) return
        const items = r.items ?? []
        setProducts(items)
        const bids = Array.from(
          new Set(items.map((i) => i.broadcast_id).filter((v): v is string => Boolean(v))),
        ).slice(0, 50)
        if (bids.length) {
          try {
            const m = await archiveApi.media(bids)
            if (alive) setMedia(m.images ?? {})
          } catch {
            /* 图片映射失败不影响商品表 */
          }
        }
      })
      .catch((e: Error) => alive && setError(e.message))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [active])

  const current = useMemo(() => sessions.find((s) => s.id === active), [sessions, active])
  const broadcastIds = useMemo(
    () => Array.from(new Set(products.map((p) => p.broadcast_id).filter(Boolean))) as string[],
    [products],
  )
  const exportHref = broadcastIds.length
    ? archiveApi.exportUrl(current?.room_id || '', broadcastIds[0])
    : ''

  return (
    <div className="flex h-full min-h-0 gap-2.5">
      {/* 左：历史场次 */}
      <aside className="panel flex w-[240px] shrink-0 flex-col overflow-hidden">
        <div className="panel-head">
          <h3 className="text-[13px] font-semibold text-ink">历史场次</h3>
          <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
            {sessions.length}
          </span>
        </div>
        <div className="scroll-soft min-h-0 flex-1 overflow-y-auto px-1.5 py-1.5">
          {sessions.map((s) => {
            const on = s.id === active
            return (
              <button
                key={s.id}
                type="button"
                onClick={() => setActive(s.id)}
                className="mb-0.5 block w-full rounded-sm px-2 py-1.5 text-left transition-colors hover:bg-white/[0.03]"
                style={on ? { background: 'rgba(255,255,255,.045)' } : undefined}
              >
                <div className="truncate text-[12.5px] leading-[1.5] text-ink">
                  {s.name || '未命名直播间'}
                </div>
                <div className="mt-0.5 flex items-center gap-1.5 text-[10.5px] text-ink-muted">
                  <span className="tnum">{fmtTime(s.first_seen)}</span>
                  {s.product_count > 0 && (
                    <span style={{ color: 'var(--text-secondary)' }}>· 商品 {s.product_count}</span>
                  )}
                  {s.transcript_count > 0 && <span>· 话术 {s.transcript_count}</span>}
                </div>
              </button>
            )
          })}
          {sessions.length === 0 && (
            <div className="px-2 py-8 text-center text-2xs leading-relaxed text-ink-muted">
              还没有历史场次
              <br />
              开一场直播后这里会自动记录
            </div>
          )}
        </div>
      </aside>

      {/* 右：本场商品 */}
      <section className="panel flex min-w-0 flex-1 flex-col overflow-hidden">
        <div className="panel-head">
          <h3 className="text-[13px] font-semibold text-ink">本场商品</h3>
          <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
            {products.length}
          </span>
          <span className="ml-2 truncate text-2xs text-ink-muted">{current?.name || ''}</span>
          {exportHref && (
            <a
              href={exportHref}
              className="ml-auto flex items-center gap-1 rounded-sm border border-line px-2 py-[3px] text-2xs text-ink-secondary transition-colors hover:border-line-strong hover:text-ink"
            >
              <Download size={11} strokeWidth={1.7} /> 导出 Excel
            </a>
          )}
        </div>

        <div className="scroll-soft min-h-0 flex-1 overflow-y-auto">
          {error && <div className="px-3 py-4 text-2xs text-ink-muted">{error}</div>}
          {!error && loading && (
            <div className="px-3 py-8 text-center text-2xs text-ink-muted">读取中…</div>
          )}
          {!error && !loading && products.length === 0 && (
            <div className="flex flex-col items-center gap-2 px-3 py-12 text-center">
              <PackageSearch size={20} strokeWidth={1.4} className="text-ink-muted/60" />
              <p className="text-2xs leading-relaxed text-ink-muted">
                这场没有商品记录
                <br />
                直播中抓到的小黄车商品会自动落库到这里
              </p>
            </div>
          )}
          {!error && !loading && products.length > 0 && (
            <table className="w-full border-collapse">
              <thead>
                <tr className="border-b border-line-subtle text-left text-[10.5px] text-ink-muted">
                  <th className="w-[52px] px-3 py-1.5 font-normal">图</th>
                  <th className="px-2 py-1.5 font-normal">商品</th>
                  <th className="w-[92px] px-2 py-1.5 font-normal">价格</th>
                  <th className="w-[150px] px-2 py-1.5 font-normal">商品 ID</th>
                </tr>
              </thead>
              <tbody>
                {products.map((p, i) => {
                  const local = media[p.product_id]
                  const src = local || p.image_url
                  return (
                    <tr
                      key={`${p.broadcast_id || ''}-${p.product_id}-${i}`}
                      className="border-b border-line-subtle/60 transition-colors hover:bg-white/[0.02]"
                    >
                      <td className="px-3 py-1.5 align-middle">
                        {src ? (
                          <img
                            src={src}
                            alt=""
                            referrerPolicy="no-referrer"
                            className="h-9 w-9 rounded-sm border border-line-subtle object-cover"
                            onError={(e) => {
                              const img = e.currentTarget
                              // 本地副本优先；本地缺失时回退远程，再失败就藏图
                              if (local && img.src !== p.image_url && p.image_url) {
                                img.src = p.image_url
                                return
                              }
                              img.style.visibility = 'hidden'
                            }}
                          />
                        ) : (
                          <span className="flex h-9 w-9 items-center justify-center rounded-sm border border-line-subtle text-[10px] text-ink-muted">
                            {String(i + 1).padStart(2, '0')}
                          </span>
                        )}
                      </td>
                      <td className="px-2 py-1.5 align-middle">
                        <div className="line-clamp-2 text-[12.5px] leading-[1.45] text-ink" title={p.name}>
                          {p.name}
                        </div>
                      </td>
                      <td className="px-2 py-1.5 align-middle">
                        <span className="price tnum text-[12.5px] text-ink">{p.price || '—'}</span>
                        {realOrigin(p.original_price) && (
                          <del className="price ml-1.5 text-[10px] text-ink-muted">{p.original_price}</del>
                        )}
                      </td>
                      <td className="tnum px-2 py-1.5 align-middle text-[10.5px] text-ink-muted">
                        {p.product_id}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>

        <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
          <span>
            图片本地已存 {Object.keys(media).length} / {products.length}
          </span>
          <span>{current ? `场次 ${current.id.slice(0, 12)}` : '—'}</span>
        </div>
      </section>
    </div>
  )
}
