import { defineConfig } from 'vite';

// Relative base so the build works at any GitHub Pages sub-path (/<repo>/signals/).
export default defineConfig({
  base: './',
  build: { outDir: 'dist', target: 'es2020' },
});
