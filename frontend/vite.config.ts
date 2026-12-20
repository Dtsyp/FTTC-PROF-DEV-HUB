import { defineConfig } from "vite";

export default defineConfig(({ mode }) => ({
  base: mode === "demo-login" ? "/demo-assets/" : "/catalogs/",
  define: { __FTTC_PREVIEW__: "false" },
  build: {
    outDir: mode === "demo-login" ? "../app/demo_login_dist" : "../app/static/catalogs",
    emptyOutDir: true,
    modulePreload: { polyfill: false },
    rollupOptions: {
      input: mode === "demo-login" ? "login.html" : "index.html",
      onwarn(warning, warn) {
        // Ant Design and React Query also ship React Server Component directives.
        if (warning.code === "MODULE_LEVEL_DIRECTIVE" && warning.message.includes('"use client"')) return;
        warn(warning);
      },
      output: { manualChunks: { react: ["react", "react-dom/client", "react-router"] } },
    },
  },
}));
