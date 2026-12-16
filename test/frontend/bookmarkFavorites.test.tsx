import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ToastProvider } from '../../frontend/src/components/ToastProvider'
import { FavoritesPage } from '../../frontend/src/pages/FavoritesPage'
import type { Bookmark } from '../../frontend/src/lib/watching'

// jsdom has no Blob.text().
File.prototype.text ??= function (this: File) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error)
    reader.readAsText(this)
  })
}

const bookmark = (id: string, change: Partial<Bookmark> = {}): Bookmark => ({
  id, kind: 'work', source: 'missav', url: `https://missav.ai/cn/abc-${id}`, code: `ABC-${id}`, title: `Title ${id}`, cover: '',
  editions: [], created_at: 1, cover_source: '', cover_state: 'ready', cover_version: 5, actresses: [], cast_state: 'unknown', ...change })
const works = `<A HREF="https://missav.ws/en/abc-500">ABC-500</A><A HREF="https://bank.example/private">Bank</A>`

let items: Bookmark[]
let calls: { url: string; body: any }[]
let importFails: boolean
let observers: ((entries: { isIntersecting: boolean }[]) => void)[]

beforeEach(() => {
  items = []; calls = []; importFails = false; observers = []
  localStorage.clear()
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
  vi.stubGlobal('IntersectionObserver', class { constructor(callback: any) { observers.push(callback) } observe() {} disconnect() {} })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input), body = init?.body ? JSON.parse(String(init.body)) : undefined
    calls.push({ url, body })
    const reply = (payload: unknown, status = 200) => new Response(JSON.stringify(payload), { status, headers: { 'Content-Type': 'application/json' } })
    if (url === '/api/bookmarks') return reply({ items, revision: 1 })
    if (url.startsWith('/api/bookmarks/cover-status')) return reply({ items: items.map(item => ({ ...item, cover_state: 'ready', cover_version: 9 })), revision: 2 })
    if (url === '/api/bookmarks/import' && !body) return reply({ hosts: ['missav.ws'], max_items: 10 })
    if (url === '/api/bookmarks/import') {
      if (!body.dry_run && importFails) return reply({ error: 'disk full' }, 503)
      if (!body.dry_run) items = [bookmark('500'), ...items]
      return reply({ accepted: 1, ids: body.dry_run ? [] : ['500'], items: [{ id: '500', kind: 'work', site: 'MissAV', code: 'ABC-500', title: 'ABC-500' }], skipped: [] })
    }
    return reply({ ok: true, items: [] })
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const open = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
  <ToastProvider><MemoryRouter><FavoritesPage /></MemoryRouter></ToastProvider></QueryClientProvider>)
async function choose(content: string) {
  fireEvent.click(await screen.findByRole('button', { name: 'Import browser bookmarks' }))
  fireEvent.change(screen.getByLabelText('Bookmarks file'), { target: { files: [new File([content], 'b.html')] } })
}

it('previews, imports and shows the result without sending foreign links', async () => {
  items = [bookmark('1')]
  open()
  await choose(works)
  const dialog = screen.getByRole('dialog')
  await within(dialog).findByText(/2 bookmarks: 1 can be imported and 1 will be skipped/)
  expect(within(dialog).getAllByText(/bank\.example/).length).toBeGreaterThan(0)
  fireEvent.click(within(dialog).getByRole('button', { name: 'Import 1' }))
  await within(dialog).findByText('Imported: 1. Skipped: 1.')
  expect(JSON.stringify(calls)).not.toContain('bank.example')
  expect(calls.filter(call => call.body && 'dry_run' in call.body).map(call => call.body.dry_run)).toEqual([true, false])
  fireEvent.click(within(dialog).getByRole('button', { name: 'View imported favorites' }))
  await screen.findByRole('heading', { name: 'Title 500' })
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByRole('heading', { name: 'Title 1' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Show all favorites' }))
  await screen.findByRole('heading', { name: 'Title 1' })
})

it('keeps the preview when saving fails, so it can be tried again', async () => {
  importFails = true
  open()
  await choose(works)
  fireEvent.click(await screen.findByRole('button', { name: 'Import 1' }))
  await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy())
  importFails = false
  fireEvent.click(screen.getByRole('button', { name: 'Import 1' }))
  await screen.findByText('Imported: 1. Skipped: 1.')
})

it('explains a file without bookmarks', async () => {
  open()
  await choose('<p>nothing</p>')
  expect((await screen.findByRole('alert')).textContent).toContain('contains no bookmarks')
})

it('replaces placeholders when thumbnails arrive', async () => {
  items = [bookmark('1', { cover_state: 'pending', cover_version: 0 })]
  const { container } = open()
  await waitFor(() => expect(container.querySelector('img')?.getAttribute('src')).toBe('/api/bookmarks/cover?id=1&v=9'))
})

it('shows a thumbnail that arrives after a later automatic retry', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    items = [bookmark('1', { cover_state: 'waiting', cover_version: 0 })]
    let arrived = false
    const answer = globalThis.fetch
    vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => String(input).startsWith('/api/bookmarks/cover-status') && !arrived
      ? new Response(JSON.stringify({ items: [], revision: 1 }), { status: 200, headers: { 'Content-Type': 'application/json' } }) : answer(input, init)))
    const { container } = open()
    await screen.findByRole('heading', { name: 'Title 1' })
    expect(container.querySelector('img')).toBeNull()
    arrived = true
    await vi.advanceTimersByTimeAsync(31_000)
    await waitFor(() => expect(container.querySelector('img')?.getAttribute('src')).toContain('v=9'))
  } finally { vi.useRealTimers() }
})

it('retries one or all missing thumbnails', async () => {
  items = [bookmark('1', { cover_state: 'failed', cover_version: 0 }), bookmark('2', { cover_state: 'waiting', cover_version: 0 })]
  const { container } = open()
  fireEvent.click(await screen.findByRole('button', { name: 'Retry cover: Title 1' }))
  await waitFor(() => expect(calls.at(-1)?.url === '/api/bookmarks' || calls.some(call => call.body?.ids)).toBe(true))
  await waitFor(() => expect((screen.getByRole('button', { name: 'Retry all' }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: 'Retry all' }))
  await waitFor(() => expect(calls.filter(call => call.body?.action === 'retry_covers').map(call => call.body.ids)).toEqual([['1'], undefined]))
  expect(container.querySelector('img')).toBeNull()
})

it('renders long lists in steps', async () => {
  items = Array.from({ length: 150 }, (_, index) => bookmark(String(index)))
  const { container } = open()
  await waitFor(() => expect(container.querySelectorAll('article')).toHaveLength(60))
  observers.at(-1)?.([{ isIntersecting: true }])
  await waitFor(() => expect(container.querySelectorAll('article')).toHaveLength(120))
})
