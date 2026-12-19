import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { Alert, Button, Input, Select, Tag } from 'antd';
import { RotateCcw, Search } from 'lucide-react';
import type { Card, List } from './catalogApi';
import { catalogNames, periodNames } from './labels';
import './catalogFilters.css';

const missing = 'none';
export const unspecified = 'Не указано';

function validDay(day: string) {
  if (!day) return true;
  if (!/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(day) || day.startsWith('0000')) return false;
  const value = new Date(day + 'T00:00:00Z');
  return Number.isFinite(value.getTime()) && value.toISOString().slice(0, 10) === day;
}

// Use the server's Moscow day groups and order. Calendar dates have no UTC offset.
export function catalogFilters(search: string, data: List, query: string) {
  const params = new URLSearchParams(search);
  const category = params.get('kind');
  const kind = category === 'internal' || category === 'external' ? category : null;
  const favorites = params.get('favorites') === 'true';
  const group = params.get('dates') ?? '';
  const dates = Object.hasOwn(periodNames, group) ? group as keyof typeof periodNames : '';
  const from = params.get('from') ?? '';
  const to = params.get('to') ?? '';
  const words = query.toLocaleLowerCase('ru').split(/\s+/).filter(Boolean);
  const types = [...new Set(params.getAll('type'))];
  const tracks = [...new Set(params.getAll('track'))];
  const error = !validDay(from) || !validDay(to) ? 'Проверьте даты начала и окончания периода.'
    : from && to && from > to ? 'Дата окончания не может быть раньше начала периода.'
    : dates === 'unknown' && (from || to) ? 'Для поиска без даты очистите границы периода.' : '';

  function matches(card: Card) {
    if (kind && card.catalog_kind !== kind) return false;
    if (favorites && !(card.published && card.favorite)) return false;
    if (dates && card.time_group !== dates) return false;
    if (from || to) {
      if (!card.starts_on) return false;
      if (from && (card.ends_on ?? card.starts_on) < from) return false;
      if (to && card.starts_on > to) return false;
    }
    if (types.length && !types.includes(card.card_type ?? missing)) return false;
    const labels = card.tracks.length ? card.tracks : [missing];
    if (tracks.length && !labels.some(code => tracks.includes(code))) return false;
    const title = card.title.toLocaleLowerCase('ru');
    return words.every(word => title.includes(word));
  }

  function url(changes: Record<string, string | string[]>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      next.delete(key);
      for (const item of [value].flat()) if (item) next.append(key, item);
    }
    return { search: next.toString() };
  }
  return { kind, favorites, dates, from, to, query, types, tracks, error, url,
    items: error ? [] : data.items.filter(matches) } as const;
}

type Filters = ReturnType<typeof catalogFilters>;

export function CatalogFilters({ filters, data, history }: {
  filters: Filters; data: List; history: ReturnType<typeof useCatalogHistory>;
}) {
  const { kind, favorites, dates, from, to, query, types, tracks, error, url } = filters;
  const navigate = useNavigate();
  const update = (changes: Parameters<Filters['url']>[0]) =>
    navigate(url(changes), { state: history.state });
  const typeOptions = data.types.map(label => ({ label, value: label }));
  const trackOptions = Object.entries(data.track_names).map(([value, label]) => ({ label, value }));
  const unknown = { label: unspecified, value: missing };
  const active = [
    kind && catalogNames[kind], favorites && 'Избранное', query.trim() && '«' + query.trim() + '»',
    dates && periodNames[dates], from && 'С ' + from.split('-').reverse().join('.'),
    to && 'По ' + to.split('-').reverse().join('.'),
    ...types.map(type => type === missing ? 'Тип не указан' : type),
    ...tracks.map(code => code === missing ? 'Трек не указан'
      : Object.hasOwn(data.track_names, code) ? data.track_names[code] : code),
  ].filter(Boolean);
  return <section className="panel discovery" aria-label="Фильтры каталога">
    <div className="discovery-fields">
      <label className="search-title">Поиск по названию
        <Input prefix={<Search size={17} />} placeholder="Одно или несколько слов" value={query}
          onChange={event => history.input(event.target.value)} onBlur={history.finishInput} allowClear />
      </label>
      <div className="facet"><span>Тип возможности</span>
        <Select mode="multiple" virtual={false} showSearch={{ optionFilterProp: 'label' }}
          aria-label="Тип возможности" placeholder="Все типы" allowClear
          options={[...typeOptions, unknown]} value={types} onChange={type => update({ type })} />
      </div>
      <div className="facet"><span>Треки</span>
        <Select mode="multiple" virtual={false} showSearch={{ optionFilterProp: 'label' }}
          aria-label="Треки" placeholder="Все треки" allowClear
          options={[...trackOptions, unknown]} value={tracks} onChange={track => update({ track })} />
      </div>
      <label className="date-group">Даты<select value={dates} onChange={event => {
        const dates = event.target.value;
        update(dates === 'unknown' ? { dates, from: '', to: '' } : { dates });
      }}>
        <option value="">Все даты</option>
        {Object.entries(periodNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>С даты<Input type="date" value={from} aria-invalid={!!error}
        onChange={event => update({ from: event.target.value, dates: dates === 'unknown' ? '' : dates })} /></label>
      <label>По дату включительно<Input type="date" value={to} aria-invalid={!!error}
        onChange={event => update({ to: event.target.value, dates: dates === 'unknown' ? '' : dates })} /></label>
    </div>
    {error && <Alert role="alert" type="error" title={error} />}
    {active.length > 0 && <div className="active-filters">
      <div className="tags" aria-label="Активные фильтры">{active.map((label, i) =>
        <Tag key={i} color="blue">{label}</Tag>)}</div>
      <Button type="link" icon={<RotateCcw size={15} />} onClick={() => navigate({ search: '' })}>Сбросить всё</Button>
    </div>}
  </section>;
}

// Workspace unmounts on a profile change. Neither URLs nor browser history store typed titles.
function createHistory() {
  return { searches: new Map<string, string>(), positions: new Map<string, number>() };
}

const HistoryContext = createContext<ReturnType<typeof createHistory> | null>(null);
export function CatalogHistory({ children }: { children: ReactNode }) {
  const [history] = useState(createHistory);
  return <HistoryContext.Provider value={history}>{children}</HistoryContext.Provider>;
}

function remember<T>(entries: Map<string, T>, key: string, value: T) {
  if (entries.size >= 100 && !entries.has(key)) entries.delete(entries.keys().next().value!);
  entries.set(key, value);
}

export function useCatalogHistory(ready: boolean) {
  const { key, state, search } = useLocation();
  const navigate = useNavigate();
  const { searches, positions } = useContext(HistoryContext)!;
  const typing = useRef<string | null>(null);
  const [query, setQuery] = useState(() => searches.get(state?.searchKey) ?? '');

  useLayoutEffect(() => {
    if (typing.current !== state?.searchKey) typing.current = null;
    setQuery(searches.get(state?.searchKey) ?? '');
  }, [key, state, searches]);

  useLayoutEffect(() => {
    if (!ready) return;
    const top = positions.get(key);
    if (top !== undefined) window.scrollTo(0, top);
    return () => remember(positions, key, window.scrollY);
  }, [key, ready, positions]);

  // Push once per edit, then update synchronously without racing router transitions.
  function input(value: string) {
    const searchKey = typing.current ?? crypto.randomUUID();
    remember(searches, searchKey, value);
    setQuery(value);
    if (!typing.current) navigate({ search }, { state: { searchKey } });
    typing.current = searchKey;
  }
  return { query, input, state, finishInput: () => { typing.current = null; } };
}
