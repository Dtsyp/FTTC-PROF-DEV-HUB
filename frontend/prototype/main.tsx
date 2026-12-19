import { createRoot } from 'react-dom/client';
import { useState } from 'react';
import { HashRouter, useNavigate } from 'react-router';
import { Cabinet } from '../src/Cabinet';
import { queryClient, resetPreview } from '../src/session';
import { installPreview, switchRole } from './adapter';

installPreview();
function Preview() {
  const navigate = useNavigate();
  const [role, setRole] = useState<'teacher' | 'supervisor'>('teacher');
  return <Cabinet key={role} preview={next => {
    if (role === next) return;
    void queryClient.cancelQueries();
    queryClient.clear();
    resetPreview();
    switchRole(next);
    setRole(next);
    navigate('/', { replace: true });
  }} />;
}
createRoot(document.getElementById('root')!).render(<HashRouter><Preview /></HashRouter>);
