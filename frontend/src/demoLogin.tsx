import { createRoot } from 'react-dom/client';
import { Alert, Button, ConfigProvider, Form, Input, Select } from 'antd';
import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query';
import axios from 'axios';
import type { components } from './schema';
import { notifySessionChange } from './sessionChange';
import './demoLogin.css';

type Login = components['schemas']['DemoLogin'];
const profiles: Record<Login['account'], string> = {
  'teacher-a': 'Преподаватель А', 'supervisor-a': 'Руководитель А',
  'teacher-b': 'Преподаватель Б', 'supervisor-b': 'Руководитель Б',
  editor: 'Редактор', admin: 'Администратор',
};
const client = axios.create({ baseURL: '/api', adapter: 'xhr', timeout: 30_000 });
const queryClient = new QueryClient();

async function signIn(values: Login) {
  try {
    await client.post('/demo/login', values, { headers: { 'X-FTTC-Action': 'session' } });
  } catch (error) {
    // Axios errors can carry the submitted password in config.data.
    const status = axios.isAxiosError(error) ? error.response?.status : undefined;
    if (status === 401) throw new Error('Неверный демопароль. Проверьте пароль из приглашения.');
    if (status === 403) throw new Error('Не удалось войти с выбранным профилем.');
    if (status === 422 || status === 413) throw new Error('Проверьте профиль и демопароль.');
    throw new Error('Не удалось подключиться к кабинету. Попробуйте ещё раз.');
  }
}

function LoginForm() {
  const [form] = Form.useForm<Login>();
  const login = useMutation({
    // Only the form holds the password. Mutation variables and results contain no credentials.
    mutationFn: () => signIn(form.getFieldsValue()),
    retry: false, gcTime: 0, networkMode: 'always',
    onError: () => form.setFieldValue('password', ''),
    onSuccess: () => {
      notifySessionChange();
      form.resetFields(['password']);
      if (location.pathname === '/login') location.replace('/' + location.search + location.hash);
      else location.reload();
    },
  });
  return <section className="entry" aria-labelledby="entry-title"><div className="entry-inner">
    <h2 id="entry-title">Вход в кабинет</h2>
    <p className="intro">Выберите тестовый профиль и введите пароль из приглашения.</p>
    <Form<Login> form={form} name="demo-login" layout="vertical" requiredMark={false}
      initialValues={{ account: 'teacher-a' }} onFinish={() => login.mutate()} disabled={login.isPending}>
      <Form.Item name="account" label="Профиль" rules={[{ required: true, message: 'Выберите профиль.' }]}>
        <Select virtual={false} options={Object.entries(profiles).map(([value, label]) => ({ value, label }))} />
      </Form.Item>
      <Form.Item name="password" label="Демопароль" rules={[{ required: true, message: 'Введите демопароль из приглашения.' }]}>
        <Input.Password autoComplete="current-password" />
      </Form.Item>
      {login.error && <Alert className="login-error" type="error" role="alert" title={login.error.message} />}
      <Button type="primary" htmlType="submit" block loading={login.isPending}>Войти в кабинет</Button>
    </Form>
    <p className="demo-note">Демонстрационный стенд с вымышленными данными. Изменения сохраняются между показами.</p>
  </div></section>;
}

function DemoLogin() {
  return <main className="login">
    <section className="identity" aria-label="О платформе">
      <div className="brand"><b aria-hidden="true">PD</b><span>FTTC PROF DEV HUB</span></div>
      <div className="introduction">
        <p className="institution">ИТМО · Иностранные языки</p>
        <h1>Платформа развития преподавателей</h1>
        <p className="description">Индивидуальные планы развития, портфолио и встречи с руководителем в одном кабинете.</p>
      </div>
      <div className="sheets" aria-hidden="true"><i /><i /><i /></div>
    </section>
    <LoginForm />
  </main>;
}

createRoot(document.getElementById('root')!).render(
  <ConfigProvider theme={{token: { colorPrimary: '#2945c7', colorText: '#172039', colorBorder: '#aab4c6',
    fontFamily: 'Inter, "Segoe UI", Arial, sans-serif', controlHeight: 48, borderRadius: 8, fontSize: 16 }}}>
    <QueryClientProvider client={queryClient}><DemoLogin /></QueryClientProvider>
  </ConfigProvider>,
);
