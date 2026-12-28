import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

// The browser sees one address for the page and the API, as on the server, so no cross-site access is needed.
const backend=process.env.TRABOT_BACKEND||'http://127.0.0.1:8000';
// Keep the browser's Host header: the backend compares it with Origin to refuse other websites.
const proxy={'/api':{target:backend,changeOrigin:false},'/ws':{target:backend.replace(/^http/,'ws'),ws:true,changeOrigin:false}};

const csp="default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'";

export default defineConfig({
  plugins:[react(),{name:'trabot-csp',apply:'build',transformIndexHtml:()=>[
    {tag:'meta',attrs:{'http-equiv':'Content-Security-Policy',content:csp},injectTo:'head-prepend'}]}],
  server:{proxy},preview:{proxy},
});
