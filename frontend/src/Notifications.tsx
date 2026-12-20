import { useMutation, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { Alert, Button, Tag } from 'antd';
import { assertCurrentSession, errorMessage, http, offline, readVisible, refreshVisible } from './session';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import type { components } from './schema';

const labels: Record<string, string> = {
  application: 'Новая заявка на участие', invitation: 'Вас пригласили в проект',
  accepted: 'Вашу заявку приняли', rejected: 'Вашу заявку отклонили',
  invitation_accepted: 'Коллега принял приглашение', invitation_rejected: 'Коллега отклонил приглашение',
  transfer: 'Вам предлагают стать владельцем', transfer_rejected: 'Коллега отказался от передачи проекта',
  left: 'Участник вышел из проекта', removed: 'Ваше участие завершено',
};

export function useInbox(profile: string) {
  return useQuery({
    queryKey: ['notifications', profile], enabled: !offline,
    queryFn: ({ signal }) => readVisible<components['schemas']['Notice'][]>('/notifications', signal),
  });
}

export function Notifications({ profile }: { profile: string }) {
  const inbox = useInbox(profile);
  const mark = useMutation({
    mutationFn: (id: string) => http.put('/notifications/' + id + '/seen', null, { headers: { 'X-FTTC-Action': 'edit' } }),
    onSettled: () => {
      assertCurrentSession();
      return refreshVisible(['notifications', profile]);
    },
  });
  return <>
    <header className="section-heading"><h1>Уведомления</h1><RefreshButton refresh={() => refreshVisible(['notifications', profile])} /></header>
    {mark.isError && <Alert type="error" title={errorMessage(mark.error)} />}
    {inbox.isError ? <ReadError error={inbox.error} retry={() => inbox.refetch()} />
      : inbox.isPending ? <p role="status">Загружаем уведомления…</p>
      : !inbox.data?.length ? <p className="panel empty">Пока нет уведомлений.</p>
      : <ul className="cards">{inbox.data.map(n => <li className="panel notice" key={n.id}>
        <div>
          <div className="tags">{!n.seen && <Tag color="blue">Новое</Tag>}
            <time className="meta-label">{new Date(n.created_at).toLocaleString('ru-RU')}</time></div>
          <h2>{labels[n.kind] ?? 'Изменение в проекте'}</h2>
          <Link to={'/projects/' + n.project_id}>{n.title}</Link>
        </div>
        {!n.seen && <Button disabled={mark.isPending} onClick={() => mark.mutate(n.id)}>Отметить прочитанным</Button>}
      </li>)}</ul>}
  </>;
}
