import { registerLand } from "./land.ts";
import { registerOwnerSurface } from "./onboarding.ts";

export function registerOwnerCommands(...[pi, deps]: Parameters<typeof registerOwnerSurface>): void {
	registerOwnerSurface(pi, deps);
	registerLand(pi);
}
