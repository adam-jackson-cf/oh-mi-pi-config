import ts from "typescript";
import type { Finding } from "./finding.ts";
import { isOutsideProduct } from "./scope.ts";
import type { Scope } from "./scope.ts";
import { collect, lineOf, parseSource } from "./syntax.ts";

const rule = "CODE.no-product-mocks";
const fix = "move the mock into a test file or a declared test support path";
const mockLibraries = ["sinon", "jest-mock", "ts-mockito", "testdouble", "mock-require", "proxyquire"];
const mockCalls = new Set(["jest.mock", "jest.doMock", "jest.unstable_mockModule", "vi.mock", "vi.doMock"]);

export function productMockFindings(relpath: string, source: string, scope: Scope): Finding[] {
  if (isOutsideProduct(scope, relpath)) {
    return [];
  }
  const sourceFile = parseSource(relpath, source);
  return collect(sourceFile, (node) => importFinding(sourceFile, node) ?? callFinding(sourceFile, node));
}

function importFinding(sourceFile: ts.SourceFile, node: ts.Node): Finding | undefined {
  const specifier = moduleSpecifier(node);
  if (specifier === undefined || !ts.isStringLiteralLike(specifier) || !isMockLibrary(specifier.text)) {
    return undefined;
  }
  return finding(sourceFile, node, `product code imports mock library ${specifier.text}`);
}

function callFinding(sourceFile: ts.SourceFile, node: ts.Node): Finding | undefined {
  if (!ts.isCallExpression(node) || !ts.isPropertyAccessExpression(node.expression)) {
    return undefined;
  }
  const target = node.expression;
  if (!ts.isIdentifier(target.expression)) {
    return undefined;
  }
  const name = `${target.expression.text}.${target.name.text}`;
  return mockCalls.has(name) ? finding(sourceFile, node, `product code calls ${name}`) : undefined;
}

function moduleSpecifier(node: ts.Node): ts.Expression | undefined {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    return node.moduleSpecifier;
  }
  if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
    return node.moduleReference.expression;
  }
  if (ts.isCallExpression(node) && isModuleLoader(node.expression)) {
    return node.arguments[0];
  }
  return undefined;
}

function isModuleLoader(callee: ts.Expression): boolean {
  return callee.kind === ts.SyntaxKind.ImportKeyword || (ts.isIdentifier(callee) && callee.text === "require");
}

function isMockLibrary(name: string): boolean {
  return mockLibraries.some((library) => name === library || name.startsWith(`${library}/`));
}

function finding(sourceFile: ts.SourceFile, node: ts.Node, problem: string): Finding {
  return { file: sourceFile.fileName, line: lineOf(sourceFile, node), rule, problem, fix };
}
