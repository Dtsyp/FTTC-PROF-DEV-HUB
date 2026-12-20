import { useMutation, useQuery } from '@tanstack/react-query';
import axios from 'axios';
import { useEffect } from 'react';
import { Link, Navigate } from 'react-router';
import { Alert, Button, Tag } from 'antd';
import { assertCurrentSession, errorMessage, http, offline, queryClient, readVisible, refreshVisible } from './session';
import { RefreshButton } from './RefreshButton';
import { ReadError } from './ReadError';
import type { components } from './schema';

const labels: Record<string, string> = {
  catalog_venue: 'Изменилась площадка мероприятия',
  catalog_event_format: 'Изменился формат мероприятия',
  catalog_both: 'Изменились площадка и формат мероприятия',
  participation: 'Обновлено решение об участии',
  outcome: 'Опубликованы итоги встречи',
  application: 'Новая заявка на участие', invitation: 'Вас пригласили в проект',
  accepted: 'Вашу заявку приняли', rejected: 'Вашу заявку отклонили',
  invitation_accepted: 'Коллега принял приглашение', invitation_rejected: 'Коллега отклонил приглашение',
  transfer: 'Вам предлагают стать владельцем', transfer_rejected: 'Коллега отказался от передачи проекта',
  left: 'Участник вышел из проекта', removed: 'Ваше участие завершено',
};

export function useInbox(profile: string) {
  return useQuery({
    queryKey: ['notifications', profile], enabled: !offline, networkMode: 'always',
    queryFn: ({ signal }) => readVisible<components['schemas']['Notice'][]>('/notifications', signal),
  });
}

export function NoticeDestination({ profile, id }: { profile: string; id: string }) {
  const target = useQuery({
    queryKey: ['notice-destination', profile, id],
    queryFn: ({ signal }) => readVisible<components['schemas']['Destination']>(
      '/notifications/' + encodeURIComponent(id) + '/destination', signal),
  });
  useEffect(() => {
    if (target.data === null) void queryClient.resetQueries({ queryKey: ['notifications', profile] });
  }, [target.data, profile]);
  if (target.isError) return <ReadError error={target.error} retry={target.refetch} />;
  if (target.isPending) return <p role="status">Проверяем доступ…</p>;
  if (!target.data) return <section className="panel"><h1>Уведомление недоступно</h1>
    <Link to="/notifications">К уведомлениям</Link></section>;
  const { section, target_id } = target.data;
  return <Navigate replace to={section === 'portfolio' ? '/portfolio#basis-' + target_id : '/' + section + '/' + target_id} />;
}

export function Notifications({ profile }: { profile: string }) {
  const inbox = useInbox(profile);
  const mark = useMutation({
    mutationFn: (id: string) => http.put('/notifications/' + id + '/seen', null, { headers: { 'X-FTTC-Action': 'edit' } }),
    onSettled: async (_, error, id) => {
      const queryKey = ['notifications', profile];
      await queryClient.cancelQueries({ queryKey });
      assertCurrentSession();
      if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
        queryClient.setQueryData<components['schemas']['Notice'][] | null>(
          queryKey, data => data?.filter(n => n.id !== id) ?? data);
      }
      await queryClient.invalidateQueries({ queryKey });
    },
  });
  return <>
    <header className="section-heading"><h1>Уведомления</h1><RefreshButton refresh={() => refreshVisible(['notifications', profile])} /></header>
    {mark.isError && <Alert type="error" title={errorMessage(mark.error)} />}
    {inbox.isError ? <ReadError error={inbox.error} retry={() => inbox.refetch()} />
      : inbox.isPending ? <p role="status">Загружаем уведомления…</p>
      : !inbox.data?.length ? <p className="panel empty">Пока нет уведомлений.</p>
      : <ul className="cards">{inbox.data.map(n => <li className="panel notice" key={n.id} data-unread={!n.seen}>
        <div>
          <div className="tags">{!n.seen && <Tag color="blue">Новое</Tag>}
            <time className="meta-label">{new Date(n.created_at).toLocaleString('ru-RU')}</time></div>
          <h2>{labels[n.kind] ?? 'Изменение в проекте'}</h2>
          <Link to={'/notifications/' + n.id}>{n.title}</Link>
        </div>
        {!n.seen && <Button disabled={mark.isPending} onClick={() => mark.mutate(n.id)}>Отметить прочитанным</Button>}
      </li>)}</ul>}
  </>;
}
