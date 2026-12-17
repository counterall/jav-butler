import type { Bookmark } from './watching'

/** Names by favorite; null while they are still being looked up. */
export type KnownNames = ReadonlyMap<string, readonly string[] | null>
export type SectionKind = 'actress' | 'single' | 'pending' | 'unknown'
export interface FavoriteSection { key: string; kind: SectionKind; name: string; items: Bookmark[] }
export type FavoriteSort = 'newest' | 'oldest'
export interface FavoritesView { layout: 'list' | 'grid'; grouped: boolean; sort: FavoriteSort }

const STORAGE_KEY = 'jav-pilot-favorites-view'
const collator = new Intl.Collator('ja')

function knownNames(item: Bookmark): readonly string[] | null {
  return item.actresses.length ? item.actresses : item.cast_state === 'ready' || item.cast_state === 'unknown' ? [] : null
}

export function snapshotNames(items: Bookmark[]): KnownNames {
  return new Map(items.map(item => [item.id, knownNames(item)]))
}

/** How many favorites would move if the groups were made again now. */
export function countOutdated(items: Bookmark[], names: KnownNames): number {
  return items.filter(item => (knownNames(item)?.join('\n') ?? null) !== (names.get(item.id)?.join('\n') ?? null)).length
}

function byActress(items: Bookmark[], names: (item: Bookmark) => readonly string[]): Map<string, Bookmark[]> {
  const groups = new Map<string, Bookmark[]>()
  for (const item of items) for (const name of names(item)) {
    const group = groups.get(name)
    if (group) group.push(item)
    else groups.set(name, [item])
  }
  return groups
}

/** Every name with its number of favorites, the most favorited first. */
export function actressCounts(items: Bookmark[]): [name: string, count: number][] {
  return [...byActress(items, item => item.actresses)].map(([name, group]): [string, number] => [name, group.length])
    .sort(([a, first], [b, second]) => second - first || collator.compare(a, b))
}

/**
 * By date added. Favorites added at the same moment, as an import without dates,
 * keep the server's order, and the other direction is its exact reverse.
 */
export function sortByAdded(items: Bookmark[], sort: FavoriteSort): Bookmark[] {
  return sort === 'oldest'
    ? [...items].reverse().sort((a, b) => a.created_at - b.created_at)
    : [...items].sort((a, b) => b.created_at - a.created_at)
}

/**
 * Sections keep the order of ``items``.
 * An actress with several favorites gets a section of her own. The others share
 * one, because a page of headings with one title each would be mostly empty.
 */
export function groupFavorites(items: Bookmark[], names: KnownNames): FavoriteSection[] {
  const known = (item: Bookmark) => names.get(item.id) ?? []
  const groups = [...byActress(items, known)].filter(([, group]) => group.length > 1)
  const own = new Set(groups.map(([name]) => name))
  const rest = { single: [] as Bookmark[], pending: [] as Bookmark[], unknown: [] as Bookmark[] }
  for (const item of items) {
    if (known(item).some(name => own.has(name))) continue
    rest[known(item).length ? 'single' : names.get(item.id) ? 'unknown' : 'pending'].push(item)
  }
  return [
    ...groups.sort(([a, first], [b, second]) => second.length - first.length || collator.compare(a, b))
      .map(([name, group]): FavoriteSection => ({ key: `actress:${name}`, kind: 'actress', name, items: group })),
    ...(['single', 'pending', 'unknown'] as const).filter(kind => rest[kind].length)
      .map((kind): FavoriteSection => ({ key: kind, kind, name: '', items: rest[kind] })),
  ]
}

/** The first entries across all sections; a favorite counts once per section. */
export function firstEntries(sections: FavoriteSection[], count: number): { section: FavoriteSection; items: Bookmark[] }[] {
  const visible = []
  for (const section of sections) {
    if (count <= 0) break
    visible.push({ section, items: section.items.slice(0, count) })
    count -= section.items.length
  }
  return visible
}

export function loadFavoritesView(): FavoritesView {
  try {
    const value = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null') as Partial<FavoritesView> | null
    return { layout: value?.layout === 'grid' ? 'grid' : 'list', grouped: value?.grouped === true, sort: value?.sort === 'oldest' ? 'oldest' : 'newest' }
  } catch { return { layout: 'list', grouped: false, sort: 'newest' } }
}

export function saveFavoritesView(view: FavoritesView): void {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(view)) } catch { /* Storage is optional. */ }
}
