import axios, { CanceledError } from 'axios';
import { QueryClient, useQuery } from '@tanstack/react-query';
import type { components } from './schema';

export type Profile = components['schemas']['Profile'];

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: false, refetchInterval: 30_000, gcTime: 0 },
    mutations: { retry: false },
  },
});

export const http = axios.create({ baseURL: '/api', adapter: 'xhr', timeout: 15_000 });
declare const __FTTC_PREVIEW__: boolean;
export const offline = typeof __FTTC_PREVIEW__ !== 'undefined' && __FTTC_PREVIEW__;
const changeKey = 'fttc-session-change';

function sessionMarker() {
  if (offline) return null;
  try { return localStorage.getItem(changeKey); }
  catch { return null; }
}

function announceChange() {
  try { localStorage.setItem(changeKey, crypto.randomUUID()); }
  catch {
    if ('BroadcastChannel' in window) {
      const channel = new BroadcastChannel(changeKey);
      channel.postMessage('changed');
      channel.close();
    }
  }
}

const destination = 'fttc-login-destination';
let returnedFromITMO = false;
export function rememberDestination() {
  try { sessionStorage.setItem(destination, location.href); } catch { /* Fall back to home. */ }
}

function finishITMO() {
  if (offline || location.pathname !== '/') return;
  const result = new URLSearchParams(location.search).get('login');
  if (!result) return;
  let target = '/';
  try {
    const saved = sessionStorage.getItem(destination);
    sessionStorage.removeItem(destination);
    if (result === 'success' && saved && new URL(saved).origin === location.origin) {
      target = saved;
      returnedFromITMO = true;
    }
  } catch { /* Storage is optional. */ }
  history.replaceState(null, '', target);
  if (result === 'success') return;
  else if (result === 'denied') return 'ITMO ID не связан с активной учётной записью. Обратитесь к администратору.';
  else return 'Не удалось войти через ITMO ID. Попробуйте ещё раз или используйте пароль.';
}

export const loginNotice = finishITMO();
let initialMarker = sessionMarker();
let closed = false;
let profileId: string | undefined;

export function resetPreview() {
  if (offline) profileId = undefined;
}

export type SignIn = { login: string; password: string } | { account: string };

export async function changeSession(data?: SignIn) {
  const path = !data ? '/auth/logout' : 'account' in data ? '/auth/local-login' : '/auth/login';
  const response = await http.post(path, data, { timeout: 5000, headers: { 'X-FTTC-Action': 'session' } });
  if (response.status !== 204) throw new Error('Смена профиля не подтверждена');
  closeSession();
  announceChange();
  if (data) location.reload();
  else location.replace('/');
}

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
  if (!offline && (event.key === changeKey || event.key === null)) restartSession();
});
if (!offline && 'BroadcastChannel' in window) {
  const channel = new BroadcastChannel(changeKey);
  channel.addEventListener('message', restartSession);
  window.addEventListener('pagehide', () => channel.close());
}
window.addEventListener('pagehide', closeSession);
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
window.addEventListener('focus', async () => {
  if (closed) return;
  // invalidateQueries would reuse an initial GET sent before publication changed.
  await queryClient.cancelQueries({ predicate: q => q.state.status === 'pending'
    && (q.queryKey[0] === 'notice-destination' || q.queryKey[0] === 'references' || q.queryKey[0] === 'colleagues' || q.queryKey[0] === 'notifications' || q.queryKey[0] === 'projects' || q.queryKey[0] === 'outcomes' || q.queryKey[0] === 'achievements' || q.queryKey[0] === 'catalogs' || q.queryKey[0] === 'participations'
      || q.queryKey[0] === 'plans' || (q.queryKey[0] === 'meetings' && q.queryKey[3] === 'plan')) });
  if (!closed) void queryClient.invalidateQueries();
});

http.interceptors.request.use(config => {
  assertCurrentSession();
  if (!offline && profileId) config.headers.set('X-FTTC-Profile', profileId);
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
        if (returnedFromITMO) {
          returnedFromITMO = false;
          announceChange();
          initialMarker = sessionMarker();
        }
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

export async function readVisible<T>(path: string, signal: AbortSignal, body?: object): Promise<T | null> {
  try {
    const response = body === undefined
      ? await http.get<T>(path, { signal })
      : await http.post<T>(path, body, { signal });
    return response.data;
  } catch (error) {
    if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
      // Replace previous data in Query's cache, including after a background refetch.
      return null;
    }
    throw error;
  }
}

// Also cancel the initial read, which invalidateQueries alone would reuse.
export async function refreshVisible(queryKey: readonly unknown[]) {
  await queryClient.cancelQueries({ queryKey });
  assertCurrentSession();
  return queryClient.invalidateQueries({ queryKey });
}

export function errorMessage(error: unknown) {
  if (axios.isAxiosError(error)) {
    const detail: unknown = error.response?.data?.detail;
    // Our API supplies a user-facing recovery message for temporary unavailability.
    const status = error.response?.status;
    if (typeof detail === 'string' && detail.trim() && status && (status < 500 || status === 503)) return detail;
    if (error.response?.status === 422) return 'Проверьте значения в полях формы.';
  }
  return 'Сервер не подтвердил запрос. Проверьте подключение и повторите попытку.';
}
