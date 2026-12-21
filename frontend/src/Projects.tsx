import { Link, useNavigate } from 'react-router';
import { useState, type FormEvent } from 'react';
import axios from 'axios';
import { Alert, Button, Input, Popconfirm, Tag } from 'antd';
import { ProjectApplications } from './ProjectApplications';
import { useApplications, useProject, useProjectChange, useProjects, useProjectTracks, type Project } from './projectApi';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import { assertCurrentSession, errorMessage, offline, refreshVisible, type Profile } from './session';

const board = '/projects';
const cardUrl = (id: string) => board + '/' + id;

function Status({ published, archived }: { published: boolean; archived?: boolean | null }) {
  if (archived) return <Tag color="gold">В архиве</Tag>;
  return <Tag color={published ? 'green' : 'default'}>{published ? 'Опубликован' : 'Черновик'}</Tag>;
}

export function ProjectBoard({ mine }: { mine: boolean }) {
  const list = useProjects(mine);
  return <>
    <header className="section-heading">
      <h1>{mine ? 'Мои проекты' : 'Доска проектов'}</h1>
      <div className="actions">
        <RefreshButton key={String(mine)} refresh={list.refetch} pending={list.isPending} />
        <Link className="primary-link" to="/projects/new">Создать проект</Link>
      </div>
    </header>
    <nav className="subnav"><Link to="/projects" aria-current={!mine ? "page" : undefined}>Все проекты</Link><Link to="/projects?mine=true" aria-current={mine ? "page" : undefined}>Мои проекты</Link></nav>
    {list.isPending ? <p role="status">Загружаем проекты…</p>
      : list.isError ? <ReadError error={list.error} retry={() => list.refetch()} />
      : !list.data ? <Alert type="warning" title="Доска недоступна" />
      : list.data.total ? <ul className="cards">{list.data.items.map(project => <li className="panel summary" key={project.id}>
      {mine && <Status published={project.published} archived={project.archived} />}
      <h2><Link to={cardUrl(project.id)}>{project.title}</Link></h2>
    </li>)}</ul> : <p className="panel empty">{mine ? 'У вас пока нет проектов.' : 'На доске пока нет опубликованных проектов.'}</p>}
  </>;
}

export function ProjectForm({ initial, close, reload }: {
  initial?: Project; close?: () => void; reload?: () => void;
}) {
  const navigate = useNavigate();
  // Freeze the fields and version together even while the detail query refetches.
  const [base] = useState(initial);
  const mutation = useProjectChange();
  const tracks = useProjectTracks();
  const stale = axios.isAxiosError(mutation.error) && mutation.error.response?.headers['x-fttc-conflict'] === 'stale-version';

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const read = (name: string) => String(data.get(name) ?? '').trim();
    const fields = { title: read('title'), description: read('description') || null, contact_url: read('contact_url') || null,
      spec: offline ? undefined : {
        goal: read('goal') || null, roles: read('roles') || null, deadline: read('deadline') || null,
        track: tracks.data ? read('track') || null : base?.spec?.track ?? null,
      } };
    mutation.mutate(base ? { action: 'edit', id: base.id, version: base.version, fields } : { action: 'create', fields }, {
      onSuccess: project => {
        assertCurrentSession();
        if (close) close();
        else navigate(cardUrl(project.id));
      },
    });
  }

  return <section className="panel editor">
    <h1>{base ? 'Редактирование проекта' : 'Новый проект'}</h1>
    <form onSubmit={submit}>
      <label>Название<Input name="title" required defaultValue={base?.title} /></label>
      <label>Описание<Input.TextArea name="description" rows={5} maxLength={6000} required={base?.published}
        defaultValue={base?.description ?? ''} /></label>
      {!offline && <>
        <label>Цель проекта<Input name="goal" maxLength={1000} defaultValue={base?.spec?.goal ?? ''} /></label>
        <label>Кого ищем<Input name="roles" maxLength={1000} defaultValue={base?.spec?.roles ?? ''} /></label>
        <div className="date-inputs">
          <label>Срок завершения<Input type="date" name="deadline" defaultValue={base?.spec?.deadline ?? ''} /></label>
          <label>Трек<select name="track" key={String(!!tracks.data)} disabled={!tracks.data}
            defaultValue={base?.spec?.track ?? ''}>
            <option value="">Без привязки</option>
            {base?.spec?.track && tracks.data && !(base.spec.track in tracks.data) &&
              <option value={base.spec.track}>{base.spec.track} · в архиве</option>}
            {Object.entries(tracks.data ?? {}).map(([code, name]) => <option key={code} value={code}>{name}</option>)}
          </select></label>
        </div>
        {tracks.isError && <ReadError error={tracks.error} retry={() => tracks.refetch()} />}
      </>}
      <label>Ссылка для связи<Input type="url" name="contact_url" pattern="[Hh][Tt][Tt][Pp][Ss]://.+" placeholder="https://"
        required={base?.published} defaultValue={base?.contact_url ?? ''} /></label>
      <p className="hint">Для публикации укажите название, описание и HTTPS-ссылку для связи.</p>
      {stale && base ? <Alert type="warning" role="alert" title="Проект изменился после открытия формы"
        description={<><p>Введённый текст сохранён в форме. Загрузка актуальной версии заменит его.</p>
          <div className="actions"><Link to={cardUrl(base.id)} target="_blank" rel="noopener noreferrer">Сравнить версии</Link>
            <Button onClick={reload}>Загрузить актуальную версию</Button></div></>} />
        : mutation.isError && <Alert type="error" role="alert" title={errorMessage(mutation.error)} />}
      <div className="actions">
        <Button type="primary" htmlType="submit" loading={mutation.isPending}>{base ? 'Сохранить изменения' : 'Сохранить черновик'}</Button>
        {close ? <Button disabled={mutation.isPending} onClick={close}>Отмена</Button> : <Link to="/projects?mine=true">К моим проектам</Link>}
      </div>
    </form>
  </section>;
}

export function ProjectDetail({ id, profile }: { id: string; profile: Profile }) {
  const query = useProject(id, profile.id);
  const tracks = useProjectTracks();
  const applications = useApplications(id, profile.id);
  const publication = useProjectChange();
  const [editing, setEditing] = useState(false);
  const [revision, setRevision] = useState(0);
  if (query.isPending) return <p role="status">Загружаем проект…</p>;
  const readError = query.isError && <ReadError error={query.error} retry={() => query.refetch()} />;
  if (query.isError && !query.data) return readError;
  const project = query.data;
  if (!project || applications.data === null) return <section className="panel"><h1>Проект недоступен</h1><p><Link to={board}>На доску проектов</Link></p></section>;
  const participation = applications.data;
  const hasPending = participation && 'pending' in participation && participation.pending.length > 0;
  async function reloadForm() {
    const latest = await query.refetch();
    if (latest.isSuccess && latest.data?.can_edit) setRevision(n => n + 1);
  }
  return <>
    {readError}
    <nav className="breadcrumb"><Link to={board}>На доску проектов</Link><Link to="/projects?mine=true">Мои проекты</Link></nav>
    {editing && project.can_edit && !project.archived ? <ProjectForm key={revision} initial={project} close={() => setEditing(false)} reload={reloadForm} /> :
      <article className="panel detail-header project-detail">
        <Status published={project.published} archived={project.archived} />
        <h1>{project.title}</h1>
        <h2>Описание</h2><p className="project-description">{project.description ?? 'Автор пока не добавил описание.'}</p>
        {project.spec?.goal && <><h2>Цель проекта</h2><p>{project.spec.goal}</p></>}
        {project.spec?.roles && <><h2>Кого ищем</h2><p>{project.spec.roles}</p></>}
        <div className="tags">
          {project.spec?.track && <Tag color="blue">{tracks.data?.[project.spec.track] ?? project.spec.track}</Tag>}
          {project.spec?.deadline && <Tag>До {project.spec.deadline.split('-').reverse().join('.')}</Tag>}
        </div>
        <h2>Связь с автором</h2>
        {project.contact_url ? <Button href={project.contact_url} target="_blank" rel="noopener noreferrer">Связаться с автором</Button>
          : <p>Автор пока не указал контакт.</p>}
        <div className="actions project-actions">
          <RefreshButton refresh={() => Promise.all([query.refetch(), !offline && refreshVisible(['projects', 'applications', id]),
            !offline && refreshVisible(['colleagues', 'search', profile.id])])} />
          {project.can_edit && !project.archived && <>
            <Button disabled={publication.isPending} onClick={() => setEditing(true)}>Редактировать</Button>
            <Button type={project.published ? 'default' : 'primary'} loading={publication.isPending}
              onClick={() => publication.mutate({ action: 'publication', id, version: project.version, fields: { published: !project.published } })}>
              {project.published ? 'Снять с публикации' : 'Опубликовать'}
            </Button>
          </>}
          {project.can_edit && !offline && <Popconfirm
            title={project.archived ? 'Вернуть проект в черновики?' : 'Перенести проект в архив?'}
            description={project.archived ? 'Для публикации потребуется отдельное действие.' :
              'Приём заявок закроется. Состав сохранится.'}
            okText="Подтвердить" cancelText="Отмена" onConfirm={() => publication.mutate({
              action: 'archive', id, version: project.version, fields: { archived: !project.archived },
            })}>
            <Button disabled={publication.isPending}>{project.archived ? 'Вернуть из архива' : 'В архив'}</Button>
          </Popconfirm>}
        </div>
        {project.published && hasPending && <p className="hint">
          При снятии с публикации заявки и приглашения закроются. Состав команды сохранится.
        </p>}
        {publication.isError && <Alert type="error" role="alert" title={errorMessage(publication.error)} />}
      </article>}
    {!offline && !editing && <>
      {applications.isError && <ReadError error={applications.error} retry={() => applications.refetch()} />}
      {participation && (project.can_edit || profile.roles.includes('teacher')) &&
        <ProjectApplications key={profile.id + id} project={project} data={participation} profile={profile.id} teacher={profile.roles.includes('teacher')} />}
    </>}
  </>;
}
