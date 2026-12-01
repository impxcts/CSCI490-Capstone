// Vite settings.
// The proxy sends anything starting with /api over to Flask on port 5001, so the
// website and backend share one address (which is what lets the login cookie work).

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import basicSsl from "@vitejs/plugin-basic-ssl";

// safe defaults for every page
const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff", // don't guess file types
  "X-Frame-Options": "DENY", // no embedding our page in other sites (stops clickjacking)
  "Referrer-Policy": "no-referrer", // don't leak our URLs
  "Permissions-Policy": "camera=(self), microphone=(), geolocation=()", // camera only, for us
};

// Content Security Policy: the browser only runs our own scripts and only talks to our
// own server, so even if something sneaky got onto the page it couldn't load code or
// send your data anywhere. Only for the built site (`npm run build` + `npm run preview`):
// the dev server needs a little inline script for instant reloads, which this would block.
const CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' https: data: blob:", // product photos come from Open Food Facts
  "connect-src 'self'", // only our own /api
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const flaskProxy = { "/api": "http://localhost:5001" };

export default defineConfig(({ mode }) => ({
  // `npm run dev:https` turns on https (phones only allow the camera on https)
  plugins: mode === "https" ? [react(), basicSsl()] : [react()],
  server: {
    host: true, // lets your phone open it too
    proxy: flaskProxy,
    headers: SECURITY_HEADERS,
  },
  preview: {
    host: true,
    proxy: flaskProxy,
    headers: { ...SECURITY_HEADERS, "Content-Security-Policy": CONTENT_SECURITY_POLICY },
  },
}));
