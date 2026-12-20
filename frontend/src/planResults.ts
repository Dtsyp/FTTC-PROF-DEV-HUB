import type { AnnualPlan } from './planApi';

type Activity = AnnualPlan['activities'][number];

// A manual result also sets marked. A catalog mark also has a result label.
// Only the field belonging to the source determines whether the position is done.
export function activityResult(item: Activity) {
  if (item.source === 'catalog' && item.marked && item.result === 'подтверждено независимо') return 'Подтверждено независимо';
  if (item.source === 'catalog') return item.marked ? 'Отмечено преподавателем' : null;
  return item.result?.trim() || null;
}

export function trackSummaries(plan: AnnualPlan) {
  // AnnualPlan already contains only active positions, ordered by the plan deadline.
  const groups = plan.tracks.filter(track => track.selected).map(track => ({
    ...track, items: [] as Activity[], manual: 0, marks: 0, confirmed: 0,
  }));
  const byCode = new Map(groups.map(group => [group.code, group]));
  for (const item of plan.activities) {
    const group = byCode.get(item.track);
    if (!group) continue;
    group.items.push(item);
    if (!activityResult(item)) continue;
    if (item.source === 'manual') group.manual++;
    else if (item.result === 'подтверждено независимо') group.confirmed++;
    else group.marks++;
  }
  return groups;
}
