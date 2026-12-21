import { Link, useNavigate, useLocation } from 'react-router';
import { type FormEvent } from 'react';
import { Alert, Button, Input } from 'antd';
import { OutcomeEditor } from './OutcomeEditor';
import { authorPath, usePrivateView } from './outcomeApi';
import { activityResult } from './planResults';
import { TrackSummary } from './TrackSummary';
import { ActivityDescription } from './ActivityDescription';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import { errorMessage, offline } from './session';
import {
  type Meeting, clearMeetingAttempt, useMeetingAttempt, useAnnualComparison, useAnnualOptions, useMeeting,
  useMeetingEmployees, useMeetingHistory, useSaveMeeting,
} from './meetingApi';

const yearName = (year: number) => `${year}/${year + 1}`;
const formatDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
const kinds = { training: 'Обучение', event: 'Мероприятие', project: 'Работа над проектом' };

function MeetingDate({ value }: { value: string | null }) {
  return value ? <time dateTime={value}>{formatDate.format(new Date(value + 'T00:00:00Z'))}</time> : <>Дата не указана</>;
}

function meetingsUrl(employee: string, plan = '', history = false) {
  const params = new URLSearchParams();
  if (employee) params.set('employee', employee);
  if (plan) params.set('plan', plan);
  if (history) params.set('view', 'history');
  return '/meetings' + (params.size ? '?' + params : '');
}

function MeetingForm({ profile, employee, plan }: { profile: string; employee: string; plan: string }) {
  const { mutation, submit } = useSaveMeeting(profile, employee);
  const attempt = useMeetingAttempt(profile, employee, plan);
  const body = attempt?.body;
  const receipt = attempt?.receipt;
  const retryOnly = !!body && !attempt?.validationRejected;

  function submitForm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (body && retryOnly) {
      submit(body);
      return;
    }
    const fields = new FormData(event.currentTarget);
    submit({ plan_id: plan, request_id: crypto.randomUUID(), meeting_date: String(fields.get('meeting_date')),
      agreements: String(fields.get('agreements')).trim(), staff_comment: String(fields.get('staff_comment')).trim() });
  }

  return <section className="panel meeting-form" aria-labelledby="new-meeting">
    <h2 id="new-meeting">Новая встреча</h2>
    {receipt && body ? <>
      <p role="status">{receipt.created ? 'Встреча сохранена' : 'Эта встреча уже сохранена'}</p>
      <div className="actions">
        <Link to={'/meetings/' + receipt.id}>Открыть запись</Link>
        <Button onClick={() => submit(body)} loading={mutation.isPending}>Повторить отправку</Button>
        <Button onClick={() => { clearMeetingAttempt(); mutation.reset(); }} disabled={mutation.isPending}>Записать ещё одну встречу</Button>
      </div>
    </> : <form key={body?.request_id ?? 'new'} onSubmit={submitForm}>
      {retryOnly && !mutation.isPending && <p role="status">Сохранение не подтверждено. Можно повторить отправку этих данных.</p>}
      <label>Дата встречи<Input name="meeting_date" type="date" required defaultValue={body?.meeting_date} readOnly={retryOnly} /></label>
      <label>Договорённости<Input.TextArea name="agreements" rows={3} maxLength={4000} required defaultValue={body?.agreements} readOnly={retryOnly} /></label>
      <label>Служебный комментарий<Input.TextArea name="staff_comment" rows={3} maxLength={4000} required defaultValue={body?.staff_comment} readOnly={retryOnly} /></label>
      <div><Button htmlType="submit" type="primary" loading={mutation.isPending}>{retryOnly ? 'Повторить отправку' : 'Сохранить встречу'}</Button></div>
    </form>}
    {mutation.isError && <Alert type="error" role="alert" title={errorMessage(mutation.error)} />}
  </section>;
}

function PlanComparison({ profile, employee, plan }: { profile: string; employee: string; plan: string }) {
  const query = useAnnualComparison(profile, employee, plan);
  if (query.isPending) return <p role="status">Загружаем ИПР…</p>;
  const warning = query.isError && <ReadError error={query.error} retry={() => query.refetch()} />;
  if (warning && !query.data) return warning;
  if (!query.data) return <Alert type="warning" title="ИПР недоступен" />;
  const { activities, tracks } = query.data;
  return <>
    <section className="panel" aria-labelledby="comparison">
      <header className="section-heading"><h2 id="comparison">План и факт</h2>
        <RefreshButton refresh={query.refetch} label="Обновить сравнение" /></header>
      {warning}
      <p className="comparison-goal">{query.data.goal.trim() ? <>
        <b>Цель на год</b> · {query.data.goal.trim()}</> : 'Цель пока не указана'}</p>
      <TrackSummary plan={query.data} />
      {activities.length ? <div className="meeting-table-scroll"><table className="meeting-table">
        <thead><tr><th scope="col">Плановая активность</th><th scope="col">Источник</th><th scope="col">Срок в ИПР</th><th scope="col">Фактический результат</th></tr></thead>
        <tbody>{activities.map(item => <tr key={item.id}>
          <th scope="row">{item.title}<small>{kinds[item.kind]} · {tracks.find(t => t.code === item.track)?.name ?? item.track}</small>
            {item.description && <ActivityDescription text={item.description} />}
          </th>
          <td>{item.source === 'manual' ? 'Вручную' : 'Каталог'}</td><td><MeetingDate value={item.due_date} /></td>
          <td>{activityResult(item) ?? <span className="empty">Без результата</span>}</td>
        </tr>)}</tbody>
      </table></div> : <p className="empty">В этом ИПР пока нет запланированных активностей.</p>}
    </section>
    <MeetingForm profile={profile} employee={employee} plan={plan} />
  </>;
}

function EmployeePlans({ profile, employee, plan, selectPlan }: {
  profile: string; employee: string; plan: string; selectPlan: (plan: string) => void;
}) {
  const plans = useAnnualOptions(profile, employee);
  if (plans.isPending) return <p role="status">Загружаем учебные годы…</p>;
  if (plans.isError) return <ReadError error={plans.error} retry={() => plans.refetch()} />;
  if (!plans.data) return <Alert type="warning" title="ИПР сотрудника недоступны" />;
  const years = [...plans.data.items].sort((a, b) => b.start_year - a.start_year);
  const selected = years.find(item => item.id === plan);
  return <>
    <div className="meeting-filter"><label htmlFor="meeting-year">Учебный год</label>
      <select id="meeting-year" value={selected?.id ?? ''} onChange={e => selectPlan(e.target.value)}>
        <option value="">Выберите учебный год</option>
        {years.map(item => <option key={item.id} value={item.id}>{yearName(item.start_year)}</option>)}
      </select>
    </div>
    {selected ? <PlanComparison key={plan} profile={profile} employee={employee} plan={plan} /> :
      !years.length && <p className="empty">У сотрудника пока нет годовых ИПР.</p>}
  </>;
}

function History({ profile, employee }: { profile: string; employee: string }) {
  const query = useMeetingHistory(profile, employee);
  if (query.isPending) return <p role="status">Загружаем историю…</p>;
  if (query.isError) return <ReadError error={query.error} retry={() => query.refetch()} />;
  if (!query.data) return <Alert type="warning" title="История встреч недоступна" />;
  const meetings = [...query.data.items].sort((a, b) =>
    (b.meeting_date ?? '').localeCompare(a.meeting_date ?? '') || a.id.localeCompare(b.id));
  return <section className="panel" aria-labelledby="history">
    <header className="section-heading"><h2 id="history">История встреч</h2>
      <RefreshButton refresh={query.refetch} label="Обновить историю" /></header>
    {meetings.length ? <ol className="meeting-history">{meetings.map(item => <li key={item.id}>
      <h3><Link to={'/meetings/' + item.id}><MeetingDate value={item.meeting_date} /></Link></h3>
      <MeetingFields item={item} />
    </li>)}</ol> : <p className="empty">Доступных встреч пока нет.</p>}
  </section>;
}

function MeetingFields({ item }: { item: Meeting }) {
  return <>
    <p className="meeting-meta">{item.start_year != null ? 'ИПР ' + yearName(item.start_year) : 'Учебный год не указан'}
      {' · '}{item.author_name ?? 'Автор не указан'}</p>
    <dl className="meeting-text">
      <dt>Договорённости</dt><dd>{item.agreements ?? 'Не указаны'}</dd>
      <dt>Служебный комментарий</dt><dd>{item.staff_comment}</dd>
    </dl>
  </>;
}

export function MeetingDetail({ profile, id }: { profile: string; id: string }) {
  const query = useMeeting(profile, id);
  const visible = usePrivateView(profile, authorPath(id), id);
  if (query.isPending) return <p role="status">Загружаем встречу…</p>;
  if (query.isError) return <ReadError error={query.error} retry={() => query.refetch()} />;
  if (!query.data) return <section className="panel"><h1>Встреча недоступна</h1><p><Link to="/meetings">К встречам 1-на-1</Link></p></section>;
  const item = query.data;
  const details = <article className="panel private-meeting">
    <h2><MeetingDate value={item.meeting_date} /></h2><MeetingFields item={item} />
  </article>;
  return <>
    <nav className="breadcrumb"><Link to={meetingsUrl(item.employee_id, item.plan_id ?? '', true)}>К истории встреч</Link></nav>
    <header className="section-heading"><h1>Встреча 1-на-1</h1>
      <RefreshButton refresh={query.refetch} label="Обновить запись" /></header>
    {!offline && item.author_id === profile ?
      <OutcomeEditor year={item.start_year} meetingDate={item.meeting_date} profile={profile} meeting={id} visible={visible}>
        {details}
      </OutcomeEditor> : visible && details}
  </>;
}

export function MeetingWorkspace({ profile }: { profile: string }) {
  const employees = useMeetingEmployees(profile);
  const navigate = useNavigate();
  const params = new URLSearchParams(useLocation().search);
  const employeeId = params.get('employee') ?? '';
  const planId = params.get('plan') ?? '';
  const historyView = params.get('view') === 'history';
  if (employees.isPending) return <p role="status">Загружаем сотрудников…</p>;
  if (employees.isError) return <ReadError error={employees.error} retry={() => employees.refetch()} />;
  if (!employees.data) return <Alert type="warning" title="Список сотрудников недоступен" />;
  const selected = employees.data.items.find(item => item.id === employeeId);
  return <>
    <header className="section-heading"><h1>Встречи 1-на-1</h1></header>
    <div className="meeting-workspace">
      <div className="meeting-toolbar">
        <div className="meeting-filter">
          <label htmlFor="meeting-employee">Сотрудник</label>
          <select id="meeting-employee" value={selected?.id ?? ''} onChange={e => {
            clearMeetingAttempt();
            navigate(meetingsUrl(e.target.value, '', historyView), { replace: true });
          }}>
            <option value="">Выберите сотрудника</option>
            {employees.data.items.map(item => <option key={item.id} value={item.id}>{item.display_name}</option>)}
          </select>
        </div>
        {selected && <Link to={meetingsUrl(selected.id, planId, !historyView)}>
          {historyView ? 'К сравнению' : 'История встреч'}</Link>}
      </div>
      {!employees.data.total && <p className="panel empty">У вас пока нет назначенных сотрудников.</p>}
      {selected && (historyView ? <History key={selected.id} profile={profile} employee={selected.id} /> :
        <EmployeePlans key={selected.id} profile={profile} employee={selected.id} plan={planId} selectPlan={id => {
          clearMeetingAttempt();
          navigate(meetingsUrl(selected.id, id), { replace: true });
        }} />)}
    </div>
  </>;
}
