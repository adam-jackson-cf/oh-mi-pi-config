export abstract class Gateway {
  abstract charge(amount: number): number;

  describe(): string {
    return "gateway";
  }
}
