import { registerLand, type LandLocally, type LandSubmitted } from "./land.ts";
import { registerOwnerSurface } from "./onboarding.ts";

export function registerOwnerCommands(pi: Parameters<typeof registerOwnerSurface>[0], deps: Parameters<typeof registerOwnerSurface>[1], submitted: LandSubmitted, locally: LandLocally): void {
	registerOwnerSurface(pi, deps);
	registerLand(pi, submitted, locally);
}
