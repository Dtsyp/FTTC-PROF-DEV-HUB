import { useMutation } from '@tanstack/react-query';
import { Alert, Button, Popconfirm, Tag } from 'antd';
import axios from 'axios';
import { Link } from 'react-router';
import { errorMessage, http, queryClient, refreshVisible } from './session';
import type { components } from './schema';
import './fostering.css';

type Task = components['schemas']['TaskApplication'];
type Person = components['schemas']['TeamRow'];
type Action = components['schemas']['TaskAction']['action'];
const status = {
  selected: 'В ИПР', pending: 'На рассмотрении', approved: 'В команде',
  declined: 'Отклонена', removed: 'Назначение снято', withdrawn: 'Отозвана',
};

function Places({ task }: { task: Task }) {
  const full = task.capacity !== null && task.occupied >= task.capacity;
  return <span className="task-places">
    {!task.active && <Tag>В архиве</Tag>}
    {task.capacity === null ? 'В команде: ' + task.occupied
      : 'Занято ' + task.occupied + ' из ' + task.capacity}
    {full && <Tag color="gold">Мест нет</Tag>}
  </span>;
}

function Decision({ task, planId, manager }: { task: Task; planId: string; manager: boolean }) {
  const change = useMutation({
    mutationFn: (action: Action) => http.put('/plans/' + planId + '/fostering/' + task.code, {
      action, expected_revision: task.revision, task_version: task.task_version,
      annual_version: task.annual_version,
    } satisfies components['schemas']['TaskAction'], { headers: { 'X-FTTC-Action': 'edit' } }),
    onSettled: async (_, error) => {
      const keys = [['plans', 'annual', planId], ['plans', 'team']];
      if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
        await Promise.all(keys.map(queryKey => queryClient.cancelQueries({ queryKey })));
        for (const queryKey of keys) queryClient.setQueriesData({ queryKey }, null);
        await refreshVisible(['profile']);
      }
      await Promise.all(keys.map(refreshVisible));
    },
  });
  const pending = task.status === 'pending';
  const approved = task.status === 'approved';
  const full = task.capacity !== null && task.occupied >= task.capacity;
  const leave = manager ? 'Снять с задачи' : 'Выйти из команды';
  return <div className="task-actions">
    <Tag color={approved ? 'green' : pending ? 'blue' : undefined}>{status[task.status]}</Tag>
    {approved && <Popconfirm key={[planId, task.task_version, task.revision].join('/')}
      title={leave + '?'} description="Место освободится для другой заявки."
      okText="Подтвердить" cancelText="Отмена" onConfirm={() => change.mutate(manager ? 'remove' : 'withdraw')}>
      <Button disabled={change.isPending}>{leave}</Button>
    </Popconfirm>}
    {manager && pending && <>
      <Button type="primary" disabled={!task.active || full || change.isPending}
        onClick={() => change.mutate('approve')}>Одобрить</Button>
      <Button disabled={change.isPending} onClick={() => change.mutate('decline')}>Отклонить</Button>
    </>}
    {!manager && pending && <Button disabled={change.isPending}
      onClick={() => change.mutate('withdraw')}>Отозвать заявку</Button>}
    {!manager && !approved && !pending && task.active &&
      <Button type="primary" disabled={change.isPending} onClick={() => change.mutate('apply')}>
        {task.status === 'selected' ? 'Подать заявку' : 'Подать снова'}
      </Button>}
    {change.isError && <Alert role="alert" type="error" title={errorMessage(change.error)} />}
  </div>;
}

export function MyApplications({ tasks, planId }: { tasks: Task[]; planId: string }) {
  if (!tasks.length) return null;
  return <div className="task-list">
    <h3>Заявки Fostering</h3>
    <p>После выбора задачи подайте заявку руководителю. Если мест нет, заявка может дождаться свободного места.</p>
    {tasks.map(task => <div className="task-row" key={task.code}>
      <div><strong>{task.name}</strong><Places task={task} /></div>
      <Decision task={task} planId={planId} manager={false} />
    </div>)}
  </div>;
}

export function Assignments({ people }: { people: Person[] }) {
  const groups = new Map<string, { person: Person; task: Task; load: number }[]>();
  for (const person of people) {
    const load = person.applications.filter(item => item.status === 'approved').length;
    for (const task of person.applications) {
      if (!['approved', 'pending'].includes(task.status)) continue;
      if (!groups.has(task.code)) groups.set(task.code, []);
      groups.get(task.code)!.push({ person, task, load });
    }
  }
  return <div className="task-list">
    <h3>Распределение по задачам Fostering</h3>
    <p>{groups.size ? 'Места учитываются по всей команде. Здесь видны только ваши сотрудники и число их назначений за год.'
      : 'Пока нет заявок и назначений. Преподаватель может подать заявку из своего ИПР.'}</p>
    {[...groups].map(([code, entries]) => <section key={code} className="task-group">
      <div className="task-heading"><h4>{entries[0].task.name}</h4><Places task={entries[0].task} /></div>
      {entries.map(({ person, task, load }) => <div className="task-row" key={person.id}>
        <div><Link to={'/plans?plan=' + person.plan_id}>{person.display_name}</Link>
          {task.name !== entries[0].task.name && <small>В ИПР · {task.name}</small>}
          <small>Назначений за год · {load}</small></div>
        <Decision task={task} planId={person.plan_id!} manager />
      </div>)}
    </section>)}
  </div>;
}
