# Contributing to memlane

Thanks for looking. This project has an unusually hard constraint set, so read
this before opening a pull request — most rejected patches are rejected for
reasons listed here, not for being wrong.

## The five rules

These are non-negotiable. Each is enforced by a script in `tools/`, and CI runs
all of them.

### 1. Zero third-party dependencies

`dependencies = []` in `pyproject.toml` is deliberate. Everything is the
standard library and `sqlite3`. No `requests`, no `pydantic`, no `numpy`, no
test framework beyond `unittest`.

Why: the memory layer is meant to be embedded in agents that ship to
environments where you cannot `pip install`. A dependency added in month one is
a deployment blocker in month six.

`tools/check_deps.py` parses every module's AST and fails on any import that is
neither stdlib nor first-party. If you believe you need a dependency, open an
issue explaining what the stdlib cannot do, do not add it to a PR.

### 2. Layer direction is one-way

```
contract (0) → store (1) → ledger, compiler (2) → runtime, evals (3) → bridges (4) → cli (5)
```

A module may import from a strictly lower layer. Never the same layer across
sibling packages, never upward.

- `contract` imports nothing from this project.
- `store` may import `contract`.
- `runtime` may import `store`, `ledger`, `compiler`, `contract`.
- `runtime` must **not** import `evals`. Hook injection goes through
  `DOCTOR_REGISTRY`.
- `cli` may import anything.

`tools/check_layers.py` resolves relative imports properly and prints a matrix
with `--graph`. Run it after adding any module.

### 3. Determinism

Given the same input bytes and the same clock value passed in explicitly, every
function must produce byte-identical output. Consequences:

- No `datetime.now()` inside logic. Take a timestamp parameter; the caller
  supplies it.
- No `random`, no `uuid4` in library code. Idempotency keys are derived from
  content hashes.
- No `set` iteration where order reaches output. Sort first.
- No `dict` ordering assumptions on data that came from JSON.

### 4. Extraction is rule-driven, never model-driven

`compiler/rules.py` is a table of 27 deterministic rules. Do not add an LLM
call, a heuristic scoring model, or an embedding lookup to this path.

Why: extraction that you cannot explain is extraction you cannot debug. When a
claim is wrong, you need to point at the rule that produced it. A rule table
gives you that; a model does not.

If you add a rule:

- Give it a unique `id`, a `priority`, a `trigger` regex, a `value_pattern`,
  and the `key` it writes.
- Add at least one positive case **and** one negative case to
  `tests/test_compiler.py` under `TestRuleRegressions`.
- If the rule can match inside a negated clause, it needs a
  `negation_sensitive` flag and a test proving 「别 X」 does not produce X.
- If the rule matches cross-sentence, prove it against `_has_real_negation`.

The standing principle is **宁可漏，不可错** — prefer a miss to a false claim. A
missing memory is recoverable; a wrong memory propagates into every downstream
decision.

### 5. Append-only means append-only

- Atoms are immutable. Corrections are new atoms plus a `superseded` marker on
  the old one. Never `UPDATE ... SET text`.
- The journal is append-only JSONL. One record per line, one `write` call per
  record, `fsync` after. Never rewrite a line in place.
- `forget` clears the body but keeps the digest and writes a `forget_log` row
  with a reason. Deletion without a paper trail is not supported.

## Development setup

```bash
git clone https://github.com/huzjie/memlane
cd memlane

python -m unittest discover -s tests -q     # 291 tests
python -m memlane doctor                    # 41 checks
python -m memlane eval --cases configs/eval-cases.json
python tools/check_deps.py
python tools/check_layers.py
python tools/check_presets.py
python tools/healthcheck.py
```

No virtualenv needed. If a command above fails on a clean checkout, that is a
bug — report it.

`make check` runs all of the above.

## What a good PR looks like

- One concern per PR. A rule fix and a docs fix are two PRs.
- The test that would have caught the bug comes first in the diff.
- If behaviour changed, `CHANGELOG.md` has an entry under `[Unreleased]`.
- If a design decision was made that a reasonable person could disagree with,
  there is a new ADR in `docs/adr/`. ADRs are short: context, decision,
  consequences. Number them sequentially.
- Commit messages say *why*, not *what*. The diff already says what.

## What gets rejected without discussion

- Adding a dependency.
- Adding an LLM call to `compiler/`.
- Changing a test to match broken behaviour instead of fixing the behaviour.
- `# type: ignore` or `# noqa` without a comment naming the reason.
- Removing a `doctor` check because it is inconvenient.
- Widening a scope or loosening a budget default without an ADR.

## Reporting a bug

Include the output of `python -m memlane doctor`, the config file (redact
anything tenant-specific), and the smallest sequence of `remember`/`recall`
calls that reproduces it. If the bug is in extraction, paste the raw input
sentence — the interesting part is usually a punctuation mark.

## Security

Do not open a public issue for a memory-isolation bypass or a chain-verification
hole. See `SECURITY.md`.
