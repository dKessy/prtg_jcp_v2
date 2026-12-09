import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // la liste des capteurs est lue dans ../backup/sensors.json
    fs: { allow: ['..'] },
    // en développement, /api est relayé vers le backend Python (comme nginx en production)
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
})
