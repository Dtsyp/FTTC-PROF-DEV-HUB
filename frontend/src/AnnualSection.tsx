import { Link } from 'react-router';
import { useState, type FormEvent } from 'react';
import { Alert, Button, Drawer, Input } from 'antd';
import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import type { AnnualPlan } from './planApi';
import { errorMessage, http, readVisible, refreshVisible } from './session';
import { Assignments, MyApplications } from './Fostering';
import { ReadError } from './ReadError';

type Details = components['schemas']['AnnualDetails'];
type Pick = components['schemas']['Pick'];
const lists: Record<Pick['category'], string> = {
  fostering: 'Задачи Fostering', autumn: 'Комиссии ППА · осень',
  spring: 'Комиссии ППА · весна', conference: 'Конференция ППС',
};
const notes = {
  january: 'Training · темы мастер-классов в январе', june: 'Training · темы мастер-классов в июне',
  schedule: 'Планируемые сроки выполнения', other: 'Дополнительные задачи вне треков', comment: 'Комментарий',
};

export function AnnualSection({ plan }: { plan: AnnualPlan }) {
  const [open, show] = useState(false);
  return <section className="panel annual-section">
    <div><h2>Задачи учебного года</h2><p>Мастер-классы, Fostering, комиссии ППА и конференция ППС</p></div>
    <Button onClick={() => show(true)}>{plan.editable ? 'Заполнить или изменить' : 'Посмотреть задачи'}</Button>
    {plan.editable && !open && <PlanApplications planId={plan.id} />}
    {open && <AnnualDrawer plan={plan} close={() => show(false)} />}
  </section>;
}

function PlanApplications({ planId }: { planId: string }) {
  const tasks = useQuery({
    queryKey: ['plans', 'annual', planId],
    queryFn: ({ signal }) => readVisible<Details>('/plans/' + planId + '/annual', signal),
  });
  return tasks.isError ? <ReadError error={tasks.error} retry={() => tasks.refetch()} />
    : tasks.data && <MyApplications tasks={tasks.data.applications} planId={planId} />;
}

function AnnualDrawer({ plan, close }: { plan: AnnualPlan; close: () => void }) {
  const key = ['plans', 'annual', plan.id];
  const path = '/plans/' + plan.id + '/annual';
  const read = useQuery({ queryKey: key, queryFn: ({ signal }) => readVisible<Details>(path, signal) });
  const save = useMutation({
    mutationFn: (body: components['schemas']['AnnualChange']) =>
      http.put(path, body, { headers: { 'X-FTTC-Action': 'edit' } }),
    onSuccess: async () => {
      await Promise.all([refreshVisible(key), refreshVisible(['plans', 'team'])]);
      close();
    },
    onError: () => refreshVisible(key),
  });
  return <Drawer open getContainer={false} rootStyle={{ position: 'fixed' }} size="min(620px, 100vw)"
    title={'Задачи учебного года · ' + plan.start_year + '/' + (plan.start_year! + 1)}
    onClose={() => { if (!save.isPending) close(); }}>
    {(read.isPending || (!plan.editable && !read.isFetchedAfterMount)) && <p role="status">Загружаем задачи…</p>}
    {read.isError && <ReadError error={read.error} retry={() => read.refetch()} />}
    {read.data === null && <Alert type="warning" title="ИПР недоступен" />}
    {read.data && (plan.editable || (read.isFetchedAfterMount && !read.isError)) && <AnnualForm details={read.data} editable={plan.editable} pending={save.isPending} error={save.error}
          submit={save.mutate} />}
  </Drawer>;
}

function AnnualForm({ details, editable, pending, error, submit }: {
  details: Details; editable: boolean; pending: boolean; error: unknown;
  submit: (body: components['schemas']['AnnualChange']) => void;
}) {
  const [initial] = useState(details);
  const { data, version } = editable ? initial : details;
  const { options } = details;
  const stale = editable && version !== details.version;
  const selected = new Set(data.choices?.map(item => item.category + '/' + item.code));
  const locked = new Set(details.applications.filter(a => a.status === 'pending' || a.status === 'approved')
    .map(a => 'fostering/' + a.code));
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editable || pending || stale) return;
    const form = new FormData(event.currentTarget);
    const choices: Pick[] = [];
    for (const category of Object.keys(lists) as Pick['category'][]) {
      for (const item of options) {
        const id = category + '/' + item.code;
        if (item.category === category && (locked.has(id) || form.has(id))) {
          choices.push({ category, code: item.code, version: item.version });
        }
      }
    }
    const fields = { ...data, choices, signed: form.get('signed') ? form.get('signed') === 'yes' : null };
    for (const key of Object.keys(notes) as (keyof typeof notes)[]) fields[key] = String(form.get(key) ?? '');
    submit({ expected_version: version, data: fields });
  }
  return <form className="plan-form annual-form" onSubmit={save}>
    <p>Эти сведения видны преподавателю и назначенному руководителю. Отметки в плане не подтверждают участие.</p>
    <label>ИП подписан · отметка преподавателя
      <select name="signed" disabled={!editable} defaultValue={data.signed == null ? '' : data.signed ? 'yes' : 'no'}
        key={String(data.signed)}>
        <option value="">Нет сведений</option><option value="yes">Да</option><option value="no">Нет</option>
      </select>
    </label>
    {Object.entries(lists).map(([category, label]) => {
      const rows = options.filter(row => row.category === category && (editable || selected.has(category + '/' + row.code)));
      return <fieldset key={category}><legend>{label}</legend>
        {editable && category === 'fostering' && rows.length > 0 &&
          <p>Сохраните выбор, затем подайте заявку из ИПР. Чтобы убрать задачу с заявкой, сначала отзовите её или выйдите из команды.</p>}
        {!rows.length && <p>{editable ? 'Список на этот год пока пуст.' : 'Ничего не выбрано.'}</p>}
        {rows.map(row => {
          const id = category + '/' + row.code;
          return <label key={id + '/' + row.version} className="annual-choice">
            {editable && <input type="checkbox" key={String(locked.has(id))} name={id}
              disabled={locked.has(id)} defaultChecked={locked.has(id) || selected.has(id)} />}
            <span>{row.name}{!row.active && ' · в архиве'}
              <small>{[row.section, row.staffing && 'Команда: ' + row.staffing,
                row.capacity && 'Мест: ' + row.capacity].filter(Boolean).join(' · ')}</small>
              {row.description && <small>{row.description}</small>}
            </span>
          </label>;
        })}
      </fieldset>;
    })}
    {(Object.keys(notes) as (keyof typeof notes)[]).map(key => <label key={key}>{notes[key]}
      {editable ? <Input.TextArea name={key} defaultValue={data[key]} rows={2} maxLength={2000} />
        : <span>{data[key] || 'Нет сведений'}</span>}
    </label>)}
    {editable && initial.options.some(old => !options.some(row => old.category === row.category &&
      old.code === row.code && old.version === row.version)) &&
      <Alert type="info" title="Список обновился. Проверьте выбранные позиции." />}
    {stale ? <Alert type="warning" title="Сведения изменились. Откройте форму заново." />
      : !!error && <Alert type="error" role="alert" title={errorMessage(error)} />}
    {editable && <Button type="primary" htmlType="submit" loading={pending} disabled={stale}>Сохранить задачи</Button>}
  </form>;
}

type TeamProps = { profile: string; employees: string[] };

export function AnnualTeam(props: TeamProps) {
  const [open, toggle] = useState(false);
  const date = new Date();
  const [year, select] = useState(date.getFullYear() - (date.getMonth() < 8 ? 1 : 0));
  return <section className="panel annual-team">
    <div className="section-heading">
      <h2>Задачи учебного года</h2>
      <Button aria-expanded={open} onClick={() => toggle(!open)}>{open ? 'Скрыть сводку' : 'Показать сводку'}</Button>
    </div>
    {open && <>
      <div className="actions">
        <Button disabled={year <= 1000} onClick={() => select(year - 1)}>Предыдущий год</Button>
        <strong>{year}/{year + 1}</strong>
        <Button disabled={year >= 9998} onClick={() => select(year + 1)}>Следующий год</Button>
      </div>
      <p>В таблице показаны планы сотрудников. Заявки и назначения по задачам находятся ниже.</p>
      <TeamTable key={year} {...props} year={year} />
    </>}
  </section>;
}

function TeamTable({ profile, employees, year }: TeamProps & { year: number }) {
  const rows = useQuery({
    queryKey: ['plans', 'team', profile, year],
    queryFn: ({ signal }) => readVisible<components['schemas']['TeamRow'][]>('/plans/team/annual/' + year, signal),
  });
  const allowed = new Set(employees);
  const visible = rows.data?.filter(row => allowed.has(row.id));
  return rows.isError ? <ReadError error={rows.error} retry={() => rows.refetch()} />
        : rows.isPending ? <p role="status">Загружаем сводку…</p>
        : !visible?.length ? <p>Нет доступных сотрудников.</p>
        : <><div className="annual-scroll"><table>
          <thead><tr><th>Сотрудник</th><th>ИП подписан</th><th>Треки</th>
            {Object.values(lists).map(name => <th key={name}>{name}</th>)}</tr></thead>
          <tbody>{visible.map(row => <tr key={row.id}>
            <th scope="row">{row.plan_id ? <Link to={'/plans?plan=' + row.plan_id}>{row.display_name}</Link>
              : <>{row.display_name} · Нет ИПР</>}</th>
            <td>{row.signed == null ? '—' : row.signed ? 'Да' : 'Нет'}</td>
            <td>{row.tracks.join(', ') || '—'}</td>
            {Object.keys(lists).map(category => <td key={category}>
              {row.choices.filter(item => item.category === category).map(item => item.name).join(', ') || '—'}
            </td>)}
          </tr>)}</tbody>
        </table></div>
          <Assignments people={visible} /></>;
}
