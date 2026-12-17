import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ToastProvider } from '../../frontend/src/components/ToastProvider'
import { RankingsPage } from '../../frontend/src/pages/RankingsPage'

// Made-up boards: works, a genre board that also lists works, and actresses.
const option = (value: string) => ({ value, label: value })
const board = (id: string, group: string, kind: string) => ({ id, label: id, group, item_kind: kind, source: 'Made-up', periods: [option('daily')], categories: [], dynamic_categories: false, note: '' })
const BOARDS = [board('works', 'works', 'work'), board('genre', 'genres', 'work'), board('actors', 'actors', 'actor')]
const work = (rank: number) => ({ rank, code: `ABC-${rank}`, work_id: null, title: `Work ${rank}`, subtitle: null, release_date: '2026-01-01',
  detail_url: `https://example.com/works/${rank}`, cover: null, rating: 4.5, votes: 10, source_id: 'x' })
const person = (rank: number) => ({ ...work(rank), code: null, title: `Actress ${rank}`, rating: null, votes: null })

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    const url = String(input)
    const reply = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } })
    if (url.startsWith('/api/rankings/boards')) return reply({ ok: true, boards: BOARDS })
    if (url.startsWith('/api/rankings')) {
      const id = new URL(url, 'http://app').searchParams.get('board') ?? ''
      const kind = BOARDS.find(item => item.id === id)?.item_kind ?? 'work'
      return reply({ ok: true, board: id, period: 'daily', category: '', item_kind: kind, fetched_at: 1,
        items: [1, 2, 3].map(kind === 'work' ? work : person) })
    }
    if (url.startsWith('/api/settings')) return reply({ ok: true, settings: { sites: [], workflow_defaults: {} } })
    return reply({ ok: true, items: [] })
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const open = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
  <ToastProvider><MemoryRouter initialEntries={['/rankings']}><RankingsPage /></MemoryRouter></ToastProvider></QueryClientProvider>)
const list = () => screen.getByRole('list', { name: 'Ranked works' })
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))

it('shows a ranking as a list or a grid with the same entries, and remembers the choice', async () => {
  const { unmount } = open()
  await screen.findByText('Work 1')
  expect(list().className).not.toContain('rankings-grid')
  expect(screen.getByRole('button', { name: 'List' }).getAttribute('aria-pressed')).toBe('true')
  const rows = within(list()).getAllByRole('listitem').map(row => row.textContent)
  press('Grid')
  expect(list().className).toContain('rankings-grid')
  expect(screen.getByRole('button', { name: 'Grid' }).getAttribute('aria-pressed')).toBe('true')
  expect(within(list()).getAllByRole('listitem').map(row => row.textContent)).toEqual(rows)
  expect(within(list()).getAllByRole('link', { name: 'Open ABC-1 on Made-up' })).toHaveLength(1)
  unmount()
  open()
  await screen.findByText('Work 1')
  expect(list().className).toContain('rankings-grid')
})

it('keeps the layout for genre and actress boards', async () => {
  localStorage.setItem('jav-pilot:rankings-view', JSON.stringify({ layout: 'grid', board: 'actors' }))
  open()
  await screen.findByText('Actress 1')
  expect(screen.getByRole('list', { name: 'Ranked people' }).className).toContain('rankings-grid')
  fireEvent.click(screen.getByRole('button', { name: 'Genres' }))
  await screen.findByText('Work 1')
  expect(list().className).toContain('rankings-grid')
})

it.each(['{broken', '{"layout":"tiles"}', '[]'])('falls back to the list for an unusable saved view %s', async value => {
  localStorage.setItem('jav-pilot:rankings-view', value)
  open()
  await screen.findByText('Work 1')
  expect(list().className).not.toContain('rankings-grid')
})
