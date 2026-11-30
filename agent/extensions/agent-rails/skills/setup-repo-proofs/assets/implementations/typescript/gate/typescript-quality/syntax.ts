import ts from "typescript";

export function parseSource(relpath: string, source: string): ts.SourceFile {
  return ts.createSourceFile(relpath, source, ts.ScriptTarget.Latest, true);
}

export function lineOf(sourceFile: ts.SourceFile, node: ts.Node): number {
  return sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile)).line + 1;
}

export function collect<T>(root: ts.Node, pick: (node: ts.Node) => T | undefined): T[] {
  const found: T[] = [];
  const visit = (node: ts.Node): void => {
    const item = pick(node);
    if (item !== undefined) {
      found.push(item);
    }
    ts.forEachChild(node, visit);
  };
  visit(root);
  return found;
}
