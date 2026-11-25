import { ArrowDown } from 'lucide-react'

interface Props {
  unread: number
  onClick: () => void
  label?: string
}

/** 向上翻看时浮在列表底部的「新弹幕」胶囊，点击一键回底 */
export default function NewItemsPill({ unread, onClick, label = '条新弹幕' }: Props) {
  if (unread <= 0) return null
  return (
    <div className="pointer-events-none absolute inset-x-0 bottom-2.5 z-10 flex justify-center">
      <button
        type="button"
        onClick={onClick}
        className="pointer-events-auto inline-flex h-[26px] items-center gap-1.5 rounded-full border border-line-strong bg-elevated/95 px-2.5 text-2xs text-ink shadow-[0_4px_14px_rgba(0,0,0,.45)] backdrop-blur-sm transition-colors hover:border-accent-line hover:text-ink"
      >
        <ArrowDown size={11} strokeWidth={2} />
        <span className="tnum font-medium">{unread > 999 ? '999+' : unread}</span>
        <span className="text-ink-muted">{label}</span>
      </button>
    </div>
  )
}
