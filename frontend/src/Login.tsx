import { useState, type ReactNode } from 'react';
import { Alert, Button, Input } from 'antd';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, Eye, EyeOff } from 'lucide-react';
import type { components } from './schema';
import { changeSession, errorMessage, http, loginNotice, rememberDestination, type SignIn } from './session';
import { ReadError } from './ReadError';
import './login.css';

export function Login({ brand }: { brand: ReactNode }) {
  const options = useQuery({ queryKey: ['options'], queryFn: async ({ signal }) =>
    (await http.get<components['schemas']['LoginOptions']>('/auth/options', { signal })).data });
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState(loginNotice);
  const [visible, setVisible] = useState(false);
  async function enter(data: SignIn) {
    if (pending) return;
    setPending(true);
    setMessage(undefined);
    try { await changeSession(data); }
    catch (error) { setMessage(errorMessage(error)); setPending(false); }
  }
  if (options.data?.accounts) return <main className="login"><section className="panel">
    {brand}<h1>Требуется вход</h1>
    {options.data.accounts.map(([account, label], i) => <Button key={account} disabled={pending}
      type={i === 0 ? 'primary' : 'default'} onClick={() => enter({ account })}>{label}</Button>)}
    {message && <Alert type="error" title={message} />}
  </section></main>;

  return <main className="signin">
    <section className="signin-intro">
      {brand}
      <div className="signin-heading">Профессиональное<br />развитие<br />преподавателей</div>
      <svg viewBox="0 0 660 450" preserveAspectRatio="none" aria-hidden="true" fill="none">
        {Array.from({ length: 40 }, (_, i) => <path key={i} stroke="currentColor" strokeWidth="1.2"
          d={`M -40 ${180 + i * 7} C ${190 + i * 5} ${-240 + i * 12} ${335 - i * 4} ${645 - i * 8} 710 ${52 + i * 7}`} />)}
      </svg>
    </section>
    <section className="signin-body">
      <div className="signin-box">
        <h1>Вход в кабинет</h1>
        {options.isPending && <p role="status">Проверяем способы входа…</p>}
        {options.isError && <ReadError error={options.error} retry={() => options.refetch()} />}
        {options.data?.itmo && <Button block size="large" disabled={pending} href="/api/auth/oidc/login"
          onClick={rememberDestination}>Войти через ITMO ID</Button>}
        {options.data?.itmo && options.data.password && <div className="signin-or">или</div>}
        {message && <Alert role="alert" type="error" title={message} />}
        {options.data?.password && <form method="post" action="/api/auth/login" onSubmit={event => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          void enter({ login: String(form.get('login')).trim(), password: String(form.get('password')) });
        }}>
          <label htmlFor="login">Логин</label>
          <Input id="login" name="login" autoComplete="username" autoCapitalize="none" spellCheck={false}
            maxLength={128} required size="large" />
          <label htmlFor="password">Пароль</label>
          <Input id="password" name="password" type={visible ? 'text' : 'password'}
            maxLength={256} autoComplete="current-password" required size="large"
            suffix={<button className="reveal" type="button" aria-label={visible ? 'Скрыть пароль' : 'Показать пароль'}
              onClick={() => setVisible(!visible)}>{visible ? <EyeOff size={19} /> : <Eye size={19} />}</button>} />
          <Button type="primary" size="large" htmlType="submit" block loading={pending}>
            Войти <ArrowRight size={18} />
          </Button>
        </form>}
        {options.data && <p>{options.data.password ? 'Чтобы получить доступ или восстановить пароль, обратитесь к администратору.' :
          'Вход временно недоступен. Попробуйте позже.'}</p>}
      </div>
    </section>
  </main>;
}
