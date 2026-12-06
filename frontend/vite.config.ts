import { defineConfig } from "vite";

export default defineConfig({
  base: "/catalogs/",
  build: {
    outDir: "../app/static/catalogs",
    emptyOutDir: true,
    modulePreload: { polyfill: false },
    rollupOptions: {
      onwarn(warning, warn) {
        // Ant Design and React Query also ship React Server Component directives.
        if (warning.code === "MODULE_LEVEL_DIRECTIVE" && warning.message.includes('"use client"')) return;
        warn(warning);
      },
      output: { manualChunks: { react: ["react", "react-dom/client"] } },
    },
  },
});
