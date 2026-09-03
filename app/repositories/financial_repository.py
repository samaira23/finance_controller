"""Data-access layer. This is the ONLY module that touches the DB session.
Services receive plain Pydantic records, never ORM objects or Session refs.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Tuple

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session

from app.models.database_models import (
    Base, Payment, Refund, Fee, Settlement, BankEntry,
    CaseRecord, LedgerEntryRecord, LabelCountRecord,
)
from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord, BankEntryRecord,
)

DATA_DIR = Path("data")
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = "sqlite:///./data/cashguard.db"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)


def get_session() -> Session:
    return SessionLocal()


class FinancialRepository:
    """CRUD + bulk-load operations for all financial record types."""

    def __init__(self, session: Session):
        self.session = session

    # -- wipe / bulk load -------------------------------------------------
    def clear_all(self) -> None:
        for model in (Payment, Refund, Fee, Settlement, BankEntry):
            self.session.query(model).delete()
        self.session.commit()

    def bulk_load_payments(self, records: List[PaymentRecord]) -> None:
        for r in records:
            self.session.add(Payment(
                id=r.id, amount=str(r.amount), status=r.status.value,
                created_at=r.created_at, reference_id=r.reference_id,
            ))
        self.session.commit()

    def bulk_load_refunds(self, records: List[RefundRecord]) -> None:
        for r in records:
            self.session.add(Refund(
                id=r.id, payment_id=r.payment_id, amount=str(r.amount),
                status=r.status.value, created_at=r.created_at,
            ))
        self.session.commit()

    def bulk_load_fees(self, records: List[FeeRecord]) -> None:
        for r in records:
            self.session.add(Fee(
                id=r.id, payment_id=r.payment_id, amount=str(r.amount),
                created_at=r.created_at,
            ))
        self.session.commit()

    def bulk_load_settlements(self, records: List[SettlementRecord]) -> None:
        for r in records:
            self.session.add(Settlement(
                id=r.id, amount=str(r.amount), status=r.status.value,
                created_at=r.created_at, reference_id=r.reference_id,
            ))
        self.session.commit()

    def bulk_load_bank_entries(self, records: List[BankEntryRecord]) -> None:
        for r in records:
            self.session.add(BankEntry(
                id=r.id, amount=str(r.amount), entry_type=r.entry_type.value,
                created_at=r.created_at, reference_id=r.reference_id,
            ))
        self.session.commit()

    # -- reads --------------------------------------------------------------
    def get_payments(self) -> List[PaymentRecord]:
        return [PaymentRecord(
            id=p.id, amount=Decimal(p.amount), status=p.status,
            created_at=p.created_at, reference_id=p.reference_id,
        ) for p in self.session.query(Payment).all()]

    def get_refunds(self) -> List[RefundRecord]:
        return [RefundRecord(
            id=r.id, payment_id=r.payment_id, amount=Decimal(r.amount),
            status=r.status, created_at=r.created_at,
        ) for r in self.session.query(Refund).all()]

    def get_fees(self) -> List[FeeRecord]:
        return [FeeRecord(
            id=f.id, payment_id=f.payment_id, amount=Decimal(f.amount),
            created_at=f.created_at,
        ) for f in self.session.query(Fee).all()]

    def get_settlements(self) -> List[SettlementRecord]:
        return [SettlementRecord(
            id=s.id, amount=Decimal(s.amount), status=s.status,
            created_at=s.created_at, reference_id=s.reference_id,
        ) for s in self.session.query(Settlement).all()]

    def get_bank_entries(self) -> List[BankEntryRecord]:
        return [BankEntryRecord(
            id=b.id, amount=Decimal(b.amount), entry_type=b.entry_type,
            created_at=b.created_at, reference_id=b.reference_id,
        ) for b in self.session.query(BankEntry).all()]

    # -- investigation-case persistence ---------------------------------
    # Stored as JSON blobs keyed by case_id, with case_key indexed for the
    # idempotency lookup. This is intentionally the simplest durable
    # representation: no new domain modeling, just "don't lose it on
    # restart." routes.py owns serialization (InvestigationCase <-> JSON)
    # so this module stays a plain data-access layer.

    def save_case(
        self, case_id: str, case_key: str, label: str,
        priority_score: int, data_json: str, created_at: datetime,
    ) -> None:
        existing = self.session.get(CaseRecord, case_id)
        if existing:
            existing.case_key = case_key
            existing.label = label
            existing.priority_score = priority_score
            existing.data_json = data_json
            existing.created_at = created_at
        else:
            self.session.add(CaseRecord(
                case_id=case_id, case_key=case_key, label=label,
                priority_score=priority_score, data_json=data_json, created_at=created_at,
            ))
        self.session.commit()

    def get_all_cases_raw(self) -> List[Tuple[str, str, str]]:
        """Returns (case_id, case_key, data_json) for every persisted case."""
        return [
            (row.case_id, row.case_key, row.data_json)
            for row in self.session.query(CaseRecord).all()
        ]

    def clear_investigation_state(self) -> None:
        """Wipes persisted cases, the allocation ledger, and label counters
        -- used by /data/load-sample so a fresh dataset starts with a clean
        investigation history, matching the existing in-memory reset."""
        self.session.query(CaseRecord).delete()
        self.session.query(LedgerEntryRecord).delete()
        self.session.query(LabelCountRecord).delete()
        self.session.commit()

    # -- allocation ledger persistence -----------------------------------

    def save_ledger_entries(self, entries: List[Tuple[str, str, Decimal, Decimal]]) -> None:
        """entries: (source_type, source_id, total_amount, allocated_amount).
        Full replace -- simplest correct approach for a ledger that is
        rewritten in full after every investigation run."""
        self.session.query(LedgerEntryRecord).delete()
        for source_type, source_id, total, allocated in entries:
            self.session.add(LedgerEntryRecord(
                source_type=source_type, source_id=source_id,
                total_amount=str(total), allocated_amount=str(allocated),
            ))
        self.session.commit()

    def get_ledger_entries(self) -> List[Tuple[str, str, Decimal, Decimal]]:
        return [
            (row.source_type, row.source_id, Decimal(row.total_amount), Decimal(row.allocated_amount))
            for row in self.session.query(LedgerEntryRecord).all()
        ]

    # -- per-label occurrence counts (used by priority "repeat" scoring) --

    def get_label_count(self, label: str) -> int:
        row = self.session.get(LabelCountRecord, label)
        return row.count if row else 0

    def set_label_count(self, label: str, count: int) -> None:
        row = self.session.get(LabelCountRecord, label)
        if row:
            row.count = count
        else:
            self.session.add(LabelCountRecord(label=label, count=count))
        self.session.commit()

    def get_all_label_counts(self) -> List[Tuple[str, int]]:
        return [(row.label, row.count) for row in self.session.query(LabelCountRecord).all()]
