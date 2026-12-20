import { useState } from 'react';
import { Alert } from 'antd';
import { ArrowLeft, ArrowRightLeft, ChevronDown } from 'lucide-react';
import { Link, useNavigate } from 'react-router';
import { type AnnualPlan, type PlanSummary, useComparison } from './planApi';
import { compareUrl, planUrl, yearName } from './planYears';
import { activityResult, trackSummaries } from './planResults';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import './planComparison.css';

export function ComparisonLink({ years, id }: { years: PlanSummary[]; id: string }) {
  // The library is ordered newest first and also contains legacy plans without a year.
  const annual = years.filter(p => p.start_year !== null && p.editable);
  const index = annual.findIndex(p => p.id === id);
  if (index < 0) return null;
  if (annual.length < 2) return <span className="empty">Сравнение появится, когда будет второй годовой ИПР.</span>;
  const older = annual[index + 1];
  return <Link className="compare-link" to={older ? compareUrl(id, older.id, id) : compareUrl(id, id, annual[index - 1].id)}>
    <ArrowRightLeft size={16} />Сравнить годы
  </Link>;
}

export function PlanComparison({ years, search }: { years: PlanSummary[]; search: string }) {
  const params = new URLSearchParams(search);
  function find(key: string) {
    const ids = params.getAll(key);
    return ids.length === 1 ? years.find(plan => plan.id === ids[0]) : undefined;
  }
  const origin = find('plan');
  const first = find('from');
  const second = find('to');
  return <section className="plan-comparison">
    <Link className="compare-link" to={origin ? planUrl(origin.id) : '/plans'}>
      <ArrowLeft size={16} />{origin ? 'Вернуться в ИПР ' + yearName(origin.start_year) : 'Мой ИПР'}
    </Link>
    <h1>Сравнение учебных лет</h1>
    {!origin || !first || !second ? <Alert type="warning" title="Нет доступа" description="Один из планов недоступен." />
      : <Comparison origin={origin.id} years={years} pair={[first, second]} />}
  </section>;
}

function Comparison({ origin, years, pair }: { origin: string; years: PlanSummary[]; pair: [PlanSummary, PlanSummary] }) {
  const navigate = useNavigate();
  const [first, second] = pair;
  const sortedYears = [...years].sort((a, b) => a.start_year! - b.start_year!);
  const query = useComparison(first, second);
  return <>
    <div className="year-controls">
      {pair.map((plan, index) => <label key={index}>
        {index === 0 ? 'Первый год' : 'Второй год'}
        <select value={plan.id} onChange={e => void navigate(index === 0
          ? compareUrl(origin, e.target.value, second.id) : compareUrl(origin, first.id, e.target.value))}>
          {sortedYears.map(p =>
            <option key={p.id} value={p.id} disabled={p.id === pair[1 - index].id}>{yearName(p.start_year)}</option>)}
        </select>
      </label>)}
      {query.isEnabled && <RefreshButton refresh={() => query.refetch()} pending={query.isFetching} />}
    </div>
    {!query.isEnabled ? <Alert type="warning" title="Выберите два разных учебных года" />
      : query.isError ? <ReadError error={query.error} retry={() => query.refetch()} />
      : query.isPending ? <p role="status">Загружаем оба плана…</p>
      : !query.data ? <Alert type="warning" title="Нет доступа" />
      : <Results key={first.id + second.id} plans={query.data} />}
  </>;
}

type Group = ReturnType<typeof trackSummaries>[number];
const metrics = ['В плане', 'С результатом', 'Без результата'];
const date = new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC' });

function Results({ plans }: { plans: AnnualPlan[] }) {
  const summaries = plans.map(plan => new Map(trackSummaries(plan).map(group => [group.code, group])));
  const codes = new Set(summaries.flatMap(groups => [...groups.keys()]));
  return <>
    <div className="year-goals">
      {plans.map(plan => <section className="panel" key={plan.id}>
        <h2>Цель · {yearName(plan.start_year)}</h2>
        <p className="comparison-goal">{plan.goal.trim() || 'Цель пока не указана'}</p>
      </section>)}
    </div>
    <section className="panel year-results">
      <h2>По трекам</h2>
      <p>Из количества за второй год вычитаем количество за первый. Нажмите на число, чтобы увидеть активности.</p>
      {[...codes].map(code => <Track key={code} plans={plans} groups={summaries.map(summary => summary.get(code))} />)}
    </section>
  </>;
}

function Track({ plans, groups }: { plans: AnnualPlan[]; groups: (Group | undefined)[] }) {
  const [expanded, setExpanded] = useState<string>();
  const name = [...new Set(groups.map(group => group?.name).filter(Boolean))].join(' → ');
  const entries = groups.map(group => group && [
    group.items, group.items.filter(activityResult), group.items.filter(item => !activityResult(item)),
  ]);
  const comparable = groups.every(Boolean);
  return <section className="year-track">
    <div className="year-row year-heading">
      <h3>{name}</h3>
      {plans.map((plan, i) => <span key={plan.id}>{yearName(plan.start_year)}
        {!groups[i] ? <small>Трек не выбран</small> : !groups[i].items.length && <small>Нет записей</small>}
      </span>)}
      <span>{comparable ? 'Изменение' : 'Без сравнения'}</span>
    </div>
    {metrics.map((metric, m) => {
      const delta = comparable ? entries[1]![m].length - entries[0]![m].length : null;
      return <div className="year-row" key={metric}>
        <span>{metric}</span>
        {plans.map((plan, i) => {
          const items = entries[i]?.[m];
          const key = plan.id + m;
          const year = yearName(plan.start_year);
          return <div key={key}>
            <small>{year}</small>
            {!items?.length ? <span>{items ? 0 : '—'}</span> :
              <button type="button" aria-label={`${name}, ${metric}, ${year} — ${items.length}`}
                aria-expanded={expanded === key} onClick={() => setExpanded(expanded === key ? undefined : key)}>
                {items.length}<ChevronDown size={14} />
              </button>}
            {expanded === key && !!items?.length && <ul>
              {items.map(item => <li key={item.id}>
                <Link to={planUrl(plan.id) + '#activity-' + item.id}>{item.title}</Link>
                <small>{item.source === 'manual' ? 'Вручную' : 'Каталог'} · {date.format(new Date(item.due_date))}</small>
                <span>{activityResult(item) ?? 'Без результата'}</span>
              </li>)}
            </ul>}
          </div>;
        })}
        <span className="year-delta">{delta === null ? '—' : delta > 0 ? '+' + delta : delta}</span>
      </div>;
    })}
  </section>;
}
