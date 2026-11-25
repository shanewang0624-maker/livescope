export default function Placeholder({ title, desc }: { title: string; desc: string }) {
  return (
    <section className="panel flex h-full flex-col items-center justify-center gap-2">
      <h2 className="text-sm font-semibold text-ink">{title}</h2>
      <p className="text-xs text-ink-muted">{desc}</p>
      <p className="mt-2 font-mono text-2xs text-ink-muted">Phase 0 骨架占位 · 用于验证 SPA fallback</p>
    </section>
  )
}
