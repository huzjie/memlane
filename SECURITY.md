# Security policy

## Reporting a vulnerability

Email the maintainer listed in `pyproject.toml`, or open a private security
advisory on GitHub. Do not open a public issue.

Expect an acknowledgement within three working days. If the report is valid you
will be credited in the release notes unless you ask otherwise.

## Threat model

`memlane` stores what an agent has been told. The things worth protecting are:

1. **Tenant isolation.** One tenant's memory must never appear in another
   tenant's recall, under any input.
2. **Scope key integrity.** The three-part scope must not be forgeable by
   crafting a subject or stream string.
3. **Ledger integrity.** Tampering with the journal must be detectable.
4. **Deletion guarantees.** `forget` must actually remove retrievable content,
   while leaving an auditable trace.

What is explicitly **out of scope**:

- An attacker with write access to the SQLite file or the journal directory.
  At that point they can rewrite anything; use filesystem permissions.
- An attacker with the process's memory. Encrypt at rest if you need that.
- Prompt injection that makes the *agent* store a false claim. Extraction is
  rule-driven and will store what it is told; validating truth is the caller's
  problem.
- Side channels via timing on recall. Queries are not constant-time.

## Design properties that matter

### Scope cannot be injected

`Scope` joins its three parts with `\x1f` (unit separator), not `:` or `|`.
User identifiers routinely contain `:`, `@` and `|`; joining with a printable
separator lets `tenant="acme", subject="bob:admin"` collide with
`tenant="acme:bob", subject="admin"`. `Scope._clean` additionally rejects
control characters inside each part, so the separator itself cannot be smuggled
in.

Any code that builds a scope key by hand instead of going through `Scope.key()`
is a bug. The store layer reads `scope_key` from the column, and every query
filters on it — there is no path that matches on a prefix.

### Ledger tampering is detectable, not prevented

The journal is append-only JSONL with a `prev` digest chain. Each entry's digest
(`d`) covers the entry body plus its parent's digest. `ChainVerifier.verify()`
walks head to tail and reports the first divergence; `find_gaps()` catches
entries removed from the middle.

This detects edits and deletions by anyone who cannot recompute the whole chain
forward. It does not stop them. If you need prevention, ship the head digest
somewhere else (a second host, a transparency log) on a schedule.

Note that the digest covers the timestamp. Two otherwise identical records
written at different times have different digests — that is intentional, it
makes replay detectable (ADR-012).

### Deletion keeps evidence

`forget(atom_id, reason, requested_by)` blanks the atom's `text` and marks it
`forgotten`, but preserves `digest`, `created_at` and the row itself, and writes
a `forget_log` entry containing the reason and the requester. `requested_by` is
required in spirit even though it defaults to empty — a forget with no reason is
rejected.

Consequence: a forgotten claim still occupies its key. Re-asserting it later is
a normal supersede, not a resurrection.

### Recall is budget-bounded by construction

`recall` takes a token budget and returns at most that many tokens. The three
tiers are full text, matched sentence, truncated prefix. A single pathological
atom cannot blow the budget — it degrades through the tiers and then stops.

## Supported versions

Only the latest minor release receives security fixes.
