import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Button } from 'antd';
import { Lightbulb, RefreshCw } from 'lucide-react';
import type { components } from './schema';
import { offline, readVisible } from './session';
import './trackSuggestions.css';

type Schema = components['schemas'];
type Resource = 'achievements' | 'catalogs';

export function useTrackSuggestions(resource: Resource, id: string | undefined, kind: string,
  initialTitle: string, original: string[]) {
  const multi = resource === 'catalogs';
  const [title, setTitle] = useState(initialTitle);
  const [settled, setSettled] = useState(title);
  const [selected, setSelected] = useState(original);
  const [accepted, setAccepted] = useState<Schema['Acceptance']>();
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(title), 250);
    return () => window.clearTimeout(timer);
  }, [title]);

  const input: Schema['SuggestionInput'] = { object_id: id, kind, title };
  const query = useQuery({
    queryKey: [resource, 'track-suggestions', input],
    enabled: !offline && title === settled,
    queryFn: ({ signal }) => readVisible<Schema['SuggestionView']>(
      (multi ? '/catalog-cards' : '/achievements') + '/track-suggestions', signal, input),
  });
  const view = query.data;
  const changed = accepted && view && accepted.fingerprint !== view.key;
  const removed = original.some(code => !selected.includes(code));

  function manual(next: string[]) {
    setSelected(next);
    const codes = accepted?.codes.filter(code => next.includes(code));
    setAccepted(multi && codes?.length && accepted && original.every(code => next.includes(code))
      ? { ...accepted, codes } : undefined);
  }

  function accept(code: string, fingerprint: string) {
    setSelected(multi ? [...new Set([...selected, code])] : [code]);
    const previous = multi && accepted?.fingerprint === fingerprint ? accepted.codes : [];
    setAccepted({ codes: [...new Set([...previous, code])], fingerprint });
  }

  const panel = !offline && <div className="track-suggestions" aria-live="polite">
    <div className="suggestion-header">
      <Lightbulb size={18} aria-hidden />
      <strong>Подсказка трека</strong>
      {view && <span>Правило v{view.version}</span>}
      <Button type="text" size="small" aria-label="Пересчитать подсказку" title="Пересчитать подсказку"
        icon={<RefreshCw size={15} />} disabled={query.isPending || query.isFetching}
        onClick={() => query.refetch()} />
    </div>
    {query.isPending ? <p>Проверяем тип и название…</p>
      : query.isError ? <div className="actions">Подсказка недоступна. Можно выбрать трек вручную.
        <Button size="small" onClick={() => query.refetch()}>Повторить</Button></div>
      : view && (view.options.length ? view.options.map(option => {
        const applied = accepted?.codes.includes(option.code) && !changed;
        return <div key={option.code} className="suggestion-option">
          <div><strong>{option.name}</strong>
            {option.reasons.map(reason => <p key={reason}>{reason}</p>)}
          </div>
          {selected.includes(option.code) && !changed
            ? <strong>{applied ? 'Принято' : 'Уже выбран'}</strong>
            : <Button disabled={multi && removed} onClick={() => accept(option.code, view.key)}>
              {multi ? 'Добавить трек' : 'Принять'}
            </Button>}
        </div>;
      }) : <p>Нет точного совпадения. Выберите трек вручную.</p>)}
    {multi && removed && !!view?.options.length && <p>Вы сняли отметку. Сохраните ручной выбор или верните отметку, чтобы добавить подсказанный трек.</p>}
    {changed && <div className="actions">Подсказка изменилась. Выбранные треки сохранены в форме.
      <Button size="small" onClick={() => setAccepted(undefined)}>Оставить мой выбор</Button></div>}
  </div>;
  return { panel, setTitle, selected, manual, accepted, denied: view === null };
}
