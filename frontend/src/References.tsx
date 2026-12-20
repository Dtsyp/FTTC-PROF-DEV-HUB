import { useState, type FormEvent } from 'react';
import { Alert, Button, Drawer, Input, Tabs, Tag } from 'antd';
import axios from 'axios';
import { History, Pencil, Plus } from 'lucide-react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { errorMessage, http, queryClient, readVisible, refreshVisible } from './session';
import type { components } from './schema';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import './references.css';

type Revision = components['schemas']['ReferenceRevision'];
type Category = Revision['category'];
type Change = components['schemas']['ReferenceChange'];
const categories = { track: 'Треки', fostering: 'Задачи Fostering', autumn: 'ППА · осень',
  spring: 'ППА · весна', conference: 'Конференция ППС', kind: 'Типы достижений', year: 'Учебные годы' };
const dates = (row: Revision) => row.starts_on ? row.starts_on + ' — ' + row.ends_on : 'Границы не заданы';

export function References({ profile }: { profile: string }) {
  const [category, select] = useState<Category>('track');
  return <section className="references">
    <h1>Справочники</h1>
    <p>Изменения действуют сразу. В сохранённых ИПР и достижениях останутся прежние названия.</p>
    <ImportLists />
    <Tabs activeKey={category} onChange={key => select(key as Category)}
      items={Object.entries(categories).map(([key, label]) => ({ key, label }))} />
    <Directory key={category} profile={profile} category={category} />
  </section>;
}

function Directory({ category, profile }: { category: Category; profile: string }) {
  const key = ['references', profile, category];
  const history = useQuery({
    queryKey: key, queryFn: ({ signal }) => readVisible<Revision[]>('/references/' + category, signal),
  });
  if (history.data === null) return <Alert type="warning" title="Нет доступа к справочникам" />;
  return <>
    {history.isError && <ReadError error={history.error} retry={() => history.refetch()} />}
    {history.isPending && <p role="status">Загружаем справочник…</p>}
    {history.data && <Values category={category} rows={history.data} queryKey={key} pending={history.isFetching} />}
  </>;
}

function Values({ rows, category, queryKey, pending }: {
  rows: Revision[]; category: Category; queryKey: string[]; pending: boolean;
}) {
  const [editor, open] = useState<Revision | 'new'>();
  const groups = new Map<string, Revision[]>();
  for (const row of rows) {
    if (!groups.has(row.code)) groups.set(row.code, []);
    groups.get(row.code)!.push(row);
  }
  const latest = [...groups.values()].map(group => group[0]);
  const count = latest.filter(row => row.active).length;
  const year = category === 'year';
  const annual = category !== 'track' && category !== 'kind' && !year;
  const add = year ? 'Добавить год' : annual ? 'Добавить позицию' : 'Добавить трек';
  const save = useMutation({
    mutationFn: ({ code, body }: { code: string; body: Change }) =>
      http.put('/references/' + category + '/' + encodeURIComponent(code), body,
        { headers: { 'X-FTTC-Action': 'edit' } }),
    onSuccess: async () => {
      open(undefined);
      await refreshVisible(queryKey);
    },
    onError: async error => {
      if (!axios.isAxiosError(error)) return;
      const status = error.response?.status;
      if (status === 403 || status === 404) {
        await queryClient.cancelQueries({ queryKey });
        queryClient.setQueryData(queryKey, null);
        await refreshVisible(['profile']);
      } else if (status === 409) await refreshVisible(queryKey);
    },
  });
  const base = editor === 'new' ? undefined : editor;
  const stale = base && groups.get(base.code)?.[0].version !== base.version;
  const required = category === 'track' && (base?.code === 'learning' || (base?.active && count === 2));
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (save.isPending || stale) return;
    const form = new FormData(e.currentTarget);
    const field = (name: string) => String(form.get(name) ?? '').trim();
    save.mutate({ code: base?.code ?? (year ? field('code') : 'ref_' + crypto.randomUUID().replaceAll('-', '')), body: {
      name: field('name'), expected_version: base?.version ?? 0, active: !!required || form.has('active'),
      year: annual ? Number(field('year')) : null, section: field('section'),
      description: field('description'), staffing: field('staffing'),
      capacity: field('capacity') ? Number(field('capacity')) : null,
      starts_on: field('start') || null, ends_on: field('end') || null,
    } });
  }
  function edit(row: Revision | 'new') {
    save.reset();
    open(row);
  }
  return <section className="panel">
    <div className="section-heading">
      <h2>Действуют {count} из {latest.length}</h2>
      <div className="actions">
        <RefreshButton refresh={() => refreshVisible(queryKey)} pending={pending} />
        {category !== 'kind' && <Button type="primary" icon={<Plus size={16} />} onClick={() => edit('new')}>{add}</Button>}
      </div>
    </div>
    {year && <p>Укажите год начала. Если интервалы пересекаются, преподаватель сам выбирает год ИПР.</p>}
    {latest.map(row => <article className="ref-row" key={row.code}>
      <div className="ref-heading">
        <div>
          <h3>{row.name} <Tag color={row.active ? 'green' : 'default'}>{row.active ? 'Действует' : 'В архиве'}</Tag></h3>
          <span><code>{row.code}</code> · Версия {row.version} · с {row.effective_on}</span>
          {year && <p>{dates(row)}</p>}
          {annual && <p>{info(row)}</p>}
        </div>
        <Button icon={<Pencil size={15} />} onClick={() => edit(row)}>Изменить</Button>
      </div>
      <details>
        <summary><History size={15} /> История изменений</summary>
        {groups.get(row.code)!.map(entry => <p key={entry.version}>
          <b>Версия {entry.version} · {entry.name}</b> · {entry.active ? 'Действует' : 'В архиве'}
          {year && ' · ' + dates(entry)}{annual && ' · ' + info(entry)}
          <br />{entry.author ?? 'Исходные данные'} · {new Date(entry.changed_at).toLocaleString('ru-RU')}
        </p>)}
      </details>
    </article>)}
    {editor && <Drawer open getContainer={false} rootStyle={{ position: 'fixed' }} size="min(440px, 100vw)"
      title={base ? 'Изменить значение' : year ? 'Добавить учебный год' : add} onClose={() => { if (!save.isPending) open(undefined); }}>
      <form className="plan-form" onSubmit={submit}>
        {base ? <p>Код <b>{base.code}</b> · Версия {base.version}</p> :
          year && <label>Год начала<Input name="code" type="number" required min={1000} max={9998} /></label>}
        <label>Название<Input name="name" required pattern=".*\S.*" maxLength={120} defaultValue={base?.name} /></label>
        {annual && <>
          <label>Год начала учебного года<Input name="year" type="number" required min={1000} max={9998}
            readOnly={!!base} defaultValue={base?.year ?? undefined} /></label>
          <label>Раздел<Input name="section" maxLength={80} defaultValue={base?.section} /></label>
          <label>Описание<Input.TextArea name="description" maxLength={2000} rows={4} defaultValue={base?.description} /></label>
          {category === 'fostering' && <label>Лимит мест
            <Input name="capacity" type="number" min={1} max={10000} step={1}
              placeholder="Без ограничения" defaultValue={base?.capacity ?? undefined} />
            <small>Оставьте пустым для свободного набора. Лимит действует на все назначения по задаче.</small>
          </label>}
          <label>Состав команды<Input name="staffing" maxLength={100} defaultValue={base?.staffing} /></label>
        </>}
        {year && <>
          <label>Начало периода<Input name="start" type="date" required={!base || !!base.starts_on}
            defaultValue={base?.starts_on ?? ''} /></label>
          <label>Конец периода<Input name="end" type="date" required={!base || !!base.ends_on}
            defaultValue={base?.ends_on ?? ''} /></label>
        </>}
        <label className="ref-active"><input type="checkbox" name="active" defaultChecked={base?.active ?? true}
          disabled={required} /> Доступно для новых записей</label>
        <p>{required ? 'В ИПР нужны обязательный и хотя бы один дополнительный трек.'
          : 'Снимите отметку, чтобы отправить значение в архив. Его можно будет вернуть.'}</p>
        {stale ? <Alert type="warning" title="Версия изменилась. Откройте значение заново." />
          : save.isError && <Alert role="alert" type="error" title={errorMessage(save.error)} />}
        <div className="actions">
          <Button type="primary" htmlType="submit" loading={save.isPending} disabled={!!stale}>Сохранить</Button>
          <Button onClick={() => open(undefined)} disabled={save.isPending}>Отмена</Button>
        </div>
      </form>
    </Drawer>}
  </section>;
}

function info(item: Revision) {
  return [item.year && item.year + '/' + (item.year + 1), item.section, item.description,
    item.staffing && 'Команда: ' + item.staffing, item.capacity && 'Мест: ' + item.capacity].filter(Boolean).join(' · ');
}

function ImportLists() {
  const [file, choose] = useState<File>();
  const [retire, setRetire] = useState(false);
  const load = useMutation({
    mutationFn: async (source: File) => {
      if (source.size > 500000) throw new Error('Слишком большой файл');
      const payload: unknown = JSON.parse(await source.text());
      if (!Array.isArray(payload)) throw new Error('Ожидается список');
      return (await http.post<{ created: number; skipped: number; retired: number }>(
        '/references/import', payload, { params: { retire_placeholders: retire }, headers: { 'X-FTTC-Action': 'edit' } }
      )).data;
    },
    onSuccess: () => refreshVisible(['references']),
    onError: () => refreshVisible(['profile']),
  });
  return <details className="ref-import">
    <summary>Загрузить справочники из файла</summary>
    <p>Выберите JSON со списками без персональных данных. Ранее загруженные коды и ручные изменения сохранятся.</p>
    <input type="file" accept=".json" aria-label="Файл справочников" disabled={load.isPending}
      onChange={e => { choose(e.target.files?.[0]); load.reset(); }} />
    <label><input type="checkbox" checked={retire} disabled={load.isPending}
      onChange={e => setRetire(e.target.checked)} /> Архивировать исходные безымянные треки при загрузке треков</label>
    {retire && <Alert type="warning" title="Сначала проверьте действующие ИПР"
      description="Архивные треки с активностями останутся в плане и займут места в лимите из трёх треков. Добавлять в них активности будет нельзя." />}
    <Button disabled={!file} loading={load.isPending} onClick={() => file && load.mutate(file)}>Загрузить</Button>
    {load.isError && <Alert role="alert" type="error"
      title={axios.isAxiosError(load.error) ? errorMessage(load.error) : 'Проверьте формат и размер JSON (до 500 КБ).'} />}
    {load.data && <p role="status">Добавлено {load.data.created} · Пропущено {load.data.skipped} · В архиве {load.data.retired}</p>}
  </details>;
}
