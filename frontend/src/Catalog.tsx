import { Link, useNavigate, useLocation } from 'react-router';
import { useState } from 'react';
import { Bookmark } from 'lucide-react';
import { Alert, Button, Tag } from 'antd';
import { type Card, useCatalogCard, useCatalogChange, useCatalogList, useFavoriteChange } from './catalogApi';
import { CatalogFilters, catalogFilters, unspecified, useCatalogHistory, useCatalogPosition } from './CatalogFilters';
import { ReviewNotes, stateNames } from './CatalogReview';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import { CardParticipation } from './Participation';
import { CardForm } from './CardForm';
import { catalogNames, kindText, periodNames, Period } from './labels';
import { errorMessage } from './session';

function sourceLabel(url: string) {
  try {
    const source = new URL(url);
    return source.host + (source.pathname === '/' ? '' : source.pathname);
  }
  catch { return 'Некорректная ссылка'; }
}

function CatalogTag({ card }: { card: Card }) {
  return <Tag color={card.catalog_kind === 'external' ? 'volcano' : 'geekblue'}>{kindText(card)}</Tag>;
}

function FavoriteButton({ card, compact = false }: { card: Card; compact?: boolean }) {
  const change = useFavoriteChange();
  const label = card.favorite ? 'Убрать из избранного' : 'Добавить в избранное';
  return <div className="bookmark">
    <Button aria-label={compact ? label + ' · ' + card.title : label} title={label} aria-pressed={card.favorite}
      disabled={change.isPending} aria-busy={change.isPending}
      icon={<Bookmark size={18} fill={card.favorite ? 'currentColor' : 'none'} />}
      onClick={() => change.mutate(card)}>{compact ? null : label}</Button>
    {change.isError && <span role="alert">{errorMessage(change.error)}</span>}
  </div>;
}

export function CatalogList({ teacher = false }: { teacher?: boolean }) {
  const location = useLocation();
  const navigate = useNavigate();
  const history = useCatalogHistory();
  const filters = catalogFilters(location.search, history.query);
  const { kind, favorites, url, request, error } = filters;
  const allowed = !favorites || teacher;
  const { list, options } = useCatalogList(request, allowed && !error);
  const data = list.data;
  useCatalogPosition(!!data && !error);
  if (!allowed || data === null) return <Alert type="warning" role="alert" title="Раздел недоступен" />;
  const readError = list.isError && <ReadError error={list.error} retry={() => list.refetch()} />;
  const title = kind ? catalogNames[kind] : 'Каталоги возможностей';

  return <>
    {readError}
    <div className="section-heading">
      <h1>{title}</h1>
      <div className="actions">
        {!error && <RefreshButton refresh={list.refetch} pending={list.isPending} />}
        {data?.can_edit && <Link to="/catalogs/review">Очередь проверки</Link>}
        {data?.can_edit && <Link className="primary-link" to="/catalogs/new">Создать карточку</Link>}
      </div>
    </div>
    <nav className="subnav"><Link aria-current={!kind ? "page" : undefined} state={history.state} to={url({ kind: '' })}>Все каталоги</Link>
      {Object.entries(catalogNames).map(([id, name]) => <Link key={id} aria-current={kind === id ? "page" : undefined} state={history.state} to={url({ kind: id })}>{name}</Link>)}
      {teacher && <Button aria-pressed={favorites} type={favorites ? 'primary' : 'default'} icon={<Bookmark size={16} />}
        onClick={() => navigate(url({ favorites: favorites ? '' : 'true' }), { state: history.state })}>Избранное</Button>}
    </nav>
    <CatalogFilters filters={filters} data={options} history={history} />
    {!error && list.isPending && <p className="count-pending" role="status">Ищем возможности…</p>}
    {!error && data && <>
      <p className="count" aria-live="polite">Найдено карточек · {data.total}</p>
      <ul className="cards">{data.items.map(card => <li className="panel list-card catalog-result" key={card.id}>
        <div className="summary">
          <div className="tags"><CatalogTag card={card} />
            <Tag>{card.card_type ?? unspecified}</Tag>
            {card.can_edit && <Tag color={card.published ? 'green' : 'default'}>{card.published ? 'Опубликовано' : 'Не опубликовано'}</Tag>}
          </div>
          <h2><Link to={'/catalogs/' + card.id} state={{ catalog: location.pathname, search: location.search }}>{card.title.trim() || 'Без названия'}</Link></h2>
          {card.tracks.length > 0 && <div className="source-host">{card.tracks.map(code => data.track_names[code]).join(' · ')}</div>}
          {card.source_url && <div className="source-host">{sourceLabel(card.source_url)}</div>}
        </div>
        <div className="date-summary"><span className="meta-label">{periodNames[card.time_group]}</span><strong><Period card={card} /></strong></div>
        {teacher && card.published && <FavoriteButton card={card} compact />}
      </li>)}</ul>
      {!data.total && <div className="panel empty">Карточек по выбранным условиям пока нет.</div>}
    </>}
  </>;
}

function BackToCatalog() {
  const { state } = useLocation();
  const navigate = useNavigate();
  const fromList = state?.catalog === '/catalogs' || state?.catalog === '/';
  const target = fromList ? { pathname: state.catalog, search: state.search } : '/catalogs';
  return <Link to={target} onClick={event => {
    if (fromList && event.button === 0 && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      navigate(-1);
    }
  }}>К каталогу</Link>;
}

export function CatalogDetail({ id, teacher }: { id: string; teacher: boolean }) {
  const query = useCatalogCard(id);
  const publication = useCatalogChange();
  const location = useLocation();
  const [editing, setEditing] = useState(location.state?.edit === true);
  const queue = '/catalogs/review' + (location.state?.filters ?? '');
  const [formRevision, setFormRevision] = useState(0);
  if (query.isPending) return <p role="status">Загружаем карточку…</p>;
  const readError = query.isError && <ReadError error={query.error} retry={() => query.refetch()} />;
  if (query.isError && !query.data) return <><BackToCatalog />{readError}</>;
  const card = query.data;
  if (!card) return <div className="panel"><h1>Карточка недоступна</h1><BackToCatalog /></div>;

  const external = card.catalog_kind === 'external';
  return <>
    {readError}
    <nav className="breadcrumb" aria-label="Расположение"><BackToCatalog /><span>/</span>{kindText(card)}
      {card.can_edit && <><span>/</span><Link to={queue}>Очередь проверки</Link></>}
    </nav>
    {editing && card.can_edit ? <CardForm key={formRevision} initialCard={card}
      onClose={() => setEditing(false)}
      onReload={async () => {
        const latest = await query.refetch();
        if (latest.isSuccess && latest.data?.can_edit) setFormRevision(n => n + 1);
      }} /> : <>
      <section className="panel detail-header">
        <div className="tags"><CatalogTag card={card} />
          {card.can_edit && <Tag color={card.published ? 'green' : 'default'}>{card.published ? 'Опубликовано' : stateNames[card.review?.state ?? 'unknown']}</Tag>}
        </div>
        <h1>{card.title.trim() || 'Без названия'}</h1>
        {card.review && <ReviewNotes review={card.review} version={card.version} />}
        <div className="actions">
          {teacher && card.published && <FavoriteButton card={card} />}
          <RefreshButton refresh={query.refetch} />
          {card.can_edit && <>
            <Button onClick={() => setEditing(true)} disabled={publication.isPending || !card.review}>Редактировать</Button>
            <Button aria-label={card.published ? 'Снять с публикации' : 'Опубликовать'}
              type={card.published ? 'default' : 'primary'} loading={publication.isPending}
              disabled={publication.isPending || !card.review || (!card.published && card.review.blockers.length > 0)}
              onClick={() => publication.mutate({ action: 'publish', id, version: card.version, publication: { published: !card.published } })}>
              {card.published ? 'Снять с публикации' : 'Опубликовать'}
            </Button>
          </>}
        </div>
        {publication.isError && <Alert role="alert" type="error" title={errorMessage(publication.error)} />}
      </section>
      <div className="detail-grid">
        <section className="panel detail-section"><h2>{external ? 'О мероприятии' : 'Когда и как'}</h2>
          <dl>
            <dt>Дата или период</dt><dd><Period card={card} /></dd>
            {card.venue && <><dt>Площадка</dt><dd>{card.venue}</dd></>}
            {card.event_format && <><dt>Формат</dt><dd>{card.event_format}</dd></>}
            {card.registration_until && <><dt>Регистрация по (МСК)</dt>
              <dd><Period card={{ starts_on: card.registration_until, ends_on: null }} /></dd></>}
            <dt>Тип возможности</dt><dd>{card.card_type ?? unspecified}</dd>
            <dt>Треки</dt><dd>{card.tracks.map(code => card.track_names[code]).join(', ') || unspecified}</dd>
          </dl>
        </section>
        <section className="panel detail-section"><h2>Источник</h2>
          <dl><dt>Ссылка на источник</dt><dd>{card.source_url
            ? <a href={card.source_url} target="_blank" rel="noopener noreferrer">{card.source_url}</a>
            : 'Не указан'}</dd></dl>
        </section>
      </div>
      {teacher && card.published && <CardParticipation card={card} />}
    </>}
  </>;
}
