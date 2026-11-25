import { ShoppingBag } from 'lucide-react'
import { MOCK_PRODUCTS } from '../mocks/feed'

export default function ProductPanel() {
  return (
    <section className="panel flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-head">
        <h3 className="text-[13px] font-semibold text-ink">小黄车</h3>
        <span className="tnum rounded-sm border border-line px-1.5 py-px text-2xs text-ink-secondary">
          {MOCK_PRODUCTS.length}
        </span>
        <span className="ml-auto flex items-center gap-1 text-2xs text-ink-muted">
          <ShoppingBag size={11} strokeWidth={1.6} /> 本场讲解
        </span>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-3">
        {MOCK_PRODUCTS.map((p) => (
          <div
            key={p.id}
            className="flex items-center gap-2.5 border-b border-line-subtle py-2.5 transition-colors last:border-b-0 hover:bg-white/[0.02]"
          >
            <span className="tnum flex h-11 w-11 shrink-0 items-center justify-center rounded-sm border border-line-subtle bg-subtle text-2xs text-ink-muted">
              {String(p.index).padStart(2, '0')}
            </span>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm text-ink">{p.title}</div>
              <div className="mt-0.5 flex items-baseline gap-2">
                <span className="price text-[13px] font-semibold text-ink">¥{p.price}</span>
                {p.origin && (
                  <del className="tnum text-2xs text-ink-muted line-through">¥{p.origin}</del>
                )}
                <span className="text-2xs text-ink-muted">{p.spec}</span>
              </div>
            </div>
          </div>
        ))}
      </div>

      <div className="flex items-center justify-between border-t border-line-subtle px-3 py-1.5 text-2xs text-ink-muted">
        <span>讲解中 1 件</span>
        <span>更新于 12:04</span>
      </div>
    </section>
  )
}
