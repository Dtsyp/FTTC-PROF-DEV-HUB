import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { Cabinet } from './Cabinet';

createRoot(document.getElementById('root')!).render(<BrowserRouter><Cabinet /></BrowserRouter>);
