import { Link, useNavigate } from 'react-router';
import axios from 'axios';
import { useState, type FormEvent } from 'react';
import { Alert, Button, Input } from 'antd';
import type { Card, Fields } from './catalogApi';
import { useCatalogChange } from './catalogApi';
import { assertCurrentSession, errorMessage } from './session';
import { catalogNames } from './labels';

export function CardForm({ initialCard, onClose, onReload }: {
  initialCard?: Card; onClose?: () => void; onReload?: () => void;
}) {
  const navigate = useNavigate();
  // The editable values and their precondition belong to the same read.
  const [card] = useState(initialCard);
  const mutation = useCatalogChange();
  const [start, setStart] = useState(card?.starts_on ?? '');
  const [end, setEnd] = useState(card?.ends_on ?? '');

  const conflict = card && axios.isAxiosError(mutation.error)
    && mutation.error.response?.headers['x-fttc-conflict'] === 'stale-version';

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const value = (name: string) => String(values.get(name) ?? '').trim();
    const catalog = value('catalog_kind');
    const fields: Fields = {
      title: value('title'),
      catalog_kind: catalog === 'external' || catalog === 'internal' ? catalog : null,
      source_url: value('source_url') || null,
      starts_on: start || null,
      ends_on: end || null,
    };
    mutation.mutate(card ? { action: 'save', id: card.id, version: card.version, fields } : { action: 'create', fields }, {
      onSuccess: result => {
        assertCurrentSession();
        if (onClose) onClose();
        else navigate(result ? '/catalogs/' + result.id : '/catalogs');
      },
    });
  }

  return <section className="panel editor">
    <h1>{card ? 'Редактирование карточки' : 'Новая карточка'}</h1>
    <form onSubmit={submit}>
      <label>Название<Input name="title" required maxLength={300} defaultValue={card?.title} /></label>
      <label>Каталог<select name="catalog_kind" defaultValue={card?.catalog_kind ?? ''} required={card?.published}>
        <option value="">Не указан</option>
        <option value="internal">{catalogNames.internal}</option>
        <option value="external">{catalogNames.external}</option>
      </select></label>
      <fieldset><legend>Дата или период</legend>
        <div className="date-inputs">
          <label>Начало<Input type="date" name="starts_on" value={start} onChange={event => setStart(event.target.value)} required={Boolean(end)} /></label>
          <label>Окончание<Input type="date" name="ends_on" value={end} onChange={event => setEnd(event.target.value)} min={start || undefined} /></label>
        </div>
        <p className="hint">Для одного дня укажите начало. Если дата неизвестна, оставьте оба поля пустыми.</p>
      </fieldset>
      <label>Ссылка на источник<Input type="url" name="source_url" placeholder="https://" pattern="https?://.+" defaultValue={card?.source_url ?? ''} required={card?.published} /></label>
      {conflict ? <Alert type="warning" role="alert" title="Карточка изменилась после открытия формы"
        description={<>
          <p>Ваши изменения остались в форме. Загрузка актуальной версии заменит поля сохранёнными значениями.</p>
          <div className="actions">
            <Link to={'/catalogs/' + card.id} target="_blank" rel="noopener noreferrer">Сравнить с сохранённой карточкой</Link>
            <Button onClick={onReload}>Загрузить актуальную версию</Button>
          </div>
        </>} />
        : mutation.isError && <Alert type="error" role="alert" title={errorMessage(mutation.error)} />}
      <div className="actions">
        <Button htmlType="submit" type="primary" loading={mutation.isPending}>
          {card ? 'Сохранить изменения' : 'Сохранить черновик'}
        </Button>
        {onClose ? <Button onClick={onClose} disabled={mutation.isPending}>Отмена</Button> : <Link to="/catalogs">К каталогу</Link>}
      </div>
    </form>
  </section>;
}
