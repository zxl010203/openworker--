// Standalone test config (kept separate from vite.config.ts so the production `vite build` is
// untouched). Reused by later frontend phases — add new `*.test.tsx` files under src/.

import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["./src/test-setup.ts"],
    // Single fork (2026-12-11): vitest 2.1.9 hardcodes cacheFs for worker module
    // fetches — transformed modules are written to `tmpDir/web/<sha1(id)>` with a
    // TOCTOU dedupe, so two forks importing the same shared module concurrently
    // open the same target file and Windows answers EPERM. The worker's module
    // load dies, its RPC fails, and one test file silently vanishes from the run
    // (52 files one run, 51 the next). Serial forks remove the race entirely;
    // the ~15s tradeoff is cheap for a deterministic suite.
    pool: "forks",
    poolOptions: { forks: { singleFork: true } },
  },
});
