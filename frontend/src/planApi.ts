import axios from 'axios';
import { type Query, useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { assertCurrentSession, http, offline, queryClient, readVisible } from './session';

type Schema = components['schemas'];
export type AnnualPlan = Schema['AnnualPlan'];
export type PlanSummary = Omit<AnnualPlan, 'activities' | 'tracks'>;
type PlanList = { items: PlanSummary[]; total: number };

export function usePlans() {
  return useQuery({
    queryKey: ['plans', 'list'],
    queryFn: ({ signal }) => readVisible<PlanList>('/plans', signal),
  });
}

export function usePlan(id: string) {
  return useQuery({
    queryKey: ['plans', 'detail', id],
    enabled: !!id,
    queryFn: ({ signal }) => readVisible<AnnualPlan>('/plans/' + encodeURIComponent(id), signal),
  });
}

class PlanUnavailable extends Error {}

export function useComparison(first: PlanSummary, second: PlanSummary) {
  return useQuery({
    // Keep both years in one cache entry, invalidated by plan and participation changes.
    queryKey: ['plans', 'detail', 'comparison', first.owner_id, first.id, second.id],
    enabled: first.start_year !== second.start_year,
    queryFn: async ({ signal }) => {
      async function load(expected: PlanSummary) {
        const plan = await readVisible<AnnualPlan>('/plans/' + encodeURIComponent(expected.id), signal);
        // Reject immediately even if the other request is still in flight.
        if (!plan?.editable || plan.id !== expected.id || plan.owner_id !== expected.owner_id
          || plan.start_year !== expected.start_year) throw new PlanUnavailable();
        return plan;
      }
      try {
        return await Promise.all([load(first), load(second)]);
      } catch (error) {
        if (error instanceof PlanUnavailable) return null;
        throw error;
      }
    },
  });
}

type Change =
  | { action: 'create'; body: Schema['PlanCreate'] }
  | { action: 'tracks'; body: Schema['TrackSelection'] }
  | { action: 'goal'; body: Schema['PlanEdit'] }
  | { action: 'add'; body: Schema['Activity'] }
  | { action: 'description'; activity: string; body: Schema['DescriptionEdit'] }
  | { action: 'result'; activity: string; body: Schema['Result'] };

const changeKey = 'fttc-plan-change';
export async function refreshPlans(action?: Change['action']) {
  function affected({ queryKey: [resource, view, path, section] }: Query) {
    if (resource === 'outcomes' && typeof path === 'string' && path.startsWith('/plan-drafts')) return true;
    if (resource === 'plans' && view === 'list') return !action || action === 'create' || action === 'goal';
    if (resource === 'participation-plans') return !action || action === 'create' || action === 'tracks';
    return (resource === 'plans' && view === 'detail') || (resource === 'meetings' && section === 'plan');
  }
  // A first GET may still contain the state from before another tab saved the plan.
  await queryClient.cancelQueries({ predicate: affected });
  assertCurrentSession();
  await queryClient.invalidateQueries({ predicate: affected });
}

export function signalPlanChange() {
  assertCurrentSession();
  try { if (!offline) localStorage.setItem(changeKey, crypto.randomUUID()); }
  catch { /* Refresh the current tab even when storage is unavailable. */ }
}

window.addEventListener('storage', event => {
  // Only signal that the authorized projections must be fetched again.
  if (event.key === changeKey) void refreshPlans();
});

export function usePlanChange(id: string) {
  const config = { headers: { 'X-FTTC-Action': 'edit' } };
  const url = '/plans/' + encodeURIComponent(id);
  return useMutation({
    mutationFn: async (change: Change) => {
      switch (change.action) {
        case 'create': return (await http.post<PlanSummary>('/plans', change.body, config)).data.id;
        case 'tracks': await http.put(url + '/tracks', change.body, config); break;
        case 'goal': await http.patch(url, change.body, config); break;
        case 'add': await http.post(url + '/activities', change.body, config); break;
        case 'description':
          await http.put(url + '/activities/' + change.activity + '/description', change.body, config);
          break;
        case 'result': await http.patch(url + '/activities/' + change.activity, change.body, config); break;
      }
      return id;
    },
    onSuccess: signalPlanChange,
    onSettled: (_data, error, change) => {
      if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
        // Never fall back to a plan denied by a write, even if the next GET fails.
        return queryClient.resetQueries({ queryKey: ['plans'] });
      }
      return refreshPlans(change.action);
    },
  });
}
