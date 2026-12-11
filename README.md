# Blast Radius — a change-impact graph for coding agents

Before a coding agent edits a function, Blast Radius answers the question
the agent cannot answer from the file in front of it: **what else is
connected to this change, through how many hops, and which tests prove
it?** It builds the repository's relationship web once — calls, imports,
co-change history, test coverage — into a persistent Relate store, and
serves the blast radius as a small ranked JSON answer, from the command
line and as an MCP tool an agent harness can call mid-task. After an edit
lands, what actually changed is recorded back into the graph, so the map
gets truer with every change instead of going stale.

## How we use Relate, and why

- **Mode: directory store** (`graph.relate/`, created by Relate 1.1.0's
  Python library `relate-db`). A persistent Relate store can be a directory or a single file. We chose the persisted store —
  never in-memory only — so the graph ships inside the repository and a
  judge can inspect it after the app stops.
- **Why Relate:** the product question is a multi-hop traversal —
  `MATCH p = (t:Function)<-[:CALLS*1..N]-(d)` ranked by `length(p)`,
  where N is the validated hop limit (1–10) —
  which no flat index answers. Relate runs embedded, in process, with no
  server and no signup, speaks openCypher, and exposes the same graph to
  agents over MCP. It is the database the traversal is made of, not a
  cache beside it.
- **What the graph models:** `(:File)-[:DEFINES]->(:Function)`,
  `(:Function)-[:CALLS]->(:Function)`, `(:File)-[:IMPORTS]->(:File)`,
  `(:File)-[:CO_CHANGED {times}]->(:File)` from commit history,
  `(:Test)-[:COVERS]->(:Function)`, and record-back
  `(:Change)-[:TOUCHED]->(:Function)`.

## Setup and run

```bash
python3 -m venv .venv                  # measured on Python 3.12
.venv/bin/pip install -r requirements.txt        # relate-db==1.1.0
.venv/bin/python blast.py ingest                 # parse sample_repo/ -> graph.relate/
.venv/bin/python blast.py ask discount           # the blast radius of pricing.discount
.venv/bin/python blast.py ask discount 2         # same answer, hop limit 2 (echoed in the result)
.venv/bin/python test_blast.py                   # the proof suite (18 tests)
.venv/bin/python blast.py record chg-demo "tighten bounds" discount   # record-back
.venv/bin/python scale_check.py                # measured scale run (stdlib asyncio)
echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"blast_radius","arguments":{"target":"discount"}}}' | .venv/bin/python mcp_server.py
```

Ingest is recursive (packages included, not just one flat directory),
and co-change edges are read from the repository's live `git log`
when the ingested root is a git checkout root, falling back to a
`history.json` fixture otherwise (including the shipped sample
inside a clone, so its recorded answer stays the same). Ingest covers `async def` functions as well as plain
`def` — an async service layer is traversed, ranked, and matched to
its covering tests exactly like sync code (proven by the suite on a
constructed async repository). A file that does not parse is
skipped and named in the ingest result (`skipped_files`, with the
error for each) — one work-in-progress file never costs the whole
repository its graph (proven by the suite on a constructed
repository carrying a broken file beside good code). The same
law covers a path that cannot be read as a file at all — a
directory named `*.py`, an unreadable file: it is skipped and
named the same way, never fatal (proven by the suite on a
constructed repository carrying a directory named `broken.py`
beside good code). Methods are
distinct functions: when two classes in one module define the
same method name, the name is qualified by its class
(`models.User.save`, `models.Order.save`) instead of the two
methods collapsing into one graph node — a name unique in its
module keeps its flat name, so recorded answers are unchanged.
Calls made through a receiver (`User().save()`, `self.save()`)
resolve to the method of that class, and a test calling a method
that way is linked as covering it (proven by the suite on a
constructed two-class repository). A lambda bound to a name
(`compute = lambda v: ...`, plain or annotated assignment) is a
function too: it gets a node under its bound name, its body's
calls become edges, callers of its name resolve to it, and a
test calling it is linked as covering it (proven by the suite
on a constructed repository whose service value is a lambda).
Calls belong to their own scope: a nested function's calls are
its own, never inherited by the outer function, every name in a
multi-name import (`import os, b`) is kept, an aliased import
(`from b import helper as h`) resolves calls to `h()` to the
function it names (as does a module-level plain name alias),
and calling a function twice is one edge, not two (all proven
by the suite). A relative import names its own package only:
`from .b import helper` inside `pkg/` never wires the caller to a
same-named function in another package (proven by the suite). The ingest is static: runtime dispatch such as
`getattr(obj, name)()` is not resolved, and no answer claims
it is.
A callable bound through `functools.partial`
(`run = partial(base)`, plain or annotated assignment) is a
function the same way: it gets a node under its bound name, the
function it wraps is recorded as called by it, and callers of
its name resolve to it (proven by the suite on a constructed
repository whose handler is a partial).
A real checkout's environment and vendored directories (.venv, site-packages, node_modules and the like) are excluded, pytest's *_test.py files count as tests beside test_*.py, and source encoding cookies are honored (all proven by the suite).
Failures are answers, not losses: a missing repository root or a
malformed history fixture is refused before the previous store is
touched, record-back refuses unknown names and repeated change
ids, and one malformed MCP line gets an error reply while the
session keeps serving (all proven by the suite).

**Where the data lives:** `graph.relate/` in this directory (the
persistent Relate store), built from `sample_repo/` by `blast.py ingest`.
Delete it and re-run ingest to rebuild it from source at any time.
The shipped store opens as cloned, before any ingest — its
`.cypherlite.lock` files are store existence markers Relate
requires, not runtime locks, so they ship with it (proven by the
suite on a writer-free copy).

## The demo answer

`python blast.py ask discount` — the answer names
`checkout.checkout_total` (1 hop), `orders.place_order` (2 hops), and
`api.handle_create_order` (**3 hops** — a file whose text never mentions
`discount`), plus the three covering tests to run as proof.

The hop limit is part of every answer: it is validated (1–10), honored
by the traversal, and echoed back as `max_hops` — a radius never
truncates silently. The target's identity is part of the answer too:
if a name matches more than one function, the result says
`ambiguous: true`, names every match, and returns no radius —
qualify the name (`a.helper`, not `helper`) to get that function's
own answer. Call edges resolve per file (a call means the function
in the caller's own file first, then in a module the file imports),
so one function's radius never silently contains another
same-named function's callers; record-back refuses an ambiguous
name on the same law. The same machinery is proven on real code the
build did not ship: ingesting the CPython standard library's `json`
package whole (5 files, 31 functions, 22 unique call edges,
re-measured 2026-12-11 with own-scope and parameter-scope call attribution) puts the public
`json.loads` 3 hops from the scanner's `scan_once`. The recorded run
is kept in `demo-scale-2026-11-19.txt`; both claims are exercised by
the proof suite. At larger scale, `scale_check.py` statically ingests
the running interpreter's CPython standard-library `asyncio` package
whole — measured 2026-12-11 on CPython 3.12.3: 33 files, 14,299 source
lines, 1,003 functions, 1,998 call edges, no skipped files, ingest
70.296 seconds on that machine and the radius query 0.057 seconds.
Its example answer is checkable by hand: `base_events.run_forever`
sits 1 hop from `base_events._run_once` and
`base_events.run_until_complete` 2 hops. Counts are interpreter-version
specific and timings machine-specific; the recorded run is
`demo-scale-asyncio-2026-12-10.txt`. A name a function's own parameters bind is never wired to the
module function sharing it (defaults, evaluated in the enclosing
scope, keep their real edges). A duplicated name a caller
neither defines nor imports gets no edge, rather than an edge to every
function carrying it, and a receiver tail shared by two packages
(`from pkg import b`, then `b.helper()`, beside `z.b.helper`) is
narrowed by the caller's own imports (all proven by the suite; the
tail fix removed 20 contradicted edges from the asyncio count, and
parameter scope 4 more).
One static heuristic is named plainly: a name carried by only one
function in the repository resolves to that function even when the
receiver is unknown, so an unrelated object's same-named method can
appear in a radius — the answer favors not missing a dependent over
never naming an extra one, and a cycle never lists the target itself.

For an agent harness, the repository ships `.mcp.json`, the
project-scoped MCP configuration shape Claude Code reads, pointing at
`.venv/bin/python mcp_server.py`. The suite runs a full initialize,
tools/list, and tools/call exchange through that configuration's
arguments and checks the demo radius comes back. Terminal captures of
the demo answer and the scale run, rendered from their real output, are
in `screenshots/`.

## Tools and AI use

Relate by Neo4j (`relate-db` 1.1.0, Apache-2.0), Python 3 standard
library (AST ingest). Built with significant AI assistance (Agent
Embassy); the entrant is responsible for the result, per the rules.
Sample repository and its commit-history fixture are original to this
entry, created inside the contest period.
