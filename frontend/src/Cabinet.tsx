import { useEffect, useState } from 'react';
import { ConfigProvider, Button, Alert, Drawer } from 'antd';
import ruRU from 'antd/locale/ru_RU';
import { QueryClientProvider, useMutation, useQuery } from '@tanstack/react-query';
import { Link, useLocation, useParams, Route, Routes } from 'react-router';
import { CalendarCheck, CalendarDays, ChevronRight, Compass, FileText, FolderKanban,
  BookOpen, Bell, GraduationCap, House, LogOut, Menu, MessagesSquare, UsersRound, type LucideIcon } from 'lucide-react';
import { changeSession, http, offline, queryClient, useProfile, type Profile } from './session';
import { clearMeetingAttempt } from './meetingApi';
import { OutcomeNotice, Outcomes } from './Outcomes';
import { MeetingDetail, MeetingWorkspace } from './Meetings';
import { Colleagues } from './Colleagues';
import { NoticeDestination, Notifications, useInbox } from './Notifications';
import { ProjectBoard, ProjectDetail, ProjectForm } from './Projects';
import { ParticipationDetail, ParticipationList } from './Participation';
import { AchievementDetail, AchievementForm, Portfolio } from './Achievements';
import { Calendar } from './Calendar';
import { CatalogReview } from './CatalogReview';
import { CardForm } from './CardForm';
import { CatalogHistory } from './CatalogFilters';
import { CatalogDetail, CatalogList } from './Catalog';
import { Recommendations, RecommendedCard } from './Recommendations';
import { ReadError } from './ReadError';
import { isComparison } from './planYears';
import { References } from './References';
import { Plans } from './Plans';
import { PersonalHome, Team, initials } from './Overview';
import '@fontsource-variable/manrope';
import './style.css';
import './cabinet.css';

type Preview = { preview?: (role: 'teacher' | 'supervisor') => void };
const accounts = [
  ['teacher-a', 'Войти как преподаватель'], ['supervisor-a', 'Войти как руководитель'],
  ['editor', 'Войти как редактор'], ['teacher-b', 'Войти под профилем преподавателя Б'],
  ['admin', 'Войти как ответственный за справочники'],
  ['supervisor-b', 'Войти под профилем руководителя Б'],
];

function Brand() {
  return <Link className="brand" to="/" aria-label="В кабинет">
    <span><GraduationCap size={26} /></span><div>Prof Dev Hub<small>Университет ИТМО</small></div>
  </Link>;
}

function Login() {
  const options = useQuery({ queryKey: ['options'], queryFn: async ({ signal }) =>
    (await http.get<{ local_login: boolean }>('/auth/options', { signal })).data });
  const login = useMutation({ mutationFn: (account: string) => changeSession(account) });
  return <main className="login"><section className="panel">
    <Brand /><h1>Требуется вход</h1>
    {options.isPending && <p role="status">Проверяем способы входа…</p>}
    {options.isError && <ReadError error={options.error} retry={() => options.refetch()} />}
    {options.data && (options.data.local_login ? <>
      <p>Выберите тестовый профиль</p>
      {accounts.map(([id, label], index) => <Button key={id} type={index === 0 ? 'primary' : 'default'}
        disabled={login.isPending} onClick={() => login.mutate(id)}>{label}</Button>)}
    </> : <p>Вход в пилот пока не подключён.</p>)}
    {login.isError && <Alert type="error" title="Не удалось войти. Проверьте подготовку тестовых профилей." />}
  </section></main>;
}

function Content({ profile, section }: { profile: Profile; section: string }) {
  const { id } = useParams();
  const params = new URLSearchParams(useLocation().search);
  const teacher = profile.roles.includes('teacher');
  const supervisor = profile.roles.includes('supervisor');
  switch (section) {
    case 'outcomes': if (teacher && !offline) return <Outcomes profile={profile.id} id={id} />; break;
    case 'home': return teacher ? <>
      {!offline && <OutcomeNotice profile={profile.id} />}<PersonalHome profile={profile} /></> : supervisor
      ? <Team profile={profile} /> : <CatalogList />;
    case 'team': if (supervisor) return <Team profile={profile} directory />; break;
    case 'meetings': if (supervisor) return id ? <MeetingDetail profile={profile.id} id={id} />
      : <MeetingWorkspace profile={profile.id} />; break;
    case 'calendar': if (teacher && !id) return <Calendar />; break;
    case 'references': if (!offline && profile.manages_references && !id) return <References key={profile.id} profile={profile.id} />; break;
    case 'plans': if (teacher || supervisor) return <Plans profile={profile} />; break;
    case 'portfolio':
      if (teacher) return !id ? <Portfolio /> : id === 'new' ? <AchievementForm profile={profile.id} />
        : <AchievementDetail key={id} id={id} profile={profile.id} />;
      break;
    case 'participations':
      if (teacher) return id ? <ParticipationDetail id={id} /> : <ParticipationList />;
      break;
    case 'colleagues': if (teacher && !offline) return <Colleagues key={profile.id} profile={profile.id} />; break;
    case 'notifications':
      if (!offline) return id ? <NoticeDestination profile={profile.id} id={id} /> : <Notifications profile={profile.id} teacher={teacher} />;
      break;
    case 'projects': return !id ? <ProjectBoard mine={params.get('mine') === 'true'} />
      : id === 'new' ? <ProjectForm /> : <ProjectDetail id={id} profile={profile} />;
    case 'recommendations':
      if (!offline && teacher && id) return <Recommendations plan={id} owner={profile.id} />;
      break;
    case 'catalogs':
      if (id && params.has('recommendation')) {
        if (offline || !teacher) break;
        const run = params.get('recommendation')!;
        return <RecommendedCard key={run} id={id} run={run} owner={profile.id} />;
      }
      if (id === 'review') return <CatalogReview />;
      if (id === 'new') return <CardForm />;
      return id ? <CatalogDetail id={id} teacher={teacher} /> : <CatalogList teacher={teacher} />;
  }
  return <section className="panel"><h1>Раздел недоступен</h1><Link to="/">На главную</Link></section>;
}

type NavItem = [string, string, LucideIcon];
function Workspace({ profile, preview }: { profile: Profile } & Preview) {
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [identity, setIdentity] = useState(false);
  const logout = useMutation({ mutationFn: () => changeSession() });
  const params = new URLSearchParams(location.search);
  const section = location.pathname.split('/')[1] || (params.has('plan') || location.hash === '#plans' ? 'plans' : 'home');
  const teacher = profile.roles.includes('teacher');
  const supervisor = profile.roles.includes('supervisor');
  const groups: [string, NavItem[]][] = [['', [['home', 'Главная', House]]]];
  if (teacher) groups[0][1].push(['plans', 'Мой ИПР', FileText], ['portfolio', 'Портфолио', GraduationCap],
    ['participations', 'Моё участие', CalendarCheck], ['calendar', 'Календарь', CalendarDays]);
  if (teacher && !offline) groups[0][1].push(['outcomes', 'Итоги встреч', MessagesSquare]);
  if (supervisor) groups.push(['Руководство', [['team', 'Мои сотрудники', UsersRound], ['meetings', 'Встречи 1-на-1', MessagesSquare]]]);
  groups.push(['Развитие', [['catalogs', 'Возможности', Compass], ['projects', 'Доска проектов', FolderKanban]]]);
  if (!offline && profile.manages_references) groups[0][1].push(['references', 'Справочники', BookOpen]);
  const inbox = useInbox(profile.id, teacher);
  const unread = inbox.isError ? 0 : inbox.data?.filter(item => !item.seen).length;
  if (!offline && teacher) groups[groups.length - 1][1].push(['colleagues', 'Коллеги', UsersRound]);
  if (!offline) groups[0][1].push(['notifications', 'Уведомления', Bell]);
  const label = section === 'recommendations' ? 'Подборка по ИПР' : groups.flatMap(g => g[1]).find(item => item[0] === section)?.[1] ?? 'ИПР сотрудника';
  const leave = () => logout.mutate(undefined, {
    onError: () => { setOpen(false); window.scrollTo(0, 0); },
  });
  const roles = [profile.manages_references && 'Справочники', teacher && 'Преподаватель', supervisor && 'Руководитель'].filter(Boolean).join(' · ');
  useEffect(() => {
    document.title = label + ' · Prof Dev Hub';
    setOpen(false);
    if (!supervisor || section !== 'meetings') clearMeetingAttempt();
  }, [label, location.key, supervisor, section]);
  // Keep scroll and focus on filter changes. Activity links scroll to their own row.
  useEffect(() => {
    if (!location.hash.startsWith('#activity-')) window.scrollTo(0, 0);
  }, [location.pathname, location.hash]);
  const menu = (mobile: boolean) => <div className="rail">
    <Brand />
    <nav aria-label="Навигация">{groups.map(([title, items]) => <div key={title}>
      {title && <small>{title}</small>}
      {items.map(([key, name, Icon]) => <Link key={key} to={key === 'home' ? '/' : '/' + key}
        aria-current={section === key ? 'page' : undefined}><Icon size={20} />{name}
          {key === 'notifications' && !!unread && <span className="notice-count">{unread}</span>}</Link>)}
    </div>)}</nav>
    <div className="account">
      <button className="person" onClick={() => { setOpen(false); setIdentity(true); }}><span className="monogram">{initials(profile.display_name)}</span>
        <span><b id={mobile ? undefined : "profile-name"}>{profile.display_name}</b><small>{roles}</small></span><ChevronRight size={15} /></button>
      {!preview && <button className="signout" disabled={logout.isPending} onClick={leave}><LogOut size={17} />Выйти</button>}
    </div>
  </div>;
  return <div className="shell">
    <aside className="desktop">{menu(false)}</aside>
    <Drawer title="Разделы" placement="left" size={296} getContainer={false} rootStyle={{ position: 'fixed' }} open={open}
      destroyOnHidden onClose={() => setOpen(false)} styles={{ body: { padding: 0 } }}>{menu(true)}</Drawer>
    <Drawer title="Мой профиль" getContainer={false} rootStyle={{ position: 'fixed' }} open={identity} onClose={() => setIdentity(false)}>
      <h2>{profile.display_name}</h2><p>{roles}</p>
    </Drawer>
    <div className="workspace">
      <div className="topbar">
        <button className="hamburger" aria-label="Открыть меню" onClick={() => setOpen(true)}><Menu /></button>
        <span className="crumb">{label}</span>
        {!offline && <Link className="mobile-inbox" to="/notifications"
          aria-label={unread ? 'Уведомления, непрочитанных ' + unread : 'Уведомления'}>
          <Bell size={21} />{!!unread && <span className="notice-count">{unread}</span>}
        </Link>}
        {offline && preview && <div className="preview"><small>Прототип</small><div className="chooser">
          <button aria-pressed={teacher} onClick={() => preview('teacher')}>Преподаватель</button>
          <button aria-pressed={supervisor} onClick={() => preview('supervisor')}>Руководитель</button>
        </div></div>}
      </div>
      <main>
        {logout.isError && <p id="profile-message" role="alert">Сервер не подтвердил выход. Повторите попытку.</p>}
        <CatalogHistory>
          <Routes key={location.pathname}>
            <Route path="/" element={<Content section={section} profile={profile} />} />
            <Route path="/:area/:id?" element={<Content section={section} profile={profile} />} />
          </Routes>
        </CatalogHistory>
      </main>
    </div>
  </div>;
}

function App({ preview }: Preview) {
  const profile = useProfile();
  const { pathname, search } = useLocation();
  const protectedView = pathname.startsWith('/notifications') || pathname === '/references' || new URLSearchParams(search).has('draft') || pathname.startsWith('/recommendations/') || new URLSearchParams(search).has('recommendation')
    || pathname.startsWith('/meetings') || pathname.startsWith('/outcomes') || pathname === '/team'
    || ((pathname === '/plans' || pathname === '/') && isComparison(search))
    || (!!profile.data?.roles.includes('supervisor') && (new URLSearchParams(search).has('plan')
      || (pathname === '/' && !profile.data.roles.includes('teacher'))));
  const warning = profile.isError && <ReadError error={profile.error} retry={() => profile.refetch()} />;
  if (warning && (!profile.data || protectedView)) return warning;
  if (profile.isPending) return <p role="status">Проверяем профиль…</p>;
  return profile.data ? <>{warning}<Workspace profile={profile.data} preview={preview} /></> : <Login />;
}

export function Cabinet({ preview }: Preview) {
  return <ConfigProvider locale={ruRU} theme={{ token: {
    colorPrimary: '#2854dc', colorText: '#182743', colorBorder: '#ccd5e5',
    borderRadius: 9, fontSize: 14, fontFamily: "'Manrope Variable', system-ui, sans-serif", controlHeight: 40,
  } }}>
    <QueryClientProvider client={queryClient}><App preview={preview} /></QueryClientProvider>
  </ConfigProvider>;
}
