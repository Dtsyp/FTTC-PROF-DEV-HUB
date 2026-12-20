import { ChevronDown } from 'lucide-react';
import type { AnnualPlan } from './planApi';
import { activityResult, trackSummaries } from './planResults';
import './trackSummary.css';

const date = new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC' });

export function TrackSummary({ plan }: { plan: AnnualPlan }) {
  return <div className="track-summary">
    {trackSummaries(plan).map(({ code, name, items, manual, marks, confirmed }) => {
      const done = manual + marks + confirmed;
      const counts = <>
        <span className="track-name"><b>{name}</b>
          <small>{items.length ? `Вручную ${manual} · Самоотметки ${marks}` : 'Нет активностей'}{confirmed > 0 && ` · Подтверждено ${confirmed}`}</small>
        </span>
        <span>В плане <strong>{items.length}</strong></span>
        <span className="track-done">С результатом <strong>{done}</strong></span>
        <span>Без результата <strong>{items.length - done}</strong></span>
      </>;
      if (!items.length) return <div className="track-empty" key={code}>{counts}</div>;
      return <details key={plan.id + code}>
        <summary>{counts}<ChevronDown size={18} aria-hidden="true" /></summary>
        <ul>{items.map(item => {
          const result = activityResult(item);
          return <li key={item.id}>
            <b>{item.title}</b>
            <span>{item.source === 'manual' ? 'Вручную' : 'Каталог'}</span>
            <time dateTime={item.due_date}>Срок {date.format(new Date(item.due_date))}</time>
            <span className={result ? 'track-result' : 'empty'}>{result ?? 'Без результата'}</span>
          </li>;
        })}</ul>
      </details>;
    })}
  </div>;
}
