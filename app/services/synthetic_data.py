"""Deterministic synthetic dataset generator for evaluation/demo purposes.

Every record is generated from a seeded RNG so results are fully
reproducible. `ground_truth_settlement_for_payment` records, for each
payment, the id of the settlement it SHOULD match to (or None) --
computed at generation time, independent of the reconciliation engine --
so evaluation can measure a genuine match/false-match rate rather than
grading the algorithm against its own output.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Dict, List, Optional

from app.models.schemas import (
    PaymentRecord,
    RefundRecord,
    FeeRecord,
    SettlementRecord,
    BankEntryRecord,
    PaymentStatus,
    RefundStatus,
    SettlementStatus,
    BankEntryType,
)
from app.utils.money import to_money


@dataclass
class SyntheticDataset:
    payments: List[PaymentRecord] = field(default_factory=list)
    refunds: List[RefundRecord] = field(default_factory=list)
    fees: List[FeeRecord] = field(default_factory=list)

    # Genuine settlements only.
    # These are used for actual-cash and investigation calculations.
    settlements: List[SettlementRecord] = field(default_factory=list)

    # Decoy settlements are deliberately kept separate from genuine
    # settlements. They exist only to test whether reconciliation can
    # reject false matches.
    decoy_settlements: List[SettlementRecord] = field(default_factory=list)

    bank_entries: List[BankEntryRecord] = field(default_factory=list)

    # Ground truth is generated independently of reconciliation.
    ground_truth_settlement_for_payment: Dict[str, Optional[str]] = field(
        default_factory=dict
    )

    @property
    def all_settlements(self) -> List[SettlementRecord]:
        """Return the complete settlement universe.

        This contains both genuine settlements and decoy settlements.

        Reconciliation should receive this complete universe so that
        decoys remain available as false-match candidates.

        Finance/cash-gap calculations and investigation should receive
        only `settlements`, because decoys do not represent real money
        received and therefore must not affect actual cash or become
        investigation evidence.
        """
        return self.settlements + self.decoy_settlements

    @property
    def total_records(self) -> int:
        """Total number of generated records, including decoys."""
        return (
            len(self.payments)
            + len(self.refunds)
            + len(self.fees)
            + len(self.settlements)
            + len(self.decoy_settlements)
            + len(self.bank_entries)
        )


def generate_synthetic_dataset(
    num_payments: int = 50,
    seed: int = 42,
) -> SyntheticDataset:
    """Generate a deterministic synthetic dataset for evaluation.

    The dataset intentionally contains a mixture of:

    - clean reference matches
    - deeper amount/date matches
    - partial settlements
    - delayed settlements
    - pending settlements
    - genuinely missing settlements
    - strong decoy settlements

    Ground truth is assigned during generation and never calls the
    reconciliation engine. This keeps evaluation independent of the
    algorithm being tested.
    """

    rng = random.Random(seed)
    base_date = datetime(2025, 6, 1)
    ds = SyntheticDataset()

    for i in range(num_payments):
        pay_id = f"SYN-PAY-{i:04d}"
        ref_id = f"SYN-REF-{i:04d}"

        amount = to_money(rng.uniform(500, 100000))

        created = base_date + timedelta(
            days=i % 60,
            hours=rng.randint(0, 23),
        )

        # ------------------------------------------------------------
        # PAYMENT STATUS
        # ------------------------------------------------------------

        roll = rng.random()

        status = (
            PaymentStatus.SUCCESS
            if roll < 0.90
            else (
                PaymentStatus.FAILED
                if roll < 0.96
                else PaymentStatus.PENDING
            )
        )

        ds.payments.append(
            PaymentRecord(
                id=pay_id,
                amount=amount,
                status=status,
                created_at=created,
                reference_id=ref_id,
            )
        )

        # Failed and pending payments have no genuine received
        # settlement.
        if status != PaymentStatus.SUCCESS:
            ds.ground_truth_settlement_for_payment[pay_id] = None
            continue

        # ------------------------------------------------------------
        # FEE
        # ------------------------------------------------------------

        fee_amount = to_money(
            amount * Decimal("0.02")
        )

        ds.fees.append(
            FeeRecord(
                id=f"SYN-FEE-{i:04d}",
                payment_id=pay_id,
                amount=fee_amount,
                created_at=created,
            )
        )

        # ------------------------------------------------------------
        # REFUND
        # ------------------------------------------------------------

        refund_amount = to_money(0)

        if rng.random() < 0.15:
            refund_amount = to_money(
                amount
                * Decimal(
                    str(
                        round(
                            rng.uniform(0.05, 0.40),
                            2,
                        )
                    )
                )
            )

            ds.refunds.append(
                RefundRecord(
                    id=f"SYN-RFD-{i:04d}",
                    payment_id=pay_id,
                    amount=refund_amount,
                    status=RefundStatus.COMPLETED,
                    created_at=created + timedelta(days=1),
                )
            )

        # ------------------------------------------------------------
        # EXPECTED NET SETTLEMENT AMOUNT
        # ------------------------------------------------------------

        net_amount = to_money(
            amount - fee_amount - refund_amount
        )

        settle_roll = rng.random()
        set_id = f"SYN-SET-{i:04d}"

        # ------------------------------------------------------------
        # 1. CLEAN REFERENCE MATCH
        # ------------------------------------------------------------
        #
        # Settlement has the payment's reference ID.
        # This should be discoverable by reconciliation Level 1.
        # ------------------------------------------------------------

        if settle_roll < 0.50:
            settle_date = created + timedelta(
                days=rng.randint(1, 2)
            )

            ds.settlements.append(
                SettlementRecord(
                    id=set_id,
                    amount=net_amount,
                    status=SettlementStatus.COMPLETED,
                    created_at=settle_date,
                    reference_id=ref_id,
                )
            )

            ds.bank_entries.append(
                BankEntryRecord(
                    id=f"SYN-BANK-{i:04d}",
                    amount=net_amount,
                    entry_type=BankEntryType.CREDIT,
                    created_at=settle_date,
                    reference_id=ref_id,
                )
            )

            ds.ground_truth_settlement_for_payment[pay_id] = set_id

        # ------------------------------------------------------------
        # 2. COMPLETED WITHOUT REFERENCE
        # ------------------------------------------------------------
        #
        # No reference ID means reconciliation must use a deeper
        # matching strategy such as amount/date or net-amount
        # relationship.
        # ------------------------------------------------------------

        elif settle_roll < 0.65:
            settle_date = created + timedelta(
                days=rng.randint(1, 2)
            )

            ds.settlements.append(
                SettlementRecord(
                    id=set_id,
                    amount=net_amount,
                    status=SettlementStatus.COMPLETED,
                    created_at=settle_date,
                    reference_id=None,
                )
            )

            ds.ground_truth_settlement_for_payment[pay_id] = set_id

        # ------------------------------------------------------------
        # 3. PARTIAL SETTLEMENT
        # ------------------------------------------------------------
        #
        # A genuine settlement exists, but it is smaller than the
        # expected net amount. The settlement is therefore real, while
        # the remaining amount contributes to the discrepancy.
        # ------------------------------------------------------------

        elif settle_roll < 0.75:
            settle_date = created + timedelta(
                days=rng.randint(1, 2)
            )

            partial_ratio = Decimal(
                str(
                    round(
                        rng.uniform(0.45, 0.80),
                        2,
                    )
                )
            )

            partial_amount = to_money(
                net_amount * partial_ratio
            )

            ds.settlements.append(
                SettlementRecord(
                    id=set_id,
                    amount=partial_amount,
                    status=SettlementStatus.COMPLETED,
                    created_at=settle_date,
                    reference_id=None,
                )
            )

            ds.ground_truth_settlement_for_payment[pay_id] = set_id

        # ------------------------------------------------------------
        # 4. DELAYED SETTLEMENT
        # ------------------------------------------------------------
        #
        # The settlement genuinely belongs to the payment, but occurs
        # outside the normal reconciliation time window.
        # ------------------------------------------------------------

        elif settle_roll < 0.84:
            settle_date = created + timedelta(
                days=8 + rng.randint(0, 5)
            )

            ds.settlements.append(
                SettlementRecord(
                    id=set_id,
                    amount=net_amount,
                    status=SettlementStatus.COMPLETED,
                    created_at=settle_date,
                    reference_id=None,
                )
            )

            ds.ground_truth_settlement_for_payment[pay_id] = set_id

        # ------------------------------------------------------------
        # 5. PENDING SETTLEMENT
        # ------------------------------------------------------------
        #
        # A settlement record exists, but it has not actually reached
        # the bank yet. Therefore it is NOT considered received by
        # ground truth.
        # ------------------------------------------------------------

        elif settle_roll < 0.92:
            settle_date = created + timedelta(
                days=rng.randint(1, 2)
            )

            ds.settlements.append(
                SettlementRecord(
                    id=set_id,
                    amount=net_amount,
                    status=SettlementStatus.PENDING,
                    created_at=settle_date,
                    reference_id=ref_id,
                )
            )

            ds.ground_truth_settlement_for_payment[pay_id] = None

        # ------------------------------------------------------------
        # 6. NO SETTLEMENT
        # ------------------------------------------------------------
        #
        # No settlement exists at all. This creates a genuine
        # unexplained cash discrepancy.
        # ------------------------------------------------------------

        else:
            ds.ground_truth_settlement_for_payment[pay_id] = None

    # ------------------------------------------------------------
    # STRONG DECOYS
    # ------------------------------------------------------------
    #
    # Decoys deliberately resemble genuine settlements.
    #
    # IMPORTANT:
    # They are stored in `decoy_settlements`, NOT `settlements`.
    #
    # This means:
    #
    #   reconciliation -> sees real + decoys
    #   finance engine -> sees real settlements only
    #   investigation -> sees real settlements only
    #
    # Therefore decoys can test false-match rejection without
    # corrupting the actual cash calculation.
    # ------------------------------------------------------------

    successful_payments = [
        payment
        for payment in ds.payments
        if payment.status == PaymentStatus.SUCCESS
    ]

    decoy_count = max(
        3,
        num_payments // 10,
    )

    for j in range(decoy_count):
        if not successful_payments:
            break

        payment = rng.choice(successful_payments)

        # Slight amount variation creates plausible amount/date
        # candidates without making the decoy an exact copy.
        variation = Decimal(
            str(
                round(
                    rng.uniform(-0.015, 0.015),
                    4,
                )
            )
        )

        decoy_amount = to_money(
            payment.amount * (Decimal("1") + variation)
        )

        decoy_date = payment.created_at + timedelta(
            days=rng.randint(0, 3)
        )

        ds.decoy_settlements.append(
            SettlementRecord(
                id=f"SYN-DECOY-{j:04d}",
                amount=decoy_amount,
                status=SettlementStatus.COMPLETED,
                created_at=decoy_date,
                reference_id=f"SYN-DECOY-REF-{j:04d}",
            )
        )

    return ds