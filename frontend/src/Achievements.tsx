import { useTrackSuggestions } from './TrackSuggestions';
import { useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { Alert, Button, Input, Tag } from 'antd';
import { Plus } from 'lucide-react';
import { useAchievement, useAchievementOptions, useAchievements, useSaveAchievement,
  type Achievement, type Entry } from './achievementApi';
import { ParticipationList } from './Participation';
import { Period } from './labels';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import { assertCurrentSession, errorMessage, offline } from './session';
import { Evidence, EvidenceList, ReviewQueue, useEvidence } from './Evidence';
import './achievements.css';

const url = (id: string) => '/portfolio/' + id;
const back = <nav className="breadcrumb"><Link to="/portfolio">К портфолио</Link></nav>;
const privacy = 'Ручная запись сама по себе не влияет на выполнение ИПР. При сверке назначенный проверяющий видит название, дату и роль.';

function Origin({ item }: { item: Achievement }) {
  return <div className="tags"><Tag color="geekblue">{item.kind_name}</Tag><Tag>Внесено вручную</Tag></div>;
}

export function Portfolio() {
  const list = useAchievements();
  const evidence = useEvidence();
  const linked = new Map(evidence.data?.map(item => [item.manual_id, item]));
  const separate = evidence.data?.filter(item => !item.manual_id || (list.isError && !list.data)) ?? [];
  const represented = new Set(evidence.data?.flatMap(item => item.bases.map(b => b.participation_id)));
  return <>
    <header className="section-heading"><h1>Портфолио</h1>
      <Link className="primary-link" to="/portfolio/new"><Plus size={17} />Добавить достижение</Link>
    </header>
    <ReviewQueue />
    <EvidenceList query={evidence} items={separate} />
    <section className="personal-entries" aria-label="Личные достижения">
      <header className="section-heading"><h2>Личные достижения</h2>
        <div className="actions">
          {!!evidence.data?.length && !separate.length &&
            <RefreshButton label="Обновить подтверждения" refresh={evidence.refetch} />}
          <RefreshButton refresh={list.refetch} pending={list.isPending} />
        </div>
      </header>
      {list.isPending && <p role="status">Загружаем достижения…</p>}
      {list.isError && <ReadError error={list.error} retry={() => list.refetch()} />}
      {list.data === null && <p role="alert">Личные записи недоступны</p>}
      {list.data && (list.data.length ? <ul className="cards">{list.data.map(item =>
        <li key={item.id} className="panel list-card summary">
          <div><Origin item={item} />
            <h2><Link to={url(item.id)}>{item.title}</Link></h2>
            <p>{item.role} · {item.organization}</p>
            {linked.has(item.id) && <Evidence item={linked.get(item.id)!} revision={item.version} />}
          </div>
          <div className="date-summary"><div><Period card={item} /></div><span>{item.track_name}</span></div>
        </li>)}</ul> : <p className="panel empty">Здесь можно записать публикацию, наставничество или другую работу вне каталога.</p>)}
    </section>
    {(offline || evidence.data) && <ParticipationList portfolio represented={represented} />}
  </>;
}

function linkWarning(link: string) {
  try {
    const parsed = new URL(link);
    if (parsed.href.length > 2083) return 'Слишком длинная ссылка после кодирования.';
    if (/^https?:\/\/[^/\\\s?#]+[^\\\s]*$/i.test(link) && !parsed.username && !parsed.password) return '';
  } catch { /* Show the same guidance for malformed and unsupported URLs. */ }
  return 'Укажите полную HTTP- или HTTPS-ссылку без логина и пароля.';
}

export function AchievementForm({ profile, initial, close, saved }: {
  profile: string; initial?: Achievement; close?: () => void; saved?: (version: number) => void;
}) {
  const options = useAchievementOptions();
  const save = useSaveAchievement();
  const navigate = useNavigate();
  // Keep the draft, expected revision and retry key together across background reads.
  const [base] = useState(initial);
  const [requestId] = useState(() => crypto.randomUUID());
  const [warning, setWarning] = useState('');
  const [kind, setKind] = useState(base?.kind ?? '');
  const tracks = useTrackSuggestions('achievements', base?.id, kind, base?.title ?? '', base ? [base.track] : []);
  if (tracks.denied) return <>{back}<p role="alert">Форма недоступна</p></>;
  const stale = initial?.version !== base?.version;
  if (options.isPending) return <p role="status">Загружаем типы и треки…</p>;
  if (options.isError && !options.data) return <ReadError error={options.error} retry={() => options.refetch()} />;
  if (!options.data) return <>{back}<p role="alert">Форма недоступна</p></>;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (save.isPending || stale) return;
    const form = new FormData(event.currentTarget);
    const read = (key: string) => String(form.get(key) ?? '').trim();
    const fields: Entry = { expected_profile: profile, request_id: requestId,
      kind, accepted: tracks.accepted, title: read('title'), starts_on: read('starts_on'), ends_on: read('ends_on') || null,
      organization: read('organization'), role: read('role'), track: read('track'), link: read('link') || null };
    if (fields.ends_on && fields.ends_on < fields.starts_on) return setWarning('Дата окончания раньше начала.');
    const problem = fields.link && linkWarning(fields.link);
    if (problem) return setWarning(problem);
    setWarning('');
    save.mutate(base ? { id: base.id, fields: { ...fields, version: base.version } } : { fields }, {
      onSuccess: item => {
        assertCurrentSession();
        if (saved) saved(item.version);
        else navigate(url(item.id), { replace: true });
      },
    });
  }

  return <>{back}<section className="panel editor achievement-editor">
    <h1>{base ? 'Изменить достижение' : 'Новое достижение'}</h1>
    <p>{privacy}</p>
    <form onSubmit={submit}>
      <fieldset disabled={save.isPending}>
        <div className="date-inputs">
          <label>Тип достижения<select name="kind" required value={kind} onChange={e => setKind(e.target.value)}>
            <option value="">Выберите тип</option>
            {Object.entries({ ...options.data.kinds, ...(base && { [base.kind]: base.kind_name }) }).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </select></label>
          <label>Трек<select name="track" required value={tracks.selected[0] ?? ''}
            onChange={e => tracks.manual([e.target.value])}>
            <option value="">Выберите трек</option>
            {Object.entries({ ...options.data.tracks, ...(base && { [base.track]: base.track_name }) }).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </select></label>
        </div>
        {tracks.panel}
        <label>Название<Input name="title" onChange={e => tracks.setTitle(e.target.value)} required maxLength={300} pattern=".*\S.*" defaultValue={base?.title} /></label>
        <div className="date-inputs">
          <label>Дата или начало периода<Input type="date" name="starts_on" max="9999-12-31" required defaultValue={base?.starts_on} /></label>
          <label>Конец периода (необязательно)<Input type="date" name="ends_on" max="9999-12-31" defaultValue={base?.ends_on ?? ''} /></label>
        </div>
        <div className="date-inputs">
          <label>Организация или издательство<Input name="organization" required maxLength={300} pattern=".*\S.*" defaultValue={base?.organization} /></label>
          <label>Ваша роль<Input name="role" required maxLength={200} pattern=".*\S.*" defaultValue={base?.role} /></label>
        </div>
        <label>Ссылка (необязательно)<Input name="link" placeholder="https://" inputMode="url" maxLength={2083} defaultValue={base?.link ?? ''} /></label>
      </fieldset>
      {stale ? <Alert type="warning" role="alert" title="Запись уже изменилась. Ваши правки остались в форме."
        description={<Link to={url(base!.id)} target="_blank" rel="noopener noreferrer">Сравнить с сохранённой версией</Link>} />
        : (warning || save.isError) && <Alert type="error" role="alert" title={warning || errorMessage(save.error)} />}
      <div className="actions">
        <Button type="primary" htmlType="submit" loading={save.isPending} disabled={stale || save.isPending}>
          {base ? 'Сохранить изменения' : 'Сохранить достижение'}
        </Button>
        <Button disabled={save.isPending} onClick={close ?? (() => navigate('/portfolio'))}>
          {stale ? 'Отбросить правки и открыть запись' : 'Отмена'}
        </Button>
      </div>
    </form>
  </section></>;
}

export function AchievementDetail({ id, profile }: { id: string; profile: string }) {
  const query = useAchievement(id);
  const [editing, setEditing] = useState(false);
  const [savedVersion, setSavedVersion] = useState(0);
  if (query.isPending) return <p role="status">Загружаем достижение…</p>;
  const warning = query.isError && <ReadError error={query.error} retry={() => query.refetch()} />;
  const item = query.data;
  if (!item) return <>{back}{warning || <h1>Достижение недоступно</h1>}</>;
  if (item.version < savedVersion) return <>{back}
    <p role="status">Изменения сохранены. Ожидаем актуальную версию.</p>{warning}</>;
  if (editing) return <AchievementForm profile={profile} initial={item} close={() => setEditing(false)}
    saved={version => { setSavedVersion(version); setEditing(false); }} />;
  return <>
    {back}{warning}
    <article className="panel detail-header achievement-detail">
      <Origin item={item} /><h1>{item.title}</h1>
      <dl className="date-inputs">
        <div><dt>Дата или период</dt><dd><Period card={item} /></dd></div>
        <div><dt>Трек</dt><dd>{item.track_name}</dd></div>
        <div><dt>Организация или издательство</dt><dd>{item.organization}</dd></div>
        <div><dt>Ваша роль</dt><dd>{item.role}</dd></div>
        {item.link && <div><dt>Ссылка</dt><dd><a href={item.link} target="_blank" rel="noopener noreferrer">{item.link}</a></dd></div>}
      </dl>
      <div className="actions"><Button type="primary" onClick={() => setEditing(true)}>Редактировать</Button>
        <span className="meta-label">Версия {item.version}</span></div>
      <p className="hint">{privacy}</p>
    </article>
  </>;
}
