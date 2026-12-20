import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, Button, Checkbox, Input, Select, Tag } from 'antd';
import { Link } from 'react-router';
import { useAchievements } from './achievementApi';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import { assertCurrentSession, errorMessage, http, queryClient, readVisible, refreshVisible } from './session';
import type { components } from './schema';
import './collaboration.css';

type Schema = components['schemas'];
type Options = Schema['SharingOptions'];
type Share = Schema['Share'];
type Person = Schema['Colleague'];
const settings = '/colleagues/sharing';
const headers = { 'X-FTTC-Action': 'edit' };
const options = (items: Record<string, string>) => Object.entries(items).map(([value, label]) => ({ value, label }));
const sharingKey = (profile: string) => ['colleagues', 'sharing', profile];

function useSharing(profile: string) {
  return useQuery({
    queryKey: sharingKey(profile),
    queryFn: ({ signal }) => readVisible<Options>(settings, signal),
  });
}

function Visibility({ initial }: { initial: Options }) {
  const portfolio = useAchievements();
  const [visible, setVisible] = useState(initial.visible);
  const [skills, setSkills] = useState(initial.skills);
  const [shares, setShares] = useState(initial.achievements);
  const [confirmed, setConfirmed] = useState(false);
  const save = useMutation({
    gcTime: 0,
    mutationFn: (body: Schema['Sharing']) => http.put<Options>(settings, body, { headers }),
    onSuccess: async ({ data }) => {
      await queryClient.cancelQueries({ queryKey: sharingKey(initial.profile) });
      assertCurrentSession();
      queryClient.setQueryData(sharingKey(initial.profile), data);
      await refreshVisible(['notifications', initial.profile]);
    },
  });
  const choices = options(initial.vocabulary);
  const stale = shares.some(s => !portfolio.data?.some(a => a.id === s.id && a.version === s.version));
  function select(entry: Share, active: boolean) {
    setShares(items => [...items.filter(s => s.id !== entry.id), ...(active ? [entry] : [])]);
  }
  return <section className="panel visibility-form">
    <h2>Что видят коллеги</h2>
    <p>По умолчанию профиль скрыт. При открытии другие преподаватели смогут найти вас по имени и пригласить в проект.</p>
    <Checkbox checked={visible} disabled={save.isPending} onChange={event => setVisible(event.target.checked)}>
      Показывать меня в поиске коллег
    </Checkbox>
    {visible ? <>
      <label>Мои компетенции<Select mode="multiple" placeholder="Выберите компетенции" options={choices}
        value={skills} onChange={setSkills} disabled={save.isPending} /></label>
      <h2>Достижения из портфолио</h2>
      <p className="hint">Коллеги увидят только название, трек и выбранные компетенции. После редактирования запись нужно открыть заново.</p>
      {portfolio.isError && <ReadError error={portfolio.error} retry={() => portfolio.refetch()} />}
      {portfolio.data?.length === 0 && <Link to="/portfolio/new">Добавить достижение</Link>}
      {portfolio.data?.map(entry => {
        const shared = shares.find(s => s.id === entry.id && s.version === entry.version);
        return <div key={entry.id} className="sharing-entry">
          <Checkbox checked={!!shared} disabled={save.isPending} onChange={event =>
            select({ id: entry.id, version: entry.version, skills: [] }, event.target.checked)}>
            {entry.title} · {entry.track_name}
          </Checkbox>
          {shared && <Select mode="multiple" aria-label={'Компетенции для ' + entry.title} options={choices}
            placeholder="Какие компетенции связаны с записью?" value={shared.skills} disabled={save.isPending}
            onChange={skills => select({ ...shared, skills }, true)} />}
        </div>;
      })}
      {stale && !portfolio.isPending && <Alert type="warning" title="Портфолио изменилось"
        action={<Button onClick={() => setShares([])}>Снять выбор</Button>} />}
    </> : initial.visible && <Checkbox checked={confirmed} onChange={e => setConfirmed(e.target.checked)}>
      Скрыть все достижения и компетенции, закрыть входящие приглашения. Членство сохранится.
    </Checkbox>}
    {save.isError && <Alert type="error" role="alert" title={errorMessage(save.error)} />}
    <div className="actions">
      <Button type="primary" loading={save.isPending}
        disabled={visible ? stale || !portfolio.data : initial.visible && !confirmed}
        onClick={() => save.mutate({ profile: initial.profile, version: initial.version, visible,
          skills: visible ? skills : [], achievements: visible ? shares : [] })}>Сохранить видимость</Button>
      <Tag color={initial.visible ? 'green' : 'default'}>{initial.visible ? 'Профиль открыт' : 'Профиль скрыт'}</Tag>
    </div>
  </section>;
}

type Invite = { choose: (person: Person) => void; excluded: string[]; busy: boolean };

function Directory({ config, invite }: { config: Options; invite?: Invite }) {
  const [filters, setFilters] = useState<Schema['ColleagueSearch']>({ q: '' });
  const results = useQuery({
    queryKey: ['colleagues', 'search', config.profile, filters],
    queryFn: ({ signal }) => readVisible<Person[]>('/colleagues/search', signal, filters),
  });
  const people = results.isError ? [] : (results.data ?? []);
  const counts = new Map<string, number>();
  for (const person of people) {
    const skills = new Set(person.achievements.flatMap(a => a.skills));
    if (!filters.track) person.skills.forEach(skill => skills.add(skill));
    skills.forEach(key => counts.set(key, (counts.get(key) ?? 0) + 1));
  }
  const track = filters.track;
  return <div className="directory">
    <form className="directory-filters" onSubmit={event => {
      event.preventDefault();
      const values = new FormData(event.currentTarget);
      setFilters({ ...filters, q: String(values.get('q') ?? '').trim() });
    }}>
      <label>Имя или достижение<Input name="q" maxLength={150} allowClear placeholder="Найти коллегу" /></label>
      <label>Компетенция<select value={filters.skill ?? ''} onChange={event =>
        setFilters({ ...filters, skill: event.target.value || null })}>
        <option value="">Все компетенции</option>
        {options(config.vocabulary).map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select></label>
      <label>Трек<select value={track ?? ''} onChange={event => setFilters({ ...filters, track: event.target.value || null })}>
        <option value="">Все треки</option>
        {options(config.tracks).map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select></label>
      <Button type="primary" htmlType="submit">Найти</Button>
    </form>
    {results.isPending ? <p role="status">Ищем коллег…</p>
      : results.isError ? <ReadError error={results.error} retry={() => results.refetch()} />
      : !results.data ? <p>Поиск недоступен.</p> : !people.length ? <p>Открытых профилей по этим условиям нет.</p>
      : <>
        {!invite && counts.size > 0 && <section className="skill-map">
          <h2>Карта компетенций</h2>
          <p className="hint">Число коллег в выборке, указавших компетенцию. Уровень владения не оценивается.</p>
          {Array.from(counts).sort((a, b) => b[1] - a[1]).map(([skill, count]) =>
            <div key={skill}><span>{config.vocabulary[skill]}</span><meter min={0} max={people.length}
              value={count} aria-label={config.vocabulary[skill]} /><b>{count}</b></div>)}
        </section>}
        <ul className="cards">{people.map(person => <li key={person.id} className="application-row">
          <div><strong>{person.name}</strong> <small className="meta-label">№ {person.id.slice(0, 8)}</small>
            {!track && <div className="tags">{person.skills.map(s => <Tag key={s} color="blue">{config.vocabulary[s]}</Tag>)}</div>}
            {person.achievements.map(a => <p key={a.id}>{a.title} · {config.tracks[a.track]}
              {a.skills.map(s => <Tag key={s}>{config.vocabulary[s]}</Tag>)}</p>)}
          </div>
          {invite && (invite.excluded.includes(person.id) ? <Tag>В команде или ожидает ответа</Tag>
            : <Button disabled={invite.busy} onClick={() => invite.choose(person)}>Пригласить</Button>)}
        </li>)}</ul>
      </>}
  </div>;
}

export function Colleagues({ profile, invite }: { profile: string; invite?: Invite }) {
  const config = useSharing(profile);
  const [editing, setEditing] = useState(false);
  if (config.isPending) return <p role="status">Загружаем настройки…</p>;
  if (config.isError) return <ReadError error={config.error} retry={() => config.refetch()} />;
  if (!config.data) return <p>Поиск недоступен.</p>;
  if (invite) return <Directory config={config.data} invite={invite} />;
  return <>
    <header className="section-heading">
      <h1>Коллеги</h1>
      <div className="actions">
        <RefreshButton refresh={() => refreshVisible(['colleagues'])} />
        <Button onClick={() => setEditing(!editing)}>{editing ? 'К поиску' : 'Моя видимость'}</Button>
      </div>
    </header>
    {editing ? <Visibility key={config.data.version} initial={config.data} />
      : <section className="panel"><Directory config={config.data} /></section>}
  </>;
}
