import { Alert, Button, Input, Popconfirm, Tag } from 'antd';
import { useRef, useState } from 'react';
import { Colleagues } from './Colleagues';
import { useApplicationChange, type Applications, type Project } from './projectApi';
import { errorMessage } from './session';

const statuses = {
  pending: 'Заявка на рассмотрении',
  accepted: 'Вы в команде проекта',
  withdrawn: 'Вы отозвали заявку',
  rejected: 'Автор отклонил заявку',
  closed: 'Заявка закрыта при снятии проекта с публикации',
  left: 'Вы вышли из проекта',
  removed: 'Автор завершил ваше участие',
  promoted: 'Вы передали проект',
};
const invitationStatuses = {
  ...statuses, pending: 'Вас пригласили в проект', rejected: 'Вы отклонили приглашение',
  withdrawn: 'Автор отозвал приглашение', closed: 'Приглашение закрыто',
};

export function ProjectApplications({ project, data, profile, teacher }: {
  project: Project; data: Applications; profile: string; teacher: boolean;
}) {
  const change = useApplicationChange(project.id, profile);
  const [message, setMessage] = useState('');
  const [inviting, setInviting] = useState(false);
  // A lost response must not turn a retry into a new invitation or offer.
  const attempts = useRef(new Map<string, string>());
  function requestId(target: string) {
    const id = attempts.current.get(target) ?? crypto.randomUUID();
    attempts.current.set(target, id);
    return id;
  }
  const busy = change.isPending;
  const error = change.isError && <Alert type="error" role="alert" title={errorMessage(change.error)} />;
  if ('members' in data) {
    if (!project.can_edit) return null;
    const requests = data.pending.filter(p => p.kind === 'application');
    const invites = data.pending.filter(p => p.kind === 'invitation');
    const offered = data.members.some(m => m.transfer);
    return <section className="panel project-detail project-team">
      <div className="section-heading">
        <h2 className="panel-title">Команда проекта <span>{data.members.length}</span></h2>
        {teacher && project.published && <Button onClick={() => setInviting(!inviting)}>
          {inviting ? 'Скрыть поиск' : 'Пригласить коллегу'}
        </Button>}
      </div>
      {teacher && project.published && inviting && <Colleagues profile={profile} invite={{
        busy, excluded: [...data.members, ...data.pending].map(p => p.profile),
        choose: person => {
          const target = [project.version, person.id, person.version].join('/');
          change.mutate({
            request_id: requestId(target), recipient: person.id, profile_version: person.version,
            project_version: project.version,
          }, { onSuccess: () => { attempts.current.delete(target); setInviting(false); } });
        },
      }} />}
      {data.members.length ? <ul className="cards">{data.members.map(member =>
        <li className="application-row" key={member.id}>
          <div><strong>{member.name}</strong> <small>№ {member.profile.slice(0, 8)}</small>
            {member.transfer && <p>Ожидается согласие на передачу. Правка проекта отменит предложение.</p>}
            {!member.eligible && <p>Профиль недоступен.</p>}
          </div>
          {project.published && <div className="actions">
            {member.transfer ? <Button disabled={busy} onClick={() =>
              change.mutate({ proposal: member.transfer!, status: 'closed' })}>Отменить передачу</Button>
              : !offered && member.eligible && <Popconfirm title="Предложить передачу проекта?"
                description="После согласия коллеги вы выйдете из команды. Проект станет его черновиком."
                okText="Предложить" cancelText="Отмена" onConfirm={() => {
                  const target = [project.version, member.id].join('/');
                  change.mutate({
                    membership: member.id, project_version: project.version, request_id: requestId(target),
                  }, { onSuccess: () => attempts.current.delete(target) });
                }}><Button disabled={busy}>Передать проект</Button></Popconfirm>}
            <Popconfirm title="Исключить участника?" okText="Исключить" cancelText="Отмена"
              onConfirm={() => change.mutate({ id: member.id, status: 'removed' })}>
              <Button disabled={busy}>Исключить</Button>
            </Popconfirm>
          </div>}
        </li>)}</ul> : <p className="empty">Пока нет участников.</p>}
      {project.published && <>
        <h2 className="panel-title">Заявки на участие <span>{requests.length}</span></h2>
        {requests.length ? <ul className="cards">{requests.map(person =>
          <li key={person.id} className="application-row">
            <div><strong>{person.name}</strong> <small>№ {person.profile.slice(0, 8)}</small>
              {person.message && <p className="project-description">{person.message}</p>}
              {!person.eligible && <p className="hint">Профиль преподавателя недоступен.</p>}
            </div>
            <div className="actions">
              <Button type="primary" disabled={busy || !person.eligible}
                onClick={() => change.mutate({ id: person.id, status: 'accepted' })}>Принять</Button>
              <Button disabled={busy}
                onClick={() => change.mutate({ id: person.id, status: 'rejected' })}>Отклонить</Button>
            </div>
          </li>)}</ul> : <p className="empty">Новых заявок нет.</p>}
        {invites.length > 0 && <>
          <h2 className="panel-title">Отправленные приглашения <span>{invites.length}</span></h2>
          <ul className="cards">{invites.map(person => <li key={person.id} className="application-row">
            <div>{person.name} <small>№ {person.profile.slice(0, 8)}</small></div>
            <Button disabled={busy} onClick={() => change.mutate({ id: person.id, status: 'withdrawn' })}>
              Отозвать приглашение
            </Button>
          </li>)}</ul>
        </>}
      </>}
      {error}
    </section>;
  }
  const { current, can_apply } = data;
  if (project.can_edit || !project.published || (!can_apply && !current)) return null;
  const invited = current?.kind === 'invitation';
  return <section className="panel project-detail project-team">
    <h2>Участие в проекте</h2>
    {current && <div className="actions" role="status">
      <Tag color={current.status === 'accepted' ? 'green' : 'blue'}>
        {(invited ? invitationStatuses : statuses)[current.status]}
      </Tag>
      {current.status === 'pending' && (invited ? <>
        <Button disabled={busy} type="primary" onClick={() =>
          change.mutate({ id: current.id, status: 'accepted' })}>Принять приглашение</Button>
        <Button disabled={busy} onClick={() =>
          change.mutate({ id: current.id, status: 'rejected' })}>Отклонить приглашение</Button>
      </> : <Button loading={busy}
        onClick={() => change.mutate({ id: current.id, status: 'withdrawn' })}>Отозвать заявку</Button>)}
      {current.status === 'accepted' && <Popconfirm title="Выйти из команды?" okText="Выйти из команды"
        cancelText="Отмена" onConfirm={() => change.mutate({ id: current.id, status: 'left' })}>
        <Button disabled={busy}>Покинуть проект</Button>
      </Popconfirm>}
    </div>}
    {current?.transfer && <>
      <h2>Вам предлагают стать владельцем</h2>
      <p>Проект станет вашим черновиком. Ожидающие заявки и приглашения закроются. Перед публикацией добавьте свой контакт.</p>
      <div className="actions">
        <Button type="primary" disabled={busy} onClick={() =>
          change.mutate({ proposal: current.transfer!, status: 'accepted' })}>Стать владельцем</Button>
        <Button disabled={busy} onClick={() =>
          change.mutate({ proposal: current.transfer!, status: 'rejected' })}>Отказаться</Button>
      </div>
    </>}
    {current?.status === 'pending' && current.message && <p className="project-description">{current.message}</p>}
    {can_apply && <form onSubmit={event => {
      event.preventDefault();
      if (!busy) change.mutate({
        project_version: project.version, previous_id: current?.id ?? null, message: message.trim() || null,
      }, { onSuccess: () => setMessage('') });
    }}>
      <label>Сообщение автору (необязательно)
        <Input.TextArea rows={3} maxLength={1000} value={message} disabled={busy}
          onChange={event => setMessage(event.target.value)} placeholder="Чем вы хотите помочь проекту?" />
      </label>
      <p className="hint">Автор увидит ваше имя и сообщение. Решение появится здесь и в уведомлениях.</p>
      <Button type="primary" htmlType="submit" loading={busy}>Подать заявку</Button>
    </form>}
    {error}
  </section>;
}
