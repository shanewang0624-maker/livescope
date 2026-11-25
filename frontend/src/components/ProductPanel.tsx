import { ShoppingBag } from 'lucide-react'
import type { Product } from '../mocks/feed'

interface Props {
  products: Product[] | null
  live?: boolean
  updatedAt?: number
}

export default function ProductPanel({ products, live = false, updatedAt }: Props) {
  const list = products ?? []
  const currentCount = list.filter((p) => p.current).length

  return (
    <section className="panel flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-head">
        <h3 className="text-[13px] font-semibold text-ink">小黄车</h3>
        <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
          {list.length}
        </span>
        <span className="ml-auto flex items-center gap-1 text-2xs text-ink-muted">
          <ShoppingBag size={11} strokeWidth={1.6} /> 本场讲解
        </span>
      </div>

      <div className="scroll-soft min-h-0 flex-1 overflow-y-auto px-2.5">
        {list.map((p) => (
          <div
            key={p.id}
            className="flex items-start gap-2.5 rounded-sm px-1 py-2 transition-colors hover:bg-white/[0.022]"
            style={p.current ? { background: 'rgba(255,255,255,.028)' } : undefined}
          >
            {p.image ? (
              <img
                src={p.image}
                alt=""
                referrerPolicy="no-referrer"
                className="mt-px h-9 w-9 shrink-0 rounded-sm border border-line-subtle object-cover"
              />
            ) : (
              <span
                className="tnum mt-px flex h-9 w-9 shrink-0 items-center justify-center rounded-sm border text-[11px]"
                style={{
                  borderColor: p.current ? 'var(--border-strong)' : 'var(--border-subtle)',
                  background: 'var(--bg-subtle)',
                  color: p.current ? 'var(--text-primary)' : 'var(--text-muted)',
                }}
              >
                {String(p.index).padStart(2, '0')}
              </span>
            )}

            <div className="min-w-0 flex-1">
              {/* 标题独占一行，1440 视口下拿到完整展示宽度 */}
              <div className="truncate text-[12.5px] leading-[1.45] text-ink" title={p.title}>
                {p.title}
              </div>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="price text-[12.5px] font-semibold leading-none text-ink">¥{p.price}</span>
                {p.origin && (
                  <del className="price text-[10px] leading-none text-ink-muted line-through">¥{p.origin}</del>
                )}
                <span className="min-w-0 truncate text-[10px] leading-none text-ink-muted">{p.spec}</span>
                {p.current && (
                  <span
                    className="ml-auto shrink-0 rounded-[3px] px-1 py-px text-[9.5px] leading-[1.35]"
                    style={{
                      background: 'rgba(34,197,94,.12)',
                      color: 'var(--state-live)',
                    }}
                  >
                    讲解中
                  </span>
                )}
              </div>
            </div>
          </div>
        ))}

        {list.length === 0 && (
          <div className="px-2 py-10 text-center text-2xs leading-relaxed text-ink-muted">
            {live ? '正在读取小黄车商品…（约 15–40 秒）' : '未开播或暂无商品'}
          </div>
        )}
      </div>

      <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
        <span>讲解中 {currentCount} 件</span>
        <span className="tnum">
          {updatedAt ? `更新于 ${new Date(updatedAt).toLocaleTimeString('zh-CN', { hour12: false })}` : '—'}
        </span>
      </div>
    </section>
  )
}
