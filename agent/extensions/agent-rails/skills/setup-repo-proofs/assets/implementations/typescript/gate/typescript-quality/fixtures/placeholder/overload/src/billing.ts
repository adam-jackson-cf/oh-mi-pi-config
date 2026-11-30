export function charge(amount: number): number;
export function charge(amount: string): number;
export function charge(amount: number | string): number {
  return Number(amount);
}

export class Ledger {
  post(entry: string): void;
  post(entry: number): void;
  post(entry: string | number): void {
    console.log(entry);
  }
}
