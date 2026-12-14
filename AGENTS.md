# AGENTS.md — orientation for coding agents

You are working on `memlane`, a long term memory layer for AI agents. This file
is the short version of everything you need before touching code. Read it in
full; it exists because the same mistakes get made repeatedly.

## What this project is

An agent tells `memlane` things. `memlane` decides what to keep as a **claim**
(a single arbitrated fact per `(scope, key)`), keeps the raw sentence as an
**atom**, and can hand back a budget-bounded slice of it later.

Three storage things, one file:

- `atoms` — append only, every raw sentence ever stored.
- `claims` — exactly one `current` row per `(scope, key)`; old values become
  `superseded`, never deleted.
- `journal.jsonl` — append only hash chain over every mutation.

## Read these first, in this order

1. `docs/adr/` — 15 short records. If you are about to make a design decision,
   one of them probably already made it. ADR-006 (decay is ranking only),
   ADR-007 (gc dry run by default), ADR-014 (negation scope) are the ones most
   often violated.
2. `memlane/contract/` — the value objects. Everything else composes these.
3. `memlane/runtime/engine.py` — the only public surface.
4. `tests/test_compiler.py::TestRuleRegressions` — one test per extraction bug
   ever fixed. Read the names; they are a list of traps.

## Commands

```bash
python -m unittest discover -s tests -q     # must be 291 OK
python -m memlane doctor                    # must be 41/41
python -m memlane eval --cases configs/eval-cases.json   # must be 14/14
python tools/check_deps.py                  # must be zero third-party
python tools/check_layers.py                # must be zero violations
python tools/check_presets.py               # must be 12/12
python tools/healthcheck.py                 # must be 15/15
make check                                  # all of the above
```

Never report work as done with any of these red. If a check fails and you
believe the check is wrong, fix the check in the same commit and say so —
do not skip it.

## Non-negotiables

**No third-party imports.** Standard library and `sqlite3` only, including in
tests. `tools/check_deps.py` scans the AST; it will catch you.

**Layer direction is one way.** `contract` → `store` → `ledger`/`compiler` →
`runtime`/`evals` → `bridges` → `cli`. Never import upward. Never import
`evals` from `runtime` — use `DOCTOR_REGISTRY`.

**Determinism.** No `now()` inside logic, no random, no unordered set reaching
output. Timestamps are parameters.

**Extraction is a rule table.** No model calls in `compiler/`. Every new rule
needs a positive and a negative test.

**Append only.** Never `UPDATE atoms SET text`. Never rewrite a journal line.
`forget` blanks text but keeps the digest and logs a reason.

## Traps that have already cost time

These are all real, all fixed, and all easy to reintroduce.

**A detector that silently stops detecting is worse than no detector.**
`check_layers.py` once reported an all-zero matrix because it only resolved
absolute imports while the code is 95% relative. Then, once fixed, it reported
94 violations because the direction test was inverted. When a checker returns
suspiciously clean output, verify it can fail — plant a violation and confirm
red.

**Position-sensitive regexes must be printed, not reasoned about.** The
time-marker negation rule went through two wrong versions for
`Go 1.22 起就不用循环变量了`. One had the wrong character class; the other
mis-assumed where `match.start()` points. Always `re.search` in a REPL and print
the span.

**Alternation order decides the winner.** `UTC|UTC\+0?8` matches `UTC` first,
so `UTC+8` truncated. Longer, more specific alternatives go first.

**A config field that is never read fails silently.** `decay` sat in preset
files for hours while `read.py` ignored it, because `RuntimeConfig` had no such
field and `from_dict` was not reached for presets at all. Symptom: editing the
config changed nothing and said nothing. When you add a config key, add a test
that changing it changes behaviour.

**A bug that only appears in the natural calling convention is the worst kind.**
`CapabilitySet([a, b])` crashed while `CapabilitySet.of(...)` worked. Prefer
normalising in `__post_init__` over trusting callers.

**Eval suites must be re-runnable.** Fixed scopes meant a second run read the
first run's claims. Pass a nonce; fold the scope key into the idempotency base.

**Group 1 of an optional regex group is `None`, not `""`.** Guard before
`.strip()`.

**False positives destroy all warnings.** One noisy doctor check teaches users
to ignore every check. Prefer under-reporting.

## Style

- Type hints on public functions. `from __future__ import annotations` at the
  top of every module with annotations.
- Module level docstring explaining *why the module exists*, not what it does.
- Comments only where the code cannot say it — usually a decision and its
  alternative.
- No bare `print` in library code; the lint job checks this. `cli/` may print.
- Line length 100 for library code, 120 for tests/examples/tools (see
  `setup.cfg`).

## When you are stuck

Run `python -m memlane doctor` first — it is 41 assertions about invariants and
usually points at the broken one. Then read the ADR for the area. Then read the
regression test whose name matches your symptom.
