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
      // Test-only shared factories: never counted toward product coverage
      // (and they live outside the include globs above).
      exclude: ['src/test-utils/**'],
      thresholds: {
        statements: 88,
        branches: 80,
        functions: 93,
        lines: 89,
      },
      reporter: ['text', 'json-summary'],
    },
  },
});
