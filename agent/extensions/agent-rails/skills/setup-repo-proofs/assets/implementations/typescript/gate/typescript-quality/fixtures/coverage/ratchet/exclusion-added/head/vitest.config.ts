import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    coverage: {
      exclude: ["src/legacy/**"],
      thresholds: {
        lines: 95,
      },
    },
  },
});
