# CASHGUARD — Evidence-Based Financial Reconciliation

**CASHGUARD** is a financial reconciliation application that helps investigate differences between expected payments and actual settlements.

It processes payment, refund, fee, settlement, and bank transaction records; identifies discrepancies; and attempts to explain them using traceable financial evidence.

The system uses deterministic reconciliation and verification rules, with an optional AI-assisted investigation layer. AI can recommend what to investigate next, but it cannot independently mark a discrepancy as verified.

> **Core principle:** No evidence, no verified explanation.

## The Problem

Payment records and bank settlements do not always line up.

Differences can arise from:
- Refunds and processing fees
- Pending or delayed settlements
- Unmatched transactions
- Incorrect or duplicate records
- Timing differences between payment and settlement dates

Manually investigating these discrepancies can be time-consuming. More importantly, an explanation should not be accepted unless it can be supported by actual records.

## What CASHGUARD Does

CASHGUARD provides a workflow for investigating financial discrepancies:

1. **Import records:** Load payment, refund, fee, settlement, and bank transaction data from CSV files.
2. **Calculate cash position:** Compute expected cash and compare it with actual cash received.
3. **Reconcile transactions:** Attempt to match related records using deterministic matching strategies.
4. **Identify discrepancies:** Classify cases as matched, under-received, or over-received.
5. **Investigate differences:** Generate possible explanations and prioritize investigation steps.
6. **Verify evidence:** Check proposed explanations against financial records before accepting them.
7. **Escalate unresolved cases:** Send discrepancies that cannot be fully explained to a human review queue.
8. **Maintain an audit trail:** Record investigation steps and decisions for later inspection.

## Key Features

### 1. Transaction Reconciliation

The reconciliation engine uses multiple matching strategies:

- Exact reference matching
- Transaction-link matching
- Amount and date-window matching
- Net-amount relationship matching

These strategies help identify relationships between payment and settlement records.

### 2. Discrepancy Detection

The finance engine calculates the difference between expected and actual cash.

Cases are classified into three categories:

- `MATCHED` — expected and actual cash agree.
- `UNDER_RECEIPT` — actual cash is lower than expected.
- `OVER_RECEIPT` — actual cash is higher than expected.

### 3. Evidence Verification

A proposed explanation is not automatically accepted.

The evidence verifier checks conditions such as:

- Whether the referenced record exists
- Whether the amount is valid
- Whether the record has an appropriate status
- Whether it falls within the investigation period
- Whether the evidence has already been allocated elsewhere
- Whether the proposed amount exceeds the remaining discrepancy

Only evidence that passes the required checks contributes to the explained amount.

### 4. Evidence Allocation Ledger

CASHGUARD maintains an allocation ledger to prevent the same financial evidence from being reused to explain multiple discrepancies beyond its available amount.

The allocation state is persisted in SQLite so that the application can restore it after a restart.

### 5. AI-Assisted Investigation

The AI layer helps prioritize which type of explanation should be investigated next.

It does not:
- Decide whether evidence is valid
- Create or invent financial records
- Independently mark discrepancies as resolved

The deterministic evidence verifier remains responsible for accepting or rejecting evidence.

Two investigation providers are available:

- **RuleBasedProvider:** Default provider. Uses a predefined investigation order and does not require an external API.
- **AnthropicLLMProvider:** Optional provider that uses an Anthropic model to recommend the next investigation step.

If the optional provider fails or returns an invalid recommendation, the application falls back to the rule-based provider.

### 6. Human Review Queue

Cases with unresolved discrepancies or over-received amounts can be reviewed manually.

The application does not automatically close cases simply because it cannot find an explanation.

### 7. Audit Trail

Investigation steps and relevant decisions are recorded so that users can inspect how a case reached its current state.

### 8. Evaluation and Demo Scenarios

The application includes synthetic financial data and predefined scenarios for testing different outcomes.

The demo scenarios cover:

- Fully explained discrepancies
- Partially explained discrepancies
- Unmatched or pending settlements
- Over-received amounts
- Attempts to reuse evidence across overlapping investigations

The evaluation module also supports testing with different dataset sizes and reports reconciliation-related metrics.

## Technology Stack

| Component | Technology |
|---|---|
| Backend | Python, FastAPI |
| Data validation | Pydantic |
| Database | SQLite |
| ORM | SQLAlchemy |
| Data processing | Pandas |
| AI integration | Anthropic API (optional) |
| Frontend | HTML, CSS, JavaScript |
| Testing | Pytest |
| Server | Uvicorn |

## Architecture

The application is organized into separate layers:

```text
finance_controller/
│
├── app/
│   ├── main.py
│   │
│   ├── api/
│   │   └── routes.py
│   │
│   ├── models/
│   │   ├── schemas.py
│   │   └── database_models.py
│   │
│   ├── repositories/
│   │   └── financial_repository.py
│   │
│   ├── services/
│   │   ├── ingestion.py
│   │   ├── finance_engine.py
│   │   ├── reconciliation.py
│   │   ├── investigation.py
│   │   ├── evidence_verifier.py
│   │   ├── priority_engine.py
│   │   ├── explanation.py
│   │   ├── synthetic_data.py
│   │   ├── metrics.py
│   │   └── demo_scenarios.py
│   │
│   └── utils/
│       └── money.py
│
├── frontend/
├── tests/
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```

### Investigation Flow

```text
Financial CSV Records
        |
        v
    Data Ingestion
        |
        v
   Finance Engine
        |
        v
 Transaction Reconciliation
        |
        v
 Expected vs Actual Cash
        |
        v
  Discrepancy Detection
        |
        v
 AI-Assisted Investigation
        |
        v
   Evidence Verifier
        |
        +--------------------+
        |                    |
        v                    v
 Evidence Accepted      Evidence Rejected
        |                    |
        v                    v
 Update Explained       Further Investigation
 Amount                       |
        |                     v
        +--------------> Human Review Queue
        |
        v
     Audit Trail
```

## Financial Calculation Invariant

CASHGUARD maintains the following invariant for an investigated discrepancy:

```text
discrepancy_amount =
    explained_amount + unexplained_amount
```

The following conditions must also hold:

```text
explained_amount >= 0
unexplained_amount >= 0
explained_amount <= discrepancy_amount
```

The application uses Python's `Decimal` type for financial calculations instead of binary floating-point arithmetic.

## Getting Started

### Prerequisites

- Python installed
- Git
- pip

### 1. Clone the Repository

```bash
git clone https://github.com/samaira23/finance_controller.git
cd finance_controller
```

### 2. Create a Virtual Environment

**Windows:**

```bash
python -m venv venv
venv\Scripts\activate
```

**Linux / macOS:**

```bash
python3 -m venv venv
source venv/bin/activate
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Start the Application

```bash
uvicorn app.main:app --reload
```

Open the following address in your browser:

```text
http://127.0.0.1:8000/
```

The FastAPI interactive API documentation is available at:

```text
http://127.0.0.1:8000/docs
```

## Running Tests

Run the test suite from the repository root:

```bash
pytest tests/ -v
```

The project includes tests for financial calculations, transaction matching, evidence verification, investigation behavior, provider fallback, evaluation metrics, and persistence.

## Optional AI Configuration

The application can run using the default rule-based provider without an external AI API key.

To enable the optional Anthropic provider, configure:

```bash
CASHGUARD_LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=your_api_key
```

Keep API keys in environment variables. Do not commit real credentials to the repository.

## Current Limitations

CASHGUARD is a prototype, not a production financial platform.

Current limitations include:

- The application is designed for a single-process, single-node deployment.
- Authentication, authorization, and multi-tenant isolation are not implemented.
- Chargeback handling is not included in the current expected-cash calculation.
- Some refund and fee evidence cases need more complete handling to avoid using records already reflected in expected cash.
- One amount-and-date matching strategy still uses a pairwise search and may become expensive as datasets grow.
- Evaluation history is maintained in memory rather than persisted.
- The application uses synthetic data for its included evaluation scenarios; it is not connected to a live payment provider or bank account.

These limitations would need to be addressed before using the system with real financial data.

## Future Improvements

- Integrate with payment gateways and bank data sources.
- Improve matching performance for larger datasets.
- Add authentication and role-based access control.
- Introduce multi-tenant data isolation.
- Expand refund, fee, and chargeback reconciliation.
- Add background processing for large reconciliation jobs.
- Improve monitoring, logging, and deployment support.

## Project Objective

CASHGUARD explores how financial reconciliation can combine deterministic algorithms, evidence validation, persistent state, and AI-assisted investigation without allowing an AI model to make unsupported financial decisions.

The goal is not to automatically explain every discrepancy. It is to explain what can be supported by evidence and clearly identify what still requires human investigation.
