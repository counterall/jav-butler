import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Bookmark as BookmarkIcon, FileUp, LayoutGrid, List, Play, RefreshCw, Search, Trash2, Users, X } from 'lucide-react'
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { AutoLoad } from '../components/AutoLoad'
import { BookmarkImportDialog } from '../components/BookmarkImportDialog'
import { useToast } from '../components/ToastProvider'
import { Button, EmptyState, IconButton, InlineNotice, PageHeader, SkeletonRows, StatusBadge } from '../components/ui'
import { bookmarkCoverUrl, bookmarkLabels, editionLabel, mergeLookups, watching, watchHref, type Bookmark, type BookmarkKind, type BookmarkList, type CoverState } from '../lib/watching'
import { actressCounts, countOutdated, firstEntries, groupFavorites, loadFavoritesView, saveFavoritesView, snapshotNames, sortByAdded, type FavoriteSection, type FavoriteSort, type FavoritesView, type KnownNames } from '../lib/favoriteGroups'
import { t } from '../lib/i18n'
import { StableImage } from './WorkUi'
import { requestJson } from '../lib/api'
import { LocalPlaybackLink } from '../components/WatchActions'
import { useSelection, SelectionTools, SelectionCheck, RemoveSelection } from '../components/SelectionTools'

const PAGE_SIZE = 60
const NO_ITEMS: Bookmark[] = []

function coverPlaceholder(state: CoverState): string {
  if (state === 'failed') return t('没有找到封面')
  return state === 'waiting' ? t('稍后自动重试') : t('正在获取封面')
}

function sectionTitle(section: FavoriteSection): ReactNode {
  if (section.kind === 'actress') return <bdi lang="ja">{section.name}</bdi>
  if (section.kind === 'single') return t('只有一部收藏的女优')
  return section.kind === 'pending' ? t('正在查找女优') : t('未知女优')
}

export function FavoritesPage() {
  const [kind, setKind] = useState<BookmarkKind | ''>('')
  const [query, setQuery] = useState('')
  const client = useQueryClient()
  const [importing, setImporting] = useState(false)
  const [imported, setImported] = useState<ReadonlySet<string> | null>(null)
  const [shown, setShown] = useState(PAGE_SIZE)
  const [view, setView] = useState(loadFavoritesView)
  const [params, setParams] = useSearchParams()
  const actress = params.get('actress') ?? ''
  const focusNext = useRef<'clear' | 'select' | null>(null)
  const clearButton = useRef<HTMLButtonElement>(null)
  const actressSelect = useRef<HTMLSelectElement>(null)
  // The favorites of one actress are a plain list: groups would only repeat her name.
  const grouped = view.grouped && !actress
  const groupScope = JSON.stringify([kind, query, Boolean(imported), actress, grouped])
  // A new order starts over too, so a selection never includes favorites that moved out of sight.
  const scope = JSON.stringify([groupScope, view.sort])
  const selection = useSelection(scope)
  useEffect(() => setShown(PAGE_SIZE), [scope, imported])
  useEffect(() => {
    if (focusNext.current) (focusNext.current === 'clear' ? clearButton : actressSelect).current?.focus()
    focusNext.current = null
  }, [actress])
  const changeView = (change: Partial<FavoritesView>) => { const next = { ...view, ...change }; setView(next); saveFavoritesView(next) }
  const showActress = (name: string, focus: 'clear' | 'select' | null = null) => {
    focusNext.current = focus
    setParams(previous => { const next = new URLSearchParams(previous); if (name) next.set('actress', name); else next.delete('actress'); return next }, { replace: true })
  }
  const showMore = useCallback(() => setShown(previous => previous + PAGE_SIZE), [])
  const toast = useToast()
  const bookmarks = useQuery({ queryKey: ['bookmarks'], queryFn: watching.bookmarks })
  const remove = useMutation({
    mutationFn: watching.remove,
    onSuccess: () => void client.invalidateQueries({ queryKey: ['bookmarks'] }),
    onError: (error: Error) => toast.push(error.message, 'error'),
  })
  const items = bookmarks.data?.items ?? NO_ITEMS
  const refresh = () => void client.invalidateQueries({ queryKey: ['bookmarks'] })
  const fetching = items.filter(item => item.cover_state === 'pending').length
  const naming = items.filter(item => item.cast_state === 'pending').length
  const unnamed = items.filter(item => item.cast_state === 'waiting').length
  const waiting = unnamed > 0 || items.some(item => item.cover_state === 'waiting')
  const missing = items.filter(item => item.cover_state === 'failed' || item.cover_state === 'waiting').length
  // Only the changes are requested, and only while a thumbnail or a name can still arrive.
  useQuery({
    queryKey: ['bookmark-covers'], enabled: fetching > 0 || naming > 0 || waiting, refetchInterval: fetching ? 4_000 : naming ? 15_000 : 30_000, gcTime: 0, retry: false,
    queryFn: async ({ signal }) => {
      const since = client.getQueryData<BookmarkList>(['bookmarks'])?.revision ?? 0
      const changes = await watching.lookupChanges(since, signal)
      client.setQueryData<BookmarkList>(['bookmarks'], list => list && mergeLookups(list, changes))
      return changes.revision
    },
  })
  const retry = useMutation({ mutationFn: (ids?: string[]) => watching.retryCovers(ids), onSuccess: refresh, onError: (error: Error) => toast.push(error.message, 'error') })
  const bulk = useMutation({ mutationFn: (ids: string[]) => requestJson('/api/bookmarks/action', { method: 'POST', body: JSON.stringify({ action: 'remove', ids }) }), onSuccess: () => { selection.finish(); void client.invalidateQueries({ queryKey: ['bookmarks'] }) }, onError: (error: Error) => toast.push(error.message, 'error') })
  const filtered = useMemo(() => {
    const text = query.toLowerCase()
    return sortByAdded(items.filter(item => (!imported || imported.has(item.id)) && (!kind || item.kind === kind) && (!actress || item.actresses.includes(actress))
      && `${item.title} ${item.code} ${item.source} ${item.editions.join(' ')} ${item.actresses.join(' ')}`.toLowerCase().includes(text)), view.sort)
  }, [items, imported, kind, actress, query, view.sort])
  const actresses = useMemo(() => actressCounts(items), [items])
  // Names keep arriving for a while. The groups stay as they were until asked, so nothing moves under the pointer.
  const [groups, setGroups] = useState<{ scope: string; names: KnownNames } | null>(null)
  // Another order keeps the groups as they are.
  if (grouped && bookmarks.data && groups?.scope !== groupScope) setGroups({ scope: groupScope, names: snapshotNames(items) })
  if (!grouped && groups) setGroups(null)
  const outdated = grouped && groups ? countOutdated(filtered, groups.names) : 0
  const retryNames = useMutation({
    mutationFn: watching.retryActresses,
    onSuccess: async () => { await client.invalidateQueries({ queryKey: ['bookmarks'] }); setGroups(null) },
    onError: (error: Error) => toast.push(error.message, 'error'),
  })
  const sections = useMemo(() => grouped && groups ? groupFavorites(filtered, groups.names) : null, [grouped, groups, filtered])
  const entryCount = sections ? sections.reduce((total, section) => total + section.items.length, 0) : filtered.length
  const visible = sections ? firstEntries(sections, shown) : [{ section: null, items: filtered.slice(0, shown) }]
  const resetFilters = () => { setKind(''); setQuery(''); setImported(null); showActress('') }
  const entries = (list: Bookmark[]) => <div className={view.layout === 'grid' ? 'watch-grid favorite-grid' : 'watch-entry-list'}>{list.map(item =>
    <div key={item.id} className={view.layout === 'grid' ? 'selection-poster' : selection.managing ? 'selection-row' : undefined}><SelectionCheck selection={selection} id={item.id} name={item.title} disabled={bulk.isPending} />
      <FavoriteItem item={item} layout={view.layout} removing={remove.isPending && remove.variables === item.id} onRemove={() => remove.mutate(item.id)} onRetry={() => retry.mutate([item.id])} retrying={retry.isPending} onActress={name => showActress(name, 'clear')} /></div>)}</div>
  return <div className="page watch-page">
    <PageHeader title={t('收藏')} description={t('资料页用于查看信息，站点作品进入作品页，播放链接直接开始解析播放。')}
      actions={<>
        <Button type="button" size="small" onClick={() => setImporting(true)}><FileUp aria-hidden="true" />{t('导入浏览器书签')}</Button>
        {filtered.length > 0 && <Link className="button button-secondary button-small" to="/watch"><Play aria-hidden="true" />{t('在线观看')}</Link>}</>} />
    {importing ? <BookmarkImportDialog onClose={() => setImporting(false)} onImported={refresh} onShow={ids => { resetFilters(); setImported(new Set(ids)) }} /> : null}
    <div className="watch-favorite-tools">
      <nav className="watch-source-tabs" aria-label={t('收藏类型')}>
        <Button type="button" aria-pressed={!kind} variant={!kind ? 'primary' : 'ghost'} onClick={() => setKind('')}>{t('全部收藏')} <span>{items.length}</span></Button>
        {(Object.entries(bookmarkLabels) as [BookmarkKind, string][]).map(([value, label]) => <Button key={value} type="button" variant={kind === value ? 'primary' : 'ghost'} aria-pressed={kind === value}
          onClick={() => setKind(value)}>{label} <span>{items.filter(item => item.kind === value).length}</span></Button>)}
      </nav>
      <label className="watch-filter"><Search aria-hidden="true" /><span className="sr-only">{t('筛选收藏')}</span><input value={query} onChange={event => setQuery(event.target.value)} placeholder={t('筛选收藏')} /></label>
    </div>
    <div className="favorite-view">
      <div className="segmented-control" role="group" aria-label={t('显示方式')}>
        <button type="button" className={view.layout === 'list' ? 'active' : ''} aria-pressed={view.layout === 'list'} onClick={() => changeView({ layout: 'list' })}><List aria-hidden="true" />{t('列表')}</button>
        <button type="button" className={view.layout === 'grid' ? 'active' : ''} aria-pressed={view.layout === 'grid'} onClick={() => changeView({ layout: 'grid' })}><LayoutGrid aria-hidden="true" />{t('网格')}</button>
      </div>
      <Button type="button" size="small" variant={view.grouped ? 'primary' : 'secondary'} aria-pressed={view.grouped} disabled={Boolean(actress)} onClick={() => changeView({ grouped: !view.grouped })}><Users aria-hidden="true" />{t('按女优分组')}</Button>
      {actresses.length || actress ? <select ref={actressSelect} aria-label={t('女优')} value={actress} onChange={event => showActress(event.target.value)}>
        <option value="">{t('全部女优')}</option>
        {actress && !actresses.some(([name]) => name === actress) ? <option value={actress}>{actress}</option> : null}
        {actresses.map(([name, count]) => <option key={name} value={name}>{`${name} (${count})`}</option>)}
      </select> : null}
      <select aria-label={t('排序')} value={view.sort} onChange={event => changeView({ sort: event.target.value as FavoriteSort })}>
        <option value="newest">{t('最新收藏在前')}</option>
        <option value="oldest">{t('最早收藏在前')}</option>
      </select>
    </div>
    {imported ? <InlineNotice>{t('正在显示刚导入的 {count} 条收藏', { count: filtered.length })} <Button type="button" size="small" variant="ghost" onClick={() => { setImported(null); showActress('') }}><X aria-hidden="true" />{t('显示全部收藏')}</Button></InlineNotice> : null}
    {fetching || missing ? <div className="watch-cover-progress">
      {fetching ? <span>{t('正在后台获取封面，剩余 {count} 张', { count: fetching })}</span> : null}
      {missing ? <><span>{t('{count} 张封面暂未获取', { count: missing })}</span><Button type="button" size="small" variant="ghost" disabled={retry.isPending} onClick={() => retry.mutate(undefined)}><RefreshCw aria-hidden="true" />{t('全部重试')}</Button></> : null}
    </div> : null}
    {(view.grouped || actress) && (naming + unnamed > 0 || outdated > 0) ? <div className="watch-cover-progress">
      {naming + unnamed > 0 ? <span>{t('正在后台查找女优，剩余 {count} 部', { count: naming + unnamed })}</span> : null}
      {outdated > 0 ? <><span>{t('{count} 部收藏有了新结果', { count: outdated })}</span><Button type="button" size="small" disabled={selection.managing} onClick={() => setGroups({ scope: groupScope, names: snapshotNames(items) })}><RefreshCw aria-hidden="true" />{t('更新分组')}</Button></> : null}
    </div> : null}
    {actress ? <header className="favorite-heading"><h2><bdi lang="ja">{actress}</bdi></h2><span className="watch-help">{t('{count} 部', { count: filtered.length })}</span>
      <button ref={clearButton} type="button" className="button button-ghost button-small" onClick={() => showActress('', 'select')}><X aria-hidden="true" />{t('显示全部女优')}</button></header> : null}
    <SelectionTools selection={selection} ids={[...new Set(visible.flatMap(part => part.items.map(item => item.id)))]} busy={bulk.isPending}><RemoveSelection count={selection.selected.size} busy={bulk.isPending} onRemove={() => bulk.mutate([...selection.selected])} /></SelectionTools>
    {bookmarks.isPending ? <SkeletonRows /> : bookmarks.isError ? <InlineNotice tone="danger" role="alert">{bookmarks.error.message}
      <Button type="button" onClick={() => void bookmarks.refetch()}>{t('重试')}</Button></InlineNotice>
      : !filtered.length ? <EmptyState title={items.length ? t('没有符合条件的收藏') : t('还没有收藏')}
        description={items.length ? t('尝试其他关键词或收藏类型。') : t('在作品详情页收藏资料，或在在线观看中保存作品与播放入口。')}
        action={items.length ? <Button onClick={resetFilters}>{t('清除筛选')}</Button> : <Link className="button button-primary" to="/watch"><BookmarkIcon aria-hidden="true" />{t('浏览在线观看')}</Link>} />
        : <>{visible.map(({ section, items: list }) => section
          ? <FavoriteGroup key={section.key} title={sectionTitle(section)} count={section.items.length}
            action={section.kind === 'unknown' ? <Button type="button" size="small" variant="ghost" disabled={retryNames.isPending || selection.managing} onClick={() => retryNames.mutate()}><RefreshCw aria-hidden="true" />{t('重新查找')}</Button> : null}>{entries(list)}</FavoriteGroup>
          : <div key="all">{entries(list)}</div>)}
          {entryCount > shown ? <AutoLoad key={shown} enabled loading={false} onLoad={showMore} /> : null}</>}
  </div>
}

function FavoriteGroup({ title, count, action, children }: { title: ReactNode; count: number; action: ReactNode; children: ReactNode }) {
  const id = useId()
  return <section className="favorite-group" aria-labelledby={id}>
    <header className="favorite-heading"><h2 id={id}>{title}</h2><span className="watch-help">{t('{count} 部', { count })}</span>{action}</header>
    {children}
  </section>
}

function ActressNames({ names, limit, onSelect }: { names: string[]; limit: number; onSelect: (name: string) => void }) {
  const [all, setAll] = useState(false)
  if (!names.length) return null
  const hidden = all ? 0 : names.length - limit
  return <div className="favorite-actresses">{names.slice(0, all ? undefined : limit).map(name =>
    <button key={name} type="button" aria-label={t('只看 {name}', { name })} onClick={() => onSelect(name)}><bdi lang="ja">{name}</bdi></button>)}
    {hidden > 0 ? <button type="button" aria-label={t('显示其余 {count} 位女优', { count: hidden })} onClick={event => {
      // This button goes away, so the focus moves to the first name it reveals.
      const list = event.currentTarget.parentElement
      setAll(true)
      requestAnimationFrame(() => (list?.children[limit] as HTMLElement | undefined)?.focus())
    }}><bdi>+{hidden}</bdi></button> : null}</div>
}

function FavoriteItem({ item, layout, removing, onRemove, onRetry, retrying, onActress }: {
  item: Bookmark; layout: FavoritesView['layout']; removing: boolean; onRemove: () => void; onRetry: () => void; retrying: boolean; onActress: (name: string) => void
}) {
  const destination = item.kind === 'detail' ? item.url : watchHref(item, item.kind === 'playback')
  const grid = layout === 'grid'
  const part = grid ? 'watch-card' : 'watch-entry'
  const missing = item.cover_state === 'failed' || item.cover_state === 'waiting'
  const retryLabel = t('重新获取封面：{title}', { title: item.title }), removeLabel = t('取消收藏 {title}', { title: item.title })
  return <article className={part}>
    <Link className={`${part}-cover`} to={destination} tabIndex={-1} aria-hidden="true"><StableImage src={bookmarkCoverUrl(item)} emptyLabel={coverPlaceholder(item.cover_state)} alt="" loading="lazy" referrerPolicy="no-referrer" /></Link>
    <div className={`${part}-body`}><div className="watch-inline-actions"><strong>{item.code}</strong><StatusBadge tone={item.kind === 'playback' ? 'info' : 'neutral'}>{bookmarkLabels[item.kind]}</StatusBadge>
      {item.editions.map(edition => <StatusBadge key={edition}>{editionLabel(edition)}</StatusBadge>)}</div>
      <h3><Link to={destination}>{item.title}</Link></h3>
      <ActressNames names={item.actresses} limit={grid ? 2 : 5} onSelect={onActress} />
      <span className="watch-help"><bdi>{item.source || t('作品资料')}</bdi> · <bdi>{new Date(item.created_at * 1000).toLocaleDateString()}</bdi></span>
    </div>
    <div className={`${part}-actions`}><Link className={`button button-small ${item.kind === 'playback' ? 'button-primary' : 'button-secondary'}`} to={destination}>
      {item.kind === 'playback' ? <Play aria-hidden="true" /> : <ArrowRight aria-hidden="true" />}{item.kind === 'playback' ? t('直接播放') : item.kind === 'detail' ? t('查看资料') : t('进入作品')}</Link>
      <LocalPlaybackLink code={item.code} />
      {grid ? <>
        {missing ? <IconButton type="button" size="small" label={retryLabel} onClick={onRetry} disabled={retrying}><RefreshCw aria-hidden="true" /></IconButton> : null}
        <IconButton type="button" size="small" label={removeLabel} onClick={onRemove} disabled={removing}><Trash2 aria-hidden="true" /></IconButton>
      </> : <>
        {missing ? <Button type="button" size="small" variant="ghost" onClick={onRetry} disabled={retrying} aria-label={retryLabel}><RefreshCw aria-hidden="true" />{t('重新获取封面')}</Button> : null}
        <Button type="button" size="small" variant="ghost" onClick={onRemove} disabled={removing} aria-label={removeLabel}><Trash2 aria-hidden="true" />{t('取消收藏')}</Button>
      </>}</div>
  </article>
}
