import { defineConfig } from 'vitest/config';
import { fileURLToPath } from 'node:url';

export default defineConfig({
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.{ts,tsx}'],
    coverage: {
      provider: 'v8',
      include: [
        'src/utils/**',
        'src/stores/**',
        // Pure service modules with direct unit tests. api.ts is excluded on
        // purpose: it is the 1665-LOC fetch client, only its keepalive/dedupe
        // helpers are exercised directly (apiSaveLayout/apiSchemaDedupe
        // tests), and every store test mocks it at the module boundary.
        'src/services/changeSetReview.ts',
        'src/services/graphSync.ts',
        'src/services/reviewEngine.ts',
      ],
      thresholds: {
        statements: 74,
        branches: 65,
        functions: 78,
        lines: 75,
      },
      reporter: ['text', 'json-summary'],
    },
  },
});
