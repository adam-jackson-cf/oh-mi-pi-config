export function charge(amount: number): number {
  throw new Error("not implemented");
}

export class Ledger {
  post(entry: string): void {
    throw new Error("TODO: post entries");
  }
}

export const refund = (amount: number): number => {
  throw Error("TBD");
};

export const audit = function (): void {
  throw new NotImplementedError(`Not yet implemented`);
};

export const handlers = {
  settle(): void {
    throw new errors.UnimplementedError("unimplemented");
  },
};

class NotImplementedError extends Error {}
const errors = { UnimplementedError: NotImplementedError };
