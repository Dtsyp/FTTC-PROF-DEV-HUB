import { ChevronDown } from 'lucide-react';
import type { AnnualPlan } from './planApi';
import { activityResult, trackSummaries } from './planResults';
import './trackSummary.css';

const date = new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC' });

export function TrackSummary({ plan }: { plan: AnnualPlan }) {
  return <div className="track-summary">
    {trackSummaries(plan).map(({ code, name, items, manual, marks }) => {
      const done = manual + marks;
      if (!items.length) return <div className="track-empty" key={code}>
        <b>{name}</b><span>Нет активностей</span>
      </div>;
      return <details key={plan.id + code}>
        <summary>
          <b>{name}</b>
          <span>В плане <strong>{items.length}</strong></span>
          <span className="track-done">С результатом <strong>{done}</strong></span>
          <span>Без результата <strong>{items.length - done}</strong></span>
          <small>Вручную {manual} · Самоотметки {marks}</small>
          <ChevronDown size={18} aria-hidden="true" />
        </summary>
        <ul>{items.map(item => {
          const result = activityResult(item);
          return <li key={item.id}>
            <div><b>{item.title}</b>
              <small>{item.source === 'manual' ? 'Вручную' : 'Каталог'} · Срок <time dateTime={item.due_date}>
                {date.format(new Date(item.due_date))}</time></small>
            </div>
            <div className={result ? 'track-result' : 'empty'}>{result ?? 'Без результата'}</div>
          </li>;
        })}</ul>
      </details>;
    })}
  </div>;
}
