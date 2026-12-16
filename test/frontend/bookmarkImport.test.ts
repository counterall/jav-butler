import { describe, expect, it } from 'vitest'

import { parseBookmarks, readBookmarkFile } from '../../frontend/src/lib/bookmarkImport'
import { bookmarkCoverUrl, bookmarkKey, mergeLookups, type Bookmark } from '../../frontend/src/lib/watching'

// jsdom has no Blob.text().
File.prototype.text ??= function (this: File) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error)
    reader.readAsText(this)
  })
}

const rules = { hosts: ['missav.ws', 'jable.tv', 'javdb.com'], max_items: 100 }
const parse = (body: string) => parseBookmarks(`<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>${body}</DL>`, rules)
const file = (content: string) => new File([content], 'bookmarks.html')

describe('parseBookmarks', () => {
  it('reads Chrome, Edge and Firefox entries in nested folders', () => {
    const icon = `data:image/png;base64,${'A'.repeat(5000)}`
    const { items, total } = parse(`<DT><H3>Folder</H3><DL><p>
      <DT><A HREF="https://missav.ws/en/abc-123?x=1&amp;y=2" ADD_DATE="1600000000" ICON="${icon}">ABC-123 &amp; more</A>
      <DT><A HREF="https://jable.tv/videos/abc-124/" ADD_DATE="1600000001" ICON_URI="https://jable.tv/i.ico" ICON="${icon}">B</A>
      <DD>A description</DL>`)
    expect(total).toBe(2)
    expect(items).toEqual([
      { url: 'https://missav.ws/en/abc-123?x=1&y=2', title: 'ABC-123 & more', added_at: 1600000000 },
      { url: 'https://jable.tv/videos/abc-124/', title: 'B', added_at: 1600000001 },
    ])
  })

  it('accepts Safari entries, which have no date', () => {
    expect(parse('<DT><A HREF="https://javdb.com/v/abc">C</A>').items[0].added_at).toBeNull()
  })

  it('keeps foreign links out of what is sent, grouped by site', () => {
    const { items, skipped, total } = parse(`<A HREF="https://bank.example/1">1</A><A HREF="https://bank.example/2">2</A>
      <A HREF="https://missav.ws.evil.example/en/abc-123">x</A><A HREF="javascript:alert(1)">js</A>
      <A HREF="/relative">r</A><A HREF="place:sort=8">smart folder</A>`)
    expect(items).toEqual([])
    expect(total).toBe(5)
    expect(skipped.map(({ reason, host, count }) => [reason, host, count])).toEqual([
      ['unsupported_host', 'bank.example', 2], ['invalid', '', 2], ['unsupported_host', 'missav.ws.evil.example', 1]])
  })
})

describe('readBookmarkFile', () => {
  it('explains archives and JSON backups', async () => {
    await expect(readBookmarkFile(file('PK\u0003\u0004'))).rejects.toThrow(/ZIP/)
    await expect(readBookmarkFile(file('{"guid":"root"}'))).rejects.toThrow(/JSON/)
    await expect(readBookmarkFile(file('<a href="x">'))).resolves.toContain('href')
  })
})

describe('bookmarkKey', () => {
  it('treats different addresses of one work as the same bookmark', () => {
    const missav = (url: string) => bookmarkKey({ source: 'missav', url, code: '' }, 'work')
    expect(missav('https://missav.ai/dm12/cn/ABC-123')).toBe(missav('https://missav.ai/cn/abc-123/'))
    expect(missav('https://missav.ai/cn/abc-123-chinese-subtitle')).not.toBe(missav('https://missav.ai/cn/abc-123'))
    const detail = (url: string) => bookmarkKey({ source: '', url, code: '' }, 'detail')
    expect(detail('/works/code%3AABC-123?code=ABC-123')).toBe(detail('/works/code:ABC123?q=abc&source=javdb'))
    expect(detail('/works/record%3Aaaaa')).not.toBe(detail('/works/record%3Abbbb'))
  })
})

// The same table is in test/python/tests/test_bookmark_import.py.
it.each([
  ['/works/code%3AABC-123?code=ABC-123', 'ABC-123', 'ABC:123'],
  ['/works/code:ABC00123', '', 'ABC:123'],
  ['/works/record%3Aa1b2c3', 'ABC-123', 'ABC:123'],
  ['/works/code%3AFC2PPV1234567', 'FC2-1234567', 'FC2PPV:1234567'],
  ['/works/record%3Aa1b2c3', '未知番号', 'record:a1b2c3'],
  ['/works/%E0%A4%A', '', '%E0%A4%A'],
])('detail key of %s (%s) matches the backend', (url, code, key) => {
  expect(bookmarkKey({ source: '', url, code }, 'detail')).toBe(key)
})

describe('thumbnails', () => {
  const item = { id: 'a', source: '', cover: 'https://img.example/a.jpg', cover_source: 'javbus', cover_state: 'pending', cover_version: 0, actresses: ['A'], cast_state: 'ready' } as Bookmark

  it('prefers the stored copy and never requests an image known to be missing', () => {
    expect(bookmarkCoverUrl({ ...item, cover_version: 7, cover_state: 'failed' })).toBe('/api/bookmarks/cover?id=a&v=7')
    expect(bookmarkCoverUrl(item)).toContain('source=javbus')
    expect(bookmarkCoverUrl({ ...item, cover_state: 'failed' })).toBe('')
    expect(bookmarkCoverUrl({ ...item, cover_source: '' })).toBe('')
  })

  it('merges changes without touching other bookmarks', () => {
    const other = { ...item, id: 'b' }
    const merged = mergeLookups({ items: [item, other], revision: 1 }, { items: [{ ...item, cover_state: 'ready', cover_version: 9 }], revision: 2 })
    expect(merged.revision).toBe(2)
    expect(merged.items[0].cover_version).toBe(9)
    expect(merged.items[1]).toBe(other)
  })
})
