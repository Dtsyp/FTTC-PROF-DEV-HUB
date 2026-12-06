import { useState, type FormEvent } from 'react';
import axios from 'axios';
import { Alert, Button, Input, Tag } from 'antd';
import { useProject, useProjectChange, useProjects, type Project } from './projectApi';
import { ReadError } from './ReadError';
import { assertCurrentSession, errorMessage } from './session';

const board = '/projects';
const cardUrl = (id: string) => board + '/' + id;

function Status({ published }: { published: boolean }) {
  return <Tag color={published ? 'green' : 'default'}>{published ? 'Опубликован' : 'Черновик'}</Tag>;
}

export function ProjectBoard({ mine }: { mine: boolean }) {
  const list = useProjects(mine);
  if (list.isPending) return <p role="status">Загружаем проекты…</p>;
  if (list.isError) return <ReadError error={list.error} retry={() => list.refetch()} />;
  if (!list.data) return <Alert type="warning" title="Доска недоступна" />;
  return <>
    <header className="section-heading">
      <h1>{mine ? 'Мои проекты' : 'Доска проектов'}</h1>
      <div className="actions">
        <Button onClick={() => list.refetch()} loading={list.isFetching}>Обновить</Button>
        <Button type="primary" href="/projects/new">Создать проект</Button>
      </div>
    </header>
    {list.data.total ? <ul className="cards">{list.data.items.map(project => <li className="panel summary" key={project.id}>
      {mine && <Status published={project.published} />}
      <h2><a href={cardUrl(project.id)}>{project.title}</a></h2>
    </li>)}</ul> : <p className="panel empty">{mine ? 'У вас пока нет проектов.' : 'На доске пока нет опубликованных проектов.'}</p>}
  </>;
}

export function ProjectForm({ initial, close, reload }: {
  initial?: Project; close?: () => void; reload?: () => void;
}) {
  // Freeze the fields and version together even while the detail query refetches.
  const [base] = useState(initial);
  const mutation = useProjectChange();
  const stale = axios.isAxiosError(mutation.error) && mutation.error.response?.headers['x-fttc-conflict'] === 'stale-version';

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const read = (name: string) => String(data.get(name) ?? '').trim();
    const fields = { title: read('title'), description: read('description') || null, contact_url: read('contact_url') || null };
    mutation.mutate(base ? { action: 'edit', id: base.id, version: base.version, fields } : { action: 'create', fields }, {
      onSuccess: project => {
        assertCurrentSession();
        if (close) close();
        else location.assign(cardUrl(project.id));
      },
    });
  }

  return <section className="panel editor">
    <h1>{base ? 'Редактирование проекта' : 'Новый проект'}</h1>
    <form onSubmit={submit}>
      <label>Название<Input name="title" required defaultValue={base?.title} /></label>
      <label>Описание<Input.TextArea name="description" rows={5} maxLength={6000} required={base?.published}
        defaultValue={base?.description ?? ''} /></label>
      <label>Ссылка для связи<Input type="url" name="contact_url" pattern="[Hh][Tt][Tt][Pp][Ss]://.+" placeholder="https://"
        required={base?.published} defaultValue={base?.contact_url ?? ''} /></label>
      <p className="hint">Для публикации заполните все три поля. Коллеги смогут открыть указанную HTTPS-ссылку.</p>
      {stale && base ? <Alert type="warning" role="alert" title="Проект изменился после открытия формы"
        description={<><p>Введённый текст сохранён в форме. Загрузка актуальной версии заменит его.</p>
          <div className="actions"><a href={cardUrl(base.id)} target="_blank" rel="noopener noreferrer">Сравнить версии</a>
            <Button onClick={reload}>Загрузить актуальную версию</Button></div></>} />
        : mutation.isError && <Alert type="error" role="alert" title={errorMessage(mutation.error)} />}
      <div className="actions">
        <Button type="primary" htmlType="submit" loading={mutation.isPending}>{base ? 'Сохранить изменения' : 'Сохранить черновик'}</Button>
        {close ? <Button disabled={mutation.isPending} onClick={close}>Отмена</Button> : <a href="/projects?mine=true">К моим проектам</a>}
      </div>
    </form>
  </section>;
}

export function ProjectDetail({ id }: { id: string }) {
  const query = useProject(id);
  const publication = useProjectChange();
  const [editing, setEditing] = useState(false);
  const [revision, setRevision] = useState(0);
  if (query.isPending) return <p role="status">Загружаем проект…</p>;
  const readError = query.isError && <ReadError error={query.error} retry={() => query.refetch()} />;
  if (query.isError && !query.data) return readError;
  const project = query.data;
  if (!project) return <section className="panel"><h1>Проект недоступен</h1><p><a href={board}>На доску проектов</a></p></section>;
  async function reloadForm() {
    const latest = await query.refetch();
    if (latest.isSuccess && latest.data?.can_edit) setRevision(n => n + 1);
  }
  return <>
    {readError}
    <nav className="breadcrumb"><a href={board}>На доску проектов</a></nav>
    {editing && project.can_edit ? <ProjectForm key={revision} initial={project} close={() => setEditing(false)} reload={reloadForm} /> :
      <article className="panel detail-header project-detail">
        <Status published={project.published} />
        <h1>{project.title}</h1>
        <h2>Описание</h2><p className="project-description">{project.description ?? 'Автор пока не добавил описание.'}</p>
        <h2>Связь с автором</h2>
        {project.contact_url ? <Button href={project.contact_url} target="_blank" rel="noopener noreferrer">Связаться с автором</Button>
          : <p>Автор пока не указал контакт.</p>}
        <div className="actions project-actions">
          <Button onClick={() => query.refetch()} loading={query.isFetching}>Обновить</Button>
          {project.can_edit && <>
            <Button disabled={publication.isPending} onClick={() => setEditing(true)}>Редактировать</Button>
            <Button type={project.published ? 'default' : 'primary'} loading={publication.isPending}
              onClick={() => publication.mutate({ action: 'publication', id, version: project.version, fields: { published: !project.published } })}>
              {project.published ? 'Снять с публикации' : 'Опубликовать'}
            </Button>
          </>}
        </div>
        {publication.isError && <Alert type="error" role="alert" title={errorMessage(publication.error)} />}
      </article>}
  </>;
}
