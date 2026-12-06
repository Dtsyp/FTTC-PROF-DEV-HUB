import { useState, type FormEvent } from 'react';
import { Alert, Button, Input, Tag } from 'antd';
import type { Card } from './catalogApi';
import { catalogNames, Period } from './labels';
import { type Participation, useParticipation, useParticipationChange, useParticipationPlans, useParticipations } from './participationApi';
import { ReadError } from './ReadError';
import { errorMessage } from './session';

const kinds = { training: 'Обучение', event: 'Мероприятие', project: 'Работа над проектом' } as const;
const yearName = (year: number) => `${year}/${year + 1}`;
const personalUrl = (item: Participation) => '/participations/' + item.id;
const planUrl = (item: Participation) => '/?plan=' + item.plan_id;
const timestamp = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });

function Status({ marked }: { marked: boolean }) {
  return <Tag color={marked ? 'green' : 'geekblue'}>{marked ? 'Участие отмечено' : 'Запланировано'}</Tag>;
}

function MarkAction({ item }: { item: Participation }) {
  const change = useParticipationChange();
  return <>
    <Button type={item.marked ? 'default' : 'primary'} loading={change.isPending}
      onClick={() => change.mutate({ action: 'mark', id: item.id, fields: { version: item.version, marked: !item.marked } })}>
      {item.marked ? 'Снять отметку участия' : 'Отметить участие'}
    </Button>
    {change.isError && <Alert type="error" role="alert" title={errorMessage(change.error)} />}
  </>;
}

function PlanningForm({ card }: { card: Card }) {
  const plans = useParticipationPlans();
  const change = useParticipationChange();
  const [planId, setPlanId] = useState('');
  const [reviewedVersion, setReviewedVersion] = useState(card.version);
  const selected = plans.data?.find(plan => plan.id === planId);
  if (plans.isPending) return <p role="status">Загружаем ваши ИПР…</p>;
  const readError = plans.isError && <ReadError error={plans.error} retry={() => plans.refetch()} />;
  if (!plans.data?.length) return readError || <p>Для планирования <a href="/#plans">откройте годовой ИПР</a> и сохраните хотя бы один дополнительный трек.</p>;

  const stale = reviewedVersion !== card.version;
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (stale || !selected) return;
    const values = new FormData(event.currentTarget);
    const kind = String(values.get('kind'));
    if (kind !== 'training' && kind !== 'event' && kind !== 'project') return;
    change.mutate({ action: 'plan', cardId: card.id, fields: { plan_id: selected.id,
      track: String(values.get('track')), kind, due_date: String(values.get('due_date')), card_version: reviewedVersion } });
  }
  return <form onSubmit={submit} className="participation-form">
    {readError}
    <div className="date-inputs">
      <div><label htmlFor="participation-plan">Годовой ИПР</label><select id="participation-plan" required value={selected?.id ?? ''} onChange={e => setPlanId(e.target.value)}>
        <option value="">Выберите учебный год</option>
        {plans.data.map(plan => <option key={plan.id} value={plan.id}>{yearName(plan.start_year)}</option>)}
      </select></div>
      <div><label htmlFor="participation-track">Трек</label><select id="participation-track" key={selected?.id ?? ''} name="track" defaultValue="" required disabled={!selected}>
        <option value="">Выберите трек</option>
        {selected?.tracks.map(track => <option key={track.code} value={track.code}>{track.name}</option>)}
      </select></div>
      <div><label htmlFor="participation-kind">Вид активности</label><select id="participation-kind" name="kind" defaultValue="" required>
        <option value="">Выберите вид</option>
        {Object.entries(kinds).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select></div>
      <label>Срок в ИПР<Input name="due_date" type="date" required /></label>
    </div>
    {stale && <Alert type="warning" role="alert" title="Редактор изменил карточку. Сверьте название, даты и источник."
      action={<Button onClick={() => { setReviewedVersion(card.version); change.reset(); }}>Использовать эту версию</Button>} />}
    {change.isError && !stale && <Alert type="error" role="alert" title={errorMessage(change.error)} />}
    <div className="actions"><Button type="primary" htmlType="submit" disabled={!selected || stale} loading={change.isPending}>Запланировать</Button>
      <a href="/#plans">Открыть другой учебный год</a></div>
  </form>;
}

export function CardParticipation({ card }: { card: Card }) {
  const existing = useParticipations(card.id);
  const item = existing.data?.[0];
  return <section className="panel participation" aria-labelledby="my-participation">
    <h2 id="my-participation">Моё участие</h2>
    {existing.isError && <ReadError error={existing.error} retry={() => existing.refetch()} />}
    {existing.isPending ? <p role="status">Проверяем участие…</p>
      : existing.data && (item ? <>
        <div className="tags"><Status marked={item.marked} /><a href={planUrl(item)}>ИПР {yearName(item.start_year)}</a></div>
        <p>{item.title} · {item.track_name} · срок {item.due_date}</p>
        <div className="actions"><MarkAction item={item} /><a href={personalUrl(item)}>Открыть личную запись</a></div>
      </> : <PlanningForm card={card} />)}
  </section>;
}

export function ParticipationList({ portfolio }: { portfolio: boolean }) {
  const list = useParticipations(undefined, portfolio);
  const title = portfolio ? 'Портфолио' : 'Моё участие';
  return <>
    <header className="section-heading"><h1>{title}</h1><Button onClick={() => list.refetch()} loading={list.isFetching}>Обновить</Button></header>
    {list.isPending && <p role="status">Загружаем записи…</p>}
    {list.isError && <ReadError error={list.error} retry={() => list.refetch()} />}
    {list.data && (list.data.length ? <ul className="cards">{list.data.map(item =>
      <li key={item.id} className="panel list-card summary">
        <div><div className="tags"><Tag>{catalogNames[item.catalog_kind]}</Tag><Status marked={item.marked} /></div>
          <h2><a href={personalUrl(item)}>{item.title}</a></h2>
          <p>{portfolio ? 'Отмечено преподавателем' : kinds[item.kind]}</p></div>
        <div className="date-summary"><a href={planUrl(item)}>ИПР {yearName(item.start_year)}</a>
          <span>{item.track_name}</span><span className="meta-label">Срок в ИПР · {item.due_date}</span></div>
      </li>)}</ul> : <p className="panel empty">{portfolio ? 'Отмеченных участий пока нет.' : 'Запланированных активностей из каталога пока нет.'} <a href="/catalogs">В каталоги</a></p>)}
  </>;
}

export function ParticipationDetail({ id }: { id: string }) {
  const query = useParticipation(id);
  if (query.isPending) return <p role="status">Загружаем личную запись…</p>;
  if (query.isError) return <ReadError error={query.error} retry={() => query.refetch()} />;
  const item = query.data;
  if (!item) return <section className="panel"><h1>Личная запись недоступна</h1><p><a href="/participations">К моему участию</a></p></section>;
  return <>
    <nav className="breadcrumb"><a href="/participations">К моему участию</a></nav>
    <article className="panel detail-header">
      <div className="tags"><Tag>{catalogNames[item.catalog_kind]}</Tag><Status marked={item.marked} /></div>
      <h1>{item.title}</h1>
      <div className="actions"><MarkAction item={item} /><a href={planUrl(item)}>Открыть ИПР {yearName(item.start_year)}</a></div>
    </article>
    <div className="detail-grid">
      <section className="panel detail-section"><h2>Запись в ИПР</h2><dl>
        <dt>Трек</dt><dd>{item.track_name}</dd>
        <dt>Вид активности</dt><dd>{kinds[item.kind]}</dd>
        <dt>Срок в ИПР</dt><dd>{item.due_date}</dd>
        {item.marked && <><dt>Основание результата</dt><dd>Отмечено преподавателем</dd></>}
      </dl></section>
      <section className="panel detail-section"><h2>Карточка при планировании</h2><dl>
        <dt>Дата или период</dt><dd><Period card={item} /></dd>
        <dt>Источник · версия {item.card_version}</dt><dd><a href={item.source_url} target="_blank" rel="noopener noreferrer">{item.source_url}</a></dd>
      </dl></section>
    </div>
    <section className="panel participation"><h2>История участия</h2>
      <ol className="participation-history">
        <li><time dateTime={item.planned_at}>{timestamp.format(new Date(item.planned_at))}</time> · Запланировано</li>
        {item.history.map(entry => <li key={entry.version}>
          <time dateTime={entry.changed_at}>{timestamp.format(new Date(entry.changed_at))}</time>
          {' · '}{entry.marked ? 'Отмечено преподавателем' : 'Отметка снята преподавателем'}</li>)}
      </ol>
    </section>
  </>;
}
