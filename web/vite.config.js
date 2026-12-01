import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 构建产物直接落到 Python 服务的静态目录（index.html + assets/），随 PyInstaller 打包
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../fxy_bridge/server/static",
    emptyOutDir: false,
  },
  server: {
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
});