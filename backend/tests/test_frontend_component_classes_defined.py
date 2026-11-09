"""Every component-style class the frontend uses must be defined in a stylesheet.

`input-luxe` sat on 86 fields, and `input` on 120, before any stylesheet defined them. An undefined class
emits no CSS and no error, so those fields drew with no border and no padding. This scan names the component-class
families the app defines by hand in CSS (`btn`, `btn-*`, `input`, `input-*`, `*-luxe`) and fails when JSX uses one
that no `.css` file under frontend/src defines.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"

# Component-class families written by hand in CSS. Tailwind has no utilities with these names.
COMPONENT_CLASS = re.compile(r"(?<![\w-])((?:btn|input)-[a-z0-9]+(?:-[a-z0-9]+)*|[a-z][a-z0-9]*(?:-[a-z0-9]+)*-luxe)(?![\w-])")
# The bare names are ordinary words too (`createElement("input")`), so they count only inside a class list: a
# className value, or a string whose every word looks like a class (lowercase-led, no sentence marks). A short
# lowercase phrase such as "text input" still passes that test and would be counted.
BARE_CLASS = re.compile(r"(?<![\w{$-])(btn|input)(?![\w}-])")
CLASS_TOKEN = re.compile(r"[!-]?[a-z0-9\[$][\w\-:/\[\].#%(){}$]*")
CLASSNAME_VALUE = re.compile(r"""className=\{?\s*["'`]([^"'`]*)["'`]""")
# String literals, skipping module specifiers (`from "input-otp"`, `require("…")`, `import("…")`) and attribute
# values that are names rather than classes (test ids, ids, keys).
LITERAL = re.compile(
    r"""(?<![\w$])(?P<lead>(?:from\s+|require\(\s*|import\(\s*)|(?:testid|testId|id|name|htmlFor|key|role)\s*[=:]\s*\{?\s*)?"""
    r"""(?:"(?P<d>[^"\n]*)"|`(?P<b>[^`]*)`|'(?P<s>[^'\n]*)')"""
)


def _defined_classes():
    css = "\n".join(path.read_text(encoding="utf-8") for path in SRC.rglob("*.css"))
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)  # a class named only in a comment is not defined
    return set(re.findall(r"\.([A-Za-z][\w-]*)", css))


def _used_component_classes():
    used = {}
    for path in sorted([*SRC.rglob("*.jsx"), *SRC.rglob("*.js")]):
        if "node_modules" in path.parts or ".test." in path.name:
            continue
        text = path.read_text(encoding="utf-8")
        for match in LITERAL.finditer(text):
            if match.group("lead"):
                continue
            value = match.group("d") or match.group("b") or match.group("s") or ""
            names = COMPONENT_CLASS.findall(value)
            words = value.split()
            if len(words) > 1 and all(CLASS_TOKEN.fullmatch(w) and not w.endswith((".", ",")) for w in words):
                names += BARE_CLASS.findall(value)
            for name in names:
                used.setdefault(name, set()).add(str(path.relative_to(SRC)))
        for match in CLASSNAME_VALUE.finditer(text):
            for name in BARE_CLASS.findall(match.group(1)):
                used.setdefault(name, set()).add(str(path.relative_to(SRC)))
    return used


def test_scan_finds_the_known_component_classes():
    used = _used_component_classes()
    # If these vanish the scan has stopped reading class strings, and the test below would pass on nothing.
    assert {"btn-primary", "btn-secondary", "input", "input-field", "input-luxe"} <= set(used)


def test_every_component_class_used_in_jsx_is_defined_in_a_stylesheet():
    defined = _defined_classes()
    missing = {name: sorted(files) for name, files in _used_component_classes().items() if name not in defined}
    assert not missing, f"component classes used in JSX but defined in no stylesheet: {missing}"
