import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { Button } from 'antd';
import { ChevronLeft, ChevronRight, CalendarDays } from 'lucide-react';
import { catalogNames, Period } from './labels';
import { type CalendarEntry, refreshCalendar, useCalendar } from './participationApi';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import './calendar.css';

const moscowDate = () => new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/Moscow' });
const monthLabel = new Intl.DateTimeFormat('ru', { month: 'long', year: 'numeric', timeZone: 'UTC' });
const dayLabel = new Intl.DateTimeFormat('ru', { day: 'numeric', month: 'long', timeZone: 'UTC' });
const weekdays = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];

// ISO calendar dates are ordered strings. Use UTC only for Gregorian arithmetic.
function monthDays(month: string) {
  const first = new Date(month + '-01T00:00:00Z');
  const last = new Date(first);
  last.setUTCMonth(first.getUTCMonth() + 1, 0);
  const adjacent = (delta: number) => {
    const date = new Date(first);
    date.setUTCMonth(first.getUTCMonth() + delta);
    return date.toISOString().slice(0, 7);
  };
  const days = Array.from({ length: last.getUTCDate() }, (_, i) => month + '-' + String(i + 1).padStart(2, '0'));
  return { first, days, adjacent, offset: (first.getUTCDay() + 6) % 7 };
}

function overlaps(item: CalendarEntry, from: string, to = from) {
  return item.starts_on !== null && item.starts_on <= to && (item.ends_on ?? item.starts_on) >= from;
}

function Agenda({ entries }: { entries: CalendarEntry[] }) {
  return <ul className="agenda">{entries.map(item => {
    const moved = item.starts_on !== item.original_start
      || (item.ends_on ?? item.starts_on) !== (item.original_end ?? item.original_start);
    return <li key={item.id} className={item.catalog_kind}>
      <div className="event-source">{catalogNames[item.catalog_kind]}</div>
      <Link to={'/participations/' + item.id}>{item.title}</Link>
      {item.starts_on && <strong><Period card={item} /></strong>}
      {moved && <div className="moved">{item.original_start
        ? <>{item.starts_on ? 'Перенос' : 'Дата уточняется'} · ранее <Period card={{ starts_on: item.original_start, ends_on: item.original_end }} /></>
        : 'Дата уточнена'}</div>}
      {!item.available && <div className="unavailable">Карточка недоступна</div>}
      <small>Срок в ИПР · <Period card={{ starts_on: item.due_date, ends_on: null }} /></small>
      {item.marked && <small>Участие отмечено</small>}
    </li>;
  })}</ul>;
}

export function Calendar() {
  const list = useCalendar();
  const [today, setToday] = useState(moscowDate);
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    const timer = window.setInterval(() => setToday(moscowDate()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  const requested = params.get('month') ?? '';
  const month = /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(requested) ? requested : today.slice(0, 7);
  const { first, days, adjacent, offset } = monthDays(month);
  const day = days.find(d => d === params.get('day'));
  const filter = params.get('kind');
  const kind = filter === 'internal' || filter === 'external' ? filter : '';
  const select = (month: string, day?: string, catalog = kind) => setParams({
    month, ...(day && { day }), ...(catalog && { kind: catalog }),
  }, { replace: true });

  const entries = (list.data ?? []).filter(e => !kind || kind === e.catalog_kind)
    .sort((a, b) => (a.starts_on ?? '').localeCompare(b.starts_on ?? '') || a.title.localeCompare(b.title, 'ru'));
  const dated = entries.filter(e => e.available && overlaps(e, days[0], days[days.length - 1]));
  const undated = entries.filter(e => e.available && !e.starts_on);
  const unavailable = entries.filter(e => !e.available);
  const shown = day ? dated.filter(e => overlaps(e, day)) : dated;

  return <div className="calendar">
    <header className="section-heading">
      <h1>Календарь</h1>
      <div className="actions">
        <select aria-label="Каталог" value={kind} onChange={e => select(month, day, e.target.value)}>
          <option value="">Все каталоги</option>
          {Object.entries(catalogNames).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
        <RefreshButton refresh={refreshCalendar} />
      </div>
    </header>
    {list.isPending && <p role="status">Загружаем календарь…</p>}
    {list.isError && <ReadError error={list.error} retry={() => list.refetch()} />}
    {list.data === null && <p>Календарь недоступен</p>}
    {list.data && <div className="calendar-layout">
      <section className="panel month">
        <div className="month-nav">
          <Button aria-label="Предыдущий месяц" icon={<ChevronLeft size={18} />} disabled={month === '0001-01'}
            onClick={() => select(adjacent(-1))} />
          <h2 aria-live="polite">{monthLabel.format(first)}</h2>
          <Button aria-label="Следующий месяц" icon={<ChevronRight size={18} />} disabled={month === '9999-12'}
            onClick={() => select(adjacent(1))} />
          <Button onClick={() => select(today.slice(0, 7), today)}>Сегодня</Button>
        </div>
        <div className="month-grid">
          {weekdays.map(d => <span key={d}>{d}</span>)}
          {days.map((date, index) => {
            const events = dated.filter(e => overlaps(e, date));
            return <button key={date} style={!index ? { gridColumnStart: offset + 1 } : undefined}
              aria-current={date === today ? 'date' : undefined} aria-pressed={day === date}
              aria-label={dayLabel.format(new Date(date)) + ', мероприятий ' + events.length}
              onClick={() => select(month, date === day ? undefined : date)}>
              <b>{index + 1}</b>
              <span>{events.slice(0, 3).map(e => <i key={e.id} className={e.catalog_kind} />)}
                {events.length > 3 && '+' + (events.length - 3)}</span>
            </button>;
          })}
        </div>
        <div className="calendar-key"><span><i className="internal" />ИТМО</span>
          <span><i className="external" />Внешние</span><span>Московское время</span></div>
      </section>
      <div className="calendar-lists">
        <section className="panel">
          <div className="panel-title"><h2>{day ? dayLabel.format(new Date(day)) : 'Планы на месяц'}</h2>
            <span>{shown.length}</span>
            {day && <Button type="link" onClick={() => select(month)}>Весь месяц</Button>}
          </div>
          {shown.length ? <Agenda entries={shown} /> : <div className="calendar-empty"><CalendarDays size={28} />
            <p>{day ? 'На этот день планов нет' : 'На этот месяц планов нет'}</p>
            <Link to="/catalogs">Найти мероприятие</Link></div>}
        </section>
        {!!undated.length && <section className="panel"><h2>Без даты</h2><Agenda entries={undated} /></section>}
        {!!unavailable.length && <section className="panel"><h2>Личная история</h2><Agenda entries={unavailable} /></section>}
      </div>
    </div>}
  </div>;
}
