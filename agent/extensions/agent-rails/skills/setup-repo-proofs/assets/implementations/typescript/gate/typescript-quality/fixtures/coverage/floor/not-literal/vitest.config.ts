import { defineConfig } from "vitest/config";

const FLOOR = 95;

export default defineConfig({
  test: {
    coverage: {
      thresholds: {
        lines: FLOOR,
      },
    },
  },
});
