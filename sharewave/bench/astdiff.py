"""Static description of a source change, computed without executing it.

`describe_change(old, new)` compares two versions of a Python module and assigns
every changed top-level symbol (functions, classes, `Class.method`, constants)
one change kind.  Kinds are ordered by how much of the public contract moved.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

KINDS = ("doc", "added", "internal", "optional_param", "signature", "removed")


@dataclass
class ModuleChange:
    kinds: dict[str, str] = field(default_factory=dict)  # symbol -> kind
    parse_error: bool = False


def _strip_doc(node: ast.AST) -> ast.AST:
    for sub in ast.walk(node):
        body = getattr(sub, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            sub.body = body[1:] or [ast.Pass()]
    return node


def _symbols(src: str) -> dict[str, tuple]:
    out: dict[str, tuple] = {}

    def func(name: str, n: ast.AST) -> None:
        # the body is compared without annotations on the signature
        out[name] = (ast.dump(ast.Module(body=_strip_doc(n).body, type_ignores=[])), n.args,
                     [ast.dump(d) for d in n.decorator_list])

    def visit(body: list[ast.stmt], prefix: str = "") -> None:
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func(prefix + n.name, n)
            elif isinstance(n, ast.ClassDef):
                bases = ",".join(ast.dump(b) for b in n.bases)
                out[prefix + n.name] = ("class:" + bases, None)
                visit(n.body, prefix + n.name + ".")
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        out[prefix + t.id] = (ast.dump(n.value), None)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                out[prefix + n.target.id] = (ast.dump(n.value) if n.value else "", None)
            elif isinstance(n, (ast.If, ast.Try)):
                visit(n.body, prefix)
                visit(n.orelse, prefix)

    visit(ast.parse(src).body)
    return out


def _sig(a: ast.arguments) -> tuple[list[str], list[str], bool, bool]:
    pos = [x.arg for x in a.posonlyargs + a.args]
    n_opt = len(a.defaults)
    req = pos[: len(pos) - n_opt] + [k.arg for k, d in zip(a.kwonlyargs, a.kw_defaults) if d is None]
    return pos + [k.arg for k in a.kwonlyargs], req, bool(a.vararg), bool(a.kwarg)


def _signature_kind(old: ast.arguments | None, new: ast.arguments | None) -> str | None:
    if old is None or new is None:
        return None if old is new else "signature"
    o, n = _sig(old), _sig(new)
    if o == n:
        return None
    # compatible iff every old name survives in order and no new requirement appears
    survives = [x for x in n[0] if x in o[0]] == o[0]
    if survives and set(n[1]) <= set(o[1]) and n[2] >= o[2] and n[3] >= o[3]:
        return "optional_param"
    return "signature"


def describe_change(old: str | None, new: str | None) -> ModuleChange:
    if old == new:
        return ModuleChange()
    try:
        o = _symbols(old) if old is not None else {}
        n = _symbols(new) if new is not None else {}
    except (SyntaxError, ValueError, RecursionError):
        return ModuleChange(parse_error=True)
    kinds: dict[str, str] = {}
    for s in o.keys() | n.keys():
        if s not in n:
            kinds[s] = "removed"
        elif s not in o:
            kinds[s] = "added"
        elif o[s] != n[s]:
            k = _signature_kind(o[s][1], n[s][1])
            if k is None and o[s][2:] != n[s][2:]:
                k = "signature"  # a property that becomes a method changes every call site
            if k:
                kinds[s] = k
            elif o[s][0] != n[s][0]:
                kinds[s] = "internal"
    if not kinds:  # imports, decorators, annotations and top-level statements belong to no symbol
        same = old is not None and new is not None and (
            ast.dump(_strip_doc(ast.parse(old))) == ast.dump(_strip_doc(ast.parse(new))))
        kinds["<module>"] = "doc" if same else "internal"
    return ModuleChange(kinds)


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def identifiers(src: str) -> set[str]:
    return set(_IDENT.findall(src))
