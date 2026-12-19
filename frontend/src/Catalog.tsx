import { Link, useNavigate, useLocation } from 'react-router';
import { useState } from 'react';
import { Bookmark } from 'lucide-react';
import { Alert, Button, Input, Tag } from 'antd';
import { type Card, useCatalogCard, useCatalogChange, useCatalogList, useFavoriteChange } from './catalogApi';
import { ReviewNotes, stateNames } from './CatalogReview';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import { CardParticipation } from './Participation';
import { CardForm } from './CardForm';
import { catalogNames, kindText, periodNames, Period } from './labels';
import { errorMessage } from './session';

function sourceHost(url: string) {
  try { return new URL(url).hostname; }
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
  const params = new URLSearchParams(useLocation().search);
  const favorites = params.get('favorites') === 'true';
  const selectedCatalog = params.get('kind');
  const list = useCatalogList();
  const [search, setSearch] = useState('');
  const navigate = useNavigate();
  const dates = params.get('dates') ?? '';
  const time = Object.hasOwn(periodNames, dates) ? dates : '';
  if (list.isPending) return <p role="status">Загружаем каталог…</p>;
  const readError = list.isError && <ReadError error={list.error} retry={() => list.refetch()} />;
  if (list.isError && !list.data) return readError;
  if (!list.data || (favorites && !teacher)) return <Alert type="warning" role="alert" title="Раздел недоступен" />;

  const kind = selectedCatalog === 'internal' || selectedCatalog === 'external' ? selectedCatalog : null;
  function catalogUrl(category: string | null, period = time, saved = favorites) {
    const query = new URLSearchParams();
    if (saved) query.set('favorites', 'true');
    if (category) query.set('kind', category);
    if (period) query.set('dates', period);
    return '/catalogs' + (query.size ? '?' + query : '');
  }
  const title = kind ? catalogNames[kind] : 'Каталоги возможностей';
  const needle = search.toLocaleLowerCase('ru').trim();
  const items = list.data.items.filter(card => (!kind || card.catalog_kind === kind)
    && (!favorites || (card.published && card.favorite))
    && (!time || card.time_group === time) && card.title.toLocaleLowerCase('ru').includes(needle));

  return <>
    {readError}
    <div className="section-heading">
      <h1>{title}</h1>
      <div className="actions">
        <RefreshButton refresh={list.refetch} />
        {list.data.can_edit && <Link to="/catalogs/review">Очередь проверки</Link>}
        {list.data.can_edit && <Link className="primary-link" to="/catalogs/new">Создать карточку</Link>}
      </div>
    </div>
    <nav className="subnav"><Link aria-current={!kind ? "page" : undefined} to={catalogUrl(null)}>Все каталоги</Link>
      {Object.entries(catalogNames).map(([id, name]) => <Link key={id} aria-current={kind === id ? "page" : undefined} to={catalogUrl(id)}>{name}</Link>)}
      {teacher && <Button aria-pressed={favorites} type={favorites ? 'primary' : 'default'} icon={<Bookmark size={16} />}
        onClick={() => navigate(catalogUrl(kind, time, !favorites))}>Избранное</Button>}
    </nav>
    <section className="panel filter-panel" aria-label="Фильтры каталога">
      <label>Поиск по названию<Input placeholder="Название возможности или мероприятия" value={search} onChange={event => setSearch(event.target.value)} allowClear /></label>
      <label>Даты<select value={time} onChange={event => navigate(catalogUrl(kind, event.target.value), { replace: true })}>
        <option value="">Все даты</option>
        {Object.entries(periodNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
    </section>
    <p className="count" aria-live="polite">Найдено карточек · {items.length}</p>
    <ul className="cards">{items.map(card => <li className="panel list-card catalog-result" key={card.id}>
      <div className="summary">
        <div className="tags"><CatalogTag card={card} />
          {card.can_edit && <Tag color={card.published ? 'green' : 'default'}>{card.published ? 'Опубликовано' : 'Не опубликовано'}</Tag>}
        </div>
        <h2><Link to={'/catalogs/' + card.id}>{card.title.trim() || 'Без названия'}</Link></h2>
        {card.source_url && <div className="source-host">{sourceHost(card.source_url)}</div>}
      </div>
      <div className="date-summary"><span className="meta-label">{periodNames[card.time_group]}</span><strong><Period card={card} /></strong></div>
      {teacher && card.published && <FavoriteButton card={card} compact />}
    </li>)}</ul>
    {!items.length && <div className="panel empty">Карточек по выбранным условиям пока нет.</div>}
  </>;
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
  if (query.isError && !query.data) return readError;
  const card = query.data;
  if (!card) return <div className="panel"><h1>Карточка недоступна</h1><Link to="/catalogs">К каталогу</Link></div>;

  const external = card.catalog_kind === 'external';
  return <>
    {readError}
    <nav className="breadcrumb" aria-label="Расположение"><Link to="/catalogs">К каталогу</Link><span>/</span>{kindText(card)}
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
              disabled={!card.review || (!card.published && card.review.blockers.length > 0)}
              onClick={() => publication.mutate({ action: 'publish', id, version: card.version, publication: { published: !card.published } })}>
              {card.published ? 'Снять с публикации' : 'Опубликовать'}
            </Button>
          </>}
        </div>
        {publication.isError && <Alert role="alert" type="error" title={errorMessage(publication.error)} />}
      </section>
      <div className="detail-grid">
        <section className="panel detail-section"><h2>{external ? 'О мероприятии' : 'Когда и как'}</h2>
          <dl><dt>Дата или период</dt><dd><Period card={card} /></dd></dl>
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
