"""No em-dash in any text the app shows (owner decision: they read as
machine-written). Comments and docstrings may use them; strings may not,
except patterns that RECOGNISE dashes in YouTube titles."""

import ast
import io
import pathlib
import tokenize

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Patterns that match dashes in titles; they never display anything.
ALLOWED = {("src/matchers/track_matcher.py", "[-\\u2013\\u2014]"),
           ("src/utils/string_utils.py", " -–—")}


def _visible_strings(path):
    src = path.read_text(encoding="utf-8")
    docs = set()
    for n in ast.walk(ast.parse(src)):
        body = getattr(n, "body", None)
        if (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module))
                and body and isinstance(body[0], ast.Expr)
                and isinstance(getattr(body[0], "value", None), ast.Constant)
                and isinstance(body[0].value.value, str)):
            docs.update(range(body[0].lineno, body[0].end_lineno + 1))
    kinds = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)}
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in kinds and tok.start[0] not in docs:
            yield tok.start[0], tok.string


def test_no_em_dash_in_app_text():
    found = []
    for path in sorted((ROOT / "src").rglob("*.py")) + [ROOT / "main.py"]:
        rel = path.relative_to(ROOT).as_posix()
        for line, text in _visible_strings(path):
            if ("—" in text or "\\u2014" in text) and not any(
                    rel == f and frag in text for f, frag in ALLOWED):
                found.append(f"{rel}:{line}: {text[:80]}")
    assert found == []


def test_no_em_dash_in_the_extension():
    for name in ("popup.html", "popup.js", "background.js"):
        text = (ROOT / "extension" / name).read_text(encoding="utf-8")
        lines = [l for l in text.splitlines() if "—" in l and not l.strip().startswith("//")]
        assert lines == [], name
