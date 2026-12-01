import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Play } from 'lucide-react'

/** Mount secondary tools near the viewport, or immediately on a heading click.
 * Keep them mounted afterwards so scrolling never loses form state/results. */
export function DeferredSection({ title, children }: { title: string; children: ReactNode }) {
  const [ready, setReady] = useState(false)
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (ready) return
    if (typeof IntersectionObserver === 'undefined') {
      setReady(true)
      return
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some(entry => entry.isIntersecting)) {
        setReady(true)
        observer.disconnect()
      }
    }, { rootMargin: '150px 0px' })
    if (container.current) observer.observe(container.current)
    return () => observer.disconnect()
  }, [ready])

  return <div ref={container}>
    {ready ? children : <button type="button" onClick={() => setReady(true)}
      className="flex min-h-16 w-full items-center gap-2 rounded-xl border border-slate-800 bg-slate-900 px-4 py-3 text-left text-sm text-slate-300">
      <Play aria-hidden="true" size={11} />{title}
    </button>}
  </div>
}
