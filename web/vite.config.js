import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

// Source lives in ./src; the build emits a single self-contained ./index.html here.
export default defineConfig({
  root: 'src',
  base: './',
  plugins: [react(), viteSingleFile()],
  resolve: {
    alias: {
      '@gravitron-ui': path.resolve(__dirname, 'src/components/gravitron'),
      '@gravitron-ui-css': path.resolve(__dirname, 'src/components/gravitron'),
      react: path.resolve(__dirname, 'node_modules/react'),
      'react-dom': path.resolve(__dirname, 'node_modules/react-dom'),
    },
  },
  build: { outDir: '..', emptyOutDir: false },
  test: { environment: 'jsdom', root: '.', include: ['tests/**/*.test.{js,jsx}'] },
  server: { proxy: { '/api': 'http://localhost:8000', '/shared': 'http://localhost:8000' } },
});
