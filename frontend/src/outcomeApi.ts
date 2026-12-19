import { useEffect, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import axios from 'axios';
import { http, queryClient, readVisible } from './session';
import type { components } from './schema';

type Schema = components['schemas'];
export type PrintView = Schema['PrintableOutcome'];
export type ReleaseRecord = Schema['ReleaseRecord'];
export type Inbox = Schema['OutcomeInbox'];
export type Mask = Schema['Approval']['fields'];
export type SharedField = Mask[string][number];
export type Line = Schema['DraftLine'];
export type Workspace = Schema['OutcomeWorkspace'];
export type Published = Schema['PublishedOutcome'];
export type Release = Schema['Release'];
type Command = { action: 'draft'; body: Schema['Draft'] }
  | { action: 'retry'; body: Schema['Retry'] }
  | { action: 'publish'; body: Schema['Approval'] }
  | { action: 'withdraw'; body: Schema['Change'] }
  | { action: 'hide'; body: Schema['Hide'] }
  | { action: 'ack'; body: Schema['Acknowledgement'] }
  | { action: 'feedback'; body: Schema['Feedback'] };

export const authorPath = (id: string) => '/meetings/' + encodeURIComponent(id) + '/outcomes';
const key = (profile: string, path: string) => ['outcomes', profile, path];

export function useOutcomeRead<T>(profile: string, path: string, interval = 5000) {
  return useQuery({
    queryKey: key(profile, path), queryFn: ({ signal }) => readVisible<T>(path, signal),
    refetchInterval: interval, gcTime: 0, networkMode: 'always', refetchOnReconnect: 'always',
  });
}

export function useOutcomeCommand(profile: string, path: string, release?: string) {
  const scope = { queryKey: key(profile, path) };
  return useMutation({
    gcTime: 0,
    mutationFn: async ({ action, body }: Command) => {
      const base = release ? '/outcomes/' + release : path;
      await http.request({ url: base + '/' + action, method: action === 'draft' ? 'put' : 'post',
        data: body, headers: { 'X-FTTC-Action': 'edit' } });
    },
    onSuccess: () => queryClient.invalidateQueries(scope),
    onError: async error => {
      const status = axios.isAxiosError(error) && error.response?.status;
      if (status === 403 || status === 404 || (release && status === 409)) {
        await queryClient.resetQueries(scope);
        if (!release) await queryClient.invalidateQueries({ queryKey: ['meetings', profile] });
      } else if (status !== 422) {
        await queryClient.invalidateQueries(scope);
      }
    },
  });
}

// A frozen tab must not paint its old snapshot before the new permission check.
export function usePrivateView(profile: string, path: string, meeting?: string) {
  const [visible, setVisible] = useState(!document.hidden);
  useEffect(() => {
    let generation = 0;
    const onVisibility = async () => {
      const current = ++generation;
      const scopes = [{ queryKey: key(profile, path) }];
      if (meeting) scopes.push({ queryKey: ['meetings', profile, 'detail', meeting] });
      setVisible(false);
      await Promise.all(scopes.map(scope => queryClient.cancelQueries(scope)));
      if (document.hidden || current !== generation) return;
      await Promise.all(scopes.map(scope => queryClient.invalidateQueries(scope)));
      if (current === generation && !document.hidden) setVisible(true);
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => { generation++; document.removeEventListener('visibilitychange', onVisibility); };
  }, [profile, path, meeting]);
  return visible;
}
