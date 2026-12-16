import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { AutoLoad } from '../../frontend/src/components/AutoLoad'
import { ToastProvider } from '../../frontend/src/components/ToastProvider'
import { BookmarkButton } from '../../frontend/src/components/WatchActions'
import { bookmarkKey, type Bookmark, type BookmarkKind, type WatchEntry } from '../../frontend/src/lib/watching'
import { parseBookmarks } from '../../frontend/src/lib/bookmarkImport'

const stored = (id: string, kind: BookmarkKind, url: string, source: string, code: string): Bookmark => ({
  id, kind, url, source, code, title: 't', cover: '', editions: [], created_at: 1, cover_source: '', cover_state: 'ready', cover_version: 1 })
let items: Bookmark[]
let calls: { url: string; body: any }[]

beforeEach(() => {
  items = []; calls = []
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input), body = init?.body ? JSON.parse(String(init.body)) : undefined
    calls.push({ url, body })
    const reply = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } })
    if (url === '/api/bookmarks') return reply({ items, revision: 1 })
    if (body?.action === 'remove') items = items.filter(item => item.id !== body.id)
    if (body?.action === 'save') items = [stored('new', body.kind, body.url, body.source, body.code), ...items]
    return reply({ ok: true, id: 'new' })
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const show = (entry: WatchEntry, kind: BookmarkKind) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ToastProvider><MemoryRouter><BookmarkButton entry={entry} kind={kind} /></MemoryRouter></ToastProvider></QueryClientProvider>)
const entry = (change: Partial<WatchEntry>): WatchEntry => ({ source: 'missav', url: 'https://missav.ai/cn/abc-123', code: 'ABC-123', title: 'T', cover: '', editions: [], ...change })
const ready = async (pressed: boolean) => {
  const button = await screen.findByRole('button', { pressed }) as HTMLButtonElement
  await waitFor(() => expect(button.disabled).toBe(false))
  return button
}
const posts = () => calls.filter(call => call.body?.action)

it.each<[BookmarkKind, WatchEntry]>([
  ['work', entry({})],
  ['playback', entry({})],
  ['detail', entry({ source: '', url: '/works/code%3AABC-123?code=ABC-123', cover_source: 'javbus' })],
])('saves and removes a %s bookmark', async (kind, item) => {
  show(item, kind)
  fireEvent.click(await ready(false))
  await waitFor(() => expect(posts()).toHaveLength(1))
  expect(posts()[0].body).toMatchObject({ action: 'save', kind, url: item.url, source: item.source })
  if (kind === 'detail') expect(posts()[0].body.cover_source).toBe('javbus')
  await waitFor(() => expect((screen.getByRole('button', { pressed: true }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { pressed: true }))
  await waitFor(() => expect(posts()).toHaveLength(2))
  expect(posts()[1].body).toEqual({ action: 'remove', id: 'new' })
  await waitFor(() => expect((screen.getByRole('button', { pressed: false }) as HTMLButtonElement).disabled).toBe(false))
})

it.each<[BookmarkKind, Bookmark, WatchEntry]>([
  ['work', stored('a', 'work', 'https://missav.ai/cn/abc-123', 'missav', 'ABC-123'), entry({ url: 'https://missav.ai/dm12/en/abc-123?x=1' })],
  ['work', stored('b', 'work', 'https://fs1.app/videos/abc-123/', 'jable', 'ABC-123'), entry({ source: 'jable', url: 'https://fs1.app/videos/ABC-123' })],
  ['detail', stored('c', 'detail', '/works/code%3AABC-123?code=ABC-123', '', 'ABC-123'), entry({ source: '', url: '/works/ABC123?x=1', code: 'ABC-123' })],
])('a bookmark saved under another address of the same work counts as saved (%s)', async (kind, saved, item) => {
  items = [saved]
  show(item, kind)
  fireEvent.click(await ready(true))
  await waitFor(() => expect(posts()[0]?.body).toEqual({ action: 'remove', id: saved.id }))
})

it('does not confuse other works, other sources or other kinds', async () => {
  items = [stored('a', 'work', 'https://missav.ai/cn/abc-124', 'missav', 'ABC-124'),
    stored('b', 'playback', 'https://missav.ai/cn/abc-123', 'missav', 'ABC-123'),
    stored('c', 'work', 'https://fs1.app/videos/abc-123/', 'jable', 'ABC-123')]
  show(entry({}), 'work')
  await ready(false)
  expect(bookmarkKey(entry({ url: 'https://missav.ai/cn/abc-123-uncensored-leak' }), 'work')).not.toBe(bookmarkKey(entry({}), 'work'))
})

it('AutoLoad loads once when its end is reached and not while loading or disabled', () => {
  const callbacks: ((entries: { isIntersecting: boolean }[]) => void)[] = []
  const disconnect = vi.fn()
  vi.stubGlobal('IntersectionObserver', class { constructor(callback: any) { callbacks.push(callback) } observe() {} disconnect = disconnect })
  const onLoad = vi.fn()
  const { rerender } = render(<AutoLoad enabled loading={false} onLoad={onLoad} />)
  expect(callbacks).toHaveLength(1)
  callbacks[0]([{ isIntersecting: false }])
  expect(onLoad).not.toHaveBeenCalled()
  callbacks[0]([{ isIntersecting: true }])
  expect(onLoad).toHaveBeenCalledTimes(1)
  rerender(<AutoLoad enabled loading onLoad={onLoad} />)
  expect(screen.getByRole('status').textContent).toBeTruthy()
  rerender(<AutoLoad enabled={false} loading={false} onLoad={onLoad} />)
  expect(callbacks).toHaveLength(1)
  rerender(<AutoLoad enabled loading={false} onLoad={onLoad} />)
  expect(callbacks).toHaveLength(2)
})

it('reads a multi-megabyte export with embedded icons quickly and only keeps supported links', () => {
  const icon = 'data:image/png;base64,' + 'A'.repeat(20_000)
  let html = '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>'
  for (let index = 0; index < 400; index += 1) html += `<DT><A HREF="https://bank.example/${index}" ADD_DATE="1" ICON="${icon}">Private ${index}</A>\n`
  for (let index = 0; index < 50; index += 1) html += `<DT><A HREF="https://jable.tv/videos/abc-${100 + index}/" ADD_DATE="1700000000" ICON="${icon}" ICON_URI="${icon}">ABC-${100 + index}</A>\n`
  html += '</DL>'
  expect(html.length).toBeGreaterThan(8_000_000)
  const started = performance.now()
  const parsed = parseBookmarks(html, { hosts: ['jable.tv'], max_items: 20_000 })
  expect(performance.now() - started).toBeLessThan(3000)
  expect(parsed.total).toBe(450)
  expect(parsed.items).toHaveLength(50)
  expect(JSON.stringify(parsed.items).length).toBeLessThan(20_000)
  expect(parsed.skipped).toHaveLength(1)
  expect(parsed.skipped[0]).toMatchObject({ reason: 'unsupported_host', host: 'bank.example', count: 400 })
  expect(parsed.skipped[0].examples).toHaveLength(20)
})
