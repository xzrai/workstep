import fs from 'node:fs'
import path from 'node:path'
import ts from './release-audit/node_modules/typescript/lib/typescript.js'

const { root, paths } = JSON.parse(fs.readFileSync(0, 'utf8'))
const findings = []
let count = 0
const chinese = /[\u3400-\u9fff]/u

// 从声明或函数体开头获取真实注释，避免把中文界面字符串当成说明。
function hasComment(node, source, text) {
  let anchor = node
  while (anchor.parent && (
    ts.isVariableDeclaration(anchor.parent) || ts.isVariableDeclarationList(anchor.parent) ||
    ts.isVariableStatement(anchor.parent) || ts.isPropertyAssignment(anchor.parent) ||
    ts.isPropertyDeclaration(anchor.parent)
  )) anchor = anchor.parent
  const comments = ts.getLeadingCommentRanges(text, anchor.getFullStart()) ?? []
  const body = node.body && ts.isBlock(node.body)
    ? ts.getLeadingCommentRanges(text, node.body.getStart(source) + 1) ?? [] : []
  // 检查每段实际注释中的中文。
  function containsChineseComment(range) {
    return chinese.test(text.slice(range.pos, range.end))
  }
  return [...comments, ...body].some(containsChineseComment)
}

// 使用与前端编译一致的语法解析器，支持无分号接口、TSX 和现代 TypeScript。
function scan(relative) {
  const filename = path.join(root, relative)
  const text = fs.readFileSync(filename, 'utf8')
  const source = ts.createSourceFile(filename, text, ts.ScriptTarget.Latest, true)
  if (source.parseDiagnostics.length) findings.push({ kind: 'parse_error', path: relative, name: '<parse>' })
  // 包含具名函数、方法、构造函数及匿名回调，接口签名不算实现。
  function visit(node) {
    if (ts.isFunctionLike(node) && node.body) {
      count++
      if (!hasComment(node, source, text)) {
        const name = node.name || (ts.isVariableDeclaration(node.parent) ? node.parent.name : undefined)
        findings.push({ kind: 'missing_chinese_comment', path: relative,
          line: source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
          name: name?.getText(source) || '<anonymous>' })
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
}

for (const relative of paths) scan(relative)
process.stdout.write(JSON.stringify({ findings, count }))
