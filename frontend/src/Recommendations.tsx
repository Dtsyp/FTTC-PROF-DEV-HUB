import { Link } from 'react-router';
import { ArrowRight, CalendarDays, Compass } from 'lucide-react';
import { useQuery } from '@tanstack/react-query';
import axios from 'axios';
import { PlanningForm } from './Participation';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import { catalogNames, Period } from './labels';
import { readVisible } from './session';
import type { components } from './schema';
import './recommendations.css';

type Selection = components['schemas']['Selection'];
type Opportunity = components['schemas']['Opportunity'];
type Suggestion = components['schemas']['Suggestion'];

function Dates({ card }: { card: Suggestion }) {
  return <div className="suggestion-dates">
    <span><CalendarDays size={15} /> <Period card={card} /></span>
    {card.registration_until && <span>Регистрация по <Period card={{ starts_on: card.registration_until, ends_on: null }} /></span>}
  </div>;
}

export function Recommendations({ plan, owner, compact = false }: {
  plan: string; owner: string; compact?: boolean;
}) {
  const query = useQuery({
    queryKey: ['plans', 'detail', 'recommendations', owner, null, plan, compact],
    queryFn: ({ signal }) => readVisible<Selection>('/plans/' + encodeURIComponent(plan)
      + '/recommendations' + (compact ? '?compact=true' : ''), signal),
  });
  const result = query.data;
  const full = '/recommendations/' + plan;
  const title = 'Подборка по ИПР';
  return <section className="suggestions" aria-label={title}>
    <div className="section-heading">
      {compact ? <h2><Compass size={21} />{title}</h2> : <h1>{title}</h1>}
      <div className="actions">
        {compact ? <Link to={full}>Вся подборка <ArrowRight size={16} /></Link> : <Link to="/">На главную</Link>}
        <RefreshButton refresh={query.refetch} label="Обновить подборку" pending={query.isPending} />
      </div>
    </div>
    {query.isPending ? <p role="status">Подбираем возможности…</p>
      : query.isError ? <ReadError error={query.error} retry={query.refetch} />
      : !result ? <p role="alert">Подборка недоступна.</p>
      : !result.ready ? <p className="panel">Чтобы получить подборку, <Link to={'/plans?plan=' + plan}>выберите дополнительный трек в ИПР</Link>.</p>
      : !result.items.length ? <p className="panel">Подходящих возможностей пока нет. <Link to="/catalogs">Посмотреть каталоги</Link></p>
      : <>
        {!compact && <p className="selection-info">ИПР {result.start_year}/{result.start_year + 1} · Сначала совпадения по треку и цели, затем по треку, затем по цели. При равных основаниях учитываем ближайший срок.</p>}
        <ol className="suggestion-grid">{result.items.map(card =>
          <li className="panel suggestion" key={card.id}>
            <div className="suggestion-meta">
              <span data-kind={card.catalog_kind}>{catalogNames[card.catalog_kind]}</span>
              <span>Правило {card.rule}</span>
            </div>
            <h3>{card.title}</h3>
            <p>{card.reason}</p>
            <Dates card={card} />
            <Link to={'/catalogs/' + card.id + '?recommendation=' + result.run_id}
              aria-label={'Открыть и запланировать · ' + card.title}>Открыть и запланировать <ArrowRight size={16} /></Link>
          </li>)}</ol>
      </>}
  </section>;
}

export function RecommendedCard({ id, run, owner }: { id: string; run: string; owner: string }) {
  const query = useQuery({
    queryKey: ['plans', 'detail', 'recommendations', owner, id, run],
    queryFn: async ({ signal }) => {
      try {
        return await readVisible<Opportunity>('/recommendations/' + encodeURIComponent(run) + '/' + encodeURIComponent(id), signal);
      } catch (error) {
        if (axios.isAxiosError(error) && [409, 422].includes(error.response?.status ?? 0)) return null;
        throw error;
      }
    },
  });
  if (query.isPending) return <p role="status">Проверяем рекомендацию…</p>;
  if (query.isError) return <ReadError error={query.error} retry={query.refetch} />;
  const card = query.data;
  if (!card) return <section className="panel"><h1>Рекомендация устарела или недоступна</h1>
    <p><Link to="/">Вернуться на главную</Link></p></section>;
  return <>
    <nav className="breadcrumb"><Link to={'/recommendations/' + card.plan_id}>К подборке</Link> / {catalogNames[card.catalog_kind]}</nav>
    <section className="panel detail-header">
      <div className="meta-label">{card.card_type || catalogNames[card.catalog_kind]} · Правило {card.rule}</div>
      <h1>{card.title}</h1>
      <p>{card.reason}</p>
      <Dates card={card} />
      <a href={card.source_url} target="_blank" rel="noopener noreferrer">Источник и условия участия</a>
    </section>
    <section className="panel participation">
      <h2>{card.participation_id ? 'Запланировать снова' : 'Добавить в ИПР'}</h2>
      <p>Планирование в ИПР не регистрирует вас у организатора.</p>
      <PlanningForm cardId={id} cardVersion={card.version} recommendation={{ run, card }} />
    </section>
  </>;
}
