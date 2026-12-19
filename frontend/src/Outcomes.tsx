import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { Alert, Button, Input, Tag } from 'antd';
import { CalendarDays, CheckCircle2, UserRound } from 'lucide-react';
import { Link } from 'react-router';
import { errorMessage, http, queryClient } from './session';
import { useOutcomeRead, usePrivateView, useOutcomeCommand, type PrintView, type Inbox, type Published } from './outcomeApi';
import { ReadError } from './ReadError';
import { RefreshButton } from './RefreshButton';
import './outcomes.css';

export const outcomeDate = (value: string) => new Date(value + 'T00:00:00Z').toLocaleDateString('ru-RU',
  { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
export const transferLabels = {
  not_requested: 'Перенос в ИПР не запрошен', pending: 'Ожидает передачи в ИПР',
  applied: 'Передано в черновик ИПР', offered: 'Предложено к существующему ИПР',
  conflict: 'Черновик не создан. Проверьте целевой год в новой редакции.',
  error: 'Ошибка передачи в ИПР. Руководитель может повторить передачу.',
};
export const statuses = { open: 'Открыто', active: 'В работе', done: 'Выполнено' };
export const kinds = { agreement: 'Договорённость', recommendation: 'Рекомендация' };

export function LineView({ line, withdrawn }: { line: Omit<Published['lines'][number], 'withdrawn'>; withdrawn?: boolean }) {
  return <div className="outcome-line">
    <div className="actions"><b>{kinds[line.kind]}</b>
      {line.status && <Tag color={line.status === 'done' ? 'green' : 'blue'}>{statuses[line.status]}</Tag>}
      {withdrawn && <Tag color="red">Рекомендация отозвана</Tag>}
      {line.track && <Tag>{line.track}</Tag>}
    </div>
    <p className="outcome-title">{line.text}</p>
    {line.reason && <p className="outcome-reason">Основание · {line.reason}</p>}
    <div className="outcome-meta">
      {line.responsible && <span><UserRound size={16} />{line.responsible === 'employee' ? 'Преподаватель' : 'Руководитель'}</span>}
      {line.due_date && <span><CalendarDays size={16} />До {outcomeDate(line.due_date)}</span>}
      {line.card_id && <Link to={'/catalogs/' + line.card_id}>Открыть возможность</Link>}
    </div>
  </div>;
}

type Received = { profile: string; item: Published; path: string; drafts: Map<string, string> };
const replyKey = (item: Published) => item.id + '/' + item.revision;

function Reply({ profile, item, path, drafts }: Received) {
  const command = useOutcomeCommand(profile, path, item.id);
  const [message, setMessage] = useState(drafts.get(replyKey(item)) ?? '');
  const revision = item.revision;
  return <div className="outcome-reply">
    {item.acknowledged ? <b className="ack"><CheckCircle2 size={18} />Ознакомление подтверждено</b> :
      <Button disabled={command.isPending} onClick={() => command.mutate({ action: 'ack', body: { revision } })}>
        Подтвердить ознакомление</Button>}
    {item.feedback ? <div><b>Ваш отклик</b><p>{item.feedback}</p></div> : <>
      <label>Отклик руководителю<Input.TextArea maxLength={4000} rows={3} value={message}
        onChange={e => { drafts.set(replyKey(item), e.target.value); setMessage(e.target.value); }} placeholder="Что стоит уточнить или обсудить?" /></label>
      <Button type="primary" disabled={command.isPending || !message.trim()}
        onClick={() => command.mutate({ action: 'feedback', body: { revision, message } })}>Отправить отклик</Button>
    </>}
    {command.isError && <Alert type="error" role="alert" title={errorMessage(command.error)} />}
  </div>;
}

export function OutcomeNotice({ profile }: { profile: string }) {
  const query = useOutcomeRead<Inbox>(profile, '/outcomes/inbox', 30000);
  const visible = usePrivateView(profile, '/outcomes/inbox');
  const inbox = visible ? query.data : null;
  if (query.isError || !inbox?.unread) return null;
  const next = inbox.items.find(item => !item.acknowledged);
  return <div className="outcome-notice">
    <Link to={inbox.unread === 1 && next ? '/outcomes/' + next.id : '/outcomes'}>
      Новые итоги встреч · {inbox.unread}</Link>
  </div>;
}

function PrintButton({ item, profile, path }: Pick<Received, 'item' | 'profile' | 'path'>) {
  const [copy, setCopy] = useState<PrintView>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), [item]);
  async function print() {
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    setFailed(false);
    try {
      const { data } = await http.get<PrintView>('/outcomes/' + item.id + '/print', { signal: controller.signal });
      if (controller.signal.aborted || document.hidden) return;
      flushSync(() => setCopy(data));
      try {
        window.print();
      } finally {
        // A fresh print check can reveal an earlier revocation or catalog change.
        if (data.revision !== item.revision || JSON.stringify(data.lines) !== JSON.stringify(item.lines)) {
          await queryClient.resetQueries({ queryKey: ['outcomes', profile, path] });
        }
      }
    } catch {
      if (!controller.signal.aborted) {
        setFailed(true);
        await queryClient.resetQueries({ queryKey: ['outcomes', profile, path] });
      }
    } finally {
      setCopy(undefined);
      setBusy(false);
    }
  }
  return <>
    <Button onClick={print} loading={busy}>Распечатать итоги</Button>
    {failed && <p role="alert">Проверьте доступ и повторите печать.</p>}
    {copy && <div className="outcome-print"><h2>Встреча · {outcomeDate(copy.meeting_date)}</h2>
      <p>Учебный год {copy.target_year}/{copy.target_year + 1}</p>
      {copy.lines.map((line, i) => <LineView key={i} line={line} withdrawn={line.withdrawn} />)}
    </div>}
  </>;
}

function Publication({ profile, item, path, drafts }: Received) {
  return <article className="panel outcome">
    <div className="outcome-heading"><div>
      <h2><Link to={'/outcomes/' + item.id}>Встреча · {outcomeDate(item.meeting_date)}</Link></h2>
      <p className="hint">Учебный год {item.target_year}/{item.target_year + 1}</p>
    </div><PrintButton item={item} profile={profile} path={path} /></div>
    {item.lines.map((line, i) => <LineView key={i} line={line} withdrawn={line.withdrawn} />)}
    {item.draft_id ? <Link to={'/plans?draft=' + item.draft_id}>Открыть черновик ИПР · {item.target_year}/{item.target_year + 1}</Link> :
      item.lines.some(l => l.kind === 'recommendation') && item.transfer_status !== 'not_requested' &&
      <p className="hint">{item.transfer_status === 'conflict' ? 'Черновик не создан. Уточните год у руководителя.' :
        transferLabels[item.transfer_status]}</p>}
    <Reply drafts={drafts} key={item.revision} profile={profile} path={path} item={item} />
  </article>;
}

export function Outcomes({ profile, id }: { profile: string; id?: string }) {
  const path = id ? '/outcomes/' + encodeURIComponent(id) : '/outcomes';
  const query = useOutcomeRead<Published | Published[]>(profile, path);
  const visible = usePrivateView(profile, path);
  const drafts = useRef(new Map<string, string>());
  useEffect(() => {
    if (query.data === undefined) return;
    const items = !query.data ? [] : Array.isArray(query.data) ? query.data : [query.data];
    const allowed = new Set(items.filter(item => !item.feedback).map(replyKey));
    for (const key of drafts.current.keys()) if (!allowed.has(key)) drafts.current.delete(key);
  }, [query.data]);
  const items = !query.data ? [] : Array.isArray(query.data) ? [...query.data].sort((a, b) =>
    b.meeting_date.localeCompare(a.meeting_date)) : [query.data];
  return <>
    {id && <nav className="breadcrumb"><Link to="/outcomes">Все итоги встреч</Link></nav>}
    <header className="section-heading"><h1>Итоги встреч</h1>
      <RefreshButton refresh={query.refetch} label="Обновить итоги" /></header>
    {!visible || query.isPending ? <p role="status">Проверяем доступ…</p> :
      query.isError ? <ReadError error={query.error} retry={() => query.refetch()} /> :
      !items.length ? <p className="panel empty">{id ? 'Эти итоги недоступны.' : 'Опубликованных итогов пока нет.'}</p> :
      <div className="outcome-list">{items.map(item =>
        <Publication drafts={drafts.current} key={item.id} profile={profile} item={item} path={path} />)}</div>}
  </>;
}
