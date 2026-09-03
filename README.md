# CASHGUARD — Explain Every Rupee

An evidence-bounded AI finance controller for the Razorpay Buildathon. It
reconciles expected cash against actual cash, investigates every gap, and
refuses to call anything "verified" without a real record behind it. Where
it can't find evidence, it says so plainly instead of guessing.

**Core rule, enforced in code, not just in prose: No Evidence → No Verified
Explanation.**


## Why CASHGUARD?

Traditional reconciliation tells you that two records match.
CASHGUARD goes further: it explains cash discrepancies, verifies every
explanation against financial evidence, prevents the same evidence from
being reused across cases, and escalates anything it cannot prove.

The key design principle is:

> **AI proposes. Deterministic controls verify. Humans handle what remains unexplained.**

---

## 1. The problem

Every payments business hits the same wall: the ledger says you should have
₹X, the bank says you actually have ₹Y, and reconciling that gap by hand —
refund by refund, fee by fee, settlement by settlement — doesn't scale and
is easy to get quietly wrong. Spreadsheet-driven reconciliation either
misses real discrepancies or "explains" them with hand-waving that nobody
can audit six months later.

## 2. The solution

CASHGUARD automates the investigation while keeping every number
traceable to a real source record:

1. **Calculate** expected cash (from payments/refunds/fees) and actual cash
   (from settlements/bank entries) for a period.
2. **Reconcile** related records deterministically, across 4 confidence
   levels.
3. **Detect** the gap and classify its direction (matched, under-received,
   or over-received).
4. **Investigate** the gap by trying refunds, fees, pending settlements,
   unmatched settlements, and timing differences, in an AI-influenced but
   verifier-gated order.
5. **Verify** every candidate explanation against 6 deterministic checks
   before counting a single rupee as explained.
6. **Resolve or escalate** — fully-explained cases close automatically;
   anything left over goes to a **Human Review Queue**, never auto-resolved.
7. **Audit** — every engine step and every AI decision is logged, in order,
   for every case.


## 3. Architecture

```
app/
├── main.py                  FastAPI app, lifespan (DB init + state reload), serves frontend/
├── models/
│   ├── schemas.py           Pydantic contracts -- Decimal everywhere, never float
│   └── database_models.py   SQLAlchemy tables (financial records + persisted cases/ledger)
├── services/
│   ├── ingestion.py         CSV -> typed records
│   ├── finance_engine.py    Expected/actual cash, cash gap (pure Decimal arithmetic)
│   ├── reconciliation.py    4-level deterministic matching (O(P+S), not O(P·S))
│   ├── investigation.py     AI-ordered, verifier-gated gap investigation + audit logging
│   ├── evidence_verifier.py Sole authority on VERIFIED/PARTIAL/REJECTED + allocation ledger
│   ├── priority_engine.py   Rule-based 0-100 urgency score
│   ├── explanation.py       AI provider layer (RuleBasedProvider default, Anthropic optional)
│   ├── synthetic_data.py    Seeded fake-but-realistic dataset generator with ground truth
│   ├── metrics.py           Evaluation: match accuracy, honest exceptions, throughput
│   └── demo_scenarios.py    5 named Control Test scenarios over the sample dataset
├── repositories/
│   └── financial_repository.py   Only module touching the DB session
├── api/routes.py            Thin FastAPI routes -- no financial logic lives here
├── utils/money.py           Decimal-only money helpers
└── data/*.csv                Bundled sample data (7 payments across 5 demo scenarios)

frontend/                     Vanilla HTML/CSS/JS single-page dashboard (no build step)
tests/                        92 tests covering every layer above
```

```mermaid
flowchart TD
    A[Financial Records] --> B[Ingestion]
    B --> C[Finance Engine]
    C --> D[Expected vs Actual Cash]
    B --> E[Reconciliation Engine]
    E --> D

    D --> F{Cash Gap}

    F -->|MATCHED| G[Close]
    F -->|OVER RECEIPT| H[Human Review]
    F -->|UNDER RECEIPT| I[AI Investigation Planner]

    I --> J[Evidence Verifier]
    J -->|Verified| K[Explain Gap]
    J -->|Rejected / Partial| I

    K --> L{Gap Remaining?}
    L -->|No| M[Resolved]
    L -->|Yes| H

    J --> N[Allocation Ledger]
    K --> O[Audit Trail]
    H --> O
    
```

## 4. The finance-ops loop

Every case travels through the same seven stages, visualized prominently
on the Dashboard and per-case on the Case Detail page:

```
INGEST → RECONCILE → DETECT GAP → AI INVESTIGATE → VERIFY → RESOLVE/ESCALATE → AUDIT
```

- **INGEST**: load payments, refunds, fees, settlements, bank entries.
- **RECONCILE**: match related records via 4 deterministic levels (exact
  reference, transaction link, amount+date window, net-amount relationship).
- **DETECT GAP**: `expected_cash - actual_cash`, classified as MATCHED,
  UNDER_RECEIPT, or OVER_RECEIPT.
- **AI INVESTIGATE**: skipped entirely for MATCHED and OVER_RECEIPT. For
  UNDER_RECEIPT, an AI provider picks which explanation type to try next.
- **VERIFY**: the deterministic verifier checks the candidate; only it can
  mark something VERIFIED/PARTIALLY_VERIFIED/REJECTED.
- **RESOLVE/ESCALATE**: fully explained → closed. Anything left over →
  Human Review Queue.
- **AUDIT**: every decision at every stage above is written to the case's
  audit trail, including AI fallbacks.

## 5. The AI's exact role (and its boundary)

The AI layer (`app/services/explanation.py`) is only ever allowed to:

- **Recommend which investigation step to try next**, based on aggregated
  signals (remaining gap, per-step candidate counts, per-step total
  available amount) — never individual records or amounts.
- **Explain its reasoning** in plain language, recorded verbatim in the
  audit trail.
- **Summarize already-verified evidence** into a human-readable case
  summary — using only numbers the verifier already confirmed.

It is **never** allowed to:
- Decide what counts as verified evidence (`EvidenceVerifier` is the sole
  authority for VERIFIED/PARTIALLY_VERIFIED/REJECTED).
- See raw financial records — only aggregate counts/totals per candidate
  type are ever placed in a prompt.
- Invent a transaction, amount, or evidence ID.

Two providers exist:
- **`RuleBasedProvider`** (default) — a fixed, sensible investigation
  order. Zero network calls, zero API key required. Used for all
  evaluation runs so benchmark numbers are always reproducible.
- **`AnthropicLLMProvider`** — calls Claude to choose a smarter order
  given the same aggregated signals. Any failure (no key, network error,
  malformed response, or an invalid/repeated step suggestion) transparently
  falls back to the rule-based order, and `used_fallback=True` is always
  recorded in the audit trail — a fallback is never disguised as a real AI
  decision.

Enable it with `CASHGUARD_LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY`
set; omit either and the system runs identically on the rule-based path.

## 6. Evidence-bounded design

Every explanation attempt runs through 6 deterministic checks in
`evidence_verifier.py` before a single rupee counts as explained: does the
record exist, is the amount valid, is the status appropriate, is it in the
investigation's time window, has it already been spent elsewhere, and does
it exceed what's still needed? The verifier also runs a **shared allocation
ledger** — a refund or settlement used to explain part of one case cannot
be reused by a different case beyond whatever amount remains, even across
overlapping periods, even across a server restart (see §9).

The fundamental invariant, checked in code on every run:

```
discrepancy_amount = explained_amount + unexplained_amount
explained_amount ≥ 0, unexplained_amount ≥ 0, explained_amount ≤ discrepancy_amount
```

Violating it raises an error rather than silently returning a bad case.

## 7. 50+ record, ground-truth evaluation

`POST /evaluation/run` (or the Evaluation page) generates a seeded,
reproducible synthetic dataset (default 50 payments → ~185 total records
across payments/refunds/fees/settlements/bank entries, including deliberately
injected decoy settlements) with an **independently-generated ground truth**
— the "correct answer" is computed at generation time, never by the
matching algorithm itself, so results are checked against reality rather
than the system grading its own homework.

Batch sizes **50 / 100 / 500 / 1000** are supported directly
(`POST /evaluation/benchmark`), showing accuracy and throughput side by
side as data volume grows.

## 8. Metrics reported

- **Match rate** — of payments that truly have a settlement, what fraction
  got matched to *something*.
- **Correct / incorrect / missed matches** and **match accuracy** — the
  stricter, ground-truth-checked breakdown (exactly right vs. wrong vs.
  never matched).
- **False-match rate** — of matches actually made, what fraction pointed at
  the wrong settlement.
- **Verification rate** — of all explanation attempts, what fraction were
  accepted (VERIFIED/PARTIALLY_VERIFIED).
- **Unexplained rate** — the fraction of the gap left with no evidence.
- **Throughput** (records/sec) — after fixing a real O(payments×settlements)
  bottleneck in Level-4 reconciliation (rewritten to O(P+S+R+F)), a full
  50/100/500/1000 benchmark now runs in ~0.3s total, up from ~38s before
  the fix.

## 9. Honest Exceptions

Every evaluation report includes an explicit, capped list of everything
CASHGUARD could **not** resolve — missed matches, incorrect matches, and
residual unexplained gaps — each with a plain-language reason, plus an
uncapped total count. Nothing is silently dropped to make the numbers look
better. The same philosophy powers the live **Human Review Queue**
(`GET /investigations/queue`, and the "Review Queue" page in the frontend):
every case with `unexplained_amount > 0` or an OVER_RECEIPT direction is
listed with its amount, priority, and a reason built from what was
actually tried and rejected — and it is never auto-resolved.

## 10. Persistence

Investigation cases, their full audit trails, the shared allocation
ledger, and per-label occurrence counters are written to SQLite right
after every investigation run (`app/repositories/financial_repository.py`
+ small tables in `database_models.py`). On startup, `main.py`'s lifespan
calls `routes.load_persisted_state()` to rehydrate all of it — **a server
restart does not erase prior results**, and critically, the anti-double-
counting guarantee survives too (verified: a settlement fully allocated in
one process was still correctly rejected on reuse after a full restart in
a fresh process). The in-memory dicts remain the live working set while
the process runs; SQLite is a durability layer underneath them, not a
replacement for them — kept intentionally simple (JSON blob per case, no
new domain modeling).

## 11. Demo instructions ("Control Tests")

The frontend's **Control Tests** page runs 5 predefined, reproducible
scenarios over the bundled sample data — think of them as end-to-end tests
you can watch run live:

| Scenario | What it proves |
|---|---|
| `fully_explained` | A gap can be closed completely by real evidence (FEE + PENDING_SETTLEMENT). |
| `partially_explained` | Partial evidence is accepted honestly, with a real remainder left unexplained. |
| `unmatched` | A pending settlement drives a timing-difference investigation. |
| `over_receipt` | Extra, unexplained cash is never auto-investigated — always NEEDS_REVIEW. |
| `double_counting` | Two overlapping periods share one settlement; the second case's reuse attempt is correctly REJECTED by the shared allocation ledger. The frontend explicitly calls out the shared record and both outcomes. |

### Running it locally

```bash
cd cashguard
pip install -r requirements.txt --break-system-packages   # or use a venv
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/` for the dashboard, or hit the API directly.
Suggested walkthrough: **Load Sample Data** → **Control Tests** (run all
5) → **Review Queue** (see what's still open) → **Evaluation** (run 50,
then benchmark 50/100/500/1000) → open any case and check its **Export
Report** button and audit timeline.

### Key endpoints

```
POST /data/load-sample
POST /investigations/run
GET  /investigations
GET  /investigations/queue              # Human Review Queue
GET  /investigations/{case_id}
GET  /investigations/{case_id}/audit-trail
GET  /investigations/{case_id}/export
GET  /demo/scenarios
POST /demo/run/{scenario_name}
POST /evaluation/run
GET  /evaluation/latest
GET  /evaluation/history
POST /evaluation/benchmark
GET  /evaluation/benchmark/latest
GET  /metrics/summary
GET  /dashboard
```

### Running tests

```bash
pytest tests/ -v
```

92 tests across 8 files, covering Decimal-only arithmetic, all 4
reconciliation levels (including a regression test for the Level-4
performance fix), evidence verification and cross-case allocation limits,
discrepancy-direction routing, AI provider fallback behavior, ground-truth
evaluation metrics, the Human Review Queue, and — new this round —
persistence/restart durability.

## 12. Known limitations / future work

- **Single-process, single-node.** No auth, no queue, no multi-tenant
  isolation — intentionally out of scope for a hackathon MVP.
- **REFUND/FEE explanation candidates aren't excluded from records already
  netted into `expected_cash`.** A completed refund/fee already subtracted
  from expected cash can still be offered as investigation evidence for
  the same period — deliberate MVP simplification, not a hidden bug; the
  sample data is designed so this doesn't produce misleading demo results.
- **Evaluation history is in-memory only** (capped at 20, not persisted to
  SQLite) — evaluations are cheaply reproducible from `(num_records, seed)`
  alone, so the extra durability wasn't worth the complexity.
- **No chargeback modeling** in the expected-cash formula.
- **`match_by_amount_and_date_window` is still O(payments × settlements)**
  (unlike the now-optimized Level 4) — acceptable up to a few thousand
  records for a demo, but would need the same amount-indexing treatment
  for genuinely large-scale production use.
- **Overlapping investigation periods intentionally double-count shared
  records into `expected_cash`/`actual_cash`** when used deliberately (as
  in the `double_counting` Control Test) — a property of choosing
  overlapping windows, not a netting bug.
