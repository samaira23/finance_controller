"""Loads CSV files into typed Pydantic records. Invalid rows are collected
and raised as a single error rather than silently dropped."""
from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

import pandas as pd

from app.models.schemas import (
    PaymentRecord, RefundRecord, FeeRecord, SettlementRecord, BankEntryRecord,
)
from app.utils.money import to_money

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class IngestionError(Exception):
    pass


def _read_csv(filename: str) -> pd.DataFrame:
    path = DATA_DIR / filename
    if not path.exists():
        raise IngestionError(f"Sample data file not found: {path}")
    df = pd.read_csv(path)
    return df.where(pd.notnull(df), None)


def load_payments() -> List[PaymentRecord]:
    df = _read_csv("payments.csv")
    records = []
    for i, row in df.iterrows():
        try:
            records.append(PaymentRecord(
                id=row["id"], amount=to_money(row["amount"]), status=row["status"],
                created_at=row["created_at"], reference_id=row.get("reference_id"),
            ))
        except Exception as exc:
            raise IngestionError(f"payments.csv row {i}: {exc}") from exc
    return records


def load_refunds() -> List[RefundRecord]:
    df = _read_csv("refunds.csv")
    records = []
    for i, row in df.iterrows():
        try:
            records.append(RefundRecord(
                id=row["id"], payment_id=row["payment_id"], amount=to_money(row["amount"]),
                status=row["status"], created_at=row["created_at"],
            ))
        except Exception as exc:
            raise IngestionError(f"refunds.csv row {i}: {exc}") from exc
    return records


def load_fees() -> List[FeeRecord]:
    df = _read_csv("fees.csv")
    records = []
    for i, row in df.iterrows():
        try:
            records.append(FeeRecord(
                id=row["id"], payment_id=row["payment_id"], amount=to_money(row["amount"]),
                created_at=row["created_at"],
            ))
        except Exception as exc:
            raise IngestionError(f"fees.csv row {i}: {exc}") from exc
    return records


def load_settlements() -> List[SettlementRecord]:
    df = _read_csv("settlements.csv")
    records = []
    for i, row in df.iterrows():
        try:
            records.append(SettlementRecord(
                id=row["id"], amount=to_money(row["amount"]), status=row["status"],
                created_at=row["created_at"], reference_id=row.get("reference_id"),
            ))
        except Exception as exc:
            raise IngestionError(f"settlements.csv row {i}: {exc}") from exc
    return records


def load_bank_entries() -> List[BankEntryRecord]:
    df = _read_csv("bank_entries.csv")
    records = []
    for i, row in df.iterrows():
        try:
            records.append(BankEntryRecord(
                id=row["id"], amount=to_money(row["amount"]), entry_type=row["entry_type"],
                created_at=row["created_at"], reference_id=row.get("reference_id"),
            ))
        except Exception as exc:
            raise IngestionError(f"bank_entries.csv row {i}: {exc}") from exc
    return records


def load_all_sample_data() -> Tuple[
    List[PaymentRecord], List[RefundRecord], List[FeeRecord],
    List[SettlementRecord], List[BankEntryRecord],
]:
    return (
        load_payments(), load_refunds(), load_fees(),
        load_settlements(), load_bank_entries(),
    )
