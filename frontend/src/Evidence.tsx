import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, Button, Tag } from 'antd';
import { useEffect } from 'react';
import { Link, useLocation } from 'react-router';
import type { components } from './schema';
import { catalogNames } from './labels';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import { assertCurrentSession, errorMessage, http, offline, readVisible, refreshVisible } from './session';

type Schema = components['schemas'];
type Item = Schema['EvidenceItem'];
const queueKey = ['achievements', 'reviews'];
const statuses: Record<string, string> = {
  confirmed: 'Подтверждено', missing: 'Нужны сведения', review: 'На проверке',
  refused: 'Отказ', revoked: 'Отозвано',
};

export function useEvidence() {
  return useQuery({
    queryKey: ['achievements', 'evidence'], enabled: !offline,
    queryFn: ({ signal }) => readVisible<Item[]>('/portfolio/evidence', signal),
  });
}

function ReviewCard({ item }: { item: Schema['Match'] }) {
  const decide = useMutation({
    gcTime: 0,
    mutationFn: (accepted: boolean) => http.put('/portfolio/reviews/' + item.id,
      { version: item.version, result_id: item.result_id, accepted }, { headers: { 'X-FTTC-Action': 'edit' } }),
    onSettled: async () => {
      assertCurrentSession();
      await refreshVisible(queueKey);
    },
  });
  return <article className="panel evidence-review">
    <Tag color="gold">Проверка соответствия</Tag><h3>{item.title}</h3>
    <p>{catalogNames[item.catalog_kind]} · {item.starts_on} · Роль в источнике — {item.role}</p>
    {item.manual_title && <p>Личная запись · {item.manual_title} · {item.manual_date} · {item.manual_role} · версия {item.manual_version}</p>}
    {item.existing_role && <p>Уже учтённая роль — {item.existing_role}. Связь сохранит один результат.</p>}
    {decide.isError && <Alert type="error" title={errorMessage(decide.error)} />}
    <div className="actions">
      <Button type="primary" disabled={decide.isPending} onClick={() => decide.mutate(true)}>Подтвердить связь</Button>
      <Button disabled={decide.isPending} onClick={() => decide.mutate(false)}>Отклонить связь</Button>
    </div>
  </article>;
}

export function ReviewQueue() {
  const queue = useQuery({
    queryKey: queueKey, enabled: !offline,
    queryFn: ({ signal }) => readVisible<Schema['Match'][]>('/portfolio/reviews', signal),
  });
  if (queue.isError) return <ReadError error={queue.error} retry={queue.refetch} />;
  if (!queue.data?.length) return null;
  return <section aria-label="Проверка соответствия">
    {queue.data.map(item => <ReviewCard key={item.id + item.version} item={item} />)}
  </section>;
}

export function Evidence({ item, revision }: { item: Item; revision?: number }) {
  const { hash } = useLocation();
  useEffect(() => {
    if (item.bases.some(b => hash === '#basis-' + b.id)) {
      document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'center' });
    }
  }, [hash, item.bases]);
  const active = item.bases.filter(b => b.state === 'confirmed').length;
  return <div className="evidence">
    <div className="tags">
      {item.confirmed && <Tag color="green">Подтверждено независимо · 1 результат</Tag>}
      {item.confirmed && <b>Действующих оснований — {active}</b>}
      {!active && item.bases.every(b => b.state === 'revoked' || b.state === 'refused') &&
        <Tag>Нет действующих подтверждений</Tag>}
      {item.bases.some(b => b.marked) && <Tag>Отмечено преподавателем</Tag>}
    </div>
    {revision && item.manual_version !== revision &&
      <p>Связь проверена для версии {item.manual_version}. Изменения в новой версии не проверены.</p>}
    {item.bases.map(b => <div key={b.id} id={'basis-' + b.id}
      data-selected={hash === '#basis-' + b.id} className="evidence-source">
      <Link to={'/participations/' + b.participation_id}>{catalogNames[b.catalog_kind]}</Link>
      {b.field ? <Tag color="gold">Нужны сведения — {b.field}</Tag>
        : <span>{b.role && b.role + ' · '}{statuses[b.state]}</span>}
      {b.state === 'missing' && <span>Попросите организатора дополнить сведения об участии.</span>}
    </div>)}
    <details><summary>История оснований</summary>
      {item.bases.map(b => <div key={b.id}><b>{catalogNames[b.catalog_kind]}</b>
        {b.history.map(h => <p key={h.version}>Версия {h.version} · {statuses[h.state]} · {new Date(h.recorded_at).toLocaleString('ru-RU')}</p>)}
      </div>)}
    </details>
  </div>;
}

export function EvidenceList({ query, items }: { query: ReturnType<typeof useEvidence>; items: Item[] }) {
  if (offline) return null;
  if (!items.length) return query.isError ? <ReadError error={query.error} retry={query.refetch} /> : null;
  return <section className="personal-entries">
    <header className="section-heading"><h2>Подтверждения участия</h2>
      <RefreshButton label="Обновить подтверждения" refresh={query.refetch} pending={query.isPending} />
    </header>
    {query.isError && <ReadError error={query.error} retry={query.refetch} />}
    {items.map(item => <article className="panel evidence-review" key={item.id}>
      <h3>{item.title}</h3><Evidence item={item} />
    </article>)}
  </section>;
}
