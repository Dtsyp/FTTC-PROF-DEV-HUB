import { useEffect, useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import axios from 'axios';
import { Alert, Button, Drawer, Input } from 'antd';
import { CalendarDays, Pencil, Plus } from 'lucide-react';
import { Link, useLocation, useNavigate } from 'react-router';
import { activityResult } from './planResults';
import { ComparisonLink, PlanComparison } from './PlanComparison';
import { isComparison, planUrl, yearName } from './planYears';
import { TrackSummary } from './TrackSummary';
import { ActivityDescription } from './ActivityDescription';
import { ReadError } from './ReadError';
import { type AnnualPlan, type PlanSummary, usePlan, usePlanChange, usePlans } from './planApi';
import { DraftLinks, DraftPage } from './PlanDrafts';
import { errorMessage, offline, readVisible, type Profile } from './session';
import { AnnualSection } from './AnnualSection';
import './plans.css';

const kinds = { training: 'Обучение', event: 'Мероприятие', project: 'Работа над проектом' };
const date = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const titles = { tracks: 'Треки развития', goal: 'Цель плана', result: 'Результат активности',
  description: 'Описание активности', create: 'Создать ИПР', add: 'Добавить активность' };
const labels = { tracks: 'Сохранить треки', goal: 'Сохранить цель', result: 'Сохранить результат',
  description: 'Сохранить описание', create: 'Создать план', add: 'Добавить в план' };
type Editor = { action: 'create' | 'add' | 'goal' | 'tracks' }
  | { action: 'result'; activity: string }
  | { action: 'description'; activity: string; original: string | null };
type Activity = AnnualPlan['activities'][number];
const extras = (plan?: AnnualPlan) => plan?.tracks.filter(t => t.selected && t.code !== 'learning').map(t => t.code) ?? [];

function PlanEditor({ editor, plan, years, close, opened }: {
  editor: Editor; plan?: AnnualPlan; years: PlanSummary[]; close: () => void; opened: (id: string) => void;
}) {
  const { action } = editor;
  const change = usePlanChange(plan?.id ?? '');
  const [tracks, setTracks] = useState(() => extras(plan));
  const [year, setYear] = useState(() => String(Math.max(new Date().getFullYear(), (years[0]?.start_year ?? 0) + 1)));
  const periods = useQuery({
    queryKey: ['references', 'years'], enabled: action === 'create' && !offline,
    queryFn: ({ signal }) => readVisible<components['schemas']['ReferenceValue'][]>('/references/years', signal),
  });
  const period = periods.data?.find(item => item.code === year);
  const exists = years.find(item => item.start_year === Number(year));
  const busy = change.isPending;
  const [initial] = useState(plan);
  const selected = 'activity' in editor ? plan?.activities.find(a => a.id === editor.activity) : undefined;
  const [description, setDescription] = useState(editor.action === 'description' ? editor.original ?? '' : '');
  const length = Array.from(description).length;
  const changed = !busy && editor.action === 'description' && selected?.description !== editor.original;
  const choices = (item?: AnnualPlan) => item?.tracks.filter(t => t.selected && t.active).map(t => t.code).join();
  const stale = (action === 'add' && choices(initial) !== choices(plan)) || changed || (action === 'result' && (!selected || !!selected.result))
    || (action === 'goal' && initial?.goal !== plan?.goal)
    || ((action === 'tracks' || action === 'add') && extras(initial).join() !== extras(plan).join());
  const unknown = action === 'add' && axios.isAxiosError(change.error)
    && (!change.error.response || change.error.response.status >= 500);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || stale || unknown || length > 2000) return;
    const fields = new FormData(event.currentTarget);
    const field = (key: string) => String(fields.get(key) ?? '').trim();
    switch (editor.action) {
      case 'create':
        if (exists) opened(exists.id);
        else change.mutate({ action: 'create', body: { start_year: Number(year) } }, { onSuccess: opened });
        break;
      case 'tracks':
        change.mutate({ action: 'tracks', body: { extra_tracks: tracks } },
          { onSuccess: close, onError: () => setTracks(extras(plan)) });
        break;
      case 'goal':
        change.mutate({ action: 'goal', body: { goal: field('goal') } }, { onSuccess: close });
        break;
      case 'add':
        change.mutate({ action: 'add', body: { track: field('track'), kind: field('kind') as Activity['kind'],
          title: field('title'), description: description.trim() || null, due_date: field('due_date') } }, { onSuccess: close });
        break;
      case 'description':
        change.mutate({ action: 'description', activity: editor.activity, body: {
          description: description.trim() || null, expected_description: editor.original,
        } }, { onSuccess: close });
        break;
      case 'result':
        change.mutate({ ...editor, body: { result: field('result') } }, { onSuccess: close });
        break;
    }
  }
  return <Drawer open getContainer={false} rootStyle={{ position: 'fixed' }} size="min(430px, 100vw)" title={titles[action]}
    onClose={() => { if (!busy) close(); }} closable={!busy} keyboard={!busy}>
    <form className="plan-form" id={action === 'add' ? 'activity-form' : undefined} onSubmit={submit}>
      {action === 'create' && <>
        <label>Год начала<Input type="number" list="configured-years" min={1000} max={9998} required value={year}
          onChange={event => setYear(event.target.value)} /></label>
        <datalist id="configured-years">{periods.data?.map(item =>
          <option key={item.code} value={item.code}>{item.name}</option>)}</datalist>
        {periods.isError && <ReadError error={periods.error} retry={() => periods.refetch()} />}
        {!exists && period && <p>{period.name}{period.starts_on && ' · ' + period.starts_on + ' — ' + period.ends_on}</p>}
        {exists ? <p>ИПР на {yearName(exists.start_year)} уже есть. Можно открыть его без изменений.</p>
          : <p>Учебный год выбираете вы. Даты мероприятий на него не влияют. Предыдущие планы останутся доступны в архиве.</p>}
      </>}
      {action === 'tracks' && <>
        <p>{plan?.tracks.find(t => t.code === 'learning')?.name} обязателен. Выберите от одного до трёх дополнительных треков.</p>
        <div id="track-options">{plan?.tracks.map(track => <label key={track.code}>
          <input type="checkbox" value={track.code} disabled={track.code === 'learning' || (tracks.length >= 3 && !tracks.includes(track.code))}
            checked={track.code === 'learning' || tracks.includes(track.code)}
            onChange={event => setTracks(event.target.checked ? [...tracks, track.code] : tracks.filter(t => t !== track.code))} />
          {track.name}{track.active === false && ' · в архиве'}
        </label>)}</div>
      </>}
      {action === 'goal' && <label>Цель плана<Input.TextArea name="goal" defaultValue={plan?.goal} rows={5} maxLength={2000} required /></label>}
      {selected && <strong>{selected.title}</strong>}
      {action === 'result' && <label>Результат<Input.TextArea name="result" rows={5} maxLength={2000} required /></label>}
      {action === 'add' && <label>Название<Input name="title" required maxLength={300} /></label>}
      {(action === 'add' || action === 'description') && <div>
        <label>Описание<Input.TextArea name="description" readOnly={busy} rows={4} value={description} placeholder="Что планируете сделать?"
          aria-describedby="description-help" aria-invalid={length > 2000} status={length > 2000 ? 'error' : undefined}
          onChange={e => setDescription(e.target.value)} /></label>
        <p id="description-help" className="description-help">Необязательно. Описание увидит ваш руководитель.
          <span className={length > 2000 ? 'too-long' : undefined}>{length} / 2000</span></p>
        {length > 2000 && <span role="alert">Сократите описание до 2000 символов.</span>}
      </div>}
      {action === 'add' && <>
        <label>Трек<select name="track" required>{plan?.tracks.filter(t => t.selected && t.active !== false).map(t =>
          <option key={t.code} value={t.code}>{t.name}</option>)}</select></label>
        <label>Вид активности<select name="kind">{Object.entries(kinds).map(([code, label]) =>
          <option key={code} value={code}>{label}</option>)}</select></label>
        <label>Срок<Input name="due_date" type="date" required /></label>
      </>}
      {stale && <Alert type="warning" role="alert" title={changed
        ? 'Описание изменено в другой вкладке. Скопируйте черновик и откройте форму заново.'
        : 'План уже изменён. Закройте форму и сверьте данные.'}
        description={changed ? selected?.description : selected?.result ?? (action === 'goal' ? plan?.goal : undefined)} />}
      {unknown && <Alert type="warning" role="alert" title="Сервер не подтвердил добавление. Проверьте список активностей перед повтором." />}
      {change.isError && !unknown && !changed && <Alert id="plan-message" type="error" role="alert" title={errorMessage(change.error)} />}
      <div className="actions">
        <Button type="primary" htmlType="submit" loading={busy} disabled={stale || unknown || length > 2000 || (action === 'tracks' && !tracks.length)}>
          {action === 'create' && exists ? 'Открыть план' : labels[action]}
        </Button>
        <Button onClick={close} disabled={busy}>Отмена</Button>
      </div>
    </form>
  </Drawer>;
}

function Activities({ plan, edit }: { plan: AnnualPlan; edit: (editor: Editor) => void }) {
  const { hash } = useLocation();
  const target = plan.activities.find(item => hash === '#activity-' + item.id)?.id;
  useEffect(() => {
    if (!target) return;
    const frame = requestAnimationFrame(() => document.getElementById('activity-' + target)?.scrollIntoView({ block: 'center' }));
    return () => cancelAnimationFrame(frame);
  }, [target]);
  if (!plan.activities.length) return <p id="activity-list" className="empty">Активностей пока нет.</p>;
  return <table className="plan-table">
    <thead><tr><th>Активность</th><th>Источник</th><th>Срок в ИПР</th><th>Статус и результат</th></tr></thead>
    <tbody id="activity-list">{plan.activities.map(item => {
      const catalog = item.source === 'catalog';
      const result = activityResult(item);
      const done = !!result;
      return <tr key={item.id} id={'activity-' + item.id} className="activity" data-current={target === item.id || undefined}>
        <th scope="row">{item.title}<small>{plan.tracks.find(t => t.code === item.track)?.name} · {kinds[item.kind]}</small>
          {item.description && <ActivityDescription text={item.description} />}
          {plan.editable && !catalog && <Button type="link" onClick={() =>
            edit({ action: 'description', activity: item.id, original: item.description })}>
            {item.description ? 'Изменить описание' : 'Добавить описание'}
          </Button>}
        </th>
        <td>{catalog ? 'Каталог' : 'Вручную'}</td>
        <td><time dateTime={item.due_date}>{date.format(new Date(item.due_date))}</time></td>
        <td>
          <span className={done ? 'plan-done' : 'plan-pending'}>{!done ? 'Запланировано' :
            catalog ? (result === 'Подтверждено независимо' ? 'Участие подтверждено' : 'Участие отмечено') : 'Выполнено'}</span>
          {done && <small>{result}</small>}
          {plan.editable && catalog && <Link to={'/participations/' + item.id}>Открыть личную запись</Link>}
          {plan.editable && !catalog && !done && <Button type="link" onClick={() => edit({ action: 'result', activity: item.id })}>
            Отметить результат
          </Button>}
        </td>
      </tr>;
    })}</tbody>
  </table>;
}

function PlanDetail({ plan, edit }: { plan: AnnualPlan; edit: (editor: Editor) => void }) {
  const annual = plan.start_year !== null;
  const ready = extras(plan).length > 0;
  return <article id="plan-detail">
    <section className="panel plan-summary">
      <div className="section-heading">
        <h2 id="plan-heading">ИПР · {plan.period_name ?? yearName(plan.start_year)}</h2>
        {plan.period_start && <p>{yearName(plan.start_year)} · {plan.period_start} — {plan.period_end}</p>}
        {plan.editable && (ready || !annual) && <Button icon={<Pencil size={15} />} onClick={() => edit({ action: 'goal' })}>
          {plan.goal.trim() ? 'Изменить цель' : 'Указать цель'}
        </Button>}
      </div>
      {annual && plan.activities.length > 0 && <div className="plan-count">
        Выполнено {plan.activities.filter(activityResult).length} из {plan.activities.length}
      </div>}
      <p id="plan-goal">{plan.goal.trim() || 'Цель пока не указана'}</p>
      {annual && <div className="section-heading track-heading">
        <h2>По трекам</h2>
        {plan.editable && <Button type={ready ? 'link' : 'primary'} onClick={() => edit({ action: 'tracks' })}>
          {ready ? 'Изменить треки' : 'Выбрать треки'}
        </Button>}
      </div>}
      {annual && <TrackSummary plan={plan} />}
      {plan.editable && annual && !ready && <p className="hint">Выберите дополнительный трек, чтобы указать цель и добавить активности.</p>}
    </section>
    {annual && !offline && <AnnualSection key={plan.id} plan={plan} />}
    <section className="panel">
      <div className="section-heading">
        <h2>План и факт</h2>
        {plan.editable && annual && <div className="actions">
          {!offline && <DraftLinks profile={plan.owner_id} plan={plan.id} />}
          {ready && <>
            <Link to="/catalogs">Найти в каталоге</Link>
            <Button type="primary" icon={<Plus size={17} />} onClick={() => edit({ action: 'add' })}>Добавить активность</Button>
          </>}
        </div>}
      </div>
      <Activities plan={plan} edit={edit} />
    </section>
  </article>;
}

export function Plans({ profile }: { profile: Profile }) {
  const { search } = useLocation();
  const list = usePlans();
  if (list.isPending) return <p role="status">Загружаем планы…</p>;
  const params = new URLSearchParams(search);
  if (params.getAll('plan').length > 1 || (params.has('draft') && params.size !== 1)) {
    return <Alert type="warning" title="Укажите один ИПР или черновик" />;
  }
  if (!offline && profile.roles.includes('teacher') && params.has('draft')) {
    const id = params.get('draft')!;
    return <DraftPage key={id} profile={profile.id} id={id} />;
  }
  if (isComparison(search)) {
    if (list.isError) return <ReadError error={list.error} retry={() => list.refetch()} />;
    if (!list.data || !profile.roles.includes('teacher')) return <Alert type="warning" title="Нет доступа" />;
    const years = list.data.items.filter(p => p.owner_id === profile.id && p.editable && p.start_year !== null);
    return <PlanComparison years={years} search={search} />;
  }
  if (list.isError && !list.data) return <ReadError error={list.error} retry={() => list.refetch()} />;
  if (!list.data) return <Alert type="warning" title="ИПР недоступен" />;
  return <>
    {list.isError && <ReadError error={list.error} retry={() => list.refetch()} />}
    <PlanView plans={list.data.items} profile={profile} search={search} />
  </>;
}

function PlanView({ plans, profile, search }: { plans: PlanSummary[]; profile: Profile; search: string }) {
  const params = new URLSearchParams(search);
  const navigate = useNavigate();
  const requested = params.get('plan');
  const owner = plans.find(item => item.id === requested)?.owner_id ?? profile.id;
  const years = plans.filter(item => item.owner_id === owner).sort((a, b) => (b.start_year ?? 0) - (a.start_year ?? 0));
  const mine = owner === profile.id && profile.roles.includes('teacher');
  const shortcut = params.get('create') === '1' || params.get('add') === '1';

  // Keep an open editor pinned across refetches. Reset it before rendering another URL,
  // including Back/Forward, without unmounting the year selector.
  function initialView(): { search: string; id: string; editor: Editor | null } {
    const id = requested || (years[0]?.start_year ? years[0].id : '');
    const editor: Editor | null = mine && shortcut
      ? { action: !id || params.get('create') === '1' ? 'create' : 'add' } : null;
    return { search, id, editor };
  }
  const [view, setView] = useState(initialView);
  const current = view.search === search ? view : initialView();
  if (current !== view) setView(current);
  const { id, editor } = current;
  const setEditor = (next: Editor | null) => setView({ ...current, editor: next });
  const detail = usePlan(id);
  const plan = detail.data ?? undefined;
  const action: Editor | null = editor?.action === 'add' && !extras(plan).length ? { action: 'tracks' } : editor;
  function openPlan(next: string) {
    if (editor && !shortcut && id === next) setEditor(null);
    void navigate(planUrl(next), { replace: shortcut });
  }
  if (id && (!years.some(p => p.id === id) || detail.data === null)) {
    return <Alert type="warning" title="ИПР недоступен" />;
  }
  function close() {
    if (shortcut) void navigate(id ? planUrl(id) : '/plans', { replace: true });
    else setEditor(null);
  }
  return <section id="plans">
    <header className="section-heading">
      <h1>{mine ? 'Мой ИПР' : years[0]?.owner_name || 'ИПР сотрудника'}</h1>
      <div id="plan-library" className="actions">
        {!!years.length && <label className="year-picker">
          <CalendarDays size={17} aria-hidden="true" />
          <select aria-label="Учебный год" value={id} onChange={event => openPlan(event.target.value)}>
            {!id && <option value="">Выберите год</option>}
            {years[0].start_year && <option value={years[0].id}>{years[0].period_name ?? yearName(years[0].start_year)}</option>}
            <optgroup label="Архив">{years.slice(years[0].start_year ? 1 : 0).map(item =>
              <option value={item.id} key={item.id}>{item.period_name ?? yearName(item.start_year)}{!item.start_year && ' · ' + item.goal.slice(0, 45)}</option>)}</optgroup>
          </select>
        </label>}
        {mine && plan?.start_year && <ComparisonLink years={years} id={id} />}
        {mine && <Button icon={<Plus size={16} />} onClick={() => setEditor({ action: 'create' })}>Новый ИПР</Button>}
      </div>
    </header>
    {id && detail.isError && <ReadError error={detail.error} retry={() => detail.refetch()} />}
    {id && detail.isPending && <p role="status">Загружаем ИПР…</p>}
    {!id && <div className="panel">{mine ? <>
      <h2>Составьте план на учебный год</h2><p className="hint">Сначала создайте ИПР, затем выберите треки и укажите цель.</p>
      <Button type="primary" onClick={() => setEditor({ action: 'create' })}>Создать ИПР</Button>
    </> : <Link to="/team">Перейти к сотрудникам</Link>}</div>}
    {mine && !offline && (!plan || !plan.start_year) && <DraftLinks profile={profile.id} />}
    {plan && <PlanDetail plan={plan} edit={setEditor} />}
    {mine && action && (action.action === 'create' || plan?.editable) &&
      <PlanEditor key={id + action.action}
        editor={action} plan={plan} years={years} close={close} opened={openPlan} />}
  </section>;
}
