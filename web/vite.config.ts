import { existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

function stubMissingThreeUISources(): Plugin {
  return {
    name: 'stub-missing-threeui-sources',
    enforce: 'pre',
    resolveId(id, importer) {
      if (!importer || !id.startsWith('./sources/') || !id.endsWith('.html?raw')) return null;
      const target = resolve(dirname(importer), id.slice(0, -4));
      if (existsSync(target)) return null;
      return `\0threeui-stub:${id}`;
    },
    load(id) {
      if (id.startsWith('\0threeui-stub:')) return 'export default "";';
      return null;
    },
  };
}

export default defineConfig({
  plugins: [stubMissingThreeUISources(), react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': {
        target: process.env.VITE_API_BASE || 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 700,
  },
});
