import { useEffect, useState, type FormEvent } from 'react';
import { Alert, Button, Checkbox, Input, Tag } from 'antd';
import { ArrowRight, NotebookPen } from 'lucide-react';
import { Link } from 'react-router';
import { useMutation } from '@tanstack/react-query';
import axios from 'axios';
import { http, errorMessage, queryClient } from './session';
import { usePlan, usePlanChange, refreshPlans, signalPlanChange } from './planApi';
import { useOutcomeRead, usePrivateView } from './outcomeApi';
import { LineView, outcomeDate } from './Outcomes';
import { planUrl, yearName } from './planYears';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import type { components } from './schema';
import './planDrafts.css';

type Schema = components['schemas'];
type Draft = Schema['PlanDraft'];
type Line = Schema['DraftSuggestion'];
type Activity = Schema['Activity'];
type Command = { action: 'note'; body: Schema['DraftNote'] } | { action: 'apply'; body: Schema['Adoption'] };
const path = '/plan-drafts';
const url = (draft: Schema['DraftLink']) => '/plans?draft=' + draft.id;

export function DraftLinks({ profile, plan }: { profile: string; plan?: string }) {
  const query = useOutcomeRead<Schema['DraftLink'][]>(profile, path, 30000);
  const visible = usePrivateView(profile, path);
  if (!visible || query.isError || !query.data?.length) return null;
  return <div className="draft-links">
    {query.data.map(d => <Link key={d.id} to={url(d)}>
      <NotebookPen size={17} />{d.plan_id === plan && d.available
        ? 'Из рекомендаций' : 'Черновик ИПР · ' + yearName(d.start_year)}
    </Link>)}
  </div>;
}

const fields = { text: 'текст', reason: 'основание', track: 'трек', due_date: 'срок',
  status: 'статус', card_id: 'ссылка', responsible: 'ответственный', withdrawn: 'отзыв' };

function differences(previous: Draft, next: Draft) {
  const changes = new Set<string>();
  if (previous.plan_version !== next.plan_version) changes.add('годовой план');
  if (previous.revision !== next.revision) changes.add('личная заметка');
  const rows = new Map(previous.lines.map(l => [l.line_id, l]));
  for (const line of next.lines) {
    const old = rows.get(line.line_id);
    if (!old) { changes.add('новая рекомендация'); continue; }
    rows.delete(line.line_id);
    if (old.release_id !== line.release_id) changes.add('редакция');
    if (line.revision !== old.revision) changes.add('состояние публикации');
    for (const field of Object.keys(fields) as (keyof typeof fields)[]) {
      if (line[field] !== old[field]) changes.add(line[field] == null ? 'доступные поля' : fields[field]);
    }
  }
  if (rows.size) changes.add('состав рекомендаций');
  return [...changes].join(', ');
}

const emptyActivity = (): Activity => ({ title: '', track: '', kind: 'training', due_date: '' });

export function DraftPage({ profile, id }: { profile: string; id: string }) {
  const endpoint = path + '/' + encodeURIComponent(id);
  const query = useOutcomeRead<Draft>(profile, endpoint);
  const visible = usePrivateView(profile, endpoint);
  const draft = query.data;
  const plan = usePlan(draft?.plan_id ?? '');
  const create = usePlanChange('');
  const [note, setNote] = useState<Schema['DraftNote']>();
  const [inputs, setInputs] = useState<Record<string, Activity>>({});
  const [selected, setSelected] = useState<string[]>([]);
  const [changes, setChanges] = useState('');
  const [reselect, setReselect] = useState(false);
  const [message, setMessage] = useState('');
  const [previous, setPrevious] = useState(draft);
  const [ownUpdate, setOwnUpdate] = useState<Command['action']>();
  const command = useMutation({
    gcTime: 0,
    mutationFn: async ({ action, body }: Command) => {
      await http.request({ method: action === 'note' ? 'put' : 'post', url: path + '/' + id + '/' + action,
        data: body, headers: { 'X-FTTC-Action': 'edit' } });
    },
    onSuccess: async (_, { action }) => {
      setOwnUpdate(action);
      if (action === 'apply') {
        signalPlanChange();
        await refreshPlans('add');
        setSelected([]);
        setInputs({});
        setMessage('Выбор сохранён в ИПР');
        setPrevious(queryClient.getQueryData<Draft>(['outcomes', profile, endpoint]));
        setChanges('');
      } else {
        const { data: latest } = await query.refetch();
        setNote(undefined);
        // Saving a note acknowledges only that note, never a concurrent publication.
        const diff = draft && latest && differences({ ...draft, revision: latest.revision }, latest);
        if (diff) {
          setSelected([]);
          setReselect(selected.length > 0);
          setChanges(diff);
          setMessage('');
        } else {
          setMessage('Заметка сохранена');
        }
        setPrevious(latest);
      }
      setOwnUpdate(undefined);
    },
    onError: async error => {
      const code = axios.isAxiosError(error) ? error.response?.status : undefined;
      if (code === 403 || code === 404) {
        await queryClient.resetQueries({ queryKey: ['outcomes', profile, endpoint] });
      } else {
        await query.refetch();
        if (draft?.plan_id) await plan.refetch();
      }
    },
  });
  // Retain only independent edits across a source change. Never display old
  // protected values in the comparison, including during the render of a GET.
  if (previous !== draft) {
    setPrevious(draft);
    if (!draft) {
      setInputs({}); setSelected([]); setNote(undefined); setChanges('');
    } else if (previous) {
      const diff = differences(previous, draft);
      if (diff && !(ownUpdate === 'note' && diff === 'личная заметка')) {
        setSelected([]);
        if (ownUpdate !== 'apply' && !create.isPending) {
          setReselect(selected.length > 0);
          setChanges(diff);
          setMessage('');
        }
      }
    }
  }
  useEffect(() => {
    if (draft?.plan_id) void queryClient.invalidateQueries({ queryKey: ['plans', 'detail', draft.plan_id] });
  }, [draft?.plan_version, draft?.plan_id]);
  const back = <nav className="breadcrumb"><Link to="/plans">Мой ИПР</Link></nav>;
  if (!visible || query.isPending) return <p role="status">Проверяем доступ…</p>;
  if (query.isError) return <>{back}<ReadError error={query.error} retry={() => query.refetch()} /></>;
  if (!draft) return <>{back}<Alert type="warning" title="Черновик недоступен" /></>;
  const year = yearName(draft.start_year);
  const linked = draft.plan_id ? planUrl(draft.plan_id) : '';
  const tracks = !plan.isError && plan.data?.editable ? plan.data.tracks.filter(t => t.selected) : [];
  const ready = !!linked && tracks.some(t => t.code !== 'learning');
  const lines = draft.lines.filter(l => selected.includes(l.line_id) && !l.withdrawn && !l.confirmed);
  const busy = command.isPending || create.isPending;
  const staleNote = note && note.revision !== draft.revision;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready || busy || !draft?.plan_id || !draft.plan_version || !lines.length) return;
    setMessage('');
    command.mutate({ action: 'apply', body: {
      plan_id: draft.plan_id, start_year: draft.start_year, plan_version: draft.plan_version, revision: draft.revision,
      choices: lines.map(({ line_id, release_id, revision, activity_id }) => ({
        line_id, release_id, revision, activity: activity_id ? null : inputs[line_id],
      })),
    } });
  }

  return <section className="plan-draft">
    {back}
    <header className="section-heading">
      <h1>Черновик ИПР · {year}</h1>
      <RefreshButton refresh={query.refetch} label="Обновить черновик" />
    </header>
    <section className="panel draft-intro">
      <div>
        <h2>Рекомендации после встреч</h2>
        <p>{!linked ? 'Годовой план ещё не создан. Рекомендации уже можно изучить.' :
          ready ? 'Выберите, что взять в план. Цель и существующие активности сохранятся.' :
          'Чтобы добавить активности, сначала выберите дополнительный трек в ИПР.'}</p>
      </div>
      {linked ? <Link to={linked}>Открыть ИПР · {year} <ArrowRight size={16} /></Link> :
        <Button type="primary" loading={create.isPending} disabled={busy}
          onClick={() => create.mutate({ action: 'create', body: { start_year: draft.start_year } })}>
          Создать ИПР на {year}</Button>}
      {create.isError && <Alert type="error" title={errorMessage(create.error)} />}
      {plan.isError && <ReadError error={plan.error} retry={() => plan.refetch()} />}
    </section>
    <div className="panel draft-note">
      <label>Личная заметка к черновику<Input.TextArea maxLength={2000} rows={2}
        value={note?.note ?? draft.note} disabled={busy} placeholder="Что хочется освоить в следующем году?"
        onChange={e => setNote({ revision: note?.revision ?? draft.revision, note: e.target.value })} /></label>
      {staleNote && <Alert type="warning" title="Заметка изменена в другой вкладке" description={draft.note} />}
      {note && <div className="actions">
        <Button disabled={busy || staleNote} onClick={() => command.mutate({ action: 'note', body: note })}>Сохранить заметку</Button>
        <Button disabled={busy} onClick={() => setNote(undefined)}>Оставить сохранённую</Button>
      </div>}
    </div>
    {changes && <Alert type={reselect ? 'warning' : 'info'} role="alert"
      title={reselect ? 'Проверьте изменения и повторите выбор' : 'Черновик обновлён'}
      description={'Изменения — ' + changes + '. Показаны только доступные сейчас значения.'} />}
    {!draft.lines.length && <p>Доступных рекомендаций нет. Ваша заметка сохранена.</p>}
    <form onSubmit={submit} className="draft-list">
      {draft.lines.map((line, i) => {
        const key = line.line_id;
        const checked = selected.includes(key);
        const activity = inputs[key] ?? emptyActivity();
        const edit = (patch: Partial<Activity>) => setInputs({ ...inputs, [key]: { ...activity, ...patch } });
        const own = plan.data?.activities.find(a => a.id === line.activity_id);
        return <section className="panel draft-line" key={key}>
          <div className="actions">
            <Link to={'/outcomes/' + line.release_id}>Встреча · {outcomeDate(line.meeting_date)}</Link>
            <Tag>Версия {line.version}</Tag>
            {line.confirmed && <Tag color="green">В плане</Tag>}
          </div>
          <LineView line={line} withdrawn={line.withdrawn} />
          {own && <p>Ваша активность · <b>{own.title}</b></p>}
          {line.activity_id && !line.confirmed && !line.withdrawn &&
            <p>Рекомендация изменилась. Можно подтвердить новую версию или оставить свою активность без изменений.</p>}
          {ready && !line.withdrawn && !line.confirmed && <Checkbox checked={checked}
            disabled={busy || (!checked && selected.length >= 30)} onChange={e => {
              if (!inputs[key]) edit({});
              setSelected(e.target.checked ? [...selected, key] : selected.filter(k => k !== key));
              setMessage(''); command.reset();
            }}>{line.activity_id ? 'Подтвердить новую версию' : 'Взять в план'} · {i + 1}</Checkbox>}
          {checked && !line.activity_id && ready && <fieldset className="draft-fields" disabled={busy}>
            <legend>Ваша активность в ИПР</legend>
            <p>Опишите задачу своими словами. Не копируйте закрытые сведения. Ваш текст останется в ИПР после отзыва и будет виден назначенному руководителю.</p>
            <label>Моё название<Input required maxLength={300} value={activity.title}
              onChange={e => edit({ title: e.target.value })} /></label>
            <label>Трек<select required value={activity.track} onChange={e => edit({ track: e.target.value })}>
              <option value="">Выберите трек</option>
              {tracks.filter(t => t.active !== false).map(t => <option key={t.code} value={t.code}>{t.name}</option>)}
            </select></label>
            <label>Вид активности<select value={activity.kind} onChange={e => edit({ kind: e.target.value as Activity['kind'] })}>
              <option value="training">Обучение</option><option value="event">Мероприятие</option>
              <option value="project">Работа над проектом</option>
            </select></label>
            <label>Мой срок<Input type="date" required value={activity.due_date} onChange={e => edit({ due_date: e.target.value })} /></label>
          </fieldset>}
        </section>;
      })}
      {ready && lines.length > 0 && <div className="draft-confirm panel">
        <label>Целевой год<select required defaultValue="" key={linked}>
          <option value="">Подтвердите год</option><option value={draft.plan_id!}>{year}</option></select></label>
        <Button type="primary" htmlType="submit" loading={command.isPending} disabled={busy}>Сохранить выбор · {lines.length}</Button>
      </div>}
    </form>
    {command.isError && <Alert type="error" role="alert" title={errorMessage(command.error)} />}
    {message && <Alert role="status" type="success" title={message} />}
  </section>;
}
