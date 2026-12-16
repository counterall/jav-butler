import { coverImageUrl, requestJson } from './api'
import { t } from './i18n'
import { codeKey } from './localPlayback'

export interface WatchSite { id: string; name: string; enabled: boolean; base_url: string }
export interface WatchEntry {
  source: string
  url: string
  code: string
  title: string
  cover: string
  /** Site that serves the cover, when it is not the entry's own source. */
  cover_source?: string
  preview?: string
  editions: string[]
  description?: string
  recommendations?: WatchEntry[]
}
export type BookmarkKind = 'detail' | 'work' | 'playback'
export type CoverState = 'pending' | 'waiting' | 'ready' | 'failed'
export type CastState = 'pending' | 'waiting' | 'ready' | 'unknown'
/** What the server finds out about a favorite in the background. */
export interface BookmarkLookup { id: string; cover: string; cover_source: string; cover_state: CoverState; cover_version: number; actresses: string[]; cast_state: CastState }
export interface Bookmark extends WatchEntry, BookmarkLookup { kind: BookmarkKind; created_at: number; cover_source: string }
export interface BookmarkList { items: Bookmark[]; revision: number }
export interface BookmarkImportRules { hosts: string[]; max_items: number }
export interface BookmarkImportItem { url: string; title: string; added_at: number | null }
export interface SkippedBookmarks { reason: string; host: string; count: number; examples: { title: string; url: string }[] }
export interface BookmarkImportResult {
  accepted: number
  ids: string[]
  items: { id: string; kind: BookmarkKind; site: string; code: string; title: string }[]
  skipped: SkippedBookmarks[]
}
export interface Playback { session: string; media_url: string; media_kind: string; height: number | null; expires_in: number }
export interface WatchCatalog { items: WatchEntry[]; has_more: boolean; source: string; page: number }

export const bookmarkLabels: Record<BookmarkKind, string> = { detail: t('资料页'), work: t('站点作品'), playback: t('播放链接') }
export const bookmarkActionLabels: Record<BookmarkKind, string> = { detail: t('收藏资料页'), work: t('收藏站点作品'), playback: t('收藏播放链接') }
export function editionLabel(value: string) {
  const labels: Record<string, string> = { '原片': t('原片'), '中文字幕': t('中文字幕'), '无码流出': t('无码流出'), '无码': t('无码'), '英文字幕': t('英文字幕') }
  return labels[value] ?? value
}

export function watchHref(entry: Pick<WatchEntry, 'source' | 'url'>, play = false, query = ''): string {
  const params = new URLSearchParams({ source: entry.source, url: entry.url })
  if (play) params.set('play', '1')
  if (query) params.set('q', query)
  return `${play ? '/player' : '/watch'}?${params}`
}

/**
 * Identity of the work behind a bookmark. The same work has several addresses
 * (language and mirror prefixes, search parameters), so URLs are not compared.
 * `bookmark_key` in the backend follows the same rules.
 */
export function bookmarkKey(entry: Pick<WatchEntry, 'source' | 'url' | 'code'>, kind: BookmarkKind): string {
  const slug = entry.url.split(/[?#]/, 1)[0].replace(/\/+$/, '').split('/').pop() ?? ''
  if (kind !== 'detail') return `${entry.source}:${slug.toLowerCase()}`
  let work = slug
  try { work = decodeURIComponent(slug) } catch { /* not percent-encoded */ }
  // An unknown code is shown as a text without digits, which identifies nothing.
  const code = [entry.code, work.startsWith('code:') ? work.slice(5) : ''].find(value => /\d/.test(value) && /[a-z]/i.test(value))
  return code ? codeKey(code) : work
}

/** The stored thumbnail, or the site's own image until it has been fetched. */
export function bookmarkCoverUrl(item: Bookmark): string {
  if (item.cover_version) return `/api/bookmarks/cover?id=${item.id}&v=${item.cover_version}`
  const source = item.cover_source || item.source
  return item.cover_state !== 'failed' && source && item.cover ? coverImageUrl(source, item.cover) : ''
}

export function mergeLookups(list: BookmarkList, changes: { items: BookmarkLookup[]; revision: number }): BookmarkList {
  const changed = new Map(changes.items.map(item => [item.id, item]))
  return { revision: Math.max(list.revision, changes.revision), items: list.items.map(item => changed.has(item.id) ? { ...item, ...changed.get(item.id) } : item) }
}

export const watching = {
  recommendations: (source: string, url: string, signal?: AbortSignal) => requestJson<{items: WatchEntry[]}>(
    `/api/watch/recommendations?${new URLSearchParams({ source, url })}`, { signal, timeoutMs: 45_000 },
  ),
  sites: () => requestJson<{ sites: WatchSite[] }>('/api/watch/sites'),
  catalog: (source: string, q: string, page: number, signal?: AbortSignal) => requestJson<WatchCatalog>(
    `/api/watch/catalog?${new URLSearchParams({ source, q, page: String(page) })}`, { signal, timeoutMs: 65_000 },
  ),
  detail: (source: string, url: string, signal?: AbortSignal) => requestJson<WatchEntry>(
    `/api/watch/detail?${new URLSearchParams({ source, url })}`, { signal, timeoutMs: 65_000 },
  ),
  resolve: (entry: WatchEntry, signal?: AbortSignal) => requestJson<Playback>('/api/watch/resolve', {
    method: 'POST', body: JSON.stringify({ source: entry.source, url: entry.url }), timeoutMs: 85_000, signal,
  }),
  close: (session: string) => requestJson('/api/watch/close', { method: 'POST', body: JSON.stringify({ session }) }),
  bookmarks: () => requestJson<BookmarkList>('/api/bookmarks'),
  lookupChanges: (since: number, signal?: AbortSignal) => requestJson<{ items: BookmarkLookup[]; revision: number }>(`/api/bookmarks/cover-status?since=${since}`, { signal }),
  retryCovers: (ids?: string[]) => requestJson('/api/bookmarks/action', { method: 'POST', body: JSON.stringify({ action: 'retry_covers', ids }) }),
  retryActresses: () => requestJson('/api/bookmarks/action', { method: 'POST', body: JSON.stringify({ action: 'retry_actresses' }) }),
  importRules: () => requestJson<BookmarkImportRules>('/api/bookmarks/import'),
  importBookmarks: (items: BookmarkImportItem[], dryRun: boolean) => requestJson<BookmarkImportResult>('/api/bookmarks/import', {
    method: 'POST', body: JSON.stringify({ items, dry_run: dryRun }), timeoutMs: 120_000,
  }),
  save: (entry: WatchEntry, kind: BookmarkKind) => requestJson<{ id: string }>('/api/bookmarks/action', {
    method: 'POST', body: JSON.stringify({ ...entry, kind, action: 'save' }),
  }),
  remove: (id: string) => requestJson('/api/bookmarks/action', { method: 'POST', body: JSON.stringify({ id, action: 'remove' }) }),
}
