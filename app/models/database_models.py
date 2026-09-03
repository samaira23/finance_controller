"""SQLAlchemy ORM models. Amounts stored as strings and converted to
Decimal on the way out to avoid SQLite float coercion."""
from sqlalchemy import Column, String, DateTime, Integer, Text
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Payment(Base):
    __tablename__ = "payments"
    id = Column(String, primary_key=True)
    amount = Column(String, nullable=False)
    status = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    reference_id = Column(String, nullable=True)


class Refund(Base):
    __tablename__ = "refunds"
    id = Column(String, primary_key=True)
    payment_id = Column(String, nullable=False)
    amount = Column(String, nullable=False)
    status = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)


class Fee(Base):
    __tablename__ = "fees"
    id = Column(String, primary_key=True)
    payment_id = Column(String, nullable=False)
    amount = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)


class Settlement(Base):
    __tablename__ = "settlements"
    id = Column(String, primary_key=True)
    amount = Column(String, nullable=False)
    status = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    reference_id = Column(String, nullable=True)


class BankEntry(Base):
    __tablename__ = "bank_entries"
    id = Column(String, primary_key=True)
    amount = Column(String, nullable=False)
    entry_type = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    reference_id = Column(String, nullable=True)


# ---------------------------------------------------------------------------
# Persistence for investigation results (added for restart durability).
# Cases and audit trails are stored as one JSON blob per case -- simplest
# possible durable representation, no new domain modeling required. The
# allocation ledger and per-label occurrence counts get their own small
# tables so the anti-double-counting guarantee survives a restart too.
# ---------------------------------------------------------------------------

class CaseRecord(Base):
    __tablename__ = "investigation_cases"
    case_id = Column(String, primary_key=True)
    case_key = Column(String, nullable=False, index=True)
    label = Column(String, nullable=False)
    priority_score = Column(Integer, nullable=False)
    data_json = Column(Text, nullable=False)  # full InvestigationCase, as JSON
    created_at = Column(DateTime, nullable=False)


class LedgerEntryRecord(Base):
    __tablename__ = "allocation_ledger"
    source_type = Column(String, primary_key=True)
    source_id = Column(String, primary_key=True)
    total_amount = Column(String, nullable=False)
    allocated_amount = Column(String, nullable=False)


class LabelCountRecord(Base):
    __tablename__ = "case_label_counts"
    label = Column(String, primary_key=True)
    count = Column(Integer, nullable=False)
