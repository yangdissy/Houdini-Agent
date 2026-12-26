"""Count Python tokens by occupied source lines and exact function clones."""
import ast
from collections import defaultdict
from hashlib import sha256
import io
import tokenize


def analyze(path):
    with tokenize.open(path) as stream:
        source = stream.read()
    tree = ast.parse(source, filename=str(path))
    docs = set()
    functions = []
    statements = 0
    for node in ast.walk(tree):
        statements += isinstance(node, ast.stmt)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                doc = node.body[0]
                docs.update(range(doc.lineno, doc.end_lineno + 1))
                statements -= 1
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node)

    lines = set()
    ignored = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
               tokenize.DEDENT, tokenize.ENDMARKER}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        first, last = token.start[0], token.end[0]
        if token.type in ignored or (token.type == tokenize.STRING and first in docs):
            continue
        if first == last:
            lines.add(first)
        else:
            lines.update(first + i for i, part in enumerate(token.string.splitlines()) if part.strip())

    clones = []
    for func in functions:
        body = func.body[1:] if ast.get_docstring(func, clean=False) is not None else func.body
        subtree = ast.Module(body=body, type_ignores=[])
        if sum(isinstance(n, ast.stmt) for n in ast.walk(subtree)) >= 8:
            key = sha256(ast.dump(subtree).encode()).digest()
            occupied = lines.intersection(range(body[0].lineno, func.end_lineno + 1))
            clones.append((key, occupied, func.name))
    return len(lines), statements, clones


def measure(root, names):
    groups = {"project": [], "runtime": [], "package": [], "core": []}
    for name in sorted(names):
        if not name.endswith(".py"):
            continue
        entry = (name, *analyze(root / name))
        groups["project"].append(entry)
        if name.startswith(("houdini_agent/", "plugins/", "shared/")) or name in (
                "houdini_agent_launcher.py", "QUICK_SHELF_CODE.py"):
            groups["runtime"].append(entry)
        if name.startswith("houdini_agent/"):
            groups["package"].append(entry)
        if name.startswith("houdini_agent/core/"):
            groups["core"].append(entry)
    report = {key: summarize(files) for key, files in groups.items()}
    ps = [name for name in names if name.endswith(".ps1")]
    report["powershell"] = dict(files=len(ps), nonblank_nonhash=sum(
        bool(line.strip()) and not line.lstrip().startswith("#")
        for name in ps for line in (root / name).read_text(encoding="utf-8-sig").splitlines()
    ))
    return report


def summarize(files):
    copies = defaultdict(list)
    for name, _, _, funcs in files:
        for key, lines, func in funcs:
            copies[key].append((name, lines, func))
    repeats = [group for group in copies.values() if len(group) > 1]
    repeated_lines = {(path, line) for group in repeats
                      for path, lines, _ in group[1:] for line in lines}
    return dict(files=len(files), sloc=sum(item[1] for item in files),
                statements=sum(item[2] for item in files),
                duplicate_groups=len(repeats), duplicate_sloc=len(repeated_lines),
                largest=sorted(((size, name) for name, size, *_ in files), reverse=True)[:5],
                clones=[[path + ":" + func for path, _, func in group]
                        for group in sorted(repeats, key=lambda g: -len(g[0][1]))[:3]])
