import { useEffect, useRef } from 'react'

import { t } from '../lib/i18n'

/** Calls onLoad when the end of a list scrolls near the viewport. */
export function AutoLoad({ enabled, loading, onLoad }: { enabled: boolean; loading: boolean; onLoad: () => void }) {
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!enabled || loading || !end.current) return
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) { observer.disconnect(); onLoad() } }, { rootMargin: '200px 0px' })
    observer.observe(end.current)
    return () => observer.disconnect()
  }, [enabled, loading, onLoad])
  return <div ref={end} className="catalog-load-boundary" role="status">{loading ? t('正在加载') : null}</div>
}
