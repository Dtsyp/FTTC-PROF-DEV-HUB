import { Link, useNavigate } from 'react-router';
import { useState, type FormEvent } from 'react';
import { Alert, Button, Input, Tag } from 'antd';
import type { components } from './schema';
import type { Card } from './catalogApi';
import { catalogNames, Period } from './labels';
import { type Participation, useParticipation, useParticipationChange, useParticipationPlans, useParticipations } from './participationApi';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import { errorMessage } from './session';

const kinds = { training: 'Обучение', event: 'Мероприятие', project: 'Работа над проектом' } as const;
const yearName = (year: number) => `${year}/${year + 1}`;
const personalUrl = (item: Participation) => '/participations/' + item.id;
const planUrl = (item: Participation) => '/plans?plan=' + item.plan_id;
// Discard an open form if another tab replaces the selection or the mark.
const revision = (item: Participation) => [item.id, item.planning_version, item.version].join('/');
const timestamp = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });

function Status({ item }: { item: Participation }) {
  if (!item.active) return <Tag>План отменён</Tag>;
  return <Tag color={item.marked ? 'green' : 'geekblue'}>{item.marked ? 'Участие отмечено' : 'Запланировано'}</Tag>;
}

function datesChanged(item: Participation, current: NonNullable<Participation['current_card']> | Card) {
  return current.starts_on !== item.starts_on || current.ends_on !== item.ends_on;
}

function EventDates({ item, current = item.current_card }: {
  item: Participation; current?: Participation['current_card'] | Card;
}) {
  if (!current) return <p className="hint">Карточка снята с публикации. Это не означает, что организатор отменил мероприятие.</p>;
  if (!datesChanged(item, current)) return null;
  return <div className="date-change">
    <b>Даты в каталоге изменились</b>
    <span>При первом планировании · <Period card={item} /></span>
    <span>Сейчас · <Period card={current} /></span>
    {item.active && <span>Срок в ИПР {yearName(item.start_year)} · {item.due_date}</span>}
  </div>;
}

function ParticipationActions({ item, card }: { item: Participation; card?: Card }) {
  const change = useParticipationChange();
  const [open, setOpen] = useState(false);
  const current = card ?? item.current_card;
  const action = item.marked ? 'Снять отметку участия' : 'Отметить участие';
  const version = { planning_version: item.planning_version };
  return <div className="participation-actions">
    <EventDates item={item} current={current} />
    {item.marked && <p>Результат сохранён. Если отметка ошибочна, снимите её перед изменением плана.</p>}
    {!card && current && (current.version !== item.card_version || !item.active) &&
      <p>В каталоге · <Link to={'/catalogs/' + item.card_id}>{current.title}</Link>
        {!datesChanged(item, current) && <> · <Period card={current} /></>}
        {current.source_url && current.source_url !== item.source_url && <> · <a href={current.source_url} target="_blank" rel="noopener noreferrer">Новый источник</a></>}
      </p>}
    {open ? <PlanningForm cardId={item.card_id} cardVersion={current?.version} item={item} close={() => setOpen(false)} />
      : <div className="actions">
        {item.active && <Button aria-label={action} aria-busy={change.isPending} disabled={change.isPending}
          type={item.marked ? 'default' : 'primary'} loading={change.isPending && change.variables.action === 'mark'}
          onClick={() => change.mutate({ action: 'mark', id: item.id, fields: { ...version, version: item.version, marked: !item.marked } })}>
          {action}
        </Button>}
        {!item.marked && item.active && <>
          <Button disabled={change.isPending} onClick={() => setOpen(true)}>Изменить срок в ИПР</Button>
          <Button danger aria-label="Отменить план" aria-busy={change.isPending} disabled={change.isPending}
            loading={change.isPending && change.variables.action === 'cancel'}
            onClick={() => change.mutate({ action: 'cancel', id: item.id, fields: version })}>Отменить план</Button>
        </>}
        {!item.active && current && <Button type="primary" onClick={() => setOpen(true)}>Запланировать снова</Button>}
        {card ? <Link to={personalUrl(item)}>Открыть личную запись</Link>
          : item.active && <Link to={planUrl(item)}>Открыть ИПР {yearName(item.start_year)}</Link>}
      </div>}
    {change.isError && <Alert type="error" role="alert" title={errorMessage(change.error)} />}
  </div>;
}

export function PlanningForm({ cardId, cardVersion, item, close, recommendation }: {
  recommendation?: { run: string; card: components['schemas']['Opportunity'] };
  cardId: string; cardVersion?: number; item?: Participation; close?: () => void;
}) {
  const navigate = useNavigate();
  const editing = item?.active;
  const plans = useParticipationPlans();
  const change = useParticipationChange();
  const [planId, setPlanId] = useState(editing ? item.plan_id : recommendation?.card.plan_id ?? '');
  const [reviewedVersion, setReviewedVersion] = useState(cardVersion);
  const selected = plans.data?.find(plan => plan.id === planId);
  const back = close && <Button disabled={change.isPending} onClick={close}>Закрыть</Button>;
  if (plans.isPending) return <p role="status">Загружаем ваши ИПР…</p>;
  const readError = plans.isError && <ReadError error={plans.error} retry={() => plans.refetch()} />;
  if (!plans.data?.length || (editing && !selected)) return <div>{readError ||
    <p>Для планирования <Link to="/plans?create=1">создайте годовой ИПР</Link> или <Link to="/plans">выберите дополнительный трек</Link> в существующем.</p>}{back}</div>;
  if (!editing && !cardVersion) return <div>Для повторного планирования нужна опубликованная карточка. {back}</div>;

  const stale = !editing && reviewedVersion !== cardVersion;
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (stale || !selected || change.isPending) return;
    const values = new FormData(event.currentTarget);
    const choice = { track: String(values.get('track')), due_date: String(values.get('due_date')) };
    if (editing && item) {
      change.mutate({ action: 'edit', id: item.id, fields: { ...choice, planning_version: item.planning_version } },
        { onSuccess: close });
      return;
    }
    const kind = String(values.get('kind'));
    if (!reviewedVersion || (kind !== 'training' && kind !== 'event' && kind !== 'project')) return;
    const fields = { ...choice, plan_id: selected.id, kind, card_version: reviewedVersion } as const;
    if (recommendation) {
      const { run, card } = recommendation;
      const planned = { ...fields, recommendation_id: run };
      const onSuccess = (saved: Participation) => navigate(personalUrl(saved), { replace: true });
      if (card.participation_id && card.planning_version !== null) {
        change.mutate({ action: 'replan', id: card.participation_id, cardId,
          fields: { ...planned, planning_version: card.planning_version } }, { onSuccess });
      } else change.mutate({ action: 'plan', cardId, fields: planned }, { onSuccess });
      return;
    }
    if (item) change.mutate({ action: 'replan', cardId, id: item.id, fields: { ...fields, planning_version: item.planning_version } });
    else change.mutate({ action: 'plan', cardId, fields });
  }
  return <form onSubmit={submit} className="participation-form">
    {readError}
    {editing && <p>ИПР {yearName(item.start_year)} · Для смены года отмените план и запланируйте участие снова.</p>}
    <div className="date-inputs">
      {!editing && <div><label htmlFor="participation-plan">Годовой ИПР</label><select id="participation-plan" disabled={!!recommendation} required value={selected?.id ?? ''} onChange={e => setPlanId(e.target.value)}>
        <option value="">Выберите учебный год</option>
        {plans.data.map(plan => <option key={plan.id} value={plan.id}>{yearName(plan.start_year)}</option>)}
      </select></div>}
      <div><label htmlFor="participation-track">Трек</label><select id="participation-track" key={selected?.id ?? ''} name="track" defaultValue={editing ? item.track : ''} required disabled={!selected}>
        <option value="">Выберите трек</option>
        {editing && !selected?.tracks.some(t => t.code === item.track) &&
          <option value={item.track}>{item.track_name} · в архиве</option>}
        {selected?.tracks.map(track => <option key={track.code} value={track.code}>{track.name}</option>)}
      </select></div>
      {!editing && <div><label htmlFor="participation-kind">Вид активности</label><select id="participation-kind" name="kind" defaultValue={item?.kind ?? ''} required>
        <option value="">Выберите вид</option>
        {Object.entries(kinds).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select></div>}
      <label>Срок в ИПР<Input name="due_date" type="date" defaultValue={editing ? item.due_date : ''} required /></label>
    </div>
    {stale && <Alert type="warning" role="alert" title="Редактор изменил карточку. Сверьте название, даты и источник."
      action={<Button onClick={() => { setReviewedVersion(cardVersion); change.reset(); }}>Использовать эту версию</Button>} />}
    {change.isError && !stale && <Alert type="error" role="alert" title={errorMessage(change.error)} />}
    <div className="actions"><Button type="primary" htmlType="submit" disabled={!selected || stale} loading={change.isPending}>
      {editing ? 'Сохранить изменения' : 'Запланировать'}</Button>
      {back}
      {!editing && !recommendation && <Link to="/plans?create=1">Создать ИПР</Link>}</div>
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
        <div className="tags"><Status item={item} /><Link to={planUrl(item)}>ИПР {yearName(item.start_year)}</Link></div>
        <p>{item.title} · {item.track_name} · {item.active ? 'срок' : 'прежний срок'} {item.due_date}</p>
        <ParticipationActions key={revision(item)} item={item} card={card} />
      </> : <PlanningForm cardId={card.id} cardVersion={card.version} />)}
  </section>;
}

export function ParticipationList({ portfolio = false, represented }: { portfolio?: boolean; represented?: Set<string> }) {
  const list = useParticipations(undefined, portfolio);
  const items = list.data?.filter(item => !represented?.has(item.id));
  if (portfolio && represented?.size && !items?.length && !list.isError) return null;

  return <>
    <header className="section-heading">
      {portfolio ? <h2>Мероприятия из каталогов</h2> : <h1>Моё участие</h1>}
      <RefreshButton refresh={list.refetch} label={portfolio ? 'Обновить отметки' : 'Обновить'} />
    </header>
    {list.isPending && <p role="status">Загружаем записи…</p>}
    {list.isError && <ReadError error={list.error} retry={() => list.refetch()} />}
    {items && (items.length ? <ul className="cards">{items.map(item =>
      <li key={item.id} className="panel list-card summary">
        <div><div className="tags"><Tag>{catalogNames[item.catalog_kind]}</Tag><Status item={item} /></div>
          <h2><Link to={personalUrl(item)}>{item.title}</Link></h2>
          <p>{portfolio ? 'Отмечено преподавателем' : kinds[item.kind]}</p>
          {!portfolio && <EventDates item={item} />}</div>
        <div className="date-summary"><Link to={planUrl(item)}>ИПР {yearName(item.start_year)}</Link>
          <span>{item.track_name}</span><span className="meta-label">{item.active ? 'Срок в ИПР' : 'Прежний срок'} · {item.due_date}</span>
          {!portfolio && <Link to={personalUrl(item)}>{item.active ? 'Управлять участием' : 'Открыть историю'}</Link>}</div>
      </li>)}</ul> : <p className="panel empty">{portfolio ? 'Отмеченных участий пока нет.' : 'Запланированных активностей из каталога пока нет.'} <Link to="/catalogs">В каталоги</Link></p>)}
  </>;
}

export function ParticipationDetail({ id }: { id: string }) {
  const query = useParticipation(id);
  if (query.isPending) return <p role="status">Загружаем личную запись…</p>;
  const warning = query.isError && <ReadError error={query.error} retry={() => query.refetch()} />;
  if (warning && !query.data) return warning;
  const item = query.data;
  if (!item) return <section className="panel"><h1>Личная запись недоступна</h1><p><Link to="/participations">К моему участию</Link></p></section>;
  return <>
    {warning}
    <nav className="breadcrumb"><Link to="/participations">К моему участию</Link></nav>
    <article className="panel detail-header">
      <div className="tags"><Tag>{catalogNames[item.catalog_kind]}</Tag><Status item={item} /></div>
      <h1>{item.title}</h1>
      <ParticipationActions key={revision(item)} item={item} />
    </article>
    <div className="detail-grid">
      <section className="panel detail-section"><h2>{item.active ? 'Запись в ИПР' : 'Прежний план'} · {yearName(item.start_year)}</h2><dl>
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
        {timeline(item).map(entry => <li key={entry.key}>
          <time dateTime={entry.at}>{timestamp.format(new Date(entry.at))}</time> · {entry.text}</li>)}
      </ol>
    </section>
  </>;
}

function timeline(item: Participation) {
  const labels = { plan: 'Запланировано', edit: 'План изменён', cancel: 'План отменён', replan: 'Запланировано повторно' };
  return [
    ...item.planning_history.map(h => ({
      key: 'plan-' + h.version, at: h.changed_at,
      text: [labels[h.action], yearName(h.start_year), h.track_name, kinds[h.kind], h.due_date].join(' · '),
    })),
    ...item.history.map(h => ({
      key: 'mark-' + h.version, at: h.changed_at,
      text: h.marked ? 'Отмечено преподавателем' : 'Отметка снята преподавателем',
    })),
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}
