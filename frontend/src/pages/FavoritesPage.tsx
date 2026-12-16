import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Bookmark as BookmarkIcon, FileUp, Play, RefreshCw, Search, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'

import { AutoLoad } from '../components/AutoLoad'
import { BookmarkImportDialog } from '../components/BookmarkImportDialog'
import { useToast } from '../components/ToastProvider'
import { Button, EmptyState, InlineNotice, PageHeader, SkeletonRows, StatusBadge } from '../components/ui'
import { bookmarkCoverUrl, bookmarkLabels, editionLabel, mergeCovers, watching, watchHref, type Bookmark, type BookmarkKind, type BookmarkList, type CoverState } from '../lib/watching'
import { t } from '../lib/i18n'
import { StableImage } from './WorkUi'
import { requestJson } from '../lib/api'
import { LocalPlaybackLink } from '../components/WatchActions'
import { useSelection, SelectionTools, SelectionCheck, RemoveSelection } from '../components/SelectionTools'

const PAGE_SIZE = 60

function coverPlaceholder(state: CoverState): string {
  if (state === 'failed') return t('没有找到封面')
  return state === 'waiting' ? t('稍后自动重试') : t('正在获取封面')
}

export function FavoritesPage() {
  const [kind, setKind] = useState<BookmarkKind | ''>('')
  const [query, setQuery] = useState('')
  const client = useQueryClient()
  const [importing, setImporting] = useState(false)
  const [imported, setImported] = useState<ReadonlySet<string> | null>(null)
  const [shown, setShown] = useState(PAGE_SIZE)
  const selection = useSelection(`${kind}:${query}:${imported ? 'imported' : ''}`)
  useEffect(() => setShown(PAGE_SIZE), [kind, query, imported])
  const showMore = useCallback(() => setShown(previous => previous + PAGE_SIZE), [])
  const toast = useToast()
  const bookmarks = useQuery({ queryKey: ['bookmarks'], queryFn: watching.bookmarks })
  const remove = useMutation({
    mutationFn: watching.remove,
    onSuccess: () => void client.invalidateQueries({ queryKey: ['bookmarks'] }),
    onError: (error: Error) => toast.push(error.message, 'error'),
  })
  const items = bookmarks.data?.items ?? []
  const refresh = () => void client.invalidateQueries({ queryKey: ['bookmarks'] })
  const fetching = items.filter(item => item.cover_state === 'pending').length
  const waiting = items.some(item => item.cover_state === 'waiting')
  const missing = items.filter(item => item.cover_state === 'failed' || item.cover_state === 'waiting').length
  // Only the changes are requested, and only while a thumbnail can still arrive.
  useQuery({
    queryKey: ['bookmark-covers'], enabled: fetching > 0 || waiting, refetchInterval: fetching ? 4_000 : 30_000, gcTime: 0, retry: false,
    queryFn: async ({ signal }) => {
      const since = client.getQueryData<BookmarkList>(['bookmarks'])?.revision ?? 0
      const changes = await watching.coverChanges(since, signal)
      client.setQueryData<BookmarkList>(['bookmarks'], list => list && mergeCovers(list, changes))
      return changes.revision
    },
  })
  const retry = useMutation({ mutationFn: (ids?: string[]) => watching.retryCovers(ids), onSuccess: refresh, onError: (error: Error) => toast.push(error.message, 'error') })
  const bulk = useMutation({ mutationFn: (ids: string[]) => requestJson('/api/bookmarks/action', { method: 'POST', body: JSON.stringify({ action: 'remove', ids }) }), onSuccess: () => { selection.finish(); void client.invalidateQueries({ queryKey: ['bookmarks'] }) }, onError: (error: Error) => toast.push(error.message, 'error') })
  const filtered = items.filter(item => (!imported || imported.has(item.id)) && (!kind || item.kind === kind) && `${item.title} ${item.code} ${item.source} ${item.editions.join(' ')}`.toLowerCase().includes(query.toLowerCase()))
  return <div className="page watch-page">
    <PageHeader title={t('收藏')} description={t('资料页用于查看信息，站点作品进入作品页，播放链接直接开始解析播放。')}
      actions={<>
        <Button type="button" size="small" onClick={() => setImporting(true)}><FileUp aria-hidden="true" />{t('导入浏览器书签')}</Button>
        {filtered.length > 0 && <Link className="button button-secondary button-small" to="/watch"><Play aria-hidden="true" />{t('在线观看')}</Link>}</>} />
    {importing ? <BookmarkImportDialog onClose={() => setImporting(false)} onImported={refresh} onShow={ids => { setKind(''); setQuery(''); setImported(new Set(ids)) }} /> : null}
    <div className="watch-favorite-tools">
      <nav className="watch-source-tabs" aria-label={t('收藏类型')}>
        <Button type="button" aria-pressed={!kind} variant={!kind ? 'primary' : 'ghost'} onClick={() => setKind('')}>{t('全部收藏')} <span>{items.length}</span></Button>
        {(Object.entries(bookmarkLabels) as [BookmarkKind, string][]).map(([value, label]) => <Button key={value} type="button" variant={kind === value ? 'primary' : 'ghost'} aria-pressed={kind === value}
          onClick={() => setKind(value)}>{label} <span>{items.filter(item => item.kind === value).length}</span></Button>)}
      </nav>
      <label className="watch-filter"><Search aria-hidden="true" /><span className="sr-only">{t('筛选收藏')}</span><input value={query} onChange={event => setQuery(event.target.value)} placeholder={t('筛选收藏')} /></label>
    </div>
    {imported ? <InlineNotice>{t('正在显示刚导入的 {count} 条收藏', { count: filtered.length })} <Button type="button" size="small" variant="ghost" onClick={() => setImported(null)}><X aria-hidden="true" />{t('显示全部收藏')}</Button></InlineNotice> : null}
    {fetching || missing ? <div className="watch-cover-progress">
      {fetching ? <span>{t('正在后台获取封面，剩余 {count} 张', { count: fetching })}</span> : null}
      {missing ? <><span>{t('{count} 张封面暂未获取', { count: missing })}</span><Button type="button" size="small" variant="ghost" disabled={retry.isPending} onClick={() => retry.mutate(undefined)}><RefreshCw aria-hidden="true" />{t('全部重试')}</Button></> : null}
    </div> : null}
    <SelectionTools selection={selection} ids={filtered.slice(0, shown).map(item => item.id)} busy={bulk.isPending}><RemoveSelection count={selection.selected.size} busy={bulk.isPending} onRemove={() => bulk.mutate([...selection.selected])} /></SelectionTools>
    {bookmarks.isPending ? <SkeletonRows /> : bookmarks.isError ? <InlineNotice tone="danger" role="alert">{bookmarks.error.message}
      <Button type="button" onClick={() => void bookmarks.refetch()}>{t('重试')}</Button></InlineNotice>
      : !filtered.length ? <EmptyState title={items.length ? t('没有符合条件的收藏') : t('还没有收藏')}
        description={items.length ? t('尝试其他关键词或收藏类型。') : t('在作品详情页收藏资料，或在在线观看中保存作品与播放入口。')}
        action={items.length ? <Button onClick={() => { setKind(''); setQuery(''); setImported(null) }}>{t('清除筛选')}</Button> : <Link className="button button-primary" to="/watch"><BookmarkIcon aria-hidden="true" />{t('浏览在线观看')}</Link>} />
        : <div className="watch-entry-list">{filtered.slice(0, shown).map(item => <div key={item.id} className={selection.managing ? 'selection-row' : undefined}><SelectionCheck selection={selection} id={item.id} name={item.title} disabled={bulk.isPending} /><FavoriteRow item={item} removing={remove.isPending && remove.variables === item.id} onRemove={() => remove.mutate(item.id)} onRetry={() => retry.mutate([item.id])} retrying={retry.isPending} /></div>)}
          {filtered.length > shown ? <AutoLoad key={shown} enabled loading={false} onLoad={showMore} /> : null}</div>}
  </div>
}

function FavoriteRow({ item, removing, onRemove, onRetry, retrying }: { item: Bookmark; removing: boolean; onRemove: () => void; onRetry: () => void; retrying: boolean }) {
  const destination = item.kind === 'detail' ? item.url : watchHref(item, item.kind === 'playback')
  return <article className="watch-entry">
    <Link className="watch-entry-cover" to={destination} tabIndex={-1} aria-hidden="true"><StableImage src={bookmarkCoverUrl(item)} emptyLabel={coverPlaceholder(item.cover_state)} alt="" loading="lazy" referrerPolicy="no-referrer" /></Link>
    <div className="watch-entry-body"><div className="watch-inline-actions"><strong>{item.code}</strong><StatusBadge tone={item.kind === 'playback' ? 'info' : 'neutral'}>{bookmarkLabels[item.kind]}</StatusBadge>
      {item.editions.map(edition => <StatusBadge key={edition}>{editionLabel(edition)}</StatusBadge>)}</div>
      <h3><Link to={destination}>{item.title}</Link></h3>
      <span className="watch-help">{item.source || t('作品资料')} · {new Date(item.created_at * 1000).toLocaleDateString()}</span>
    </div>
    <div className="watch-entry-actions"><Link className={`button button-small ${item.kind === 'playback' ? 'button-primary' : 'button-secondary'}`} to={destination}>
      {item.kind === 'playback' ? <Play aria-hidden="true" /> : <ArrowRight aria-hidden="true" />}{item.kind === 'playback' ? t('直接播放') : item.kind === 'detail' ? t('查看资料') : t('进入作品')}</Link>
      <LocalPlaybackLink code={item.code} />
      {item.cover_state === 'failed' || item.cover_state === 'waiting' ? <Button type="button" size="small" variant="ghost" onClick={onRetry} disabled={retrying} aria-label={t('重新获取封面：{title}', { title: item.title })}><RefreshCw aria-hidden="true" />{t('重新获取封面')}</Button> : null}
      <Button type="button" size="small" variant="ghost" onClick={onRemove} disabled={removing} aria-label={t('取消收藏 {title}', { title: item.title })}><Trash2 aria-hidden="true" />{t('取消收藏')}</Button></div>
  </article>
}
