/* Extract active JS/JSX/TS/TSX strings using the project's locked Babel parser.
 * This helper never executes application source. Comments and identifiers are not copy.
 */
const fs = require('fs');
const path = require('path');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const parser = require(require.resolve('@babel/parser', {paths: [path.join(input.parserRoot, 'frontend')]}));
const results = [];
const machineAttributes = new Set(['className', 'class', 'id', 'data-testid', 'src', 'srcSet', 'href', 'to']);
const displayAttributes = new Set(['alt', 'title', 'aria-label', 'placeholder', 'label']);
const machineProperties = new Set(['className', 'cls']);
function staticValue(node) {
  if (!node) return '';
  if (['StringLiteral', 'NumericLiteral'].includes(node.type)) return String(node.value);
  if (node.type === 'TemplateLiteral') return node.quasis.map((q, index) => (q.value.cooked ?? q.value.raw) + (index < node.expressions.length ? staticValue(node.expressions[index]) : '')).join('');
  if (node.type === 'BinaryExpression' && node.operator === '+') return staticValue(node.left) + staticValue(node.right);
  return ' ⟪dynamic⟫ ';
}
function jsxWhitespace(text) {
  // React/Babel's JSX whitespace rule: indentation-only lines add no text.
  const lines = text.split(/\r\n|\n|\r/); let last = 0;
  lines.forEach((line, i) => {if (/[^ \t]/.test(line)) last = i;});
  return lines.map((line, i) => {
    let value = line.replace(/\t/g, ' ');
    if (i !== 0) value = value.replace(/^ +/, '');
    if (i !== lines.length - 1) value = value.replace(/ +$/, '');
    return value && i !== last ? value + ' ' : value;
  }).join('');
}
function jsxText(node) {
  if (node.type === 'JSXText') return jsxWhitespace(node.value);
  if (node.type === 'JSXExpressionContainer') return staticValue(node.expression);
  if (node.type === 'JSXElement' || node.type === 'JSXFragment') return node.children.map(jsxText).join('');
  return '';
}
for (const file of input.files) {
  try {
    const ast = parser.parse(fs.readFileSync(path.join(input.root, file), 'utf8'), {
      sourceType: 'unambiguous', plugins: ['jsx', ...( /\.tsx?$/.test(file) ? ['typescript'] : [])],
    });
    const add = (node, value, kind) => results.push({file, line: node.loc?.start.line || 1, value, kind});
    function walk(node, parent, key, display = false) {
      if (!node || typeof node !== 'object') return;
      if (Array.isArray(node)) {node.forEach(n => walk(n, parent, key, display)); return;}
      display = display || (node.type === 'JSXAttribute' && displayAttributes.has(node.name?.name));
      const prop = parent?.key?.name || parent?.key?.value;
      const attribute = parent?.type === 'JSXAttribute' && parent.name?.name;
      if (node.type === 'JSXElement' || node.type === 'JSXFragment') add(node, jsxText(node), 'rendered JSX');
      if (node.type === 'JSXText') add(node, jsxWhitespace(node.value), 'rendered JSX');
      if (node.type === 'StringLiteral' || node.type === 'TemplateLiteral') {
        const machine = (attribute && machineAttributes.has(attribute)) ||
          (parent?.type === 'ObjectProperty' && key === 'key' && !parent.computed) ||
          (parent?.type === 'ObjectProperty' && machineProperties.has(prop)) ||
          (['ImportDeclaration', 'ExportNamedDeclaration', 'ExportAllDeclaration'].includes(parent?.type) && key === 'source');
        if (!machine) add(node, staticValue(node), display ? 'JSX display attribute' : 'JavaScript string');
      }
      if (node.type === 'BinaryExpression' && node.operator === '+') add(node, staticValue(node), 'concatenated JavaScript string');
      for (const [childKey, child] of Object.entries(node)) {
        if (!['loc', 'start', 'end', 'extra', 'comments', 'leadingComments', 'trailingComments', 'innerComments'].includes(childKey)) walk(child, node, childKey, display);
      }
    }
    walk(ast);
  } catch (error) { results.push({file, line: 1, error: String(error.message)}); }
}
process.stdout.write(JSON.stringify(results));
