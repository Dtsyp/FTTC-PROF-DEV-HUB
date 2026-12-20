import { useState } from 'react';
import { Link } from 'react-router';
import { ArrowRight, CalendarDays, Check, ChevronRight, Compass, FileText, FolderPlus,
  History, MessagesSquare, Plus, UsersRound } from 'lucide-react';
import { Input } from 'antd';
import { activityResult } from './planResults';
import { usePlan, usePlans, type AnnualPlan } from './planApi';
import { useMeetingEmployees } from './meetingApi';
import { ReadError } from './ReadError';
import { Recommendations } from './Recommendations';
import { AnnualTeam } from './AnnualSection';
import { offline, type Profile } from './session';

type Activity = AnnualPlan['activities'][number];
const kinds = { training: 'Обучение', project: 'Проект', event: 'Мероприятие' };
const year = (start: number) => start + '/' + (start + 1);
const activityUrl = (item: Activity, plan: string) => item.source === 'catalog'
  ? '/participations/' + item.id : '/plans?plan=' + plan + '#activity-' + item.id;
export const initials = (name: string) => name.trim().split(/\s+/).filter(w => /^\p{L}/u.test(w)).slice(0, 2).map(w => w[0]).join('');

function Hero({ plan }: { plan?: AnnualPlan }) {
  const total = plan?.activities.length ?? 0;
  const count = plan?.activities.filter(activityResult).length ?? 0;
  const percent = total ? Math.round(100 * count / total) : 0;
  return <section className="hero">
    <svg className="contours" viewBox="0 0 600 260" preserveAspectRatio="none" aria-hidden="true">
      {Array.from({ length: 24 }, (_, i) => <path key={i}
        d={`M ${100 + i * 13} 280 Q 330 ${120 + i * 8} 470 ${145 + i * 4} T 660 ${-60 + i * 7}`} />)}
    </svg>
    <div className="goal">
      <div className="eyebrow"><FileText size={17} />{plan?.start_year ? 'Мой ИПР · ' + year(plan.start_year) : 'Индивидуальный план развития'}</div>
      <h2>{plan ? plan.goal.trim() || 'Определите цель на учебный год' : 'Создайте свой первый план развития'}</h2>
      <Link to={plan ? '/plans?plan=' + plan.id : '/plans?create=1'}>{plan ? 'Открыть ИПР' : 'Создать ИПР'}<ArrowRight size={17} /></Link>
    </div>
    {plan && <div className="progress">
      <svg viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="53" />
        <circle cx="60" cy="60" r="53" pathLength="100" strokeDasharray={percent + ' 100'} /></svg>
      <strong>{percent}%</strong><span>выполнено</span>
      <small>Готово {count} из {total}</small>
    </div>}
  </section>;
}

function ActivityPanel({ plan, finished }: { plan: AnnualPlan; finished: boolean }) {
  const today = new Date().toLocaleDateString('sv-SE');
  const items = plan.activities.filter(a => !!activityResult(a) === finished)
    .sort((a, b) => {
      const order = a.due_date.localeCompare(b.due_date);
      if (finished || (a.due_date < today && b.due_date < today)) return -order;
      return Number(a.due_date < today) - Number(b.due_date < today) || order;
    });
  const overdueCount = finished ? 0 : items.filter(item => item.due_date < today).length;
  return <section className="panel activity-panel">
    <div className="panel-title"><h2>{finished ? 'Результаты' : 'Ближайшие сроки'}</h2>
      <span>{items.length}</span></div>
    {items.length === 0 && <p className="empty">{finished ? 'Здесь появятся ваши результаты и отметки участия.' : 'Нет активностей с открытым сроком.'}</p>}
    {items.slice(0, 3).map(a => {
      const date = new Date(a.due_date + 'T00:00:00');
      const overdue = !finished && a.due_date < today;
      return <Link className="activity-link" key={a.id} to={activityUrl(a, plan.id)}>
        {finished ? <span className="result-icon"><Check size={21} /></span> :
          <time className={overdue ? 'overdue' : ''} dateTime={a.due_date}>
            {date.getDate()}<small>{date.toLocaleDateString('ru', { month: 'short' }).replace('.', '')}</small></time>}
        <div><b>{a.title}</b><small>{finished ? a.source === 'manual' ? a.result : 'Участие отмечено вами'
          : [overdue ? 'Срок прошёл' : '', kinds[a.kind], plan.tracks.find(t => t.code === a.track)?.name].filter(Boolean).join(' · ')}</small></div>
        <ChevronRight size={18} />
      </Link>;
    })}
    {overdueCount > 0 && <p className="past-due">Прошёл срок у {overdueCount} из {items.length}</p>}
    <Link className="more" to={finished ? '/portfolio' : '/plans?plan=' + plan.id}>
      {finished ? 'Перейти в портфолио' : 'Все активности'}<ArrowRight size={16} /></Link>
  </section>;
}

function Heading({ name }: { name: string }) {
  return <div className="section-heading welcome">
    <h1>Здравствуйте, {name.split(' · ')[0].split(' ')[0]}!</h1>
    <span><CalendarDays size={17} />{new Date().toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' })}</span>
  </div>;
}

export function PersonalHome({ profile }: { profile: Profile }) {
  const list = usePlans();
  const latest = list.data?.items.filter(p => p.owner_id === profile.id && p.start_year)
    .sort((a, b) => b.start_year! - a.start_year!)[0];
  const detail = usePlan(latest?.id ?? '');
  if (list.isError) return <ReadError error={list.error} retry={() => list.refetch()} />;
  if (detail.isError) return <ReadError error={detail.error} retry={() => detail.refetch()} />;
  if (list.isPending || (latest && detail.isPending)) return <p role="status">Загружаем ИПР…</p>;
  if (!list.data || (latest && detail.data?.owner_id !== profile.id)) return <p>ИПР недоступен</p>;
  const plan = detail.data ?? undefined;
  const ready = plan?.tracks.some(t => t.code !== 'learning' && t.selected);
  return <>
    <Heading name={profile.display_name} />
    <div className="overview">
      <Hero plan={plan} />
      <section className="panel shortcuts"><h2>Быстрые действия</h2>
        <Link to={!plan ? '/plans?create=1' : ready ? '/plans?add=1' : '/plans'}><span><Plus /></span>
          {!plan ? 'Создать план' : ready ? 'Добавить активность' : 'Выбрать треки'}<ChevronRight /></Link>
        <Link to="/catalogs?dates=current"><span><Compass /></span>Найти мероприятие<ChevronRight /></Link>
        <Link to="/projects/new"><span><FolderPlus /></span>Создать проект<ChevronRight /></Link>
      </section>
      {!offline && plan && <Recommendations plan={plan.id} owner={profile.id} compact />}
      {plan && <><ActivityPanel plan={plan} finished={false} /><ActivityPanel plan={plan} finished /></>}
    </div>
  </>;
}

export function Team({ profile, directory = false }: { profile: Profile; directory?: boolean }) {
  const employees = useMeetingEmployees(profile.id);
  const list = usePlans();
  const [search, setSearch] = useState('');
  if (employees.isError) return <ReadError error={employees.error} retry={() => employees.refetch()} />;
  if (list.isError) return <ReadError error={list.error} retry={() => list.refetch()} />;
  if (employees.isPending || list.isPending) return <p role="status">Загружаем сотрудников…</p>;
  if (!employees.data || !list.data) return <p>Список сотрудников недоступен</p>;
  const latest = new Map<string, (typeof list.data.items)[number]>();
  for (const plan of list.data.items) {
    if (plan.start_year && plan.start_year > (latest.get(plan.owner_id)?.start_year ?? 0)) latest.set(plan.owner_id, plan);
  }
  const people = employees.data.items;
  const withPlan = people.filter(p => latest.has(p.id)).length;
  const filtered = people.filter(p => p.display_name.toLowerCase().includes(search.trim().toLowerCase()));
  return <>
    {directory ? <div className="section-heading"><h1>Мои сотрудники</h1></div> : <Heading name={profile.display_name} />}
    {(!directory || profile.roles.includes('teacher')) &&
      <div className="team-stats">
        <Link to="/team"><UsersRound />Сотрудники<b>{people.length}</b></Link>
        <div><FileText />Есть годовой ИПР<b>{withPlan}</b></div>
        <div><CalendarDays />Пока без ИПР<b>{people.length - withPlan}</b></div>
      </div>}
    {directory && !offline && <AnnualTeam profile={profile.id} employees={people.map(person => person.id)} />}
    <section className="panel roster">
      <div className="section-heading"><h2>{directory ? 'Планы развития' : 'Мои сотрудники'}</h2>
        <Input placeholder="Поиск по имени" aria-label="Поиск по имени" allowClear value={search}
          onChange={e => setSearch(e.target.value)} style={{ maxWidth: 260 }} /></div>
      {!filtered.length && <p>{people.length ? 'По этому запросу никто не найден.' : 'У вас пока нет назначенных сотрудников.'}</p>}
      {filtered.map(person => {
        const plan = latest.get(person.id);
        const url = '/meetings?employee=' + person.id + (plan ? '&plan=' + plan.id : '');
        return <div className="staff-row" key={person.id}>
          <div><span className="monogram">{initials(person.display_name)}</span><div><b>{person.display_name}</b>
            {plan?.start_year ? <Link to={'/plans?plan=' + plan.id}>ИПР {year(plan.start_year)}</Link> : <small>Плана пока нет</small>}</div></div>
          <p>{plan?.goal.trim() || (plan ? 'Цель пока не указана' : '—')}</p>
          <div>{plan && <Link to={url}><MessagesSquare size={16} />План и факт</Link>}
            <Link to={url + '&view=history'}><History size={16} />История встреч</Link></div>
        </div>;
      })}
    </section>
  </>;
}
