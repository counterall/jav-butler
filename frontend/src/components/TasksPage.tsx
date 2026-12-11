import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { taskSources, taskPage, type TaskSource } from '../lib/taskSummary'
import { api } from '../lib/api'
import { t } from '../lib/i18n'
import { BackLink } from './BackLink'
import { PageHeader, Button, Field, InlineNotice, SkeletonRows, StatusBadge } from './ui'
import '../styles/tasks.css'

function Queue({ source, code }: { source: TaskSource; code: string }) {
  const [page, setPage] = useState(0)
  const task = useQuery({
    queryKey: ['task-summary', source, page, code],
    queryFn: () => taskPage(source, page, code),
    refetchInterval: 15000,
    retry: false,
  })
  return (
    <section className="task-queue" aria-labelledby={`queue-${source}`}>
      <header className="task-queue-heading">
        <h2 id={`queue-${source}`}>{taskSources[source]}</h2>
        {task.isSuccess && !task.data.rows.length && <span>{t('暂无任务')}</span>}
      </header>
      {task.isError ? (
        <InlineNotice tone="warning" role="alert">
          {task.error.message} <Button size="small" onClick={() => void task.refetch()}>{t('重试')}</Button>
        </InlineNotice>
      ) : task.isPending ? (
        <SkeletonRows count={1} />
      ) : (
        <>
          {task.data.rows.length > 0 && (
            <ul className="task-rows">
              {task.data.rows.map((row) => (
                <li key={row.id}>
                  <Link to={row.href} className="task-row">
                    <span>{row.title}</span>
                    <StatusBadge>{row.status}</StatusBadge>
                    <ChevronRight aria-hidden="true" />
                  </Link>
                </li>
              ))}
            </ul>
          )}
          {(page > 0 || task.data.more) && (
            <div className="task-paging">
              <Button size="small" disabled={!page} onClick={() => setPage(page - 1)}>{t('上一页')}</Button>
              <Button size="small" disabled={!task.data.more} onClick={() => setPage(page + 1)}>{t('下一页')}</Button>
            </div>
          )}
        </>
      )}
    </section>
  )
}

export function TasksPage() {
  const [params, set] = useSearchParams()
  const selected = params.get('source') || ''
  const code = params.get('q') || ''
  const probe = params.get('probe') || ''
  const sources = (Object.keys(taskSources) as TaskSource[])
    .filter(source => !selected || selected === source)
  const result = useQuery({
    queryKey: ['task-probe', probe],
    queryFn: () => api.magnetProbe(probe),
    enabled: Boolean(probe),
    refetchInterval: 15000,
    retry: false,
  })
  return (
    <div className="page tasks-page">
      <BackLink fallback={probe ? '/tasks' : '/downloads'} />
      <PageHeader title={probe ? t('磁链探测') : t('任务总览')} />
      {probe ? (
        <section className="task-panel" aria-label={t('磁链探测')}>
          {result.isError ? (
            <InlineNotice tone="warning" role="alert">
              {result.error.message} <Button size="small" onClick={() => void result.refetch()}>{t('重试')}</Button>
            </InlineNotice>
          ) : result.data ? (
            result.data.items.length ? (
              <ul className="task-rows">
                {result.data.items.map((item) => (
                  <li key={item.info_hash} className="task-row">
                    <span>{item.catalog_code || item.info_hash}</span>
                    <StatusBadge>{item.seed_status === 'available' ? t('已发现有做种资源')
                      : item.seed_status === 'none_observed' ? t('暂未发现做种') : t('观察不充分')}</StatusBadge>
                  </li>
                ))}
              </ul>
            ) : <p className="task-empty">{t('暂无任务')}</p>
          ) : <SkeletonRows />}
        </section>
      ) : (
        <div className="task-panel">
          <form
            className="task-filters"
            onSubmit={(event) => {
              event.preventDefault()
              const form = new FormData(event.currentTarget)
              set({ q: String(form.get('q') || '').trim(), source: String(form.get('source') || '') })
            }}
          >
            <Field label={t('番号')}>
              <input key={code} name="q" defaultValue={code} maxLength={64} />
            </Field>
            <Field label={t('来源')}>
              <select key={selected} name="source" defaultValue={selected}>
                <option value="">{t('全部来源')}</option>
                {Object.entries(taskSources).map(([key, label]) => (
                  <option key={key} value={key}>{label}</option>
                ))}
              </select>
            </Field>
            <Button type="submit">{t('筛选')}</Button>
          </form>
          {sources.length ? sources.map(source => (
            <Queue key={source + ':' + code} source={source} code={code} />
          )) : <p className="task-empty">{t('暂无任务')}</p>}
        </div>
      )}
    </div>
  )
}
