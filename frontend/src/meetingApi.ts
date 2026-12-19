import { skipToken, useMutation, useQuery } from '@tanstack/react-query';
import axios from 'axios';
import type { components } from './schema';
import { http, queryClient, readVisible } from './session';

type Schema = components['schemas'];
export type Meeting = Schema['Meeting'];
export type MeetingCreate = Schema['MeetingCreate'];
const employeeUrl = (id: string) => '/employees/' + encodeURIComponent(id);
const historyKey = (profile: string, employee: string) => ['meetings', profile, employee, 'history'];

// Only the current submission lives in this document's QueryClient. A temporary
// read failure may unmount every meeting screen; ending the session clears the client.
const attemptKey = ['meeting-submission'] as const;
type Attempt = {
  profile: string; employee: string; body: MeetingCreate; validationRejected?: boolean; receipt?: Schema['MeetingSaved'];
};

export function clearMeetingAttempt() {
  queryClient.setQueryData(attemptKey, null);
}

function currentAttempt() {
  return queryClient.getQueryData<Attempt | null>(attemptKey);
}

export function useMeetingAttempt(profile: string, employee: string, plan: string) {
  const { data } = useQuery<Attempt | null>({
    queryKey: attemptKey, queryFn: skipToken, gcTime: Infinity,
  });
  return data?.profile === profile && data.employee === employee && data.body.plan_id === plan ? data : null;
}

const employeesKey = (profile: string) => ['meetings', profile, 'employees'];
const yearsKey = (profile: string, employee: string) => ['meetings', profile, employee, 'years'];

// A denied child read can mean reassignment. Recheck the visible selectors immediately.
function recheckEmployees(profile: string) {
  void queryClient.invalidateQueries({ queryKey: employeesKey(profile) });
}

export function useMeetingEmployees(profile: string) {
  return useQuery({
    queryKey: employeesKey(profile),
    queryFn: async ({ signal }) => {
      const data = await readVisible<Schema['EmployeeList']>('/employees', signal);
      const attempt = currentAttempt();
      if (attempt?.profile === profile && !data?.items.some(item => item.id === attempt.employee)) clearMeetingAttempt();
      return data;
    },
  });
}

export function useAnnualOptions(profile: string, employee: string) {
  return useQuery({
    queryKey: yearsKey(profile, employee),
    queryFn: async ({ signal }) => {
      const data = await readVisible<Schema['AnnualOptions']>(employeeUrl(employee) + '/annual-plans', signal);
      if (!data) recheckEmployees(profile);
      const attempt = currentAttempt();
      if (attempt?.profile === profile && attempt.employee === employee &&
          !data?.items.some(item => item.id === attempt.body.plan_id)) clearMeetingAttempt();
      return data;
    },
  });
}

export function useAnnualComparison(profile: string, employee: string, plan: string) {
  return useQuery({
    queryKey: ['meetings', profile, employee, 'plan', plan],
    queryFn: async ({ signal }) => {
      const data = await readVisible<Schema['AnnualPlan']>(employeeUrl(employee) + '/annual-plans/' + encodeURIComponent(plan), signal);
      if (!data) {
        const attempt = currentAttempt();
        if (attempt?.profile === profile && attempt.employee === employee && attempt.body.plan_id === plan) clearMeetingAttempt();
        recheckEmployees(profile);
        void queryClient.invalidateQueries({ queryKey: yearsKey(profile, employee) });
      }
      return data;
    },
  });
}

export function useMeetingHistory(profile: string, employee: string) {
  return useQuery({
    queryKey: historyKey(profile, employee),
    queryFn: async ({ signal }) => {
      const data = await readVisible<Schema['MeetingHistory']>(employeeUrl(employee) + '/meetings', signal);
      if (!data) recheckEmployees(profile);
      return data;
    },
  });
}

export function useMeeting(profile: string, id: string) {
  return useQuery({
    queryKey: ['meetings', profile, 'detail', id],
    networkMode: 'always', refetchOnReconnect: 'always',
    queryFn: ({ signal }) => readVisible<Meeting>('/meetings/' + encodeURIComponent(id), signal),
  });
}

export function useSaveMeeting(profile: string, employee: string) {
  const mutation = useMutation({
    gcTime: 0,
    mutationFn: async (body: MeetingCreate) => {
      const response = await http.post<Schema['MeetingSaved']>(employeeUrl(employee) + '/meetings', body, {
        headers: { 'X-FTTC-Action': 'edit' },
      });
      return response.data;
    },
    onSuccess: (receipt, body) => {
      const attempt = currentAttempt();
      if (attempt?.body.request_id === body.request_id) {
        queryClient.setQueryData<Attempt>(attemptKey, { ...attempt, receipt });
      }
      return queryClient.invalidateQueries({ queryKey: historyKey(profile, employee) });
    },
    onError: (error, body) => {
      const status = axios.isAxiosError(error) ? error.response?.status : undefined;
      const attempt = currentAttempt();
      if (attempt?.body.request_id === body.request_id) {
        if (status === 422) queryClient.setQueryData<Attempt>(attemptKey, { ...attempt, validationRejected: true });
        else if (status && [400, 401, 403, 404, 409].includes(status)) clearMeetingAttempt();
      }
      if (status === 403 || status === 404) {
        // An assignment may have ended. Drop the comparison before any retry can fail.
        recheckEmployees(profile);
        return queryClient.resetQueries({ queryKey: ['meetings', profile, employee] });
      }
      return queryClient.invalidateQueries({ queryKey: ['meetings', profile] });
    },
  });

  function submit(body: MeetingCreate) {
    const attempt = currentAttempt();
    if (attempt?.profile === profile && attempt.employee === employee &&
        attempt.body.plan_id === body.plan_id && !attempt.validationRejected) {
      mutation.mutate(attempt.body);
    } else {
      queryClient.setQueryData<Attempt>(attemptKey, { profile, employee, body });
      mutation.mutate(body);
    }
  }
  return { mutation, submit };
}
