import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ToastProvider } from '../../frontend/src/components/ToastProvider'
import { actressCounts, countOutdated, firstEntries, groupFavorites, loadFavoritesView, snapshotNames } from '../../frontend/src/lib/favoriteGroups'
import { FavoritesPage } from '../../frontend/src/pages/FavoritesPage'
import type { Bookmark } from '../../frontend/src/lib/watching'

const bookmark = (id: string, actresses: string[] = [], change: Partial<Bookmark> = {}): Bookmark => ({
  id, kind: 'work', source: 'missav', url: `https://missav.ai/cn/abc-${id}`, code: `ABC-${id}`, title: `Title ${id}`, cover: '',
  editions: [], created_at: 1, cover_source: '', cover_state: 'ready', cover_version: 5, actresses,
  cast_state: actresses.length ? 'ready' : 'unknown', ...change })
const group = (items: Bookmark[]) => groupFavorites(items, snapshotNames(items)).map(section => [section.name || section.kind, section.items.map(item => item.id).join()])

describe('grouping', () => {
  it('orders actresses by number of favorites and lists a work under each of them', () => {
    expect(group([bookmark('1', ['B', 'A']), bookmark('2', ['A']), bookmark('3', ['B']), bookmark('4', ['A'])]))
      .toEqual([['A', '1,2,4'], ['B', '1,3']])
  })

  it('puts hundreds of actresses with one favorite into one section, each work once', () => {
    const items = Array.from({ length: 300 }, (_, index) => bookmark(String(index), [`N${String(999 - index)}`]))
    const sections = groupFavorites([...items, bookmark('two', ['X', 'Y'])], snapshotNames([...items, bookmark('two', ['X', 'Y'])]))
    expect(sections.map(section => section.kind)).toEqual(['single'])
    expect(sections[0].items).toHaveLength(301)
    expect(sections[0].items[0].id).toBe('299')
  })

  it('keeps names that are still being looked up apart from unknown ones, also for new favorites', () => {
    const items = [bookmark('1'), bookmark('2', [], { cast_state: 'waiting' })]
    const names = snapshotNames(items)
    expect(groupFavorites([...items, bookmark('new', ['A'])], names).map(section => [section.kind, section.items.map(item => item.id).join()]))
      .toEqual([['pending', '2,new'], ['unknown', '1']])
  })

  it('counts what a new grouping would change', () => {
    const names = snapshotNames([bookmark('1', [], { cast_state: 'pending' }), bookmark('2', ['A'])])
    expect(countOutdated([bookmark('1', [], { cast_state: 'waiting' }), bookmark('2', ['A'])], names)).toBe(0)
    expect(countOutdated([bookmark('1'), bookmark('2', ['B']), bookmark('3', ['A'])], names)).toBe(3)
  })

  it('cuts across sections and counts names', () => {
    const items = [bookmark('1', ['A', 'B']), bookmark('2', ['A', 'B'])]
    const sections = groupFavorites(items, snapshotNames(items))
    expect(firstEntries(sections, 3).map(part => part.items.length)).toEqual([2, 1])
    expect(actressCounts(items)).toEqual([['A', 2], ['B', 2]])
  })
})

let items: Bookmark[], changes: Bookmark[], calls: any[]
let observers: ((entries: { isIntersecting: boolean }[]) => void)[]
beforeEach(() => {
  items = []; changes = []; calls = []; observers = []
  localStorage.clear()
  vi.stubGlobal('IntersectionObserver', class { constructor(callback: any) { observers.push(callback) } observe() {} disconnect() {} })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input), body = init?.body ? JSON.parse(String(init.body)) : undefined
    if (body) calls.push(body)
    const reply = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } })
    if (url === '/api/bookmarks') return reply({ items, revision: 1 })
    if (url.startsWith('/api/bookmarks/cover-status')) return reply({ items: changes, revision: 2 })
    return reply({ ok: true, items: [] })
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers() })

const open = (path = '/favorites') => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
  <ToastProvider><MemoryRouter initialEntries={[path]}><FavoritesPage /></MemoryRouter></ToastProvider></QueryClientProvider>)
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const sections = () => screen.queryAllByRole('region').map(region => within(region).getByRole('heading', { level: 2 }).textContent)
const titles = () => screen.queryAllByRole('heading', { level: 3 }).map(heading => heading.textContent)

it('switches to grid and groups, and remembers both', async () => {
  items = [bookmark('1', ['A']), bookmark('2', ['A']), bookmark('3')]
  const { container, unmount } = open()
  await screen.findByRole('heading', { name: 'Title 1' })
  expect(container.querySelectorAll('.watch-entry')).toHaveLength(3)
  press('Grid'); press('Group by actress')
  expect(container.querySelectorAll('.watch-card')).toHaveLength(3)
  expect(sections()).toEqual(['A', 'Unknown actress'])
  unmount()
  open()
  await screen.findByRole('region', { name: 'A' })
  expect(screen.getByRole('button', { name: 'Grid' }).getAttribute('aria-pressed')).toBe('true')
})

it.each(['{broken', '7', '{"layout":"x","grouped":"yes"}'])('ignores an unusable saved view %s', value => {
  localStorage.setItem('jav-pilot-favorites-view', value)
  expect(loadFavoritesView()).toEqual({ layout: 'list', grouped: false })
})

it('shows one actress as a plain list and moves the focus along', async () => {
  localStorage.setItem('jav-pilot-favorites-view', '{"layout":"list","grouped":true}')
  items = [bookmark('1', ['A', 'B']), bookmark('2', ['A']), bookmark('3', ['B'])]
  open()
  const first = await screen.findByRole('region', { name: 'A' })
  fireEvent.click(within(first).getAllByRole('button', { name: 'Show only A' })[0])
  expect(sections()).toEqual([])
  expect(titles()).toEqual(['Title 1', 'Title 2'])
  expect(document.activeElement?.textContent).toBe('Show all actresses')
  press('Show all actresses')
  expect(sections()).toEqual(['A', 'B'])
  expect(document.activeElement).toBe(screen.getByRole('combobox', { name: 'Actress' }))
  fireEvent.change(screen.getByRole('combobox', { name: 'Actress' }), { target: { value: 'B' } })
  expect(titles()).toEqual(['Title 1', 'Title 3'])
})

it('opens with the actress of the address, and clearing the filters shows everything', async () => {
  items = [bookmark('1', ['A'])]
  open('/favorites?actress=Z')
  await screen.findByRole('button', { name: 'Clear filters' })
  press('Clear filters')
  expect(titles()).toEqual(['Title 1'])
})

it('finds favorites by name in the text filter', async () => {
  items = [bookmark('1', ['佐藤花子']), bookmark('2')]
  open()
  await screen.findByRole('heading', { name: 'Title 2' })
  fireEvent.change(screen.getByRole('textbox', { name: 'Filter favorites' }), { target: { value: '花子' } })
  expect(titles()).toEqual(['Title 1'])
})

it('keeps the selection between list and grid, and drops it when the groups change', async () => {
  items = [bookmark('1', ['A', 'B']), bookmark('2', ['A', 'B'])]
  open()
  await screen.findByRole('heading', { name: 'Title 1' })
  press('Group by actress'); press('Manage selection')
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select loaded items' }))
  expect(screen.getByText('2 selected')).toBeTruthy()
  expect((screen.getByRole('checkbox', { name: 'Select loaded items' }) as HTMLInputElement).checked).toBe(true)
  press('Grid')
  expect(screen.getAllByRole('checkbox', { name: 'Select Title 1' }).map(box => (box as HTMLInputElement).checked)).toEqual([true, true])
  press('Remove selected'); press('Confirm removal')
  await waitFor(() => expect(calls.find(call => call.action === 'remove')?.ids.sort()).toEqual(['1', '2']))
  await screen.findByRole('button', { name: 'Manage selection' })
  press('Manage selection')
  press('Group by actress')
  expect(screen.queryByRole('checkbox')).toBeNull()
})

it('loads the last groups although works are repeated', async () => {
  localStorage.setItem('jav-pilot-favorites-view', '{"layout":"list","grouped":true}')
  items = Array.from({ length: 50 }, (_, index) => bookmark(String(index), ['A', 'B']))
  const { container } = open()
  await waitFor(() => expect(container.querySelectorAll('article')).toHaveLength(60))
  expect(screen.getAllByText('50 titles')).toHaveLength(2)
  observers.at(-1)?.([{ isIntersecting: true }])
  await waitFor(() => expect(container.querySelectorAll('article')).toHaveLength(100))
})

it('moves nothing while names arrive until asked', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.setItem('jav-pilot-favorites-view', '{"layout":"list","grouped":true}')
  items = [bookmark('1', ['A']), bookmark('2', ['A']), bookmark('3', [], { cast_state: 'pending' }), bookmark('4', [], { cast_state: 'pending' })]
  open()
  await screen.findByRole('region', { name: 'A' })
  changes = [bookmark('3', ['B']), bookmark('4', ['B'])]
  await vi.advanceTimersByTimeAsync(16_000)
  await screen.findByText('New results for 2 favorites')
  expect(sections()).toEqual(['A', 'Looking up the actress'])
  expect(screen.getAllByRole('button', { name: 'Show only B' })).toHaveLength(2)
  press('Update groups')
  expect(sections()).toEqual(['A', 'B'])
  const requests = vi.mocked(fetch).mock.calls.length
  await vi.advanceTimersByTimeAsync(60_000)
  expect(vi.mocked(fetch).mock.calls.slice(requests).some(([url]) => String(url).includes('cover-status'))).toBe(false)
})

it('looks unknown names up again', async () => {
  localStorage.setItem('jav-pilot-favorites-view', '{"layout":"list","grouped":true}')
  items = [bookmark('1')]
  open()
  const unknown = await screen.findByRole('region', { name: 'Unknown actress' })
  items = [bookmark('1', [], { cast_state: 'pending' })]
  fireEvent.click(within(unknown).getByRole('button', { name: 'Look up again' }))
  await screen.findByRole('region', { name: 'Looking up the actress' })
  expect(calls.filter(call => call.action)).toEqual([{ action: 'retry_actresses' }])
})

it('shows a few names on a card and how many more there are', async () => {
  localStorage.setItem('jav-pilot-favorites-view', '{"layout":"grid","grouped":false}')
  items = [bookmark('1', ['A', 'B', 'C', 'D'])]
  open()
  fireEvent.click(await screen.findByRole('button', { name: 'Show 2 more actresses' }))
  expect(screen.getAllByRole('button', { name: /^Show only/ })).toHaveLength(4)
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Show only C' })))
})

it('combines the type tabs, the text filter and the groups, and retries unknown names for all', async () => {
  items = [bookmark('1', ['A']), bookmark('2', ['A'], { kind: 'detail', source: '', url: '/works/code%3AABC-2' }), bookmark('3', ['A']),
    bookmark('4', ['B']), bookmark('5', ['B']), bookmark('6')]
  localStorage.setItem('jav-pilot-favorites-view', JSON.stringify({ layout: 'grid', grouped: true }))
  open()
  await screen.findByRole('heading', { name: 'Title 1' })
  expect(sections()).toEqual(['A', 'B', 'Unknown actress'])
  fireEvent.click(screen.getByRole('button', { name: /^Site work/ }))
  expect(sections()).toEqual(['A', 'B', 'Unknown actress'])
  expect(titles()).toHaveLength(5)
  fireEvent.change(screen.getByPlaceholderText('Filter favorites'), { target: { value: 'title 3' } })
  // One favorite of A is left, so she moves to the shared section; the menu still counts every favorite.
  expect(sections()).toEqual(['Actresses with one favorite'])
  expect(titles()).toEqual(['Title 3'])
  expect(screen.getByRole('option', { name: 'A (3)' })).toBeTruthy()
  fireEvent.change(screen.getByPlaceholderText('Filter favorites'), { target: { value: 'Title 6' } })
  expect(sections()).toEqual(['Unknown actress'])
  press('Look up again')
  await waitFor(() => expect(calls).toContainEqual({ action: 'retry_actresses' }))
})
