import { type ReactNode, useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Tag } from 'antd';
import { errorMessage, queryClient } from './session';
import { authorPath, useOutcomeCommand, useOutcomeRead, type Line, type Workspace, type Release, type ReleaseRecord, type Mask, type SharedField } from './outcomeApi';
import { transferLabels, LineView, kinds, statuses, outcomeDate } from './Outcomes';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';

const blank = (): Line => ({ kind: 'agreement', text: '', responsible: 'employee', due_date: '', status: 'open' });
const options = (values: Record<string, string>) => Object.entries(values).map(([key, value]) =>
  <option key={key} value={key}>{value}</option>);

function RowFields({ line, data, update }: { line: Line; data: Workspace; update: (patch: Partial<Line>) => void }) {
  return <div className="outcome-fields">
    <label>Вид<select value={line.kind} onChange={e => update({ kind: e.target.value as Line['kind'] })}>
      {options(kinds)}</select></label>
    <label>Ответственный<select value={line.responsible}
      onChange={e => update({ responsible: e.target.value as Line['responsible'] })}>
      <option value="employee">Преподаватель</option><option value="author">Руководитель</option></select></label>
    <label>Срок<Input type="date" required value={line.due_date} onChange={e => update({ due_date: e.target.value })} /></label>
    <label>Статус<select value={line.status} onChange={e => update({ status: e.target.value as Line['status'] })}>
      {options(statuses)}</select></label>
    <label className="wide">Текст<Input.TextArea rows={2} required maxLength={4000} value={line.text}
      onChange={e => update({ text: e.target.value })} /></label>
    <label className="wide">Основание{line.kind === 'agreement' && ' (по желанию)'}
      <Input.TextArea rows={2} maxLength={4000} required={line.kind === 'recommendation'} value={line.reason ?? ''}
        onChange={e => update({ reason: e.target.value || null })} /></label>
    <label>Трек<select value={line.track ?? ''} onChange={e => update({ track: e.target.value || null })}>
      <option value="">Без трека</option>{Object.entries(data.tracks).map(([code, name]) =>
        !data.archived_tracks.includes(code) || code === line.track
          ? <option key={code} value={code}>{name}{data.archived_tracks.includes(code) && ' · в архиве'}</option>
          : null)}</select></label>
    <label>Возможность<select value={line.card_id ?? ''} onChange={e => update({ card_id: e.target.value || null })}>
      <option value="">Без ссылки</option>
      {line.card_id && !data.cards[line.card_id] && <option value={line.card_id} disabled>Карточка недоступна</option>}
      {options(data.cards)}</select></label>
  </div>;
}

const labels: Record<SharedField, string> = { responsible: 'Ответственный', due_date: 'Срок',
  status: 'Статус', track: 'Трек', reason: 'Основание', card_id: 'Ссылка на возможность' };

function masked(line: Line, data: Workspace, allowed: SharedField[]) {
  const values = display(line, data);
  return { kind: line.kind, text: line.text, ...Object.fromEntries(allowed.map(key => [key, values[key]])) };
}

function display(line: Line, data: Workspace): Line {
  return { ...line, track: line.track && data.tracks[line.track],
    card_id: line.card_id && data.cards[line.card_id] ? line.card_id : null };
}

type Command = ReturnType<typeof useOutcomeCommand>;

function LiveRelease({ release, data, command }: { release: Release; data: Workspace; command: Command }) {
  const visible = release.selected.filter(i => !release.hidden.includes(i));
  return <section className="panel outcome">
    <div className="actions"><h2>Опубликовано · версия {release.version}</h2>
      <Tag color={visible.length ? 'green' : 'default'}>{visible.length ? 'Доступно сотруднику' : 'Доступ снят'}</Tag></div>
    <p className="hint">Учебный год {release.target_year}/{release.target_year + 1}</p>
    <div className="actions">
      <span>{transferLabels[release.transfer_status]}</span>
      {['error', 'pending'].includes(release.transfer_status) && visible.some(i =>
        release.lines[i].kind === 'recommendation' && !release.withdrawn.includes(i)) && <Button loading={command.isPending}
        onClick={() => command.mutate({ action: 'retry', body: { release_id: release.id, revision: release.revision } })}>
        Повторить передачу</Button>}
    </div>
    {visible.map(i => {
      const line = release.lines[i];
      const allowed = release.fields[i].filter(name => !release.removed[i]?.includes(name));
      const current = allowed.filter(name => name !== 'card_id' ||
        (line.card_id && data.card_versions[line.card_id] === release.card_versions[i]));
      const withdrawn = release.withdrawn.includes(i);
      const body = { release_id: release.id, revision: release.revision, line: i };
      return <div key={i} className="outcome">
        <LineView line={masked(line, data, current)} withdrawn={withdrawn} />
        {allowed.length > 0 && <details><summary>Управлять доступом к полям</summary>
          <div className="actions">{allowed.map(field => <Button key={field} disabled={command.isPending}
            onClick={() => command.mutate({ action: 'hide', body: { ...body, field } })}>
            Скрыть · {labels[field]}</Button>)}</div>
        </details>}
        <div className="actions">
          {line.kind === 'recommendation' && !withdrawn && <Button disabled={command.isPending}
            onClick={() => command.mutate({ action: 'withdraw', body })}>Отозвать рекомендацию</Button>}
          <Button danger disabled={command.isPending}
            onClick={() => command.mutate({ action: 'hide', body })}>Скрыть от сотрудника</Button>
        </div>
      </div>;
    })}
    {!!visible.length && <>
      <p className="hint">При отзыве рекомендация останется видимой с пометкой. После изменения итогов потребуется новое ознакомление.</p>
      <b>{release.acknowledged ? 'Сотрудник ознакомился' : 'Ознакомление пока не подтверждено'}</b>
      {release.feedback && <div><b>Отклик сотрудника</b><p>{release.feedback}</p></div>}
    </>}
  </section>;
}

type Editing = { version: number; lines: Line[] };

function DraftForm({ data, command, close, draft, setLines }: {
  data: Workspace; command: Command; close: () => void; draft: Editing; setLines: (lines: Line[]) => void;
}) {
  const { version, lines } = draft;
  const stale = version !== data.version;
  return <form className="panel outcome" onSubmit={event => {
    event.preventDefault();
    if (!stale) command.mutate({ action: 'draft', body: { version, lines } }, { onSuccess: close });
  }}>
    <h2>Черновик итогов</h2>
    <p className="hint">Сотрудник увидит только выбранные строки после публикации.</p>
    {lines.map((line, i) => <fieldset key={i} disabled={command.isPending}>
      <legend>Строка {i + 1}</legend>
      <RowFields line={line} data={data} update={patch =>
        setLines(lines.map((old, j) => i === j ? { ...old, ...patch } : old))} />
      {lines.length > 1 && <Button type="link" danger disabled={command.isPending}
        onClick={() => setLines(lines.filter((_, j) => j !== i))}>Удалить строку</Button>}
    </fieldset>)}
    {stale && <Alert type="warning" title="Есть новая версия. Закройте форму, чтобы перейти к ней." />}
    <div className="actions">
      <Button disabled={command.isPending || lines.length >= 30} onClick={() => setLines([...lines, blank()])}>Добавить строку</Button>
      <Button type="primary" htmlType="submit" disabled={stale} loading={command.isPending}>Сохранить черновик</Button>
      <Button disabled={command.isPending} onClick={close}>Закрыть</Button>
    </div>
  </form>;
}

type Choice = { key: string; yearText: string; fields: Mask; preview?: Record<string, number> };

const choiceKey = (data: Workspace) => [data.version, data.release?.id, data.release?.revision].join('/');

function Selection({ data, command, edit, year, meetingDate, choice, updateChoice }: {
  data: Workspace; command: Command; edit: () => void; year: number | null;
  meetingDate: string | null; choice?: Choice; updateChoice: (choice: Choice) => void;
}) {
  const key = choiceKey(data);
  const current: Choice = choice?.key === key ? choice : {
    key, fields: {}, yearText: String(data.release?.target_year ?? (year && data.lines.some(l => l.kind === 'recommendation') ? year + 1 : year) ?? ''),
  };
  const { fields, yearText, preview } = current;
  const setFields = (next: Mask) => updateChoice({ ...current, fields: next });
  const setPreview = (next?: Record<string, number>) => updateChoice({ ...current, preview: next });
  const selected = Object.keys(fields).map(Number);
  const target = Number(yearText);
  const versions = Object.fromEntries(selected.filter(i => fields[i].includes('card_id'))
    .map(i => [i, data.card_versions[data.lines[i].card_id!]]));
  const unavailable = Object.values(versions).some(v => !v);
  const stale = preview && Object.keys(versions).some(i => preview[i] !== versions[i]);
  const valid = Number.isInteger(target) && target >= 1000 && target <= 9998;
  return <section className="panel outcome">
    <h2>{preview ? 'Как увидит сотрудник' : 'Черновик · версия ' + data.version}</h2>
    {preview && meetingDate && <b>Встреча · {outcomeDate(meetingDate)}</b>}
    {preview ? <p className="hint">Учебный год {target}/{target + 1}</p> : <>
      <label className="outcome-year">Начало целевого учебного года
        <Input type="number" min={1000} max={9998} value={yearText} onChange={e => updateChoice({ ...current, yearText: e.target.value })} />
      </label>
      <p className="hint">Выберите строки. Сотрудник увидит вид, текст и только отмеченные вами дополнительные поля.</p>
    </>}
    {data.lines.map((line, i) => {
      const checked = !!fields[i];
      if (preview && !checked) return null;
      const available = (Object.keys(labels) as SharedField[]).filter(name => line[name] != null);
      const update = (names: SharedField[]) => setFields({ ...fields, [i]: names });
      return <div key={i} className="outcome">
        {!preview && <Checkbox checked={checked} onChange={() => {
          if (!checked) update([]);
          else { const next = { ...fields }; delete next[i]; setFields(next); }
        }}>Включить строку {i + 1}</Checkbox>}
        <LineView line={preview ? masked(line, data, fields[i]) : display(line, data)} />
        {!preview && checked && <div className="outcome-mask">
          {available.map(name => <Checkbox key={name} checked={fields[i].includes(name)}
            onChange={e => update(e.target.checked ? [...fields[i], name] : fields[i].filter(f => f !== name))}>
            {labels[name]}</Checkbox>)}
          <Button type="link" onClick={() => update(available)}>Открыть все поля</Button>
        </div>}
      </div>;
    })}
    {selected.some(i => data.lines[i].kind === 'recommendation') && (year && target === year + 1 ?
      <p className="hint">После публикации рекомендации попадут в черновик ИПР на {target}/{target + 1}. Действующий план сохранится.</p> :
      <Alert type="warning" title="Для черновика нужен следующий учебный год. Итоги опубликуются без переноса." />)}
    {unavailable && <Alert type="warning" title="Карточка недоступна. Снимите отметку со ссылки или выберите другую строку." />}
    {stale && <Alert type="warning" title="Карточка изменилась. Вернитесь к выбору полей и проверьте ссылку." />}
    {preview && data.release && <Alert type="warning" title="Новая публикация заменит прежние итоги этой встречи." />}
    <div className="actions">{preview ? <>
      <Button disabled={command.isPending} onClick={() => setPreview(undefined)}>Изменить выбор</Button>
      <Button type="primary" disabled={unavailable || stale} loading={command.isPending}
        onClick={() => command.mutate({ action: 'publish', body: { version: data.version, selected, fields,
          target_year: target, card_versions: preview,
          previous_release: data.release?.id, previous_revision: data.release?.revision } })}>
        Опубликовать выбранное</Button>
    </> : <>
      <Button onClick={edit}>Редактировать</Button>
      <Button type="primary" disabled={!selected.length || unavailable || !valid}
        onClick={() => setPreview(versions)}>Предпросмотр</Button>
    </>}</div>
  </section>;
}

function Audit({ profile, path }: { profile: string; path: string }) {
  const history = useOutcomeRead<ReleaseRecord[]>(profile, path + '/history');
  if (history.isError) return <ReadError error={history.error} retry={() => history.refetch()} />;
  if (!history.data) return null;
  return <div className="outcome">{[...history.data].sort((a, b) => b.version - a.version).map(item =>
    <div key={item.id} className="outcome-log">
      <b>Версия {item.version} · {new Date(item.published_at).toLocaleString('ru-RU')}</b>
      <p>Учебный год {item.target_year}/{item.target_year + 1}</p>
      <p>{transferLabels[item.transfer_status]}</p>
      {Object.entries(item.fields).map(([i, names]) => <p key={i}>
        Строка {Number(i) + 1} · {item.lines[Number(i)].text}
        <small>Вид, текст{names.map(name => ', ' + labels[name].toLowerCase())}</small>
      </p>)}
      {item.changes.map(change => <p key={change.revision}>Изменение {change.revision} · Строка {change.line + 1} · {
        change.action === 'withdraw' ? 'Рекомендация отозвана' : change.field ? 'Скрыто поле «' +
          labels[change.field] + '»' : 'Доступ снят'}</p>)}
      {item.replies.map(reply => <p key={reply.action + reply.revision}>Состояние {reply.revision} · {
        reply.action === 'ack' ? 'Ознакомление подтверждено' : 'Отклик · ' + reply.message}</p>)}
    </div>)}</div>;
}

export function OutcomeEditor({ profile, meeting, visible, year, meetingDate, children }: {
  profile: string; meeting: string; visible: boolean; year: number | null; meetingDate: string | null; children: ReactNode;
}) {
  const path = authorPath(meeting);
  const query = useOutcomeRead<Workspace>(profile, path);
  const command = useOutcomeCommand(profile, path);
  const [choice, setChoice] = useState<Choice>();
  const [editing, setEditing] = useState<Editing>();
  const [history, setHistory] = useState(false);
  const authorized = useRef(false);
  useEffect(() => {
    if (query.data) authorized.current = true;
    if (query.data === null && authorized.current) {
      authorized.current = false;
      setEditing(undefined);
      setChoice(undefined);
      void queryClient.resetQueries({ queryKey: ['meetings', profile, 'detail', meeting] });
    }
  }, [query.data, profile, meeting]);
  if (!visible) return null;
  if (query.isError) return <ReadError error={query.error} retry={() => query.refetch()} />;
  const data = query.data;
  if (!data) return choice?.preview ? null : children;
  const previewing = choice?.key === choiceKey(data) && choice.preview !== undefined;
  const edit = () => { command.reset(); setEditing({ version: data.version, lines: data.lines.length ? data.lines : [blank()] }); };
  return <>
    {!previewing && children}
    <div className="outcome-list">
      <header className="section-heading"><h2>Итоги встречи</h2>
        <RefreshButton refresh={query.refetch} label="Обновить итоги" /></header>
      {!previewing && data.release && <LiveRelease data={data} release={data.release} command={command} />}
      {editing ? <DraftForm data={data} command={command} draft={editing}
        setLines={lines => setEditing({ ...editing, lines })} close={() => setEditing(undefined)} /> :
        data.lines.length && data.version !== data.release?.version ?
          <Selection year={year} meetingDate={meetingDate} choice={choice} updateChoice={setChoice} data={data} command={command} edit={edit} /> :
          <div><Button type="primary" onClick={edit}>{data.version ? 'Создать новую редакцию' : 'Подготовить итоги'}</Button></div>}
      {!previewing && data.release && <section className="panel outcome">
        <Button aria-expanded={history} onClick={() => setHistory(!history)}>История публикаций</Button>
        {history && <Audit profile={profile} path={path} />}
      </section>}
      {command.isError && <Alert type="error" role="alert" title={errorMessage(command.error)} />}
    </div>
  </>;
}
