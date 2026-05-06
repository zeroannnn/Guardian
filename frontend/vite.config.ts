import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Allow Vite's strict host check to pass when the dev server is fronted
    // by an ephemeral Cloudflare quick tunnel (used for phone-on-mobile-data
    // testing). Leading dot = any subdomain.
    allowedHosts: ['.trycloudflare.com'],
  },
});

