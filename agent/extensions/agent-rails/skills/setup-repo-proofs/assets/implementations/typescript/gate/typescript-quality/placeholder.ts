import ts from "typescript";
import type { Finding } from "./finding.ts";
import { isOutsideProduct } from "./scope.ts";
import type { Scope } from "./scope.ts";
import { collect, lineOf, parseSource } from "./syntax.ts";

const rule = "CODE.no-placeholder-bodies";
const fix = "implement it or delete the declaration";
const placeholderText = /\b(todo|tbd|not (yet )?implemented|unimplemented|implement me)\b/i;

export function placeholderFindings(relpath: string, source: string, scope: Scope): Finding[] {
  if (isOutsideProduct(scope, relpath)) {
    return [];
  }
  const sourceFile = parseSource(relpath, source);
  if (sourceFile.isDeclarationFile) {
    return [];
  }
  return collect(sourceFile, (node) => placeholderFinding(sourceFile, node));
}

function placeholderFinding(sourceFile: ts.SourceFile, node: ts.Node): Finding | undefined {
  const statement = soleThrow(node);
  if (statement === undefined || !ts.isFunctionLike(node) || !isPlaceholderError(statement.expression)) {
    return undefined;
  }
  return {
    file: sourceFile.fileName,
    line: lineOf(sourceFile, statement),
    rule,
    problem: `${functionName(node)} has a placeholder body (throw ${statement.expression.getText(sourceFile)})`,
    fix,
  };
}

function soleThrow(node: ts.Node): ts.ThrowStatement | undefined {
  const body = bodyOf(node);
  if (body === undefined || body.statements.length !== 1) {
    return undefined;
  }
  const statement = body.statements[0];
  return ts.isThrowStatement(statement) ? statement : undefined;
}

function bodyOf(node: ts.Node): ts.Block | undefined {
  if (!ts.isFunctionLike(node) || !("body" in node)) {
    return undefined;
  }
  const body = (node as ts.FunctionLikeDeclaration).body;
  return body !== undefined && ts.isBlock(body) ? body : undefined;
}

function isPlaceholderError(expression: ts.Expression): boolean {
  if (!ts.isNewExpression(expression) && !ts.isCallExpression(expression)) {
    return false;
  }
  const message = expression.arguments?.[0];
  return (
    isErrorConstructor(expression.expression) &&
    message !== undefined &&
    ts.isStringLiteralLike(message) &&
    placeholderText.test(message.text)
  );
}

function isErrorConstructor(callee: ts.Expression): boolean {
  if (ts.isIdentifier(callee)) {
    return callee.text.endsWith("Error");
  }
  return ts.isPropertyAccessExpression(callee) && callee.name.text.endsWith("Error");
}

function functionName(node: ts.SignatureDeclaration): string {
  if (node.name !== undefined) {
    return node.name.getText();
  }
  if (ts.isConstructorDeclaration(node)) {
    return "constructor";
  }
  const owner = node.parent;
  if (ts.isVariableDeclaration(owner) || ts.isPropertyAssignment(owner) || ts.isPropertyDeclaration(owner)) {
    return owner.name.getText();
  }
  return ts.isArrowFunction(node) ? "arrow function" : "function expression";
}
