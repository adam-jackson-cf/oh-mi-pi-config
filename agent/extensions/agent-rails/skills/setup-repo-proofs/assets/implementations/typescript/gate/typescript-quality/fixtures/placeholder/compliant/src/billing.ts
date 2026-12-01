export function charge(amount: number): number {
  return amount * 100;
}

export function guard(ok: boolean): void {
  if (!ok) {
    throw new Error("not implemented");
  }
}

export function reject(): never {
  throw new Error("refunds are closed");
}

export function report(): never {
  console.warn("todo list is empty");
  throw new Error("TODO");
}

export function rethrow(reason: string): never {
  throw new Error(reason);
}

export const label = (): string => "not implemented";

export function fail(): never {
  throw "not implemented";
}
