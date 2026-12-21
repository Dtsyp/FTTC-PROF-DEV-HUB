import { useLayoutEffect, useRef } from 'react';
import { Link, useSearchParams } from 'react-router';
import { Alert, Tag } from 'antd';
import { CircleAlert, CircleCheck, Pencil } from 'lucide-react';
import { type Review, useReviewQueue } from './catalogApi';
import { catalogNames, kindText } from './labels';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import './catalogReview.css';

export const stateNames = {
  draft: 'Черновик', withdrawn: 'Снято с публикации', unknown: 'Не опубликовано', published: 'Опубликовано',
};

const kinds = { ...catalogNames, none: 'Каталог не указан' };
const states = { draft: stateNames.draft, withdrawn: stateNames.withdrawn, unknown: stateNames.unknown };
const readinessOptions = { blocked: 'Есть ошибки', ready: 'Можно публиковать' };

export function ReviewNotes({ review, version }: { review: Review; version: number }) {
  const blocked = review.blockers.length > 0;
  return <div className="review-notes">
    <div className="meta-label">Версия {version}{review.edited_by && <> · Последняя правка — {review.edited_by}</>}</div>
    {review.state !== 'published' && <div className={blocked ? 'blocked' : 'ready'}>
      {blocked ? <CircleAlert size={17} /> : <CircleCheck size={17} />}
      <strong>{blocked ? 'Публикация недоступна' : 'Можно публиковать'}</strong>
    </div>}
    {blocked && <ul>{review.blockers.map(reason => <li key={reason}>{reason}</li>)}</ul>}
    {review.warnings.length > 0 && <p>Рекомендуем заполнить {review.warnings.length === 1 ? 'поле' : 'поля'} «{review.warnings.join('», «')}».</p>}
  </div>;
}

export function CatalogReview() {
  const queue = useReviewQueue();
  const [params, setParams] = useSearchParams();
  // A second change may arrive before React Router renders the first one.
  const latest = useRef(params);
  useLayoutEffect(() => { latest.current = params; }, [params]);
  if (queue.isPending) return <p role="status">Загружаем очередь…</p>;
  const error = queue.isError && <ReadError error={queue.error} retry={() => queue.refetch()} />;
  if (!queue.data) return error || <Alert type="warning" role="alert" title="Очередь недоступна" />;

  function selected(name: string, choices: Record<string, string>) {
    const value = params.get(name) ?? '';
    return Object.hasOwn(choices, value) ? value : '';
  }
  const kind = selected('kind', kinds);
  const state = selected('state', states);
  const readiness = selected('readiness', readinessOptions);
  const items = queue.data.items.filter(card =>
    (!kind || (card.catalog_kind ?? 'none') === kind) && (!state || card.review.state === state)
    && (!readiness || (card.review.blockers.length ? 'blocked' : 'ready') === readiness));

  function filter(name: string, label: string, all: string, choices: Record<string, string>) {
    return <label>{label}<select value={selected(name, choices)} onChange={event => {
      const next = new URLSearchParams(latest.current);
      if (event.target.value) next.set(name, event.target.value);
      else next.delete(name);
      latest.current = next;
      setParams(next, { replace: true });
    }}>
      <option value="">{all}</option>
      {Object.entries(choices).map(([code, text]) => <option key={code} value={code}>{text}</option>)}
    </select></label>;
  }

  return <>
    <nav className="breadcrumb"><Link to="/catalogs">К каталогу</Link></nav>
    <div className="section-heading">
      <h1>Очередь проверки</h1>
      <div className="actions">
        <RefreshButton refresh={queue.refetch} />
        <Link className="primary-link" to="/catalogs/new">Создать карточку</Link>
      </div>
    </div>
    <section className="panel review-filters" aria-label="Фильтры очереди">
      {filter('kind', 'Каталог', 'Все каталоги', kinds)}
      {filter('state', 'Статус', 'Все статусы', states)}
      {filter('readiness', 'Готовность', 'Все карточки', readinessOptions)}
    </section>
    {error}
    <p className="count" aria-live="polite">Показано {items.length} из {queue.data.items.length}</p>
    <ul className="cards">{items.map(card => {
      const path = '/catalogs/' + card.id;
      const filters = params.size ? '?' + params : '';
      return <li className="panel review-card" key={card.id}>
        <div className="summary">
          <div className="tags">
            <Tag color={card.catalog_kind === 'external' ? 'volcano' : 'geekblue'}>{kindText(card)}</Tag>
            <Tag>{stateNames[card.review.state]}</Tag>
          </div>
          <h2><Link to={path} state={{ filters }}>{card.title.trim() || 'Без названия'}</Link></h2>
          <ReviewNotes review={card.review} version={card.version} />
        </div>
        <Link className="review-edit" to={path} state={{ edit: true, filters }}><Pencil size={15} />Исправить</Link>
      </li>;
    })}</ul>
    {!items.length && <div className="panel empty">{queue.data.items.length
      ? 'Карточек по выбранным условиям нет.' : 'В очереди пока нет карточек.'}</div>}
  </>;
}
