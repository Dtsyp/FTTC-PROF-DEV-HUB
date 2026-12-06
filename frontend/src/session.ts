import axios, { CanceledError } from 'axios';
import { QueryClient, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { sessionChangeKey as changeKey } from './sessionChange';

export type Profile = components['schemas']['Profile'];

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: false, refetchInterval: 30_000, gcTime: 0 },
    mutations: { retry: false },
  },
});

export const http = axios.create({ baseURL: '/api', adapter: 'xhr', timeout: 15_000 });

function sessionMarker() {
  try { return localStorage.getItem(changeKey); }
  catch { return null; }
}

const initialMarker = sessionMarker();
let closed = false;
let profileId: string | undefined;

function closeSession() {
  if (closed) return;
  closed = true;
  // Hide even forms with unsaved text before the document enters the back/forward cache.
  document.getElementById('root')!.hidden = true;
  void queryClient.cancelQueries();
  queryClient.clear();
}

function restartSession() {
  if (closed) return;
  closeSession();
  location.reload();
}

export function assertCurrentSession() {
  if (initialMarker !== sessionMarker()) restartSession();
  if (closed) throw new CanceledError('Профиль изменился');
}

window.addEventListener('storage', event => {
  if (event.key === changeKey || event.key === null) restartSession();
});
if ('BroadcastChannel' in window) {
  const channel = new BroadcastChannel(changeKey);
  channel.addEventListener('message', restartSession);
  window.addEventListener('pagehide', () => channel.close());
}
window.addEventListener('pagehide', closeSession);
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
window.addEventListener('focus', () => {
  if (!closed) void queryClient.invalidateQueries();
});

http.interceptors.request.use(config => {
  assertCurrentSession();
  return config;
});
http.interceptors.response.use(response => {
  assertCurrentSession();
  return response;
}, error => {
  assertCurrentSession();
  if (axios.isAxiosError(error) && error.response?.status === 401 && profileId) restartSession();
  return Promise.reject(error);
});

export function useProfile() {
  return useQuery({
    queryKey: ['profile'],
    queryFn: async ({ signal }) => {
      try {
        const { data } = await http.get<Profile>('/me', { signal });
        if (profileId && profileId !== data.id) restartSession();
        assertCurrentSession();
        profileId = data.id;
        return data;
      } catch (error) {
        if (axios.isAxiosError(error) && [401, 403, 404].includes(error.response?.status ?? 0)) {
          if (profileId) restartSession();
          return null;
        }
        throw error;
      }
    },
  });
}

export async function readVisible<T>(path: string, signal: AbortSignal): Promise<T | null> {
  try {
    const response = await http.get<T>(path, { signal });
    return response.data;
  } catch (error) {
    if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
      // Replace previous data in Query's cache, including after a background refetch.
      return null;
    }
    throw error;
  }
}

export function errorMessage(error: unknown) {
  if (axios.isAxiosError(error)) {
    const detail: unknown = error.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (error.response?.status === 422) return 'Проверьте значения в полях формы.';
  }
  return 'Сервер не подтвердил запрос. Проверьте подключение и повторите попытку.';
}
