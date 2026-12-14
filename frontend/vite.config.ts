import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` proxies the API to the local backend (`lasagnastack-web`, port 8200).
// `npm run build` writes dist/, which the backend then serves itself.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": process.env.LSA_API_URL ?? "http://127.0.0.1:8200" },
  },
});
