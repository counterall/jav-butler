import { useMutation } from '@tanstack/react-query'
import { FileUp, X } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'

import { parseBookmarks, readBookmarkFile, skipReasonLabel } from '../lib/bookmarkImport'
import { t } from '../lib/i18n'
import { watching, type BookmarkImportItem, type BookmarkImportResult, type SkippedBookmarks } from '../lib/watching'
import { Button, IconButton, InlineNotice, SkeletonRows } from './ui'
import '../styles/bookmarkImport.css'

const MAX_ROWS = 100
const SKIP_REASONS = ['site_disabled', 'limit_reached', 'code_unrecognized', 'not_work', 'already_saved', 'duplicate', 'unsupported_host', 'invalid']

interface Preview { items: BookmarkImportItem[]; local: SkippedBookmarks[]; total: number; result: BookmarkImportResult }

/** Mounted only while open; closing the dialog element restores the focus. */
export function BookmarkImportDialog({ onClose, onImported, onShow }: {
  onClose: () => void
  onImported: () => void
  onShow: (ids: string[]) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => { if (!dialog.current?.open) dialog.current?.showModal() }, [])

  const check = useMutation({
    mutationFn: async (file: File): Promise<Preview> => {
      const [rules, html] = await Promise.all([watching.importRules(), readBookmarkFile(file)])
      // Parsing a large export blocks the page, so let the loading state appear first.
      await new Promise(resolve => setTimeout(resolve, 50))
      const parsed = parseBookmarks(html, rules)
      if (!parsed.total) throw new Error(t('文件中没有书签，请选择浏览器导出的书签 HTML 文件。'))
      if (parsed.items.length > rules.max_items) throw new Error(t('受支持的书签超过 {count} 条，请分批导出后再导入。', { count: rules.max_items }))
      return { items: parsed.items, local: parsed.skipped, total: parsed.total, result: await watching.importBookmarks(parsed.items, true) }
    },
  })
  const save = useMutation({ mutationFn: (items: BookmarkImportItem[]) => watching.importBookmarks(items, false), onSuccess: onImported })

  const preview = check.data
  const done = save.data
  const busy = check.isPending || save.isPending
  const close = () => { if (!save.isPending) dialog.current?.close() }
  const skipped = preview ? [...(done ?? preview.result).skipped, ...preview.local] : []
  const choose = (file: File | undefined) => {
    if (!file) return
    save.reset()
    check.mutate(file)
  }

  return <dialog ref={dialog} className="bookmark-import" aria-labelledby="bookmark-import-title"
    onClose={onClose} onCancel={event => { if (save.isPending) event.preventDefault() }}>
    <header>
      <h2 id="bookmark-import-title">{t('导入浏览器书签')}</h2>
      <IconButton type="button" label={t('关闭')} onClick={close} disabled={save.isPending}><X aria-hidden="true" /></IconButton>
    </header>
    {!preview && !check.isPending ? <div className="bookmark-import-help">
      <p>{t('先在浏览器的书签管理器中把书签导出为 HTML 文件，再在这里选择该文件。')}</p>
      <p>{t('只会导入受支持站点的作品；其他网站的书签只在浏览器中检查，不会上传。')}</p>
    </div> : null}
    {check.isError ? <InlineNotice tone="danger" role="alert">{check.error.message}</InlineNotice> : null}
    {check.isPending ? <><p role="status">{t('正在检查书签…')}</p><SkeletonRows count={3} /></> : null}
    {preview ? <>
      <p className="bookmark-import-summary" role="status">{done
        ? t('已导入 {count} 条收藏，跳过 {skipped} 条。', { count: done.accepted, skipped: preview.total - done.accepted })
        : preview.result.accepted
          ? t('文件中有 {total} 条书签，可导入 {count} 条，将跳过 {skipped} 条。', { total: preview.total, count: preview.result.accepted, skipped: preview.total - preview.result.accepted })
          : t('文件中有 {total} 条书签，没有可导入的新收藏。', { total: preview.total })}</p>
      {done?.accepted ? <p>{t('封面会在后台陆续获取，可以关闭此窗口。')}</p> : null}
      {!done && preview.result.items.length ? <details>
        <summary>{t('查看将导入的收藏')}</summary>
        <ul className="bookmark-import-list">{preview.result.items.slice(0, MAX_ROWS).map(item => <li key={item.id}><strong>{item.code}</strong><span>{item.title}</span><small>{item.site}</small></li>)}</ul>
        {preview.result.accepted > MAX_ROWS ? <p>{t('仅显示前 {count} 条', { count: MAX_ROWS })}</p> : null}
      </details> : null}
      <SkippedLinks groups={skipped} />
    </> : null}
    {save.isError ? <InlineNotice tone="danger" role="alert">{save.error.message}</InlineNotice> : null}
    <footer>
      <input ref={input} className="sr-only" type="file" accept=".html,.htm,text/html" tabIndex={-1} aria-label={t('书签文件')}
        onChange={event => { choose(event.target.files?.[0]); event.target.value = '' }} />
      {done ? <>
        {done.accepted ? <Button type="button" onClick={() => { onShow(done.ids); close() }}>{t('查看刚导入的收藏')}</Button> : null}
        <Button type="button" variant="primary" onClick={close}>{t('完成')}</Button>
      </> : <>
        <Button type="button" variant={preview?.result.accepted ? 'secondary' : 'primary'} disabled={busy} onClick={() => input.current?.click()}>
          <FileUp aria-hidden="true" />{preview || check.isError ? t('选择其他文件') : t('选择书签文件')}</Button>
        {preview?.result.accepted ? <Button type="button" variant="primary" disabled={busy} onClick={() => save.mutate(preview.items)}>
          {save.isPending ? t('正在导入…') : t('导入 {count} 条', { count: preview.result.accepted })}</Button> : null}
      </>}
    </footer>
  </dialog>
}

function SkippedLinks({ groups }: { groups: SkippedBookmarks[] }) {
  return <>{SKIP_REASONS.map(reason => {
    const matching = groups.filter(group => group.reason === reason)
    if (!matching.length) return null
    const total = matching.reduce((sum, group) => sum + group.count, 0)
    return <details key={reason}>
      <summary>{skipReasonLabel(reason)} <span>{total}</span></summary>
      {reason === 'site_disabled' ? <p><Link to="/sites">{t('管理站点')}</Link></p> : null}
      <ul className="bookmark-import-list">{matching.slice(0, MAX_ROWS).map(group => <li key={group.host}>
        <details><summary>{group.host || t('无效链接')} <span>{group.count}</span></summary>
          <ul>{group.examples.map((item, index) => <li key={index}><span>{item.title || item.url}</span><small dir="ltr">{item.url}</small></li>)}</ul>
          {group.count > group.examples.length ? <p>{t('仅显示前 {count} 条', { count: group.examples.length })}</p> : null}
        </details></li>)}</ul>
      {matching.length > MAX_ROWS ? <p>{t('仅显示前 {count} 条', { count: MAX_ROWS })}</p> : null}
    </details>
  })}</>
}
