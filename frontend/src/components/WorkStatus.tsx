import { t } from '../lib/i18n'
import { useLocalPlayback } from '../lib/localPlayback'
import { downloadHistorySummary } from '../lib/downloadHistory'
import { webDownloadVariantLabel } from '../lib/webDownloads'
import { StatusBadge } from './ui'

export function InventoryStatus({ code }: { code: string }) {
  const q = useLocalPlayback(code)
  if (q.isError) return <StatusBadge tone="warning">{t('媒体库状态暂不可用')}</StatusBadge>
  if (!q.data) return null
  const labels = (q.data.editions || [])
    .map((e) =>
      [e.quality_height && e.quality_height + 'p', e.variant && webDownloadVariantLabel(e.variant)]
        .filter(Boolean)
        .join(' '),
    )
    .filter(Boolean)
  const summary = [downloadHistorySummary(q.data), ...new Set(labels)].filter(Boolean).join(' · ')
  return summary ? <StatusBadge tone={q.data.library ? 'success' : 'info'}>{summary}</StatusBadge> : null
}
