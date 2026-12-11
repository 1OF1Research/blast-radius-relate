#!/usr/bin/env python3
"""Blast Radius — a change-impact graph for coding agents, on Relate.

Ingest a Python repository (recursively, packages included) into a
persistent Relate store, then answer, before an edit: what is
connected to this target, through how many hops, ranked how — and
which tests prove the change. Co-change edges come from the live
`git log` when the repository is a git checkout, falling back to a
history.json fixture when it is not. Both `def` and `async def`
functions are ingested — before 2026-11-21 the parser matched only
`ast.FunctionDef`, so every async function in a repository was
invisible: not a node, no call edges, and `ask` answered
``found: False`` for code that was plainly there. A file that does
not parse is skipped and named in the ingest result
(``skipped_files``) — before 2026-11-22 one broken file raised
SyntaxError out of ingest and the repository got no graph at all.
Methods are distinct functions: before 2026-11-23 a function's
qualified name was module + bare name with no scope, so two classes
in one module defining the same method (`User.save`, `Order.save`)
collapsed into a single graph node — one method's radius silently
stood for both, and a test calling the method through an instance
(`User().save()`, an attribute call) was never linked as covering
it. Now a bare name that collides inside its module is qualified
by its scope (`models.User.save`); a name unique in its module
keeps exactly its flat name, so every previously recorded answer
is unchanged. Call and coverage resolution uses the receiver as a
hint (`User().save()` means the `save` scoped under `User`;
`self.save()` means the caller's own class), and coverage reads
attribute calls as well as bare-name calls. A path that cannot be
read as a Python file at all — a directory named `*.py`, an
unreadable file — is skipped and named exactly like an
unparseable one: before 2026-11-24 the read raised
IsADirectoryError (an OSError, outside the caught set) out of
ingest and the repository again got no graph at all. A lambda
bound to a name (`compute = lambda v: ...`) is a function:
before 2026-11-25 it was not a FunctionDef, so it got no node,
no call edges in either direction, and no covering test, and
`ask` answered ``found: False`` for it; now a plain or annotated
assignment of a Lambda to a single Name is ingested under that
name, with the same scope and qualified-name law as a def.
A callable bound through `functools.partial` (`run = partial(base)`)
is a function too: before 2026-11-26 it was an assignment of a Call,
not a Lambda, so it got no node, callers of its name resolved to
nothing, and the function it wraps never gained it as a dependent.
Now a plain or annotated assignment of a `partial(...)` or
`partialmethod(...)` call to a single Name is ingested under that
name, and the wrapped callable (the call's first argument) is
recorded as called by it — the edge that makes the wrapper a
dependent of the wrapped function, two hops from its callers.

Graph model
  (:File {path})-[:DEFINES]->(:Function {name, file})
  (:Function)-[:CALLS]->(:Function)
  (:File)-[:IMPORTS]->(:File)
  (:File)-[:CO_CHANGED {times}]->(:File)     from commit history
  (:Test {name, file})-[:COVERS]->(:Function)
  (:Change {id, summary})-[:TOUCHED]->(:Function)   record-back

Store mode: directory store (graph.relate/). Relate 1.1.0 persists a
store as a directory on disk; the contest rules accept a directory
or a single file. Chosen so the whole graph ships inside the
repository as one inspectable store a judge can open — no server,
no signup, nothing in memory only.
"""
import ast
import json
import subprocess
import sys
from pathlib import Path

import relate


# ---------------------------------------------------------------- ingest
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", ".tox", ".nox",
              "site-packages", "node_modules"}


def _is_test_file(rel):
    """pytest's default file shapes: test_*.py and *_test.py."""
    name = Path(rel).name
    return name.startswith("test_") or name.endswith("_test.py")


def _partial_callable(call):
    """(bare name, receiver hint) of the callable a partial wraps.

    `partial(base)` and `partialmethod(base)` return a callable;
    an ordinary call's result is a value, not a callable, so only
    these two factory names qualify. Returns None for any other
    call, and for a partial whose first argument names nothing
    resolvable (a lambda, a nested call).
    """
    f = call.func
    fname = f.id if isinstance(f, ast.Name) else \
        f.attr if isinstance(f, ast.Attribute) else None
    if fname not in ("partial", "partialmethod") or not call.args:
        return None
    arg = call.args[0]
    if isinstance(arg, ast.Name):
        return arg.id, None
    if isinstance(arg, ast.Attribute):
        hint, recv = None, arg.value
        if isinstance(recv, ast.Name):
            hint = recv.id
        elif isinstance(recv, ast.Call) and \
                isinstance(recv.func, ast.Name):
            hint = recv.func.id
        return arg.attr, hint
    return None


def parse_repo(root: Path):
    """Recursively parse every *.py under root (packages included).

    File keys are repo-relative paths (``pkg/mod.py``); function
    qualified names are dotted module paths (``pkg.mod.func``). A flat
    repository keeps exactly its v1 names (``pricing.discount``).

    A file that cannot be read or parsed is skipped, not fatal: its
    repo-relative path and the error are collected into the returned
    ``skipped`` list, and ingest names them in its result. Before
    2026-11-22 the unguarded parse raised out of ingest, so a single
    work-in-progress file — the normal state of a live repository —
    cost the whole repository its graph. Before 2026-11-24 a path
    that is not a readable file at all (a directory named ``*.py``,
    an unreadable file) raised an OSError the parse guard did not
    catch, with the same total-loss result.
    """
    files, functions, calls, covers, skipped = {}, {}, [], [], []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        # A real checkout carries its environment beside its code:
        # before 2026-12-10 ingesting a repository root also ingested
        # .venv/site-packages, so vendored functions polluted radii.
        if _SKIP_DIRS & set(Path(rel).parts[:-1]):
            continue
        mod = rel[:-3].replace("/", ".")
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        try:
            # Bytes, not text: ast.parse honors a PEP 263 coding
            # cookie; read_text() forced UTF-8 and skipped valid
            # latin-1 source before 2026-12-10.
            tree = ast.parse(path.read_bytes())
        except (SyntaxError, UnicodeDecodeError, ValueError,
                OSError) as e:
            skipped.append({"file": rel, "error": f"{type(e).__name__}: {e}"})
            continue
        # Every name an import binds counts: before 2026-12-10 only
        # names[0] was kept, so `import os, b` lost b entirely.
        imports = []
        # An alias is the name the source actually calls: before
        # 2026-12-10 `from a import target as t` recorded the import
        # but a call to t() resolved to nothing, so that caller was
        # silently absent from target's radius.
        aliases = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                imports += [a.name for a in n.names]
                for a in n.names:
                    if a.asname:
                        aliases[a.asname] = a.name.rsplit(".", 1)[-1]
            elif isinstance(n, ast.ImportFrom):
                module = n.module
                if n.level:
                    # A relative import names one package, not every
                    # package sharing its tail: before 2026-12-10
                    # `from .b import helper` in pkg/ recorded just
                    # "b", so the caller was wired to z.b.helper as
                    # well as pkg.b.helper. Resolve the level against
                    # this file's own package; a level above the
                    # ingested root resolves to nothing, honestly.
                    parts = mod.split(".") if rel.endswith("/__init__.py") \
                        else mod.split(".")[:-1]
                    if n.level - 1 > len(parts):
                        continue
                    base = parts[:len(parts) - (n.level - 1)]
                    module = ".".join(base + ([module] if module else []))
                if module:
                    imports += [module] + [f"{module}.{a.name}"
                                           for a in n.names]
                else:
                    imports += [a.name for a in n.names]
                for a in n.names:
                    if a.asname:
                        aliases[a.asname] = a.name
        files[rel] = imports
        # Module-level plain name alias (`x = target`): the source
        # calls x(), and before 2026-12-10 that caller was absent too.
        # Module level only, so a local variable never aliases a file.
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 \
                    and isinstance(n.targets[0], ast.Name) \
                    and isinstance(n.value, ast.Name):
                aliases[n.targets[0].id] = aliases.get(n.value.id,
                                                       n.value.id)
        # Scope per function node: the chain of enclosing class and
        # function names, from a parent map. A bare name unique in
        # its module keeps the flat qualified name every recorded
        # answer uses; a bare name carried by more than one scope in
        # the same module (two classes defining `save`) is qualified
        # by its scope, so the methods stay distinct graph nodes.
        parent = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parent[child] = node
        fnodes = [n for n in ast.walk(tree)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        # A lambda bound to a name is a function too: `compute =
        # lambda v: base() + v` is callable, called, and covered by
        # tests exactly like a def. Before 2026-11-25 it was not a
        # FunctionDef, so ingest produced no node for it at all —
        # no call edges in either direction (its body's calls were
        # never walked, and calls to its name resolved to nothing),
        # its covering test was never linked, and `ask compute`
        # answered found: False for code that was plainly there.
        # An assignment (plain or annotated) of a Lambda to a single
        # Name joins fnodes under that name; its scope and qualified
        # name follow the same law as a def's.
        for n in ast.walk(tree):
            target = None
            value = None
            if isinstance(n, ast.Assign) and len(n.targets) == 1 \
                    and isinstance(n.targets[0], ast.Name):
                target, value = n.targets[0].id, n.value
            elif isinstance(n, ast.AnnAssign) \
                    and isinstance(n.target, ast.Name):
                target, value = n.target.id, n.value
            if target is not None and isinstance(value, ast.Lambda):
                n._fn_name = target
                fnodes.append(n)
            elif target is not None and isinstance(value, ast.Call) \
                    and _partial_callable(value) is not None:
                # `run = partial(base)` binds a callable, not a
                # value: partial's result is called by name exactly
                # like a def. The wrapped callable is remembered so
                # the edge pass can record the wrapper calling it.
                n._fn_name = target
                n._wraps = _partial_callable(value)
                fnodes.append(n)

        def name_of(node):
            return getattr(node, "_fn_name", None) or node.name

        def scope_of(node):
            parts, cur = [], parent.get(node)
            while cur is not None:
                if isinstance(cur, (ast.ClassDef, ast.FunctionDef,
                                    ast.AsyncFunctionDef)):
                    parts.append(cur.name)
                cur = parent.get(cur)
            return list(reversed(parts))

        scopes = {id(n): scope_of(n) for n in fnodes}
        flat_count = {}
        for n in fnodes:
            flat_count[name_of(n)] = flat_count.get(name_of(n), 0) + 1

        def qname_of(node):
            if flat_count[name_of(node)] > 1 and scopes[id(node)]:
                return ".".join([mod] + scopes[id(node)] + [name_of(node)])
            return f"{mod}.{name_of(node)}"

        def call_of(sub, own_scope):
            """(bare name, receiver hint) for one Call node, or None.

            The hint names what the call was made on when the source
            says so: `User().save()` and `User.save()` hint `User`;
            `self.save()` inside a class hints that class. Before
            2026-11-23 the receiver was discarded, and coverage did
            not read attribute calls at all.
            """
            f = sub.func
            if isinstance(f, ast.Name):
                if f.id not in flat_count:
                    return aliases.get(f.id, f.id), None
                return f.id, None
            if not isinstance(f, ast.Attribute):
                return None
            hint, recv = None, f.value
            if isinstance(recv, ast.Name):
                hint = recv.id
                if hint == "self" and own_scope:
                    hint = own_scope[-1]
                elif hint not in flat_count:
                    hint = aliases.get(hint, hint)
            elif isinstance(recv, ast.Call) and \
                    isinstance(recv.func, ast.Name):
                hint = recv.func.id
            return f.attr, hint

        fnode_ids = {id(n) for n in fnodes}

        def own_calls(node):
            """Call nodes in this function's own scope only.

            Before 2026-12-10 ast.walk(node) descended into nested
            definitions, so an outer function inherited its inner
            function's calls and sat 1 hop from a target it only
            reaches through the inner function (2 hops). Nested def
            and class bodies, and bound lambda/partial assignments
            (functions in their own right), are pruned; their
            decorators, bases, and defaults still run here.
            """
            out = []

            def visit(n, root=False):
                if not root and id(n) in fnode_ids:
                    if isinstance(n, (ast.FunctionDef,
                                      ast.AsyncFunctionDef)):
                        for d in n.decorator_list:
                            visit(d)
                        for d in list(n.args.defaults) + \
                                [x for x in n.args.kw_defaults if x]:
                            visit(d)
                    return
                if not root and isinstance(n, ast.ClassDef):
                    for d in n.decorator_list + n.bases:
                        visit(d)
                    for k in n.keywords:
                        visit(k.value)
                    return
                if isinstance(n, ast.Call):
                    out.append(n)
                for c in ast.iter_child_nodes(n):
                    visit(c)

            visit(node, root=True)
            return out

        def resolved_calls(node):
            """Own calls, minus names the function's parameters bind.

            A parameter is a local binding, not the module function
            sharing its name: before 2026-12-11 `def f(helper):
            return helper()` (and the bound-lambda form) wired f to
            an imported helper it never calls. Only body calls are
            shadowed -- decorators and defaults run in the enclosing
            scope, so `def f(helper=helper())` keeps its real edge.
            A parameter receiver carries no scope hint (self aside).
            """
            fn = node if isinstance(node, (ast.FunctionDef,
                    ast.AsyncFunctionDef)) else getattr(node, "value", None)
            params, body = set(), []
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.Lambda)):
                a = fn.args
                params = {x.arg for x in a.posonlyargs + a.args +
                          a.kwonlyargs}
                params |= {x.arg for x in (a.vararg, a.kwarg) if x}
                body = fn.body if isinstance(fn.body, list) else [fn.body]
            body_ids = {id(n) for stmt in body for n in ast.walk(stmt)}
            out = []
            for sub in own_calls(node):
                if id(sub) in body_ids and isinstance(sub.func, ast.Name) \
                        and sub.func.id in params:
                    continue
                got = call_of(sub, scopes[id(node)])
                if got and id(sub) in body_ids and \
                        isinstance(sub.func, ast.Attribute) and \
                        isinstance(sub.func.value, ast.Name) and \
                        sub.func.value.id in params and not \
                        (sub.func.value.id == "self" and scopes[id(node)]):
                    got = (got[0], None)
                if got:
                    out.append((sub, got))
            return out

        for node in fnodes:
            qname = qname_of(node)
            functions[qname] = rel
            wraps = getattr(node, "_wraps", None)
            mine = resolved_calls(node)
            for sub, got in mine:
                if wraps is not None and sub is getattr(
                        node, "value", None):
                    continue  # the partial(...) call itself
                calls.append((qname, got[0], got[1]))
            if wraps is not None:
                wrapped = wraps[0] if wraps[0] in flat_count else \
                    aliases.get(wraps[0], wraps[0])
                calls.append((qname, wrapped, wraps[1]))
            if _is_test_file(rel):
                for sub, got in mine:
                    covers.append((qname, got[0], got[1]))
    return files, functions, calls, covers, skipped


def cochange_counts(root: Path) -> dict:
    """Pair counts of .py files that changed in the same commit.

    Live source first: `git log` of the repository at root, but only
    when root is that checkout's top level. A sample directory
    inside a larger clone is not the repository at root: the parent
    log names paths with the sample prefix, none of which match the
    ingested files, so before 2026-12-10 a cloned layout silently
    produced zero co-change edges and never reached the fixture.
    Fallback: a history.json fixture in the ingested root (the
    shipped sample's shape). Returns {} when neither exists.
    """
    counts: dict = {}

    def add(fs):
        fs = sorted(set(fs))
        for i in range(len(fs)):
            for j in range(i + 1, len(fs)):
                key = (fs[i], fs[j])
                counts[key] = counts.get(key, 0) + 1

    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=30)
        out = subprocess.run(
            ["git", "-C", str(root), "log", "--name-only",
             "--pretty=format:%x01%H"],
            capture_output=True, text=True, timeout=30) \
            if top.returncode == 0 and \
            Path(top.stdout.strip()).resolve() == root.resolve() else None
        if out is not None and out.returncode == 0:
            current: list = []
            for line in out.stdout.splitlines():
                if line.startswith("\x01"):
                    if current:
                        add(current)
                    current = []
                elif line.strip().endswith(".py"):
                    current.append(line.strip())
            if current:
                add(current)
            if counts:
                return counts
    except Exception:
        pass
    hist_file = root / "history.json"
    if hist_file.exists():
        # Valid JSON is not a valid fixture: before 2026-12-10 a
        # wrong-shaped history raised KeyError/TypeError (a traceback
        # the CLI does not catch) or, for {"files": "a.py"}, silently
        # yielded no edges. Refuse the shape as a named ValueError,
        # before ingest touches the previous store.
        history = json.loads(hist_file.read_text())
        if not isinstance(history, list) or not all(
                isinstance(e, dict) and isinstance(e.get("files"), list)
                and all(isinstance(f, str) for f in e["files"])
                for e in history):
            raise ValueError(
                "history.json must be a list of "
                '{"files": [path, ...]} entries')
        for entry in history:
            add([f for f in entry["files"] if f.endswith(".py")])
    return counts


def _resolve(caller: str, bare: str, functions: dict, files: dict,
             by_bare: dict, hint: str = None) -> list:
    """Resolve a bare call name to the functions it can actually mean.

    A bare name used inside a file means, in order: a function defined
    in that same file; else a function in a module that file imports;
    else no edge at all. That last case matters: until 2026-12-10 a
    caller that neither defined nor imported a duplicated name was
    wired to every function carrying it, so each radius silently
    contained a caller the source never connected to it. An
    unresolvable duplicated name is now left unresolved, the same
    honest boundary as an ambiguous ask. Before 2026-11-20 every
    same-named function received the
    edge, so on any repository with duplicate bare names (two modules
    each defining `helper`) one function's radius silently contained
    another function's callers.

    A receiver hint outranks the file rules when it names a scope one
    of the candidates actually carries: `User().save()` inside any
    file means the `save` scoped under `User`, not every `save` in
    the caller's file (two classes in one module share a file, so the
    same-file rule alone cannot separate their methods).
    """
    cands = by_bare.get(bare, [])
    if len(cands) <= 1:
        return list(cands)
    caller_file = functions[caller]
    same_file = [c for c in cands if functions[c] == caller_file]
    imported = []
    for imp in files.get(caller_file, []):
        # An exact module outranks a shared tail: before 2026-12-11
        # `from .b import helper` at an ingested package root (the
        # scale run's shape) wired the caller to z.b.helper beside
        # b.helper. The tail stays only as a fallback when no
        # ingested module carries the imported name exactly.
        exact = [c for c in cands if c.rsplit(".", 1)[0] == imp]
        imported += exact or [c for c in cands
                              if c.rsplit(".", 1)[0].endswith("." + imp)]
    imported = list(dict.fromkeys(imported))
    if hint:
        hinted = [c for c in cands if hint in c.split(".")[:-1]]
        if hinted:
            # A tail hint can name two packages (`from pkg import b`
            # then b.helper(), beside z.b.helper): before 2026-12-10
            # both received the edge. When the caller's own file or
            # imports identify some of the hinted candidates, that
            # evidence narrows the hint; it never widens it.
            reachable = same_file or imported
            narrowed = [c for c in hinted if c in reachable]
            return narrowed or hinted
    if same_file:
        return same_file
    return imported


def ingest(root: Path, store: Path) -> dict:
    # Validate and read everything before touching the old store:
    # before 2026-12-10 a missing root silently replaced a good
    # graph with an empty one, and a malformed history.json raised
    # only after the previous store had been deleted.
    if not root.is_dir():
        raise FileNotFoundError(f"repository root is not a directory: {root}")
    files, functions, calls, covers, skipped = parse_repo(root)
    cochange = cochange_counts(root)
    if store.exists():
        # Relate 1.1.0 persists a store as a directory on disk (the rules
        # accept a directory or a single file); remove either shape.
        import shutil
        shutil.rmtree(store) if store.is_dir() else store.unlink()
    by_bare = {}
    for q in functions:
        by_bare.setdefault(q.split(".")[-1], []).append(q)
    conn = relate.connect(str(store))
    cur = conn.cursor()
    for fname in files:
        cur.execute("CREATE (:File {path: $p})", {"p": fname})
    for q, fname in functions.items():
        label = "Test" if _is_test_file(fname) else "Function"
        cur.execute(f"CREATE (:{label} {{name: $n, file: $f}})", {"n": q, "f": fname})
        cur.execute("MATCH (f:File {path: $p}), (g {name: $n}) "
                    "CREATE (f)-[:DEFINES]->(g)", {"p": fname, "n": q})
    for fname, mods in files.items():
        seen_imp = set()
        for m in mods:
            candidates = {f"{m}.py", m.replace(".", "/") + ".py",
                          m.replace(".", "/") + "/__init__.py"}
            for target in candidates & files.keys():
                if target != fname and target not in seen_imp:
                    seen_imp.add(target)
                    cur.execute("MATCH (a:File {path: $a}), (b:File {path: $b}) "
                                "CREATE (a)-[:IMPORTS]->(b)", {"a": fname, "b": target})
    n_calls = 0
    # One edge per caller/callee pair: calling base() twice is one
    # relationship, not two (before 2026-12-10 counts inflated).
    seen_calls = set()
    for caller, bare, hint in calls:
        for callee in _resolve(caller, bare, functions, files, by_bare, hint):
            if callee != caller and (caller, callee) not in seen_calls:
                seen_calls.add((caller, callee))
                cur.execute("MATCH (a {name: $a}), (b {name: $b}) "
                            "CREATE (a)-[:CALLS]->(b)", {"a": caller, "b": callee})
                n_calls += 1
    seen_covers = set()
    for test, bare, hint in covers:
        for fn in _resolve(test, bare, functions, files, by_bare, hint):
            if not Path(functions[fn]).name.startswith("test_") \
                    and (test, fn) not in seen_covers:
                seen_covers.add((test, fn))
                cur.execute("MATCH (t:Test {name: $t}), (f:Function {name: $f}) "
                            "CREATE (t)-[:COVERS]->(f)", {"t": test, "f": fn})
    n_co = 0
    for (a, b), times in cochange.items():
        if a in files and b in files:
            cur.execute("MATCH (x:File {path: $a}), (y:File {path: $b}) "
                        "CREATE (x)-[:CO_CHANGED {times: $t}]->(y)",
                        {"a": a, "b": b, "t": times})
            n_co += 1
    conn.close()
    return {"files": len(files), "functions": len(functions),
            "call_edges": n_calls, "cochange_edges": n_co,
            "skipped_files": [s["file"] for s in skipped],
            "skipped": skipped}


# ----------------------------------------------------------------- query
def blast_radius(store: Path, target: str, max_hops: int = 4) -> dict:
    """Ranked blast radius for a bare or qualified function name.

    The hop limit is part of the answer, never a silent truncation:
    it is validated (an int in 1..10), interpolated into the Cypher
    range as that validated int, and echoed back in the result as
    ``max_hops`` so a caller can see exactly how far the answer
    looked. (Before 2026-11-19 the parameter was accepted and
    silently ignored — the range was hardcoded at 1..4.)

    The target's identity is part of the answer too: if the name
    matches more than one function, the result says so
    (``ambiguous: True`` with every match named) and returns no
    radius, rather than silently answering for the first match.
    Call edges are resolved per file (same file, then imported
    modules; an unresolvable duplicated name gets no edge) so one function's radius never
    silently contains another same-named function's callers.
    """
    if not isinstance(target, str) or not target.strip():
        raise ValueError("target must be a non-empty string")
    if isinstance(max_hops, bool) or not isinstance(max_hops, int) \
            or not 1 <= max_hops <= 10:
        raise ValueError("max_hops must be an int in 1..10")
    try:
        conn = relate.connect(str(store), read_only=True)
    except relate.exceptions.Error as e:
        # A missing or incomplete store is an answer, not a
        # traceback (2026-12-10): name the rebuild step.
        raise OSError(f"cannot open store {store} ({e}); "
                      "run `blast.py ingest` to build it") from None
    cur = conn.cursor()
    target = target.lstrip(".")
    cur.execute("MATCH (t:Function) WHERE t.name ENDS WITH $s RETURN t.name, t.file",
                {"s": target})
    # A suffix is a name only at a dotted boundary: "g.discount" must
    # not silently mean "pricing.discount". An exact qualified name
    # wins over a longer name that merely ends with it.
    rows = [r for r in cur.fetchall()
            if target and (r["t.name"] == target
                           or r["t.name"].endswith("." + target))]
    exact = [r for r in rows if r["t.name"] == target]
    if exact:
        rows = exact
    if not rows:
        conn.close()
        return {"target": target, "found": False, "max_hops": max_hops,
                "dependents": [], "tests": []}
    matches = sorted({r["t.name"] for r in rows})
    if len(matches) > 1:
        # Ambiguity is disclosed, never silently resolved: before
        # 2026-11-20 the first matching row was picked and its radius
        # returned as if the name had meant one function.
        conn.close()
        return {"target": target, "found": False, "ambiguous": True,
                "matches": matches, "max_hops": max_hops,
                "dependents": [], "tests": []}
    qname = rows[0]["t.name"]
    target_file = rows[0]["t.file"]
    cur.execute(
        f"MATCH p = (t:Function {{name: $n}})<-[:CALLS*1..{max_hops}]-(d:Function) "
        "RETURN d.name AS name, length(p) AS hops ORDER BY hops, name",
        {"n": qname})
    best = {}
    for row in cur.fetchall():
        # A cycle can walk back to the target; the radius answers
        # what ELSE is connected, so the target is never its own
        # dependent (2026-12-10).
        if row["name"] == qname:
            continue
        if row["name"] not in best or row["hops"] < best[row["name"]]:
            best[row["name"]] = row["hops"]
    dependents = [{"name": n, "hops": h,
                   "score": round(1.0 / h, 3)}
                  for n, h in sorted(best.items(), key=lambda kv: (kv[1], kv[0]))]
    cur.execute(
        "MATCH (t:Test)-[:COVERS]->(f:Function) "
        "WHERE f.name = $n OR f.name IN $deps RETURN DISTINCT t.name AS test",
        {"n": qname, "deps": [d["name"] for d in dependents]})
    tests = sorted(r["test"] for r in cur.fetchall())
    cur.execute(
        "MATCH (a:File)-[c:CO_CHANGED]->(b:File) "
        "WHERE a.path = $f OR b.path = $f RETURN a.path AS a, b.path AS b, c.times AS times",
        {"f": target_file})
    cochange = [{"a": r["a"], "b": r["b"], "times": r["times"]} for r in cur.fetchall()]
    conn.close()
    return {"target": qname, "found": True, "max_hops": max_hops,
            "dependents": dependents,
            "tests": tests, "cochange": cochange}


# ------------------------------------------------------------ record-back
def record_change(store: Path, change_id: str, summary: str, touched: list) -> None:
    # No orphans, no duplicates: before 2026-12-10 an unknown name
    # still created an unlinked Change and a repeated id created a
    # second Change whose MATCH linked every touched edge to both.
    if not isinstance(change_id, str) or not change_id.strip():
        raise ValueError("change id must be a non-empty string")
    if not touched or not all(isinstance(n, str) and n.strip()
                              for n in touched):
        raise ValueError("touched must name at least one function")
    try:
        conn = relate.connect(str(store))
    except relate.exceptions.Error as e:
        raise OSError(f"cannot open store {store} ({e}); "
                      "run `blast.py ingest` to build it") from None
    cur = conn.cursor()
    cur.execute("MATCH (f:Function) RETURN f.name")
    all_names = sorted(r["f.name"] for r in cur.fetchall())
    cur.execute("MATCH (c:Change {id: $i}) RETURN c.id", {"i": change_id})
    if cur.fetchall():
        conn.close()
        raise ValueError(f"change id {change_id!r} is already recorded")
    resolved = []
    for name in touched:
        cands = [q for q in all_names if q == name or q.endswith("." + name)]
        if name in cands:
            resolved.append(name)
        elif len(cands) == 1:
            resolved.append(cands[0])
        elif len(cands) > 1:
            conn.close()
            raise ValueError(
                f"touched name {name!r} is ambiguous: {cands} — "
                "qualify it; record-back never guesses")
        else:
            conn.close()
            raise ValueError(f"touched name {name!r} matches no function")
    resolved = list(dict.fromkeys(resolved))
    cur.execute("CREATE (:Change {id: $i, summary: $s})",
                {"i": change_id, "s": summary})
    for qname in resolved:
        cur.execute("MATCH (c:Change {id: $i}), (f:Function {name: $n}) "
                    "CREATE (c)-[:TOUCHED]->(f)",
                    {"i": change_id, "n": qname})
    conn.close()


def main(argv):
    usage = ("commands: ingest [repo] | ask <function> [max_hops] | "
             "record <id> <summary> <fn,fn>")
    if len(argv) < 2:
        print(__doc__)
        return 2
    here = Path(__file__).parent
    store = here / "graph.relate"
    try:
        if argv[1] == "ingest" and len(argv) <= 3:
            root = Path(argv[2]) if len(argv) > 2 else here / "sample_repo"
            print(json.dumps(ingest(root, store), indent=2))
        elif argv[1] == "ask" and 3 <= len(argv) <= 4:
            hops = int(argv[3]) if len(argv) > 3 else 4
            print(json.dumps(blast_radius(store, argv[2], max_hops=hops),
                             indent=2))
        elif argv[1] == "record" and len(argv) == 5:
            record_change(store, argv[2], argv[3], argv[4].split(","))
            print("recorded", argv[2])
        else:
            print(usage, file=sys.stderr)
            return 2
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
