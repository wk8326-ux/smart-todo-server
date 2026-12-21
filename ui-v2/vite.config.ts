import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  base: '/v2/',
  plugins: [react(), tailwindcss()],
  build: {
    outDir: '../dist/v2',
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (id.includes('recharts') || id.includes('d3-')) return 'recharts';
          if (id.includes('@radix-ui')) return 'radix-ui';
          if (id.includes('@dnd-kit')) return 'dnd-kit';
          if (id.includes('@tanstack')) return 'tanstack';
          if (id.includes('marked') || id.includes('dompurify') || id.includes('markdown') || id.includes('remark') || id.includes('rehype') || id.includes('unified') || id.includes('micromark') || id.includes('mdast') || id.includes('hast') || id.includes('vfile') || id.includes('unist') || id.includes('property-information') || id.includes('comma-separated') || id.includes('space-separated')) return 'markdown';
          if (id.includes('sonner') || id.includes('cmdk') || id.includes('react-resizable-panels')) return 'ui-libs';
          if (id.includes('lucide-react')) return 'lucide-icons';
          if (id.includes('react-dom') || id.includes('/react/') || id.includes('scheduler')) return 'react-vendor';
          return undefined;
        },
      },
    },
  },
  server: {
    port: 5174,
    proxy: {
      '/api': 'http://127.0.0.1:8765',
      '/healthz': 'http://127.0.0.1:8765',
    },
  },
});
