// A standalone review copy. No adapter, role selector or fixtures in the normal build.
import { build } from 'vite';
import { mkdir, readFile, writeFile } from 'node:fs/promises';

const bundle = await build({
  configFile: false,
  define: { __FTTC_PREVIEW__: 'true', 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    write: false,
    lib: { entry: 'prototype/main.tsx', formats: ['iife'], name: 'Cabinet' },
    rollupOptions: { onwarn(warning, warn) {
      if (warning.code !== 'MODULE_LEVEL_DIRECTIVE') warn(warning);
    } },
  },
});
const { output } = Array.isArray(bundle) ? bundle[0] : bundle;
const js = output.find(item => item.type === 'chunk').code;
const css = output.find(item => item.fileName.endsWith('.css')).source;
const notices = await Promise.all(['@fontsource-variable/manrope', 'lucide-react', 'react-router'].map(
  name => readFile('node_modules/' + name + (name === 'react-router' ? '/LICENSE.md' : '/LICENSE'), 'utf8')));
await mkdir('dist', { recursive: true });
await writeFile('dist/FTTC-Cabinet.html', `<!doctype html><html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data: blob:">
<!-- ${notices.join('\n').replaceAll('--', '—')} -->
<title>PROF DEV HUB · Прототип</title><style>${css}</style></head>
<body><div id="root"></div><script>${js.replaceAll(/<\/script/gi, '<\\/script')}</script></body></html>`);
