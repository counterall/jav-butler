import { t } from './i18n'
import type { BookmarkImportItem, BookmarkImportRules, SkippedBookmarks } from './watching'

const MAX_FILE_BYTES = 64 * 1024 * 1024
const MAX_EXAMPLES = 20

export interface ParsedBookmarks {
  items: BookmarkImportItem[]
  /** Links dropped here: they are never sent to the server. */
  skipped: SkippedBookmarks[]
  total: number
}

export async function readBookmarkFile(file: File): Promise<string> {
  if (file.size > MAX_FILE_BYTES) throw new Error(t('书签文件过大（最大 64 MB）。'))
  let text: string
  try {
    text = await file.text()
  } catch {
    throw new Error(t('无法读取此文件，请重新选择。'))
  }
  const start = text.slice(0, 512).replace(/^\uFEFF/, '').trimStart()
  if (start.startsWith('PK')) throw new Error(t('这是压缩包，请先解压，再选择其中的书签 HTML 文件。'))
  if (start.startsWith('{') || start.startsWith('[')) throw new Error(t('这是 JSON 备份，请在浏览器的书签管理器中选择“导出书签到 HTML”。'))
  return text
}

/** Reads the HTML format every browser exports, keeping only links to supported sites. */
export function parseBookmarks(html: string, rules: BookmarkImportRules): ParsedBookmarks {
  // Embedded icons make up most of an export and are never needed.
  const document = new DOMParser().parseFromString(html.replace(/\sICON(?:_URI)?="[^"]*"/gi, ''), 'text/html')
  const hosts = new Set(rules.hosts)
  const items: BookmarkImportItem[] = []
  const skipped = new Map<string, SkippedBookmarks>()
  let total = 0
  for (const link of document.querySelectorAll('a[href]')) {
    // Not link.href, which would resolve relative addresses against this app.
    const url = link.getAttribute('href')?.trim() ?? ''
    if (/^place:/i.test(url)) continue // Firefox's saved searches, not bookmarks
    total += 1
    const title = (link.textContent ?? '').trim().slice(0, 500)
    const parsed = /^https?:/i.test(url) && URL.canParse(url) ? new URL(url) : null
    if (parsed && hosts.has(parsed.hostname)) {
      const added = Number(link.getAttribute('add_date'))
      items.push({ url, title, added_at: Number.isFinite(added) && added > 0 ? added : null })
      continue
    }
    const host = parsed?.hostname ?? ''
    const group = skipped.get(host) ?? { reason: parsed ? 'unsupported_host' : 'invalid', host, count: 0, examples: [] }
    group.count += 1
    if (group.examples.length < MAX_EXAMPLES) group.examples.push({ title, url: url.slice(0, 500) })
    skipped.set(host, group)
  }
  return { items, skipped: [...skipped.values()].sort((a, b) => b.count - a.count), total }
}

export function skipReasonLabel(reason: string): string {
  switch (reason) {
    case 'unsupported_host': return t('不支持的站点')
    case 'not_work': return t('不是作品页面')
    case 'code_unrecognized': return t('无法识别番号')
    case 'site_disabled': return t('站点已停用，启用后可重新导入')
    case 'already_saved': return t('已在收藏中')
    case 'duplicate': return t('文件中重复')
    case 'limit_reached': return t('超出收藏上限')
    default: return t('无效链接')
  }
}
