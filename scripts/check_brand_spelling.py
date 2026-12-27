#!/usr/bin/env python3
"""Fail closed on misspelled display-name literals in active product source.

No application imports, services, credentials or network are used. JavaScript is
parsed by the existing locked Babel dependency; Python is parsed with stdlib AST.
This is a source guard, not a claim about dynamic/user/provider data, images or
arbitrary CSS. Rendered-wordmark tests separately cover CSS and shared Logo.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

CANONICAL = "EquineSync"
# Include Unicode spaces, dashes, underscores, middle dots and zero-width joins.
BRAND = re.compile(r"(?<![\w])equine[\s_.\-\u00ad\u00b7\u200b-\u200f\u2010-\u2015\u202f\u2060\ufeff]*sync(?![\w])", re.I)
# Actual addresses are permitted wherever they appear; copy around them is checked.
ADDRESS = re.compile(r"(?:[a-z][a-z0-9+.-]*://[^\s<>\"']+|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<![\w-])(?:[\w-]+\.)*(?:equine-sync|equinesync)\.(?:com|invalid|local)(?:/[^\s<>\"']*)?|(?<![\w-])(?:[\w-]+\.)+(?:onrender\.com|vercel\.app))", re.I)
# Machine identifiers do not contain the standalone display name. These exact
# operational values are retained, rather than waiving their containing files.
MACHINE_VALUES = frozenset({"equinesync-api", "equinesync-shell", "equinesync-web", "equinesync-report", "equinesync-private-draft-v1", "equinesync-private-account-export-v1", "equinesync-private-closure-export-v1", "equinesync:horseops:draft:v1"})
FILE_REFERENCE = re.compile(r"(?<!\w)(?:[\w./@-]+/)?equinesync(?:[-_a-z0-9.]| ⟪dynamic⟫ )*\.(?:csv|json|ics|svg)(?!\w)")
TEST_NAMES = re.compile(r"(?:^test_|[._](?:test|spec)\.)")
IGNORED_PARTS = {"node_modules", "__pycache__", "__tests__", "tests", ".venv"}

@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    message: str

class CopyHTML(HTMLParser):
    """Read text and accessible/display attributes, excluding CSS/script source."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.attributes = []
        self.hidden_source = 0
    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}: self.hidden_source += 1
        if tag in {"div", "p", "title", "li", "h1", "h2", "h3", "h4", "section", "article", "br", "td", "tr", "text"}: self.text.append((self.getpos()[0], " "))
        values = dict(attrs)
        for key in ("alt", "title", "aria-label", "placeholder"):
            if values.get(key): self.attributes.append((self.getpos()[0], values[key]))
        if tag == "meta" and values.get("content") and values.get("name", values.get("property", "")).lower() in {"description", "application-name", "apple-mobile-web-app-title", "og:title", "og:description", "twitter:title", "twitter:description"}:
            self.attributes.append((self.getpos()[0], values["content"]))
    def handle_endtag(self, tag):
        if tag in {"div", "p", "title", "li", "h1", "h2", "h3", "h4", "section", "article", "br", "td", "tr", "text"}: self.text.append((self.getpos()[0], " "))
        if tag in {"script", "style"}: self.hidden_source = max(0, self.hidden_source - 1)
    def handle_data(self, data):
        if not self.hidden_source: self.text.append((self.getpos()[0], data))


def bad_spellings(value: str, *, machine: bool = False) -> list[str]:
    value = html.unescape(value)
    if machine and value in MACHINE_VALUES: return []
    value = ADDRESS.sub("⟪address⟫", value)
    if machine:
        # Checked-in Tailwind brand-token names, not product-name text.
        value = re.sub(r"\b(?:bg|text|placeholder|border|ring|shadow|outline|fill|stroke|from|via|to)-equinesync-(?:graphite|slate|lilac|frost|action|onAction|dark|darkLift|onDark|onLilac)\b", "⟪class⟫", value)
        value = re.sub(r"(?:[\w.-]+/)+[\w.-]+\.(?:java|xml|plist|md|py|jsx?|tsx?)\b", "⟪source path⟫", value)
        value = value.replace("com.equinesync. ⟪dynamic⟫", "⟪bundle prefix⟫")
        value = FILE_REFERENCE.sub("⟪file⟫", value)
        # Namespace/header/storage identifiers are not display names. Require
        # punctuation or an underscore continuation, never just wrong-case text.
        value = re.sub(r"\b(?:[\w-]+\.)?equinesync[._][\w.-]+\b", "⟪identifier⟫", value)
        # A colon-namespaced machine key (idempotency keys, storage keys): the
        # whole literal is the key — at least two colon-separated segments of
        # identifier characters or dynamic parts, nothing else. A prefix inside
        # other text is copy and stays checked.
        if re.fullmatch(r"equinesync:(?:[\w.-]+| ⟪dynamic⟫ )(?::(?:[\w.-]+| ⟪dynamic⟫ ))+", value): value = "⟪namespaced key⟫"
        value = re.sub(r"\bx-equinesync-[\w-]+\b", "⟪header⟫", value)
    return sorted({m.group() for m in BRAND.finditer(value) if m.group() != CANONICAL})


def check_text(file, line, value, kind, *, machine=False):
    return [Finding(file, line, f"{kind}: {bad!r}; use {CANONICAL}") for bad in bad_spellings(value, machine=machine)]


def check_html(file, source, base_line=1):
    parser = CopyHTML()
    parser.feed(source)
    findings = []
    for line, value in parser.attributes:
        findings.extend(check_text(file, base_line + line - 1, value, "HTML display attribute"))
    for line, value in parser.text:
        findings.extend(check_text(file, base_line + line - 1, value, "HTML text node"))
    # Inline spans remain adjacent; block elements insert visible boundaries.
    text = "".join(value for _, value in parser.text)
    findings.extend(check_text(file, base_line, text, "HTML text"))
    return findings


def python_literals(file, source):
    tree = ast.parse(source, filename=file)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    docstrings = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            docstrings.add(body[0].value)
    def value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str): return node.value
        if isinstance(node, ast.JoinedStr): return "".join(value(part.value) if isinstance(part, ast.FormattedValue) else value(part) for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add): return value(node.left) + value(node.right)
        return " ⟪dynamic⟫ "
    for node in ast.walk(tree):
        if not (isinstance(node, (ast.JoinedStr, ast.BinOp)) or isinstance(node, ast.Constant) and isinstance(node.value, str)): continue
        if node in docstrings: continue
        parent = parents.get(node)
        if isinstance(parent, ast.JoinedStr): continue
        if isinstance(parent, ast.Dict) and node in parent.keys: continue
        # A default database identifier and logger namespace are not output copy.
        if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute) and parent.func.attr == "getLogger": continue
        text = value(node)
        if text == "equinesync" and isinstance(parent, ast.Set):
            declaration = parents.get(parent)
            if isinstance(declaration, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "REFUSED_DB_NAMES" for target in declaration.targets): continue
        if text == "equinesync" and isinstance(parent, ast.BoolOp) and parent.values[-1] is node:
            first = parent.values[parent.values.index(node) - 1]
            if isinstance(first, ast.Call) and ast.unparse(first.func) in {"os.environ.get", "os.getenv"} and first.args and isinstance(first.args[0], ast.Constant) and first.args[0].value == "DB_NAME": continue
        yield getattr(node, "lineno", 1), text


def source_files(root):
    for area in ("frontend/src", "frontend/public", "backend"):
        directory = root / area
        if not directory.exists(): continue
        for path in directory.rglob("*"):
            if not path.is_file(): continue
            relative = path.relative_to(root)
            if any(part in IGNORED_PARTS for part in relative.parts) or TEST_NAMES.search(path.name): continue
            if area == "frontend/src" and path.suffix not in {".js", ".jsx", ".ts", ".tsx", ".json", ".html", ".svg"}: continue
            if area == "frontend/public" and path.suffix not in {".html", ".json", ".svg"}: continue
            if area == "backend" and path.suffix not in {".py", ".html"}: continue
            yield path
    for relative in ("frontend/capacitor.config.json", "frontend/ios/App/App/Info.plist"):
        if (root / relative).exists(): yield root / relative
    native = root / "frontend/android/app/src/main/res"
    if native.exists(): yield from native.glob("values*/strings.xml")


def json_values(data, key=""):
    # These properties address resources or identity, not display text.
    machine_keys = {"appId", "hostname", "src", "href", "id", "start_url", "scope", "webDir", "className"}
    if isinstance(data, dict):
        for child_key, value in data.items():
            if child_key not in machine_keys: yield from json_values(value, child_key)
    elif isinstance(data, list):
        for value in data: yield from json_values(value, key)
    elif isinstance(data, str): yield key, data


def scan(root: Path, parser_root: Path | None = None):
    root = root.resolve()
    files = sorted(set(source_files(root)))
    findings = []
    javascript = []
    for path in files:
        file = path.relative_to(root).as_posix()
        if path.suffix in {".js", ".jsx", ".ts", ".tsx"}:
            javascript.append(file); continue
        try:
            source = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                for line, value in python_literals(file, source):
                    if re.search(r"<\s*(?:html|div|span|p|svg|text|table|h[1-6]|img|a)\b", value, re.I): findings.extend(check_html(file, value, line))
                    else: findings.extend(check_text(file, line, value, "Python string", machine=True))
            elif path.suffix in {".html", ".svg"}: findings.extend(check_html(file, source))
            elif path.suffix == ".json":
                for key, value in json_values(json.loads(source)): findings.extend(check_text(file, 1, value, f"JSON {key}"))
            elif path.suffix == ".plist":
                data = plistlib.loads(path.read_bytes())
                for key in ("CFBundleDisplayName", "CFBundleName"):
                    if key in data: findings.extend(check_text(file, 1, data[key], f"iOS {key}"))
            elif path.suffix == ".xml":
                for item in ET.fromstring(source).iter("string"):
                    if item.get("name") not in {"package_name", "custom_url_scheme"}: findings.extend(check_text(file, 1, "".join(item.itertext()), "Android display string"))
        except (SyntaxError, ValueError, ET.ParseError) as error:
            findings.append(Finding(file, getattr(error, "lineno", 1) or 1, f"parse failed: {error}"))
    if javascript:
        helper = Path(__file__).with_name("brand_source_literals.cjs")
        result = subprocess.run(["node", str(helper)], input=json.dumps({"root": str(root), "parserRoot": str(parser_root or root), "files": javascript}), text=True, capture_output=True)
        if result.returncode:
            findings.append(Finding("frontend", 1, "Babel extraction failed; run npm ci in frontend. " + result.stderr.splitlines()[0]))
        else:
            for item in json.loads(result.stdout):
                if "error" in item: findings.append(Finding(item["file"], item["line"], "parse failed: " + item["error"]))
                else:
                    strict = item["kind"] in {"rendered JSX", "JSX display attribute"}
                    findings.extend(check_text(item["file"], item["line"], item["value"], item["kind"], machine=not strict))
                    if "<" in item["value"]: findings.extend(check_html(item["file"], item["value"], item["line"]))
    return sorted(set(findings), key=lambda item: (item.file, item.line, item.message)), len(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--parser-root", type=Path, help="Dependency root for isolated fixture tests only")
    args = parser.parse_args()
    findings, count = scan(args.root, args.parser_root)
    for item in findings: print(f"{item.file}:{item.line}: {item.message}")
    print(f"Brand spelling guard: {count} active source files; {len(findings)} violation(s).")
    return bool(findings)

if __name__ == "__main__": sys.exit(main())
