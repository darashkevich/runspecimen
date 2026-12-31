"""OW-M1-10 Private Answers privacy defaults (no model calls / no network)."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import sys
import tempfile
import traceback
import unittest
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Iterator, Optional, Type
from unittest import mock

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _posix_path_text(text: str) -> str:
    """Normalize path separators so traceback assertions pass on Windows."""
    return text.replace("\\", "/")


def _format_exception(
    exc: BaseException, tb: Optional[TracebackType] = None
) -> str:
    """Python 3.9-safe traceback text (single-arg form is 3.10+).

    Pass ``tb`` captured while the exception is still being handled —
    ``unittest.TestCase.assertRaises`` suppresses the exception, after which
    CPython clears ``exc.__traceback__`` and format_exception cannot see the
    frames (or chained cause/context text) the regression claims to cover.
    Path separators are normalized to ``/`` so POSIX assertions stay portable.
    """
    return _posix_path_text(
        "".join(
            traceback.format_exception(
                type(exc),
                exc,
                tb if tb is not None else exc.__traceback__,
            )
        )
    )


def _format_production_traceback(
    exc: BaseException, tb: Optional[TracebackType] = None
) -> str:
    """Traceback text limited to onlywhen_private_answers.py frames + chains.

    Test call sites that pass rejected needles as arguments must not
    false-fail privacy regressions; production frames still prove the
    traceback was not cleared and does not echo nested findings text.
    Emitted frame paths always use forward slashes (Windows-safe).
    """
    parts: list[str] = [f"{type(exc).__name__}: {exc}"]
    use_tb = tb if tb is not None else exc.__traceback__
    for frame in traceback.extract_tb(use_tb):
        path = _posix_path_text(frame.filename)
        # Require the src module path — not tests/test_onlywhen_private_answers.py.
        if path.endswith("/runspecimen/onlywhen_private_answers.py"):
            parts.append(f"{path}:{frame.lineno}:{frame.line or ''}")
    if exc.__cause__ is not None:
        parts.append(str(exc.__cause__))
        parts.append(
            _format_exception(exc.__cause__, exc.__cause__.__traceback__)
        )
    if exc.__context__ is not None and exc.__context__ is not exc.__cause__:
        parts.append(str(exc.__context__))
        parts.append(
            _format_exception(exc.__context__, exc.__context__.__traceback__)
        )
    return "\n".join(parts)


class _CapturedRaise:
    """Exception + traceback text captured before assertRaises clears frames."""

    exception: Optional[BaseException] = None
    traceback_text: str = ""
    production_traceback_text: str = ""


@contextlib.contextmanager
def _capture_raised(exc_type: Type[BaseException]) -> Iterator[_CapturedRaise]:
    """Like assertRaises, but keep traceback text before CPython clears it."""
    captured = _CapturedRaise()
    try:
        yield captured
    except exc_type as exc:
        captured.exception = exc
        captured.traceback_text = _format_exception(exc, exc.__traceback__)
        captured.production_traceback_text = _format_production_traceback(
            exc, exc.__traceback__
        )
        return
    raise AssertionError(f"{exc_type.__name__} not raised")

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.onlywhen_csv import (  # noqa: E402
    HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
    ChargeRow,
    analyze_charges_csv_text,
)
from runspecimen.onlywhen_findings import (  # noqa: E402
    CERTAINTY_OBSERVED,
    FINDING_KIND_MERCHANT_OBSERVATION,
    FINDING_KIND_MONTHLY_TOTAL,
    LABEL_OBSERVATION,
    SUMMARY_TEMPLATE_TOTAL_ONLY,
    TITLE_TEMPLATE_MERCHANT_OBSERVATION,
    TITLE_TEMPLATE_OBSERVED_TOTAL,
    CalculationStep,
    CalculationTrace,
    EvidenceCitation,
    OnlyWhenFindingError,
    build_november_total_finding,
    compute_finding_id,
    evidence_index_from_charge_rows,
    make_finding,
    render_addend_step_label,
    render_finding_expression,
    render_finding_summary,
    render_finding_title,
    render_sum_step_label,
)
from runspecimen.onlywhen_private_answers import (  # noqa: E402
    FINDING_PROSE_DISPLAY_ORDER,
    CLOUD_ALLOWED_DESTINATION_LABELS,
    CLOUD_ALLOWED_QUERIES,
    CLOUD_PERIOD_LABEL_RE,
    DEFAULT_CLOUD_DESTINATION_LABEL,
    DEFAULT_KEPT_LOCAL,
    DEFAULT_RECURRING_QUERY,
    DISCLOSABLE_ITEM_FIELDS,
    DISCLOSURE_ALIAS_RE,
    KEPT_LOCAL_INVENTORY,
    SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW,
    TRANSMISSION_STATE_PREVIEW,
    CloudDisclosure,
    MinimizedDisclosureItem,
    OnlyWhenPrivateAnswersError,
    PrivateAnswerPreview,
    amount_looks_like_pan_magnitude,
    assert_cloud_mode_disclosed,
    assert_no_account_identifiers,
    assert_preview_not_transmitted,
    build_cloud_disclosure,
    build_local_preview,
    build_november_recurring_preview,
    disclosure_alias_for_index,
    finding_prose_display_lines,
    minimize_charge_rows,
    november_preview_from_workspace,
    preview_from_dict,
    preview_to_json,
    render_finding_for_private_answers,
    text_looks_like_account_identifier,
)
from runspecimen.onlywhen_schemas import (  # noqa: E402
    MODEL_DESTINATION_KINDS,
    ModelDestination,
    OnlyWhenSchemaError,
)

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
NOVEMBER = FIXTURES / "statements" / "november-charges.csv"
PREVIEW_FIXTURE = (
    FIXTURES / "private-answers" / "recurring-charges-preview.v1.json"
)
FINDING_FIXTURE = FIXTURES / "findings" / "november-total.v2.json"


def _november_charges():
    return analyze_charges_csv_text(NOVEMBER.read_text(encoding="utf-8"))


def _subset_finding_trace(cites, amount):
    steps = tuple(
        CalculationStep(
            op="addend",
            label=render_addend_step_label(cite, row_number=index),
            amount=cite.amount,
            currency=cite.currency,
            row_ids=(cite.row_id,),
        )
        for index, cite in enumerate(cites, start=1)
    ) + (
        CalculationStep(
            op="sum",
            label=render_sum_step_label(cites),
            amount=amount,
            currency=cites[0].currency,
            row_ids=tuple(cite.row_id for cite in cites),
        ),
    )
    return CalculationTrace(
        expression=render_finding_expression(cites, amount=amount),
        result_amount=amount,
        result_currency=cites[0].currency,
        steps=steps,
    )


def _citations_for_rows(rows, source_relpath):
    return tuple(
        EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=source_relpath,
        )
        for row in rows
    )


def _subset_monthly_total_finding(rows, source_relpath):
    cites = _citations_for_rows(rows, source_relpath)
    amount = sum((cite.amount for cite in cites), Decimal("0.00"))
    index = evidence_index_from_charge_rows(
        _november_charges().rows, source_relpath=source_relpath
    )
    return make_finding(
        kind=FINDING_KIND_MONTHLY_TOTAL,
        certainty=CERTAINTY_OBSERVED,
        title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
        summary=render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY, cites, certainty=CERTAINTY_OBSERVED
        ),
        currency=cites[0].currency,
        amount=amount,
        evidence=cites,
        calculation=_subset_finding_trace(cites, amount),
        labels=(LABEL_OBSERVATION,),
        evidence_index=index,
    )


def _subset_merchant_observation_finding(rows, source_relpath):
    cites = _citations_for_rows(rows, source_relpath)
    amount = sum((cite.amount for cite in cites), Decimal("0.00"))
    index = evidence_index_from_charge_rows(
        _november_charges().rows, source_relpath=source_relpath
    )
    return make_finding(
        kind=FINDING_KIND_MERCHANT_OBSERVATION,
        certainty=CERTAINTY_OBSERVED,
        title=render_finding_title(
            TITLE_TEMPLATE_MERCHANT_OBSERVATION, cites
        ),
        summary=render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY, cites, certainty=CERTAINTY_OBSERVED
        ),
        currency=cites[0].currency,
        amount=amount,
        evidence=cites,
        calculation=_subset_finding_trace(cites, amount),
        labels=(LABEL_OBSERVATION,),
        evidence_index=index,
    )


def _base_preview_dict() -> dict:
    return json.loads(PREVIEW_FIXTURE.read_text(encoding="utf-8"))


class PrivateAnswersMinimizationTests(unittest.TestCase):
    def test_november_preview_uses_aliases_not_merchant_names(self) -> None:
        charges = _november_charges()
        preview = build_november_recurring_preview(charges)
        self.assertEqual(preview.transmission_state, TRANSMISSION_STATE_PREVIEW)
        self.assertFalse(preview.transmitted)
        self.assertEqual(len(preview.items), 3)
        self.assertEqual(
            tuple(item.disclosure_alias for item in preview.items),
            ("Merchant A", "Merchant B", "Merchant C"),
        )
        self.assertEqual(
            tuple(item.amount for item in preview.items),
            HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
        )
        items_blob = json.dumps([i.to_dict() for i in preview.items])
        for name in ("Cafe Alba", "Northline Transit", "Streamlight Media"):
            self.assertNotIn(name, items_blob)
        for date in ("2026-11-03", "2026-11-14", "2026-11-22"):
            self.assertNotIn(date, items_blob)

    def test_preview_not_marked_transmitted(self) -> None:
        preview = build_november_recurring_preview(_november_charges())
        assert_preview_not_transmitted(preview)
        self.assertFalse(preview.to_dict()["transmitted"])
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            PrivateAnswerPreview(
                schema_version=preview.schema_version,
                preview_id="bad-tx",
                query=preview.query,
                period_label=preview.period_label,
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=True,
                disclosed_fields=preview.disclosed_fields,
                kept_local=preview.kept_local,
                items=preview.items,
                model_destination=preview.model_destination,
            )

    def test_fixture_round_trip_and_no_account_identifiers(self) -> None:
        raw = _base_preview_dict()
        preview = preview_from_dict(raw)
        self.assertEqual(preview.schema_version, 1)
        self.assertEqual(
            preview.to_dict()["schema_kind"], SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW
        )
        self.assertIsNone(preview.finding)
        self.assertEqual(preview.finding_prose_display_lines(), ())
        for item in preview.items:
            assert_no_account_identifiers(item.to_dict())
        items_blob = json.dumps(preview.to_dict()["items"]).lower()
        for needle in (
            "iban",
            "account_number",
            "account_id",
            "de89370400440532013000",
            "4111-1111-1111-1111",
        ):
            self.assertNotIn(needle, items_blob)
        self.assertIn("account_identifiers", preview.kept_local)
        rebuilt = build_november_recurring_preview(_november_charges())
        self.assertEqual(
            [i.to_dict() for i in rebuilt.items],
            [i.to_dict() for i in preview.items],
        )

    def test_account_identifiers_stripped_from_notes_input(self) -> None:
        text = (
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-03,Cafe Alba,dining,12.00,EUR,"
            "IBAN DE89370400440532013000 acct 123456789012\n"
            "2026-11-14,Northline Transit,transit,18.00,EUR,"
            "card 4111-1111-1111-1111\n"
            "2026-11-22,Streamlight Media,subscriptions,9.00,EUR,ok\n"
        )
        charges = analyze_charges_csv_text(text)
        for row in charges.rows:
            if row.note:
                self.assertTrue(
                    text_looks_like_account_identifier(row.note)
                    or row.note == "ok"
                )
        items = minimize_charge_rows(charges.rows)
        for item in items:
            assert_no_account_identifiers(item.to_dict())
        preview = build_local_preview(
            charges.rows,
            preview_id="pa-hostile-notes",
            period_label="2026-11",
        )
        blob = preview_to_json(preview)
        self.assertNotIn("DE89370400440532013000", blob)
        self.assertNotIn("4111-1111-1111-1111", blob)
        self.assertNotIn("123456789012", blob)
        items_blob = json.dumps([i.to_dict() for i in preview.items])
        self.assertNotIn("Cafe Alba", items_blob)

    def test_assert_no_account_identifiers_refuses_keys(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_no_account_identifiers({"iban": "DE00"})
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_no_account_identifiers({"amount": "12.00", "account_number": "1"})


class PrivateAnswersTypedFieldTests(unittest.TestCase):
    """P2: allowlist by type — alias / period / currency / amount."""

    def _assert_exception_omits_rejected_value(
        self, exc: BaseException, bad: str
    ) -> None:
        """Rejected free text must not be interpolated into str/repr(exc).

        The fixed alias pattern message may contain the substring ``Merchant``;
        still refuse ``got '…'`` echoes. Non-pattern needles must be absent.
        """
        msg = str(exc)
        rep = repr(exc)
        self.assertNotIn(f"got {bad!r}", msg)
        self.assertNotIn(f"got {bad!r}", rep)
        self.assertNotIn(f"got '{bad}'", msg)
        self.assertNotIn(f'got "{bad}"', msg)
        if bad not in DISCLOSURE_ALIAS_RE.pattern:
            self.assertNotIn(bad, msg)
            self.assertNotIn(bad, rep)

    def test_disclosure_alias_refuses_merchant_email_path(self) -> None:
        for bad in (
            "Cafe Alba",
            "user@example.com",
            "/etc/passwd",
            "Merchant",
            "Merchant ABC",
            "merchant A",
            "Merchant a",
        ):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                MinimizedDisclosureItem(
                    disclosure_alias=bad,
                    period_kind="Monthly",
                    amount=Decimal("12.00"),
                    currency="EUR",
                )
            self._assert_exception_omits_rejected_value(ctx.exception, bad)
            raw = _base_preview_dict()
            raw["items"][0]["disclosure_alias"] = bad
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
                preview_from_dict(raw)
            self._assert_exception_omits_rejected_value(ctx2.exception, bad)

    def test_refusal_messages_do_not_echo_rejected_free_text(self) -> None:
        """P2: exception text/repr must not leak merchant/email/path values."""
        samples = (
            "Cafe Alba",
            "user@example.com",
            "/etc/passwd",
            "Cafe Alba on 2026-11-03",
        )
        for bad in samples:
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                MinimizedDisclosureItem(
                    disclosure_alias=bad,
                    period_kind="Monthly",
                    amount=Decimal("12.00"),
                    currency="EUR",
                )
            msg = str(ctx.exception)
            self._assert_exception_omits_rejected_value(ctx.exception, bad)
            self.assertIn("value refused", msg)
            self.assertIn(DISCLOSURE_ALIAS_RE.pattern, msg)

            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_pk:
                MinimizedDisclosureItem(
                    disclosure_alias="Merchant A",
                    period_kind=bad,
                    amount=Decimal("12.00"),
                    currency="EUR",
                )
            self._assert_exception_omits_rejected_value(ctx_pk.exception, bad)
            self.assertIn("value refused", str(ctx_pk.exception))

    def test_period_kind_closed_enum_refuses_card_group(self) -> None:
        # Repro: en-dash card group must not be accepted as period_kind.
        en_dash_card = "4111\u20131111\u20131111\u20131111"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind=en_dash_card,
                amount=Decimal("12.00"),
                currency="EUR",
            )
        self.assertNotIn(en_dash_card, str(ctx.exception))
        self.assertNotIn(en_dash_card, repr(ctx.exception))
        raw = _base_preview_dict()
        raw["items"][0]["period_kind"] = en_dash_card
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            preview_from_dict(raw)
        self.assertNotIn(en_dash_card, str(ctx2.exception))
        self.assertNotIn(en_dash_card, repr(ctx2.exception))
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx3:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Weekly",
                amount=Decimal("12.00"),
                currency="EUR",
            )
        self.assertNotIn("Weekly", str(ctx3.exception))
        self.assertNotIn("Weekly", repr(ctx3.exception))

    def test_currency_uses_findings_iso_validator(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="verified savings",
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )

    def test_currency_refusal_traceback_omits_rejected_code(self) -> None:
        """P2: nested findings currency errors must not appear in traceback."""
        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )
        assert ctx.exception is not None
        tb = ctx.traceback_text
        self.assertTrue(tb)
        self.assertIsNotNone(
            getattr(ctx.exception, "__traceback__", None)
            or tb  # tb captured before clear; post-exit __traceback__ may be None
        )
        # Prove we formatted real frames (not a cleared-traceback stub).
        self.assertIn("/runspecimen/onlywhen_private_answers.py", tb)
        self.assertNotIn("ZZZ", ctx.production_traceback_text)
        self.assertNotIn(
            "unknown currency", ctx.production_traceback_text.casefold()
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertIn("value refused", str(ctx.exception))

    def test_refusal_paths_clear_cause_context_and_needles(self) -> None:
        """P2-1: every wrap-site refusal has empty cause/context and no needle."""

        def _assert_clean(
            exc: BaseException,
            tb_text: str,
            production_tb: str,
            *needles: str,
        ) -> None:
            self.assertIsNone(exc.__cause__)
            self.assertIsNone(exc.__context__)
            self.assertTrue(tb_text)
            self.assertIn("/runspecimen/onlywhen_private_answers.py", tb_text)
            self.assertIn(
                "/runspecimen/onlywhen_private_answers.py", production_tb
            )
            blob = "".join((str(exc), repr(exc), production_tb))
            for needle in needles:
                self.assertNotIn(needle, blob)

        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx_cur:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )
        assert ctx_cur.exception is not None
        _assert_clean(
            ctx_cur.exception,
            ctx_cur.traceback_text,
            ctx_cur.production_traceback_text,
            "ZZZ",
            "unknown currency",
        )

        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx_dec:
            from runspecimen.onlywhen_private_answers import _require_money_decimal

            _require_money_decimal("not-a-decimal@@", "amount")
        assert ctx_dec.exception is not None
        _assert_clean(
            ctx_dec.exception,
            ctx_dec.traceback_text,
            ctx_dec.production_traceback_text,
            "not-a-decimal@@",
        )

        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        leak = OnlyWhenFindingError(
            "merchant Cafe Alba path /tmp/secret.csv refused"
        )
        with mock.patch(
            "runspecimen.onlywhen_private_answers.serialize_finding",
            side_effect=leak,
        ):
            with _capture_raised(OnlyWhenPrivateAnswersError) as ctx_att:
                PrivateAnswerPreview(
                    schema_version=1,
                    preview_id="pa-finding-context",
                    query=DEFAULT_RECURRING_QUERY,
                    period_label="2026-11",
                    transmission_state=TRANSMISSION_STATE_PREVIEW,
                    transmitted=False,
                    disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                    kept_local=DEFAULT_KEPT_LOCAL,
                    items=minimize_charge_rows(charges.rows),
                    model_destination=ModelDestination(
                        kind="local", label="On this Mac"
                    ),
                    finding=finding,
                    source_rows=tuple(charges.rows),
                )
        assert ctx_att.exception is not None
        _assert_clean(
            ctx_att.exception,
            ctx_att.traceback_text,
            ctx_att.production_traceback_text,
            "Cafe Alba",
            "/tmp/secret.csv",
            "merchant Cafe",
        )

        with mock.patch(
            "runspecimen.onlywhen_private_answers.serialize_finding",
            side_effect=leak,
        ):
            with _capture_raised(OnlyWhenPrivateAnswersError) as ctx_ren:
                render_finding_for_private_answers(finding)
        assert ctx_ren.exception is not None
        _assert_clean(
            ctx_ren.exception,
            ctx_ren.traceback_text,
            ctx_ren.production_traceback_text,
            "Cafe Alba",
            "/tmp/secret.csv",
            "merchant Cafe",
        )

        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx_neg:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("-12.00"),
                currency="EUR",
            )
        assert ctx_neg.exception is not None
        _assert_clean(
            ctx_neg.exception,
            ctx_neg.traceback_text,
            ctx_neg.production_traceback_text,
            "-12.00",
        )

    def test_negative_amount_refused_via_findings_money_gate(self) -> None:
        """P3-1: typed amounts reuse findings non-negative money gate."""
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("-1.00"),
                currency="EUR",
            )
        self.assertIn("value refused", str(ctx.exception))
        self.assertNotIn("-1.00", str(ctx.exception))
        raw = _base_preview_dict()
        raw["items"][0]["amount"] = "-9.00"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            preview_from_dict(raw)
        self.assertNotIn("-9.00", str(ctx2.exception))
        self.assertIsNone(ctx2.exception.__context__)

    def test_hardened_scanner_catches_en_dash_soft_hyphen_zwsp(self) -> None:
        en_dash = "4111\u20131111\u20131111\u20131111"
        soft_hyphen = "4111\u00ad1111\u00ad1111\u00ad1111"
        zwsp_digits = "4111\u200b1111\u200b1111\u200b1111"
        for sample in (en_dash, soft_hyphen, zwsp_digits):
            self.assertTrue(
                text_looks_like_account_identifier(sample),
                msg=repr(sample),
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                assert_no_account_identifiers(sample, label="period_kind")

    def test_scanner_treats_all_non_alnum_as_separators_after_nfkc(self) -> None:
        """P3: NFKC products and Po/Pc splitters must not hide PAN digit runs."""
        samples = (
            "4111\u22121111\u22121111\u22121111",  # MINUS SIGN
            "4111\u00b71111\u00b71111\u00b71111",  # MIDDLE DOT
            "4111\u20271111\u20271111\u20271111",  # HYPHENATION POINT
            "4111\u30fb1111\u30fb1111\u30fb1111",  # KATAKANA MIDDLE DOT
            "4111\uff0d1111\uff0d1111\uff0d1111",  # FULLWIDTH HYPHEN-MINUS
            "4111\u22191111\u22191111\u22191111",  # BULLET OPERATOR
            "4111\u20241111\u20241111\u20241111",  # ONE DOT LEADER → '.' via NFKC
            "4111\uff0e1111\uff0e1111\uff0e1111",  # FULLWIDTH FULL STOP → '.'
            "4111/1111/1111/1111",
            "4111_1111_1111_1111",
            "4111*1111*1111*1111",
            "4111\\1111\\1111\\1111",
            "4111\uff0f1111\uff0f1111\uff0f1111",  # FULLWIDTH SOLIDUS → '/'
        )
        for sample in samples:
            self.assertTrue(
                text_looks_like_account_identifier(sample),
                msg=repr(sample),
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                assert_no_account_identifiers(sample, label="query")

    def test_nfkc_dot_leader_preview_id_refused_for_cloud_disclosure(self) -> None:
        """Regression: U+2024 must not sneak a PAN past preview_id → cloud."""
        charges = _november_charges()
        pan = "4111\u20241111\u20241111\u20241111"
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id=pan,
                period_label="2026-11",
                model_destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
            )
        # Local construction also refuses the same preview_id.
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id=pan,
                period_label="2026-11",
            )

    def test_pan_magnitude_amount_refused_at_construction(self) -> None:
        """P3: PAN-magnitude amounts fail in __post_init__, not only to_dict."""
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("4111111111111111.00"),
                currency="EUR",
            )
        self.assertIn("amount", str(ctx.exception))
        self.assertTrue(amount_looks_like_pan_magnitude(Decimal("4111111111111111.00")))

    def test_large_money_amount_not_false_positive_as_pan(self) -> None:
        """P3: ≥8 digit money (e.g. 10000000.00) uses magnitude, not text scan."""
        self.assertFalse(amount_looks_like_pan_magnitude(Decimal("10000000.00")))
        self.assertFalse(text_looks_like_account_identifier("12.00"))
        item = MinimizedDisclosureItem(
            disclosure_alias="Merchant A",
            period_kind="Monthly",
            amount=Decimal("10000000.00"),
            currency="EUR",
        )
        self.assertEqual(item.to_dict()["amount"], "10000000.00")
        assert_no_account_identifiers(item.to_dict(), label="minimized_item")

    def test_envelope_fields_are_account_scanned(self) -> None:
        """P3: T7 envelope strings (not only items) are walked for account ids."""
        charges = _november_charges()
        pan = "4111\u22121111\u22121111\u22121111"
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label="2026-11",
                query=f"charges for {pan}",
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id=pan,
                period_label="2026-11",
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label=pan,
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label="2026-11",
                # Unknown inventory entry (closed kept_local) fails before scan.
                kept_local=("source_files", pan),
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label="2026-11",
                model_destination=ModelDestination(kind="local", label=pan),
            )


class PrivateAnswersFindingGateTests(unittest.TestCase):
    """P1/P2: never accept rendered prose; Finding is local ref on the wire."""

    def test_finding_prose_lines_key_refused_on_input(self) -> None:
        raw = _base_preview_dict()
        raw["finding_prose_lines"] = [
            {"key": "title", "text": "verified savings tip"},
        ]
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        self.assertIn("finding_prose_lines", str(ctx.exception))

    def test_full_finding_payload_refused_on_preview_wire(self) -> None:
        """P2: serialized Finding (merchants/dates) cannot ride preview JSON."""
        finding = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw = _base_preview_dict()
        raw["finding"] = finding
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        msg = str(ctx.exception).casefold()
        self.assertTrue(
            "local" in msg and "finding_id" in msg,
            msg=msg,
        )
        # Banned-claim variants are also refused as full Finding payloads.
        bad_title = dict(finding)
        bad_title["title"] = "verified savings tip"
        raw["finding"] = bad_title
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

    def test_out_of_order_prose_input_cannot_affect_output(self) -> None:
        """P2/P4: prose-lines key refused; display always T13 from Finding."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        preview = build_november_recurring_preview(charges, finding=finding)
        expected = finding_prose_display_lines(finding)
        self.assertEqual(preview.finding_prose_display_lines(), expected)
        self.assertEqual(render_finding_for_private_answers(finding), expected)
        keys = [k for k, _ in expected]
        ranks = [FINDING_PROSE_DISPLAY_ORDER.index(k) for k in keys]
        self.assertEqual(ranks, sorted(ranks))
        # Exact T13 key sequence (not merely first-key + membership). A helper
        # that returns ``(first,) + original`` would duplicate finding_id and
        # must not pass.
        self.assertEqual(
            keys,
            [
                "finding_id",
                "title",
                "summary",
                "labels",
                "expression",
                "step_labels",
                "step_labels",
                "step_labels",
                "step_labels",
            ],
        )
        self.assertEqual(keys.count("finding_id"), 1)
        self.assertEqual(len(keys), 9)

        # Wire form is a local finding_id ref — not a serialized Finding.
        payload = preview.to_dict()
        self.assertNotIn("finding_prose_lines", payload)
        self.assertEqual(payload["finding"], {"finding_id": finding.finding_id})
        restored = preview_from_dict(payload)
        # Ref alone does not restore Finding; display stays empty until attach.
        self.assertIsNone(restored.finding)
        self.assertEqual(restored.finding_id, finding.finding_id)
        self.assertEqual(restored.finding_prose_display_lines(), ())
        # Injecting out-of-order prose lines is rejected and cannot change output.
        tampered = dict(payload)
        tampered["finding_prose_lines"] = [
            {"key": "expression", "text": "first"},
            {"key": "finding_id", "text": "second"},
            {"key": "title", "text": "verified savings tip"},
        ]
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(tampered)
        # In-process Finding still yields T13 display (local derivation).
        rendered_keys = [k for k, _ in preview.finding_prose_display_lines()]
        self.assertEqual(rendered_keys[0], "finding_id")
        self.assertIn("title", rendered_keys)
        self.assertIn("summary", rendered_keys)
        self.assertIn("expression", rendered_keys)
        self.assertEqual(
            rendered_keys,
            [k for k, _ in finding_prose_display_lines(finding)],
        )

    def test_attached_finding_evidence_outside_period_label_refused(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-period-mismatch",
                period_label="2026-10",
                finding=finding,
            )
        self.assertIn("period_label", str(ctx.exception).casefold())
        self.assertNotIn("Cafe Alba", str(ctx.exception))

    def test_monthly_total_finding_incomplete_for_period_refused(self) -> None:
        """Completeness uses finding kind + cited row ids, never the finding id."""
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        incomplete = _subset_monthly_total_finding(charges.rows[:1], source)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-incomplete-total",
                period_label="2026-11",
                finding=incomplete,
            )
        msg = str(ctx.exception).casefold()
        self.assertIn("incomplete", msg)
        self.assertNotIn("Cafe Alba", str(ctx.exception))
        self.assertNotIn(incomplete.finding_id, str(ctx.exception))
        # Same subset is allowed for a merchant_observation (type-based).
        observation = _subset_merchant_observation_finding(
            charges.rows[:1], source
        )
        ok = build_local_preview(
            charges,
            preview_id="pa-observation-subset",
            period_label="2026-11",
            finding=observation,
        )
        self.assertEqual(ok.finding_id, observation.finding_id)

    def test_incomplete_monthly_total_refused_on_every_public_path(self) -> None:
        """P1: incomplete Finding cannot ride construct / factory / serialize."""
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        incomplete = _subset_monthly_total_finding(charges.rows[:1], source)
        self.assertIn("€12.00", incomplete.summary)
        rows = tuple(charges.rows)
        items = minimize_charge_rows(rows)
        dest = ModelDestination(kind="local", label="On this Mac")

        # Direct construction without source_rows refuses closed.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_missing:
            PrivateAnswerPreview(
                schema_version=1,
                preview_id="pa-incomplete-direct",
                query=DEFAULT_RECURRING_QUERY,
                period_label="2026-11",
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                kept_local=DEFAULT_KEPT_LOCAL,
                items=items,
                model_destination=dest,
                finding=incomplete,
            )
        self.assertIn("source_rows", str(ctx_missing.exception).casefold())

        # Direct construction with source_rows still refuses incompleteness.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_direct:
            PrivateAnswerPreview(
                schema_version=1,
                preview_id="pa-incomplete-direct",
                query=DEFAULT_RECURRING_QUERY,
                period_label="2026-11",
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                kept_local=DEFAULT_KEPT_LOCAL,
                items=items,
                model_destination=dest,
                finding=incomplete,
                source_rows=rows,
            )
        self.assertIn("incomplete", str(ctx_direct.exception).casefold())

        # Factory path refuses the same incomplete Finding.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_build:
            build_local_preview(
                charges,
                preview_id="pa-incomplete-factory",
                period_label="2026-11",
                finding=incomplete,
            )
        self.assertIn("incomplete", str(ctx_build.exception).casefold())

        # Serialize / replace path: start from a bound complete Finding, then
        # attempt to swap in the incomplete body (runs shared validation).
        complete = build_november_total_finding(charges, source_relpath=source)
        ok = build_november_recurring_preview(charges, finding=complete)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_replace:
            dataclasses.replace(
                ok,
                finding=incomplete,
                finding_id=incomplete.finding_id,
            )
        self.assertIn("incomplete", str(ctx_replace.exception).casefold())
        # to_dict on the bound preview still succeeds and re-validates.
        payload = ok.to_dict()
        self.assertEqual(payload["finding"], {"finding_id": complete.finding_id})

    def test_items_must_match_minimized_source_rows(self) -> None:
        """P1: attached Finding refuses when items and source_rows disagree.

        Completeness alone is not enough: an incomplete monthly_total that
        cites one of three November rows can pass completeness against
        ``source_rows=rows[:1]`` while ``items=minimize(full)`` still
        discloses the whole period. Items must be exactly the shared
        minimization of in-period ``source_rows``.
        """
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        full_rows = tuple(charges.rows)
        subset_rows = full_rows[:1]
        incomplete = _subset_monthly_total_finding(subset_rows, source)
        self.assertIn("€12.00", incomplete.summary)
        full_items = minimize_charge_rows(full_rows)
        subset_items = minimize_charge_rows(subset_rows)
        self.assertEqual(len(full_items), 3)
        self.assertEqual(len(subset_items), 1)
        dest = ModelDestination(kind="local", label="On this Mac")
        disclosed = tuple(sorted(DISCLOSABLE_ITEM_FIELDS))

        def _direct(
            *,
            items,
            source_rows,
            finding,
            preview_id: str = "pa-items-mismatch",
        ) -> PrivateAnswerPreview:
            return PrivateAnswerPreview(
                schema_version=1,
                preview_id=preview_id,
                query=DEFAULT_RECURRING_QUERY,
                period_label="2026-11",
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=disclosed,
                kept_local=DEFAULT_KEPT_LOCAL,
                items=items,
                model_destination=dest,
                finding=finding,
                source_rows=source_rows,
            )

        # Repro: truncated source_rows + full-period items + incomplete finding.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_repro:
            _direct(
                items=full_items,
                source_rows=subset_rows,
                finding=incomplete,
            )
        self.assertIn("items", str(ctx_repro.exception).casefold())
        self.assertIn("source_rows", str(ctx_repro.exception).casefold())
        self.assertNotIn("Cafe Alba", str(ctx_repro.exception))

        # Items as a strict superset of source_rows (observation cites subset).
        observation = _subset_merchant_observation_finding(subset_rows, source)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_super:
            _direct(
                items=full_items,
                source_rows=subset_rows,
                finding=observation,
                preview_id="pa-items-superset",
            )
        self.assertIn("items", str(ctx_super.exception).casefold())

        # Items as a strict subset of source_rows.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_sub:
            _direct(
                items=subset_items,
                source_rows=full_rows,
                finding=observation,
                preview_id="pa-items-subset",
            )
        self.assertIn("items", str(ctx_sub.exception).casefold())

        # Same length, one to_dict field changed — every disclosable field.
        # Weakening equality to drop any of these fields must turn this red.
        complete = build_november_total_finding(charges, source_relpath=source)
        first = full_items[0]
        self.assertEqual(set(first.to_dict()), set(DISCLOSABLE_ITEM_FIELDS))
        self.assertEqual(first.disclosure_alias, "Merchant A")
        self.assertEqual(full_items[2].disclosure_alias, "Merchant C")

        def _force_period_kind(item, period_kind: str):
            """Bypass closed period_kind enum so equality can see a mismatch."""
            clone = dataclasses.replace(item)
            object.__setattr__(clone, "period_kind", period_kind)
            return clone

        field_mutators = {
            "disclosure_alias": lambda item: dataclasses.replace(
                item, disclosure_alias="Merchant C"
            ),
            "amount": lambda item: dataclasses.replace(
                item, amount=Decimal("99.00")
            ),
            "currency": lambda item: dataclasses.replace(
                item, currency="USD"
            ),
            "period_kind": lambda item: _force_period_kind(item, "Weekly"),
        }
        self.assertEqual(
            set(field_mutators),
            set(DISCLOSABLE_ITEM_FIELDS),
            "every MinimizedDisclosureItem.to_dict field needs a mutator",
        )
        for field, mutator in sorted(field_mutators.items()):
            mismatched = (mutator(first),) + full_items[1:]
            self.assertEqual(len(mismatched), len(full_items))
            mutated_dict = mismatched[0].to_dict()
            original_dict = first.to_dict()
            self.assertNotEqual(mutated_dict[field], original_dict[field])
            for other in DISCLOSABLE_ITEM_FIELDS - {field}:
                self.assertEqual(
                    mutated_dict[other],
                    original_dict[other],
                    f"{field} mutator must not change {other}",
                )
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_field:
                _direct(
                    items=mismatched,
                    source_rows=full_rows,
                    finding=complete,
                    preview_id=f"pa-items-field-{field}",
                )
            self.assertIn("items", str(ctx_field.exception).casefold())

        # Same rows, different order (alias/order is part of the contract).
        reordered = tuple(reversed(full_items))
        self.assertEqual(len(reordered), len(full_items))
        self.assertNotEqual(
            tuple(item.to_dict() for item in reordered),
            tuple(item.to_dict() for item in full_items),
        )
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_order:
            _direct(
                items=reordered,
                source_rows=full_rows,
                finding=complete,
                preview_id="pa-items-order",
            )
        self.assertIn("items", str(ctx_order.exception).casefold())

        # replace() path: start consistent, then diverge items.
        ok = build_november_recurring_preview(charges, finding=complete)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_replace:
            dataclasses.replace(ok, items=subset_items)
        self.assertIn("items", str(ctx_replace.exception).casefold())

        # Consistent subset world through build_local_preview(subset) stays ok.
        subset_ok = build_local_preview(
            subset_rows,
            preview_id="pa-subset-world",
            period_label="2026-11",
            finding=incomplete,
        )
        self.assertEqual(subset_ok.items, subset_items)
        self.assertEqual(subset_ok.source_rows, subset_rows)
        self.assertEqual(len(subset_ok.items), 1)

        # Wire-only reload (opaque finding_id, no body) stays allowed.
        wire = ok.to_dict()
        self.assertEqual(
            wire["finding"], {"finding_id": complete.finding_id}
        )
        reloaded = preview_from_dict(wire)
        self.assertIsNone(reloaded.finding)
        self.assertIsNone(reloaded.source_rows)
        self.assertEqual(reloaded.finding_id, complete.finding_id)

    def test_stale_finding_refused_on_every_public_path(self) -> None:
        """P1: stale Finding after corrected rows refuses construct/factory/serialize."""
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        finding = build_november_total_finding(charges, source_relpath=source)
        csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
            "2026-11-03", "2026-11-04", 1
        )
        corrected = analyze_charges_csv_text(csv_text)
        corrected_rows = tuple(corrected.rows)
        items = minimize_charge_rows(corrected_rows)
        dest = ModelDestination(kind="local", label="On this Mac")

        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_missing:
            PrivateAnswerPreview(
                schema_version=1,
                preview_id="pa-stale-direct",
                query=DEFAULT_RECURRING_QUERY,
                period_label="2026-11",
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                kept_local=DEFAULT_KEPT_LOCAL,
                items=items,
                model_destination=dest,
                finding=finding,
            )
        self.assertIn("source_rows", str(ctx_missing.exception).casefold())

        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_direct:
            PrivateAnswerPreview(
                schema_version=1,
                preview_id="pa-stale-direct",
                query=DEFAULT_RECURRING_QUERY,
                period_label="2026-11",
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                kept_local=DEFAULT_KEPT_LOCAL,
                items=items,
                model_destination=dest,
                finding=finding,
                source_rows=corrected_rows,
            )
        direct_msg = str(ctx_direct.exception).casefold()
        self.assertTrue(
            "bound" in direct_msg or "period_label" in direct_msg,
            msg=direct_msg,
        )
        self.assertNotIn("Cafe Alba", str(ctx_direct.exception))

        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_build:
            build_november_recurring_preview(corrected, finding=finding)
        build_msg = str(ctx_build.exception).casefold()
        self.assertTrue(
            "bound" in build_msg or "period_label" in build_msg,
            msg=build_msg,
        )

        ok = build_november_recurring_preview(charges, finding=finding)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_replace:
            dataclasses.replace(ok, source_rows=corrected_rows)
        replace_msg = str(ctx_replace.exception).casefold()
        self.assertTrue(
            "bound" in replace_msg or "period_label" in replace_msg,
            msg=replace_msg,
        )
        self.assertEqual(ok.to_dict()["finding"], {"finding_id": finding.finding_id})

    def test_finding_id_round_trips_without_finding_body(self) -> None:
        """P3-1: wire finding_id persists; Finding body and display stay empty."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        preview = build_november_recurring_preview(charges, finding=finding)
        self.assertEqual(preview.finding_id, finding.finding_id)
        payload = preview.to_dict()
        self.assertEqual(payload["finding"], {"finding_id": finding.finding_id})
        restored = preview_from_dict(payload)
        self.assertIsNone(restored.finding)
        self.assertEqual(restored.finding_id, finding.finding_id)
        self.assertEqual(restored.finding_prose_display_lines(), ())
        # Second hop still emits the same local ref.
        again = preview_from_dict(restored.to_dict())
        self.assertEqual(again.to_dict()["finding"], {"finding_id": finding.finding_id})
        self.assertIsNone(again.finding)
        self.assertEqual(again.finding_prose_display_lines(), ())

    def test_attached_finding_wire_is_local_ref_only(self) -> None:
        """P2: preview JSON must not embed raw merchants/dates from Finding."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        preview = build_november_recurring_preview(charges, finding=finding)
        payload = preview.to_dict()
        self.assertEqual(payload["finding"], {"finding_id": finding.finding_id})
        blob = json.dumps(payload)
        for needle in (
            "Cafe Alba",
            "Northline Transit",
            "Streamlight Media",
            "2026-11-03",
            "2026-11-14",
            "2026-11-22",
            "Cafe Alba on 2026-11-03",
        ):
            self.assertNotIn(needle, blob)
        # Display still derived locally from the in-memory Finding
        # (template-rendered claim fields from onlywhen_findings).
        rendered = preview.finding_prose_display_lines()
        rendered_keys = [k for k, _ in rendered]
        self.assertEqual(
            rendered_keys,
            [
                "finding_id",
                "title",
                "summary",
                "labels",
                "expression",
                "step_labels",
                "step_labels",
                "step_labels",
                "step_labels",
            ],
        )
        self.assertEqual(rendered_keys.count("finding_id"), 1)
        self.assertEqual(rendered, finding_prose_display_lines(finding))
        step_labels = [
            text
            for key, text in rendered
            if key == "step_labels"
        ]
        self.assertEqual(step_labels.count("Evidence row 1 on 2026-11-03"), 1)
        self.assertIn("Evidence row 1 on 2026-11-03", step_labels)
        prose_blob = json.dumps([text for _, text in rendered])
        self.assertNotIn("Cafe Alba", prose_blob)
        restored = preview_from_dict(payload)
        self.assertIsNone(restored.finding)
        self.assertEqual(restored.finding_id, finding.finding_id)

    def test_finding_validation_traceback_omits_merchant_cause(self) -> None:
        """P2: injected OnlyWhenFindingError merchant text must not reach tb."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        leak = OnlyWhenFindingError("prose refused for Cafe Alba evidence")
        # Defence-in-depth path: PrivateAnswerPreview.__post_init__ re-validates.
        with mock.patch(
            "runspecimen.onlywhen_private_answers.serialize_finding",
            side_effect=leak,
        ):
            with _capture_raised(OnlyWhenPrivateAnswersError) as ctx:
                PrivateAnswerPreview(
                    schema_version=1,
                    preview_id="pa-finding-cause",
                    query=DEFAULT_RECURRING_QUERY,
                    period_label="2026-11",
                    transmission_state=TRANSMISSION_STATE_PREVIEW,
                    transmitted=False,
                    disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                    kept_local=DEFAULT_KEPT_LOCAL,
                    items=minimize_charge_rows(charges.rows),
                    model_destination=ModelDestination(
                        kind="local", label="On this Mac"
                    ),
                    finding=finding,
                    source_rows=tuple(charges.rows),
                )
        assert ctx.exception is not None
        tb = ctx.production_traceback_text
        self.assertIn("/runspecimen/onlywhen_private_answers.py", tb)
        self.assertNotIn("Cafe Alba", tb)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertIn("value refused", str(ctx.exception))

        # Render path also drops __cause__/__context__.
        with mock.patch(
            "runspecimen.onlywhen_private_answers.serialize_finding",
            side_effect=leak,
        ):
            with _capture_raised(OnlyWhenPrivateAnswersError) as ctx2:
                render_finding_for_private_answers(finding)
        assert ctx2.exception is not None
        tb2 = ctx2.production_traceback_text
        self.assertIn("/runspecimen/onlywhen_private_answers.py", tb2)
        self.assertNotIn("Cafe Alba", tb2)
        self.assertIsNone(ctx2.exception.__cause__)
        self.assertIsNone(ctx2.exception.__context__)
        self.assertIn("value refused", str(ctx2.exception))


class PrivateAnswersDisclosedFieldsTests(unittest.TestCase):
    """P2: disclosed_fields must exactly equal fields items emit."""

    def test_underdeclared_disclosed_fields_refused_at_construction(self) -> None:
        charges = _november_charges()
        preview = build_november_recurring_preview(charges)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            PrivateAnswerPreview(
                schema_version=preview.schema_version,
                preview_id="pa-underdeclare",
                query=preview.query,
                period_label=preview.period_label,
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=("amount",),
                kept_local=preview.kept_local,
                items=preview.items,
                model_destination=preview.model_destination,
            )
        self.assertIn("exactly equal", str(ctx.exception))

    def test_underdeclared_disclosed_fields_refused_on_parse(self) -> None:
        raw = _base_preview_dict()
        raw["disclosed_fields"] = ["amount"]
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        self.assertIn("exactly equal", str(ctx.exception))
        # Happy path still declares the full emitted set.
        ok = preview_from_dict(_base_preview_dict())
        self.assertEqual(set(ok.disclosed_fields), set(DISCLOSABLE_ITEM_FIELDS))


class PrivateAnswersDestinationInventoryTests(unittest.TestCase):
    """P3: ModelDestination kind, cloud preview gate, kept_local inventory."""

    def test_model_destination_rejects_webhook_kind_at_construction(self) -> None:
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            ModelDestination(kind="webhook", label="hook.example")
        # Refusal must not echo the rejected kind (Astra P3).
        self.assertNotIn("webhook", str(ctx.exception))
        self.assertIn("value refused", str(ctx.exception))
        for kind in sorted(MODEL_DESTINATION_KINDS):
            dest = ModelDestination(kind=kind, label="ok")
            self.assertEqual(dest.kind, kind)

    def test_cloud_destination_preview_requires_disclosure_gate(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        # Construction with full disclosed_fields satisfies the gate.
        preview = build_local_preview(
            charges,
            preview_id="pa-a1b2c3d4",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(preview.model_destination.kind, "cloud")
        self.assertIn(preview.query, CLOUD_ALLOWED_QUERIES)
        # destination.label remains account-scanned (#137 coverage + cloud path).
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-a1b2c3d4",
                period_label="2026-11",
                model_destination=ModelDestination(
                    kind="cloud",
                    label="4111\u22121111\u22121111\u22121111",
                ),
            )

    def test_cloud_intent_refuses_free_text_query_and_period_label(self) -> None:
        """P3-2: cloud-intent envelope strings are closed forms only."""
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        merchant_query = "What did Cafe Alba charge me?"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-a1b2c3d4",
                period_label="2026-11",
                query=merchant_query,
                model_destination=dest,
            )
        self.assertNotIn("Cafe Alba", str(ctx.exception))
        self.assertNotIn("Cafe Alba", repr(ctx.exception))
        self.assertIn("value refused", str(ctx.exception))

        free_period = "November at Cafe Alba"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            build_local_preview(
                charges,
                preview_id="pa-a1b2c3d4",
                period_label=free_period,
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        self.assertNotIn("Cafe Alba", str(ctx2.exception))
        self.assertNotIn(free_period, str(ctx2.exception))

        # Local-only still accepts non-PAN free text (account-scanned only).
        local = build_local_preview(
            charges,
            preview_id="pa-local-query",
            period_label="November local review",
            query=merchant_query,
            model_destination=ModelDestination(kind="local", label="On this Mac"),
        )
        self.assertEqual(local.query, merchant_query)
        self.assertIn("Cafe Alba", local.to_dict()["query"])

        # Parse path: cloud destination + free-text query fails closed.
        raw = _base_preview_dict()
        raw["model_destination"] = dest.to_dict()
        raw["query"] = merchant_query
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx3:
            preview_from_dict(raw)
        self.assertNotIn("Cafe Alba", str(ctx3.exception))
        self.assertNotIn("Cafe Alba", repr(ctx3.exception))

    def test_cloud_period_label_rejects_unicode_and_fullwidth_digits(self) -> None:
        """P3-1: CLOUD_PERIOD_LABEL_RE must use ASCII [0-9], not Unicode \\d."""
        self.assertIsNotNone(CLOUD_PERIOD_LABEL_RE.fullmatch("2026-11"))
        # Arabic-Indic year digits + ASCII month (would match Unicode \\d).
        arabic_indic = "\u0662\u0660\u0662\u0666-11"
        self.assertIsNone(CLOUD_PERIOD_LABEL_RE.fullmatch(arabic_indic))
        # Full-width digits.
        fullwidth = "\uff12\uff10\uff12\uff16-\uff11\uff11"
        self.assertIsNone(CLOUD_PERIOD_LABEL_RE.fullmatch(fullwidth))
        charges = _november_charges()
        dest = ModelDestination(
            kind="cloud", label=DEFAULT_CLOUD_DESTINATION_LABEL
        )
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-a1b2c3d4",
                period_label=arabic_indic,
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        self.assertIn("value refused", str(ctx.exception))
        self.assertNotIn(arabic_indic, str(ctx.exception))

    def test_cloud_destination_label_refuses_merchant_and_email(self) -> None:
        """P2-2: cloud destination.label is allowlisted; merchant/email refuse."""
        charges = _november_charges()
        self.assertIn(DEFAULT_CLOUD_DESTINATION_LABEL, CLOUD_ALLOWED_DESTINATION_LABELS)
        merchant_label = "Cafe Alba alice@example.com"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-a1b2c3d4",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=ModelDestination(
                    kind="cloud", label=merchant_label
                ),
            )
        self.assertNotIn("Cafe Alba", str(ctx.exception))
        self.assertNotIn("alice@example.com", str(ctx.exception))
        self.assertIsNone(ctx.exception.__context__)

        # Local destination still accepts merchant free text (account-scanned);
        # emails are refused by the account-id detector on every surface.
        local_label = "Cafe Alba local desk"
        local = build_local_preview(
            charges,
            preview_id="pa-local-merchant-label",
            period_label="2026-11",
            model_destination=ModelDestination(
                kind="local", label=local_label
            ),
        )
        self.assertEqual(local.model_destination.label, local_label)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_email:
            build_local_preview(
                charges,
                preview_id="pa-local-email-label",
                period_label="2026-11",
                model_destination=ModelDestination(
                    kind="local", label="alice@example.com"
                ),
            )
        self.assertNotIn("alice@example.com", str(ctx_email.exception))

        # Cloud disclosure refuses the same free-text label (bound to a
        # cloud-intent preview with an opaque id).
        preview = build_local_preview(
            charges,
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=ModelDestination(
                kind="cloud", label="Example Cloud Model"
            ),
        )
        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx2:
            build_cloud_disclosure(
                preview,
                destination=ModelDestination(kind="cloud", label=merchant_label),
                disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
            )
        assert ctx2.exception is not None
        self.assertNotIn("Cafe Alba", str(ctx2.exception))
        blob = ctx2.production_traceback_text
        self.assertIn("/runspecimen/onlywhen_private_answers.py", blob)
        self.assertNotIn("alice@example.com", blob)
        self.assertIsNone(ctx2.exception.__context__)

    def test_kept_local_must_match_closed_inventory(self) -> None:
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-kept",
                period_label="2026-11",
                kept_local=("source_files", "merchant_names"),
            )
        self.assertIn("closed inventory", str(ctx.exception))
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-kept-extra",
                period_label="2026-11",
                kept_local=DEFAULT_KEPT_LOCAL + ("custom_bucket",),
            )
        raw = _base_preview_dict()
        raw["kept_local"] = ["source_files"]
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)
        self.assertEqual(KEPT_LOCAL_INVENTORY, frozenset(DEFAULT_KEPT_LOCAL))


class PrivateAnswersExactKeyTests(unittest.TestCase):
    """P3: keys must exactly equal the allowlist."""

    def test_unknown_and_noisy_keys_fail_closed(self) -> None:
        raw = _base_preview_dict()
        raw["extra"] = True
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        raw = _base_preview_dict()
        # ZWSP-suffixed allowlist lookalike.
        raw["preview_id\u200b"] = raw.pop("preview_id")
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        raw = _base_preview_dict()
        # Homoglyph / soft-normalized account key on an item.
        item = dict(raw["items"][0])
        item["account_id"] = "12345678"
        raw["items"][0] = item
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        raw = _base_preview_dict()
        item = dict(raw["items"][0])
        item["iban\u200b"] = "DE00"
        raw["items"][0] = item
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        # Soft-hyphen inside an otherwise allowlisted key name.
        raw = _base_preview_dict()
        item = dict(raw["items"][0])
        amount = item.pop("amount")
        item["am\u00adount"] = amount
        raw["items"][0] = item
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)


class PrivateAnswersCloudDisclosureTests(unittest.TestCase):
    def test_cloud_mode_requires_destination_and_fields(self) -> None:
        full = sorted(DISCLOSABLE_ITEM_FIELDS)
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=None, disclosed_fields=full
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=ModelDestination(kind="local", label="Mac"),
                disclosed_fields=full,
            )
        cloud = ModelDestination(kind="cloud", label="Provider X")
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=cloud,
                disclosed_fields=None,
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=cloud,
                disclosed_fields=[],
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=cloud,
                disclosed_fields=["merchant_names"],
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=cloud,
                disclosed_fields=["amount"],
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=cloud,
                disclosed_fields=["amount", "amount"],
            )
        ok = assert_cloud_mode_disclosed(destination=cloud, disclosed_fields=full)
        self.assertEqual(ok.kind, "cloud")

    def test_cloud_disclosure_keeps_transmitted_false(self) -> None:
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        preview = build_local_preview(
            _november_charges(),
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        disclosure = build_cloud_disclosure(
            preview,
            destination=dest,
            disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
        )
        payload = disclosure.to_dict()
        self.assertFalse(payload["transmitted"])
        self.assertEqual(payload["destination"]["kind"], "cloud")
        self.assertEqual(
            set(payload["disclosed_fields"]), set(DISCLOSABLE_ITEM_FIELDS)
        )
        assert_preview_not_transmitted(preview)
        # Exact allowlist: Finding never appears on cloud disclosure payloads.
        self.assertNotIn("finding", payload)
        self.assertEqual(
            set(payload),
            {
                "schema_kind",
                "schema_version",
                "preview_id",
                "destination",
                "disclosed_fields",
                "transmitted",
            },
        )

    def test_finding_never_enters_cloud_destination_or_disclosure(self) -> None:
        """P3: attached Finding (raw merchants/paths) cannot bind to cloud."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-a1b2c3d4",
                period_label="2026-11",
                model_destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
                finding=finding,
            )
        self.assertIn("Finding", str(ctx.exception))

        local = build_november_recurring_preview(charges, finding=finding)
        self.assertIsNotNone(local.finding)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            build_cloud_disclosure(
                local,
                destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
                disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
            )
        self.assertIn("Finding", str(ctx2.exception))


class PrivateAnswersAstraQaRegressionTests(unittest.TestCase):
    """Codex Astra QA DO-NOT-SHIP closures on OW-M1-10 (P2/P3)."""

    def test_p2_1_cloud_disclosure_rejects_none_underdeclare_duplicates(self) -> None:
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        preview = build_local_preview(
            _november_charges(),
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        for fields in (None, ["amount"], ["amount", "amount"]):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_cloud_disclosure(
                    preview, destination=dest, disclosed_fields=fields
                )
            msg = str(ctx.exception)
            self.assertIn("value refused", msg)
        ok = build_cloud_disclosure(
            preview,
            destination=dest,
            disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
        )
        self.assertEqual(set(ok.disclosed_fields), set(DISCLOSABLE_ITEM_FIELDS))

    def test_p2_2_email_preview_id_and_invalid_finding_id_refused(self) -> None:
        charges = _november_charges()
        email = "user@example.org"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id=email,
                period_label="2026-11",
            )
        self.assertNotIn(email, str(ctx.exception))
        self.assertNotIn(email, repr(ctx.exception))

        raw = _base_preview_dict()
        raw["finding"] = {"finding_id": "Cafe Alba"}
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            preview_from_dict(raw)
        self.assertNotIn("Cafe Alba", str(ctx2.exception))
        self.assertIn("value refused", str(ctx2.exception))

        # Wire finding_id must not ride into cloud disclosure.
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        local = build_november_recurring_preview(charges, finding=finding)
        wire = local.to_dict()
        restored = preview_from_dict(wire)
        self.assertEqual(restored.finding_id, finding.finding_id)
        self.assertIsNone(restored.finding)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx3:
            build_cloud_disclosure(
                restored,
                destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
                disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
            )
        self.assertIn("finding_id", str(ctx3.exception).casefold())

    def test_p2_3_prefixed_iban_detected_in_query_and_preview_id(self) -> None:
        prefixed = "IBAN RO77AAAAAB12CD34EF56GH78"
        self.assertTrue(text_looks_like_account_identifier(prefixed))
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id=prefixed,
                period_label="2026-11",
            )
        self.assertNotIn("RO77", str(ctx.exception))
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            build_local_preview(
                charges,
                preview_id="pa-iban-query",
                period_label="2026-11",
                query=f"Show {prefixed}",
            )
        self.assertNotIn("RO77", str(ctx2.exception))

    def test_p2_4_november_preview_excludes_unrelated_purchases(self) -> None:
        charges = _november_charges()
        # In-month one-off gift: period filter alone would keep it; category
        # filter must drop it so November recurring preview stays at 3 items.
        gift = ChargeRow(
            row_id="charge-gift",
            date="2026-11-24",
            merchant_alias="Gift shop",
            category="one-off",
            amount=Decimal("87.00"),
            currency="EUR",
            note="",
            raw_amount="87.00",
        )
        # Out-of-month recurring-category row: period filter must drop it.
        december_sub = ChargeRow(
            row_id="charge-dec-sub",
            date="2026-12-01",
            merchant_alias="Winter Stream",
            category="subscriptions",
            amount=Decimal("42.00"),
            currency="EUR",
            note="",
            raw_amount="42.00",
        )
        mixed = list(charges.rows) + [gift, december_sub]
        preview = build_november_recurring_preview(mixed)
        self.assertEqual(len(preview.items), 3)
        amounts = [item.amount for item in preview.items]
        self.assertNotIn(Decimal("87.00"), amounts)
        self.assertNotIn(Decimal("42.00"), amounts)
        self.assertIn("unrelated_purchases", preview.kept_local)
        blob = json.dumps(preview.to_dict())
        self.assertNotIn("87.00", blob)
        self.assertNotIn("42.00", blob)
        self.assertNotIn("Gift shop", blob)
        self.assertNotIn("Winter Stream", blob)

    def test_p3_merchant_aliases_stable_by_identity(self) -> None:
        charges = _november_charges()
        cafe_again = ChargeRow(
            row_id="charge-cafe-2",
            date="2026-11-10",
            merchant_alias="Cafe Alba",
            category="dining",
            amount=Decimal("5.00"),
            currency="EUR",
            note="",
            raw_amount="5.00",
        )
        rows = list(charges.rows) + [cafe_again]
        preview = build_local_preview(
            rows, preview_id="pa-alias-stable", period_label="2026-11"
        )
        # First and fourth rows are both Cafe Alba → same Merchant A.
        self.assertEqual(preview.items[0].disclosure_alias, "Merchant A")
        self.assertEqual(preview.items[3].disclosure_alias, "Merchant A")
        self.assertEqual(
            [item.disclosure_alias for item in preview.items],
            ["Merchant A", "Merchant B", "Merchant C", "Merchant A"],
        )

    def test_p3_refusal_messages_do_not_echo_schema_or_email_destination(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            PrivateAnswerPreview(
                schema_version=999999999,
                preview_id="pa-schema",
                query=DEFAULT_RECURRING_QUERY,
                period_label="2026-11",
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=False,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                kept_local=DEFAULT_KEPT_LOCAL,
                items=(),
                model_destination=None,
            )
        self.assertNotIn("999999999", str(ctx.exception))
        self.assertIn("value refused", str(ctx.exception))

        email = "leaky@example.com"
        with self.assertRaises(OnlyWhenSchemaError) as ctx2:
            ModelDestination(kind="webhook", label=email)
        self.assertNotIn("webhook", str(ctx2.exception))
        self.assertNotIn(email, str(ctx2.exception))

        raw = _base_preview_dict()
        raw["schema_version"] = 42
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx3:
            preview_from_dict(raw)
        self.assertNotIn("42", str(ctx3.exception))

    def test_p3_construction_matches_parse_for_schema_and_label_limits(self) -> None:
        # bool / float must fail closed on construction (same as parse).
        for bad in (True, False, 1.0):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                PrivateAnswerPreview(
                    schema_version=bad,  # type: ignore[arg-type]
                    preview_id="pa-schema-type",
                    query=DEFAULT_RECURRING_QUERY,
                    period_label="2026-11",
                    transmission_state=TRANSMISSION_STATE_PREVIEW,
                    transmitted=False,
                    disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                    kept_local=DEFAULT_KEPT_LOCAL,
                    items=(),
                    model_destination=None,
                )
            self.assertIn("JSON integer", str(ctx.exception))
            self.assertNotIn("True", str(ctx.exception))
            self.assertNotIn("1.0", str(ctx.exception))

        raw = _base_preview_dict()
        raw["schema_version"] = True
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)
        raw["schema_version"] = 1.0
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        too_long = "x" * (16 * 1024 + 1)
        with self.assertRaises(OnlyWhenSchemaError) as ctx2:
            ModelDestination(kind="local", label=too_long)
        self.assertIn("max length", str(ctx2.exception))
        # Parse path also refuses oversized labels.
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(
                {
                    **_base_preview_dict(),
                    "model_destination": {"kind": "local", "label": too_long},
                }
            )

    def test_get_type_hints_resolves_on_python39(self) -> None:
        """Annotations must not use runtime PEP 604 unions (3.9 get_type_hints)."""
        import typing

        for cls in (
            MinimizedDisclosureItem,
            PrivateAnswerPreview,
            CloudDisclosure,
        ):
            hints = typing.get_type_hints(cls)
            self.assertIsInstance(hints, dict)
            self.assertGreater(len(hints), 0)


class PrivateAnswersAstraRun10RegressionTests(unittest.TestCase):
    """Codex Astra run10 DO-NOT-SHIP closures (0 P1 / 2 P2 / 4 P3)."""

    def test_p2_1_in_month_one_off_gift_stays_local(self) -> None:
        charges = _november_charges()
        gift = ChargeRow(
            row_id="charge-gift-nov",
            date="2026-11-24",
            merchant_alias="Merchant D",
            category="one-off",
            amount=Decimal("87.00"),
            currency="EUR",
            note="",
            raw_amount="87.00",
        )
        mixed = list(charges.rows) + [gift]
        preview = build_november_recurring_preview(mixed)
        self.assertEqual(len(preview.items), 3)
        self.assertNotIn(Decimal("87.00"), [i.amount for i in preview.items])
        blob = json.dumps(preview.to_dict())
        self.assertNotIn("87.00", blob)
        self.assertNotIn("Merchant D", blob)
        # Category-only: same-month recurring-shaped rows still disclose.
        self.assertEqual(
            [i.disclosure_alias for i in preview.items],
            ["Merchant A", "Merchant B", "Merchant C"],
        )

    def test_p2_unicode_category_bypass_stays_local(self) -> None:
        """Unicode dashes / ZWSP must not bypass the unrelated-purchase filter."""
        charges = _november_charges()
        variants = (
            ("one\u2010off", "Merchant D"),  # hyphen
            ("one\u2011off", "Merchant E"),  # non-breaking hyphen
            ("gift\u200b", "Merchant F"),  # ZWSP
            ("one\u2013off", "Merchant G"),  # en dash
            ("one\u2014off", "Merchant H"),  # em dash
            ("one\u2212off", "Merchant I"),  # minus sign
            ("gift\ufeff", "Merchant J"),  # BOM
            ("gift\u00ad", "Merchant K"),  # soft hyphen
        )
        extras: list[ChargeRow] = []
        for i, (category, alias) in enumerate(variants):
            extras.append(
                ChargeRow(
                    row_id=f"charge-unicode-{i}",
                    date="2026-11-24",
                    merchant_alias=alias,
                    category=category,
                    amount=Decimal("87.00"),
                    currency="EUR",
                    note="",
                    raw_amount="87.00",
                )
            )
        preview = build_november_recurring_preview(list(charges.rows) + extras)
        self.assertEqual(len(preview.items), 3)
        blob = json.dumps(preview.to_dict())
        self.assertNotIn("87.00", blob)
        for _, alias in variants:
            self.assertNotIn(alias, blob)
        # Required Cursor QA cases explicitly.
        for required in ("one\u2010off", "one\u2011off", "gift\u200b"):
            self.assertTrue(
                any(r.category == required for r in extras),
                msg=f"missing required variant {required!r}",
            )

    def test_p2_2_cloud_preview_id_refuses_free_text(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        fields = sorted(DISCLOSABLE_ITEM_FIELDS)
        for free_id in (
            "Cafe Alba",
            "statements/november-charges.csv",
            "pa-cafe-alba",
            "pa-alba",
        ):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id=free_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            msg = str(ctx.exception)
            self.assertIn("opaque cloud preview id", msg)
            self.assertNotIn("Cafe Alba", msg)
            self.assertNotIn("november-charges", msg)
            self.assertNotIn("cafe-alba", msg)
            self.assertNotIn("pa-alba", msg)
        # Opaque id: both preview and disclosure serialize cleanly.
        preview = build_local_preview(
            charges,
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        disclosure = build_cloud_disclosure(
            preview, destination=dest, disclosed_fields=fields
        )
        for blob in (
            json.dumps(preview.to_dict()),
            json.dumps(disclosure.to_dict()),
        ):
            self.assertNotIn("Cafe Alba", blob)
            self.assertNotIn("november-charges.csv", blob)
            self.assertIn("pa-november-recurring-2026", blob)

    def test_p3_disclosure_destination_bound_to_preview(self) -> None:
        charges = _november_charges()
        fields = sorted(DISCLOSABLE_ITEM_FIELDS)
        preview = build_local_preview(
            charges,
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=ModelDestination(
                kind="cloud", label="Provider X"
            ),
        )
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_cloud_disclosure(
                preview,
                destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
                disclosed_fields=fields,
            )
        self.assertIn("must match the preview", str(ctx.exception))
        ok = build_cloud_disclosure(
            preview,
            destination=ModelDestination(kind="cloud", label="Provider X"),
            disclosed_fields=fields,
        )
        self.assertEqual(ok.destination.label, "Provider X")
        self.assertEqual(ok.preview_id, preview.preview_id)

    def test_p3_finding_id_construction_matches_serialization(self) -> None:
        charges = _november_charges()
        raw = build_november_recurring_preview(charges).to_dict()
        for bad_id in ("finding-20261103", "finding-41111111", "finding-alba"):
            payload = dict(raw)
            payload["finding"] = {"finding_id": bad_id}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx.exception).casefold())
            self.assertNotIn(bad_id.removeprefix("finding-"), str(ctx.exception))

    def test_p3_ordinary_year_query_not_iban_false_positive(self) -> None:
        queries = (
            "What are my 2026 recurring charges?",
            "In 2026, what did I spend?",
            "My 2026 recurring charges",
        )
        for query in queries:
            self.assertFalse(
                text_looks_like_account_identifier(query),
                msg=repr(query),
            )
            preview = build_local_preview(
                _november_charges(),
                preview_id="pa-year-query",
                period_label="2026",
                query=query,
            )
            self.assertEqual(preview.query, query)
            blob = json.dumps(preview.to_dict())
            # Exact serialized query (not a weakened ``"2026"`` substring).
            self.assertIn(query, blob)
            if "2026 recurring" in query:
                self.assertIn("2026 recurring", blob)

    def test_p3_omitted_optional_keys_fail_closed(self) -> None:
        raw = _base_preview_dict()
        self.assertIn("model_destination", raw)
        self.assertIn("finding", raw)
        for key in ("model_destination", "finding"):
            slim = dict(raw)
            del slim[key]
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(slim)
            self.assertIn("exact allowlisted keys", str(ctx.exception))
        # Explicit null remains valid and round-trips as null.
        raw["model_destination"] = None
        raw["finding"] = None
        restored = preview_from_dict(raw)
        wire = restored.to_dict()
        self.assertIsNone(wire["model_destination"])
        self.assertIsNone(wire["finding"])


class PrivateAnswersAstraQa8FindingsTests(unittest.TestCase):
    """Codex Astra QA closures: 5 P2 + 3 P3 on OW-M1-10 tip."""

    def test_p2_1_dining_one_off_note_and_minimize_exclude_unrelated(self) -> None:
        """Dining/transit rows with one-off notes stay local; minimize filters too."""
        charges = _november_charges()
        party = ChargeRow(
            row_id="charge-party",
            date="2026-11-24",
            merchant_alias="Party Cafe",
            category="dining",
            amount=Decimal("87.00"),
            currency="EUR",
            note="one-off birthday dinner",
            raw_amount="87.00",
        )
        gift = ChargeRow(
            row_id="charge-gift-direct",
            date="2026-11-24",
            merchant_alias="Gift shop",
            category="one-off",
            amount=Decimal("55.00"),
            currency="EUR",
            note="",
            raw_amount="55.00",
        )
        # Public minimize API must not classify unrelated rows as Monthly.
        self.assertEqual(minimize_charge_rows([party, gift]), ())
        mixed = list(charges.rows) + [party, gift]
        local = build_november_recurring_preview(mixed)
        self.assertEqual(len(local.items), 3)
        self.assertNotIn(Decimal("87.00"), [i.amount for i in local.items])
        self.assertIn("unrelated_purchases", local.kept_local)
        local_blob = json.dumps(local.to_dict())
        self.assertNotIn("87.00", local_blob)
        self.assertNotIn("Party Cafe", local_blob)
        self.assertNotIn("Gift shop", local_blob)

        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        cloud = build_local_preview(
            mixed,
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(len(cloud.items), 3)
        cloud_blob = json.dumps(cloud.to_dict())
        self.assertNotIn("87.00", cloud_blob)
        self.assertNotIn("Party Cafe", cloud_blob)

    def test_p2_2_cloud_preview_id_refuses_merchant_derived_tokens(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        for bad_id in ("pa-cafe-alba", "pa-alba"):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id=bad_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            msg = str(ctx.exception)
            self.assertIn("opaque cloud preview id", msg)
            self.assertNotIn("cafe", msg.casefold())
            self.assertNotIn("alba", msg.casefold())
        # Letter-only hex (deadbeef) is non-opaque; require ≥1 digit. Digit-
        # bearing bodies must also stay mixed (no ≥4-letter runs) so
        # merchant-word hex like ``pa-deadcafe01`` cannot reconstruct.
        opaque_ok = "pa-ab12cd34ef56ab78"
        ok = build_local_preview(
            charges,
            preview_id=opaque_ok,
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        disclosure = build_cloud_disclosure(
            ok,
            destination=dest,
            disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
        )
        for blob in (json.dumps(ok.to_dict()), json.dumps(disclosure.to_dict())):
            self.assertIn(opaque_ok, blob)
            self.assertNotIn("Cafe Alba", blob)

    def test_p2_cloud_preview_id_refuses_hex_charset_merchant_token(
        self,
    ) -> None:
        """Opaque ``pa-…`` ids must not embed hex-charset merchant tokens.

        Regression for ``_assert_preview_id_not_merchant_derived``: ``Face Cord``
        yields token ``face``, which is a valid opaque-hex run and is not caught
        by the static cafe/alba risk-root gate alone.
        """
        csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
            "Cafe Alba", "Face Cord"
        )
        charges = analyze_charges_csv_text(csv_text)
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        bad_id = "pa-face0001ab"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id=bad_id,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        msg = str(ctx.exception).casefold()
        self.assertIn("merchant", msg)
        self.assertNotIn("face", msg)
        self.assertNotIn("cord", msg)

    def test_p2_3_standalone_iban_in_ordinary_prose_refused(self) -> None:
        prose = "Show RO77AAAAAB12CD34EF56GH78"
        self.assertTrue(text_looks_like_account_identifier(prose))
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-iban-prose",
                period_label="2026-11",
                query=prose,
            )
        self.assertNotIn("RO77", str(ctx.exception))
        payload = build_november_recurring_preview(charges).to_dict()
        payload["query"] = prose
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(payload)

    def test_p2_4_trailing_sentence_punct_still_detects_email(self) -> None:
        bare = "Show charges for user@example.org"
        dotted = "Show charges for user@example.org."
        self.assertTrue(text_looks_like_account_identifier(bare))
        self.assertTrue(text_looks_like_account_identifier(dotted))
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-email-punct",
                period_label="2026-11",
                query=dotted,
            )
        self.assertNotIn("user@example.org", str(ctx.exception))
        ok = build_november_recurring_preview(charges).to_dict()
        ok["query"] = dotted
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(ok)

    def test_p2_5_finding_id_refuses_raw_merchant_token(self) -> None:
        raw = _base_preview_dict()
        for bad_id in ("alba", "finding-alba", "finding-cafe-alba"):
            payload = dict(raw)
            payload["finding"] = {"finding_id": bad_id}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertNotIn("alba", str(ctx.exception))
            self.assertIn("digest", str(ctx.exception).casefold())

    def test_p3_1_year_period_queries_do_not_false_positive(self) -> None:
        charges = _november_charges()
        for query in (
            "In 2026, what did I spend?",
            "My 2026 recurring charges",
        ):
            self.assertFalse(text_looks_like_account_identifier(query), msg=query)
            preview = build_local_preview(
                charges,
                preview_id="pa-year-ok",
                period_label="2026",
                query=query,
            )
            self.assertEqual(preview.period_label, "2026")
            self.assertEqual(preview.query, query)

    def test_p3_2_invalid_calendar_date_excluded_from_period(self) -> None:
        charges = _november_charges()
        synthetic = ChargeRow(
            row_id="charge-nov31",
            date="2026-11-31",
            merchant_alias="Example",
            category="subscriptions",
            amount=Decimal("87.00"),
            currency="EUR",
            note="synthetic",
            raw_amount="87.00",
        )
        preview = build_november_recurring_preview(list(charges.rows) + [synthetic])
        self.assertEqual(len(preview.items), 3)
        self.assertNotIn(Decimal("87.00"), [i.amount for i in preview.items])
        blob = json.dumps(preview.to_dict())
        self.assertNotIn("87.00", blob)
        self.assertNotIn("Example", blob)

    def test_p3_3_out_of_month_subscription_excluded_from_november(self) -> None:
        charges = _november_charges()
        december = ChargeRow(
            row_id="charge-dec",
            date="2026-12-15",
            merchant_alias="Gift shop",
            category="subscriptions",
            amount=Decimal("99.00"),
            currency="EUR",
            note="",
            raw_amount="99.00",
        )
        preview = build_november_recurring_preview(list(charges.rows) + [december])
        self.assertEqual(len(preview.items), 3)
        self.assertNotIn(Decimal("99.00"), [i.amount for i in preview.items])
        blob = json.dumps(preview.to_dict())
        self.assertNotIn("99.00", blob)
        self.assertNotIn("Gift shop", blob)


class PrivateAnswersAstraRun16FindingsTests(unittest.TestCase):
    """Codex Astra run16: broader remaining P2 + three new P3 regressions."""

    def test_p2_1_punctuated_unrelated_purchase_notes_stay_local(self) -> None:
        charges = _november_charges()
        notes = (
            "birthday dinner (one-off)",
            "one-off: birthday dinner",
            "non-recurring.",
        )
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-punct",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(minimize_charge_rows([party]), ())
            mixed = list(charges.rows) + [party]
            local = build_november_recurring_preview(mixed)
            self.assertEqual(len(local.items), 3)
            self.assertNotIn(Decimal("87.00"), [i.amount for i in local.items])
            local_blob = json.dumps(local.to_dict())
            self.assertNotIn("87.00", local_blob)
            self.assertNotIn("Party Cafe", local_blob)
            cloud = build_local_preview(
                mixed,
                preview_id="pa-november-recurring-2026",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(len(cloud.items), 3)
            cloud_blob = json.dumps(cloud.to_dict())
            self.assertNotIn("87.00", cloud_blob)
            self.assertNotIn("Party Cafe", cloud_blob)

    def test_p2_2_cloud_preview_id_refuses_hex_shaped_merchant_token(self) -> None:
        csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
            "Cafe Alba", "decafcafe"
        )
        charges = analyze_charges_csv_text(csv_text)
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-decafcafe",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        msg = str(ctx.exception)
        # Letter-only hex is refused as non-opaque (digit required) before
        # merchant-token compare; message must not echo the rejected id.
        self.assertIn("opaque", msg.casefold())
        self.assertNotIn("decafcafe", msg.casefold())

    def test_p2_3_grouped_iban_in_prose_refused(self) -> None:
        grouped = "Show RO77 AAAA AB12 CD34 EF56 GH78"
        compact = "Show RO77AAAAAB12CD34EF56GH78"
        bare_spaced = "RO77 AAAA AB12 CD34 EF56 GH78"
        for prose in (grouped, compact, bare_spaced):
            self.assertTrue(
                text_looks_like_account_identifier(prose), msg=repr(prose)
            )
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-iban-grouped",
                period_label="2026-11",
                query=grouped,
            )
        self.assertNotIn("RO77", str(ctx.exception))
        payload = build_november_recurring_preview(charges).to_dict()
        payload["query"] = grouped
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(payload)

    def test_p2_4_email_punctuation_inside_quotes_or_parens(self) -> None:
        quoted = "Show charges for \u201cuser@example.org.\u201d"
        paren = "Show charges (contact user@example.org.)"
        bare_dotted = "Show charges for user@example.org."
        for prose in (quoted, paren, bare_dotted):
            self.assertTrue(
                text_looks_like_account_identifier(prose), msg=repr(prose)
            )
        charges = _november_charges()
        for prose in (quoted, paren):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id="pa-email-wrap",
                    period_label="2026-11",
                    query=prose,
                )
            self.assertNotIn("user@example.org", str(ctx.exception))

    def test_p2_5_finding_refs_containing_merchant_names_refused(self) -> None:
        raw = _base_preview_dict()
        for fid in (
            "finding-bp",
            "finding-alba",
            "finding-alba2026",
            "finding-bp0",
        ):
            payload = dict(raw)
            payload["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertNotIn("alba", str(ctx.exception))
            self.assertNotIn("bp0", str(ctx.exception).casefold())
            self.assertIn("digest", str(ctx.exception).casefold())

    def test_p3_1_year_month_queries_do_not_false_positive(self) -> None:
        charges = _november_charges()
        for query in (
            "In 2026-11, what did I spend?",
            "My 2026-11 recurring charges",
        ):
            self.assertFalse(
                text_looks_like_account_identifier(query), msg=query
            )
            preview = build_local_preview(
                charges,
                preview_id="pa-year-month-ok",
                period_label="2026-11",
                query=query,
            )
            self.assertEqual(preview.period_label, "2026-11")
            self.assertEqual(preview.query, query)
            self.assertIn(query, json.dumps(preview.to_dict()))

    def test_p3_2_excluded_purchases_do_not_consume_preview_limit(self) -> None:
        charges = _november_charges()
        gifts = [
            ChargeRow(
                row_id=f"charge-gift-{i}",
                date="2026-11-24",
                merchant_alias=f"Gift shop {i}",
                category="gift",
                amount=Decimal("1.00"),
                currency="EUR",
                note="",
                raw_amount="1.00",
            )
            for i in range(62)
        ]
        mixed = list(charges.rows) + gifts
        self.assertEqual(len(mixed), 65)
        # 62 excluded gifts must not burn the 64-row budget before the 3 qualify.
        items = minimize_charge_rows(mixed)
        self.assertEqual(len(items), 3)
        preview = build_november_recurring_preview(mixed)
        self.assertEqual(len(preview.items), 3)

        # Cloud-intent: digit tokens from ``Gift shop {i}`` (e.g. ``20``) must
        # not false-positive against allowlisted year segment ``2026``, and the
        # same corpus must accept an opaque hex ``pa-…`` id.
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        allowlisted = "pa-november-recurring-2026"
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        for preview_id in (allowlisted, opaque):
            cloud = build_local_preview(
                mixed,
                preview_id=preview_id,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(len(cloud.items), 3)
            self.assertEqual(cloud.preview_id, preview_id)
            blob = json.dumps(cloud.to_dict())
            self.assertIn(preview_id, blob)
            self.assertNotIn("Gift shop", blob)

    def test_p3_3_alphabetic_merchant_suffix_embed_refused(self) -> None:
        """Suffix/substring embeds of alphabetic tokens (>=4) must refuse."""
        csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
            "Cafe Alba", "cafe"
        )
        charges = analyze_charges_csv_text(csv_text)
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        # Letter-only hex body is non-opaque; digit-bearing embed still hits
        # the merchant-token gate (``cafe`` in ``deadcafe01``).
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_opaque:
            build_local_preview(
                charges,
                preview_id="pa-deadcafe",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        self.assertIn("opaque", str(ctx_opaque.exception).casefold())
        self.assertNotIn("deadcafe", str(ctx_opaque.exception).casefold())
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-deadcafe01",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        msg = str(ctx.exception)
        self.assertIn("merchant", msg.casefold())
        self.assertNotIn("cafe", msg.casefold())
        self.assertNotIn("deadcafe", msg.casefold())

        raw = build_november_recurring_preview(charges).to_dict()
        raw["finding"] = {"finding_id": "finding-deadcafe0"}
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_fid:
            preview_from_dict(raw)
        fid_msg = str(ctx_fid.exception)
        self.assertIn("digest", fid_msg.casefold())
        self.assertNotIn("cafe", fid_msg.casefold())
        self.assertNotIn("deadcafe", fid_msg.casefold())

        # Short 2–3 char tokens stay on segment equality so opaque hex is safe.
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        csv_ab = NOVEMBER.read_text(encoding="utf-8").replace("Cafe Alba", "ab")
        charges_ab = analyze_charges_csv_text(csv_ab)
        ok = build_local_preview(
            charges_ab,
            preview_id=opaque,
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(ok.preview_id, opaque)

    def test_p3_4_opaque_hex_cloud_preview_id_accepted(self) -> None:
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        self.assertFalse(text_looks_like_account_identifier(opaque))
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        preview = build_local_preview(
            charges,
            preview_id=opaque,
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(preview.preview_id, opaque)
        disclosure = build_cloud_disclosure(
            preview,
            destination=dest,
            disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
        )
        self.assertEqual(disclosure.preview_id, opaque)
        for blob in (
            json.dumps(preview.to_dict()),
            json.dumps(disclosure.to_dict()),
        ):
            self.assertIn(opaque, blob)


class PrivateAnswersAstraRun18FindingsTests(unittest.TestCase):
    """Codex Astra run18 DO-NOT-SHIP closures (0 P1 / 4 P2 / 3 P3)."""

    def test_p2_1_multiline_and_tab_one_off_notes_stay_local(self) -> None:
        charges = _november_charges()
        notes = (
            "one-off\nbirthday dinner",
            "birthday\tone-off",
            "one-off\tbirthday dinner",
            "non-recurring\ngift note",
        )
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-ws",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(minimize_charge_rows([party]), (), msg=repr(note))
            mixed = list(charges.rows) + [party]
            local = build_november_recurring_preview(mixed)
            self.assertEqual(len(local.items), 3)
            self.assertNotIn(Decimal("87.00"), [i.amount for i in local.items])
            local_blob = json.dumps(local.to_dict())
            self.assertNotIn("87.00", local_blob)
            self.assertNotIn("Party Cafe", local_blob)
            cloud = build_local_preview(
                mixed,
                preview_id="pa-november-recurring-2026",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(len(cloud.items), 3)
            cloud_blob = json.dumps(cloud.to_dict())
            self.assertNotIn("87.00", cloud_blob)

    def test_p2_2_letter_only_hex_preview_id_refused_on_reconstruction(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        preview = build_local_preview(
            charges,
            preview_id=opaque,
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        payload = preview.to_dict()
        payload["preview_id"] = "pa-decafcafe"
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(payload)
        msg = str(ctx.exception)
        self.assertIn("opaque", msg.casefold())
        self.assertNotIn("decafcafe", msg.casefold())

        # CloudDisclosure reconstruction path also refuses letter-only hex.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_disc:
            CloudDisclosure(
                schema_version=1,
                destination=dest,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                preview_id="pa-decafcafe",
            )
        self.assertIn("opaque", str(ctx_disc.exception).casefold())
        self.assertNotIn("decafcafe", str(ctx_disc.exception).casefold())

    def test_p2_3_short_suffixed_finding_refs_refused_construct_and_wire(self) -> None:
        for fid in ("finding-bp0", "finding-bp2026"):
            raw = _base_preview_dict()
            raw["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(raw)
            self.assertIn("digest", str(ctx_wire.exception).casefold())
            self.assertNotIn("bp", str(ctx_wire.exception).casefold())

    def test_p2_4_opaque_preview_id_still_faces_eight_digit_check(self) -> None:
        # Pure-digit bodies are no longer opaque (hex letters required) and still
        # refuse. Letter+digit opaque bodies with 8+ digit runs must not skip the
        # documented eight-digit account-id gate after the opacity check.
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        payload_base = build_local_preview(
            charges,
            preview_id="pa-ab12cd34ef56ab78cd90ef12ab34cd56",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        ).to_dict()
        for stuffed in ("pa-12345678", "pa-20261103"):
            self.assertTrue(
                text_looks_like_account_identifier(stuffed), msg=stuffed
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id=stuffed,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            msg = str(ctx.exception).casefold()
            self.assertTrue(
                "opaque" in msg or "account" in msg, msg=msg
            )
            self.assertNotIn(stuffed.removeprefix("pa-"), str(ctx.exception))
            # Reconstruction via preview_from_dict must refuse too (run27 P3-6).
            payload = dict(payload_base)
            payload["preview_id"] = stuffed
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            wire_msg = str(ctx_wire.exception).casefold()
            self.assertTrue(
                "opaque" in wire_msg or "account" in wire_msg,
                msg=wire_msg,
            )
            self.assertNotIn(
                stuffed.removeprefix("pa-"), str(ctx_wire.exception)
            )

        for stuffed in ("pa-ab12345678cd90ef", "pa-deadbeef12345678"):
            self.assertTrue(
                text_looks_like_account_identifier(stuffed), msg=stuffed
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id=stuffed,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            self.assertIn("account", str(ctx.exception).casefold())
            self.assertNotIn(stuffed.removeprefix("pa-"), str(ctx.exception))

            payload = dict(payload_base)
            payload["preview_id"] = stuffed
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            self.assertIn("account", str(ctx_wire.exception).casefold())
            self.assertNotIn(
                stuffed.removeprefix("pa-"), str(ctx_wire.exception)
            )

    def test_p3_1_ordinary_dated_spending_questions_do_not_false_positive(self) -> None:
        charges = _november_charges()
        for query in (
            "What did I spend on 2024-01-15?",
            "amount 99.00 on 2026-11-03",
            "Show charges for 2026-11-01 through 2026-11-30",
            "In 2026-11, what did I spend?",
            "My 2026 recurring charges",
        ):
            self.assertFalse(
                text_looks_like_account_identifier(query), msg=query
            )
            preview = build_local_preview(
                charges,
                preview_id="pa-dated-query-ok",
                period_label="2026-11",
                query=query,
            )
            self.assertEqual(preview.query, query)
            self.assertIn(query, json.dumps(preview.to_dict()))
        # Real eight-digit runs still refuse.
        self.assertTrue(text_looks_like_account_identifier("12345678"))
        self.assertTrue(
            text_looks_like_account_identifier("Show account 41111111 details")
        )

    def test_p3_2_fixed_id_components_do_not_collide_with_merchant_tokens(self) -> None:
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        for merchant in ("Pa", "PA Gas", "Finding Co"):
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            charges = analyze_charges_csv_text(csv_text)
            preview = build_local_preview(
                charges,
                preview_id=opaque,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(preview.preview_id, opaque)
            disclosure = build_cloud_disclosure(
                preview,
                destination=dest,
                disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
            )
            self.assertEqual(disclosure.preview_id, opaque)
            self.assertNotIn(merchant, json.dumps(preview.to_dict()))

    def test_p3_3_traceback_capture_sees_real_frames(self) -> None:
        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )
        assert ctx.exception is not None
        self.assertTrue(ctx.traceback_text)
        self.assertIn(
            "/runspecimen/onlywhen_private_answers.py", ctx.traceback_text
        )
        self.assertNotIn("ZZZ", ctx.production_traceback_text)
        # After assertRaises-style suppress, __traceback__ is cleared — the
        # helper must not rely on post-exit exc.__traceback__ alone.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as cleared:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )
        self.assertIsNone(cleared.exception.__traceback__)
        stub = _format_exception(cleared.exception)
        self.assertNotIn(
            "/runspecimen/onlywhen_private_answers.py", stub
        )


class PrivateAnswersAstraRun18ResidualP2Tests(unittest.TestCase):
    """Remaining Astra run18 residual P2 closures (NEW-P2-A / NEW-P2-B)."""

    def test_p2_a_cf_and_nonspace_cc_one_off_notes_stay_local(self) -> None:
        """Cf / non-space Cc must delimit exclusion tokens, not glue them."""
        charges = _november_charges()
        notes = (
            "one-off\u200bbirthday dinner",  # ZWSP
            "one-off\x00birthday dinner",  # NUL
            "one-off\ufeffbirthday dinner",  # BOM
            "birthday\u200bone-off",
            "one\u00adoff birthday",  # soft hyphen joins → oneoff denylist
        )
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-cf",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(minimize_charge_rows([party]), (), msg=repr(note))
            mixed = list(charges.rows) + [party]
            local = build_november_recurring_preview(mixed)
            self.assertEqual(len(local.items), 3, msg=repr(note))
            self.assertNotIn(Decimal("87.00"), [i.amount for i in local.items])
            local_blob = json.dumps(local.to_dict())
            self.assertNotIn("87.00", local_blob)
            self.assertNotIn("Party Cafe", local_blob)
            cloud = build_local_preview(
                mixed,
                preview_id="pa-november-recurring-2026",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(len(cloud.items), 3, msg=repr(note))
            cloud_blob = json.dumps(cloud.to_dict())
            self.assertNotIn("87.00", cloud_blob)
            self.assertNotIn("Party Cafe", cloud_blob)

    def test_p2_b_short_merchant_digit_letter_and_hyphen_refused(
        self,
    ) -> None:
        """Short merchant embeds refuse on construct and wire consistently."""
        csv_bp = NOVEMBER.read_text(encoding="utf-8").replace("Cafe Alba", "bp")
        charges_bp = analyze_charges_csv_text(csv_bp)
        finding_bp = build_november_total_finding(
            charges_bp,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        bad_ids = (
            "finding-bp0a",
            "finding-bp0x",
            "finding-0bp",
            "finding-bp-0",
        )
        for fid in bad_ids:
            raw = _base_preview_dict()
            raw["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(raw)
            wire_msg = str(ctx_wire.exception)
            self.assertIn("digest", wire_msg.casefold(), msg=fid)
            self.assertNotIn("bp", wire_msg.casefold(), msg=fid)

            # Document reconstruction via PrivateAnswerPreview also refuses.
            base = build_november_recurring_preview(charges_bp)
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_doc:
                PrivateAnswerPreview(
                    schema_version=base.schema_version,
                    preview_id=base.preview_id,
                    query=base.query,
                    period_label=base.period_label,
                    transmission_state=base.transmission_state,
                    transmitted=False,
                    disclosed_fields=base.disclosed_fields,
                    kept_local=base.kept_local,
                    items=base.items,
                    model_destination=base.model_destination,
                    finding=None,
                    finding_id=fid,
                )
            doc_msg = str(ctx_doc.exception)
            self.assertIn("digest", doc_msg.casefold(), msg=fid)
            self.assertNotIn("bp", doc_msg.casefold(), msg=fid)

        # Opaque hex preview ids still accept short hex-charset merchants.
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        csv_ab = NOVEMBER.read_text(encoding="utf-8").replace("Cafe Alba", "ab")
        charges_ab = analyze_charges_csv_text(csv_ab)
        ok = build_local_preview(
            charges_ab,
            preview_id=opaque,
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(ok.preview_id, opaque)
        # Fixed prefixes stay non-colliding with merchant tokens.
        for merchant in ("Pa", "Finding Co"):
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            charges = analyze_charges_csv_text(csv_text)
            preview = build_local_preview(
                charges,
                preview_id=opaque,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(preview.preview_id, opaque)


class PrivateAnswersAstraRun20FindingsTests(unittest.TestCase):
    """Codex Astra run20 DO-NOT-SHIP closures (0 P1 / 4 P2 / 4 P3)."""

    def test_p2_1_soft_hyphenated_exclusion_notes_stay_local(self) -> None:
        """Soft hyphen inside exclusion tokens must join, not delimit."""
        soft_notes = (
            "non-recur\u00adring.",
            "gi\u00adft",
        )
        csv_text = NOVEMBER.read_text(encoding="utf-8").rstrip() + (
            '\n2026-11-24,Party Cafe,dining,87.00,EUR,"non-recur\u00adring."\n'
        )
        charges = analyze_charges_csv_text(csv_text)
        self.assertEqual(charges.warnings, ())
        self.assertEqual(len(minimize_charge_rows(charges.rows)), 3)
        local = build_november_recurring_preview(charges)
        self.assertEqual(len(local.items), 3)
        self.assertNotIn(Decimal("87.00"), [i.amount for i in local.items])
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        cloud = build_local_preview(
            charges,
            preview_id="pa-november-recurring-2026",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(len(cloud.items), 3)
        for note in soft_notes:
            party = ChargeRow(
                row_id="charge-party-shy",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(minimize_charge_rows([party]), (), msg=repr(note))
            mixed = list(_november_charges().rows) + [party]
            preview = build_november_recurring_preview(mixed)
            self.assertEqual(len(preview.items), 3, msg=repr(note))
            self.assertNotIn(Decimal("87.00"), [i.amount for i in preview.items])

    def test_p2_2_merchant_derived_hex_preview_id_refused_on_reconstruction(
        self,
    ) -> None:
        """Digit-bearing merchant-word hex refuses on every reconstruction path."""
        dest = ModelDestination(kind="cloud", label="Provider X")
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        cases = (
            ("cafe", "pa-deadcafe01"),
            ("decafcafe", "pa-decafcafe01"),
        )
        for merchant, bad_id in cases:
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            charges = analyze_charges_csv_text(csv_text)
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_fresh:
                build_local_preview(
                    charges,
                    preview_id=bad_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            self.assertIn("merchant", str(ctx_fresh.exception).casefold())
            self.assertNotIn(merchant, str(ctx_fresh.exception).casefold())

            payload = build_local_preview(
                charges,
                preview_id=opaque,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            ).to_dict()
            payload["preview_id"] = bad_id
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            self.assertIn("merchant", str(ctx_wire.exception).casefold())
            self.assertNotIn(merchant, str(ctx_wire.exception).casefold())

            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_disc:
                CloudDisclosure(
                    schema_version=1,
                    destination=dest,
                    disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                    preview_id=bad_id,
                )
            self.assertIn("merchant", str(ctx_disc.exception).casefold())
            self.assertNotIn(merchant, str(ctx_disc.exception).casefold())

        # Letter-only hex remains refused as non-opaque.
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_letter:
            CloudDisclosure(
                schema_version=1,
                destination=dest,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                preview_id="pa-decafcafe",
            )
        self.assertIn("opaque", str(ctx_letter.exception).casefold())
        self.assertNotIn("decafcafe", str(ctx_letter.exception).casefold())

    def test_p2_3_multi_segment_finding_refs_refused_on_reconstruction(
        self,
    ) -> None:
        csv_bp = NOVEMBER.read_text(encoding="utf-8").replace("Cafe Alba", "bp")
        charges_bp = analyze_charges_csv_text(csv_bp)
        finding_bp = build_november_total_finding(
            charges_bp,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        bad_ids = (
            "finding-bp2026-11",
            "finding-bp-november",
            "finding-bp2026",
            "finding-alba2026",
        )
        for fid in bad_ids:
            raw = build_november_recurring_preview(charges_bp).to_dict()
            raw["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(raw)
            self.assertIn("digest", str(ctx_wire.exception).casefold(), msg=fid)
            self.assertNotIn("bp", str(ctx_wire.exception).casefold(), msg=fid)

    def test_p2_4_calendar_shaped_eight_digit_identifiers_refused(self) -> None:
        for sample in (
            "pa-20261103",
            "finding-20261103",
            "finding-2026-11-03",
            "20261103",
            "pa-12345678",
        ):
            self.assertTrue(
                text_looks_like_account_identifier(sample), msg=sample
            )
        # Exact-date exclusion for ordinary prose still holds.
        self.assertFalse(
            text_looks_like_account_identifier(
                "What did I spend on 2024-01-15?"
            )
        )
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-20261103",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        raw = build_november_recurring_preview(charges).to_dict()
        for fid in ("finding-20261103", "finding-2026-11-03"):
            payload = dict(raw)
            payload["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx.exception).casefold())

    def test_p3_1_ordinary_spending_questions_not_iban_false_positive(
        self,
    ) -> None:
        charges = _november_charges()
        queries = (
            "What are my top 10 subscriptions?",
            "Which charges over €10 recur monthly?",
            "Show my 12 recurring charges",
        )
        for query in queries:
            self.assertFalse(
                text_looks_like_account_identifier(query), msg=query
            )
            preview = build_local_preview(
                charges,
                preview_id="pa-spend-q-ok",
                period_label="2026-11",
                query=query,
            )
            self.assertEqual(preview.query, query)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.query, query)
        # Real IBANs still refuse.
        for prose in (
            "Show RO77AAAAAB12CD34EF56GH78",
            "Show RO77 AAAA AB12 CD34 EF56 GH78",
        ):
            self.assertTrue(text_looks_like_account_identifier(prose), msg=prose)

    def test_p3_2_fixed_finding_id_components_skip_merchant_collision(
        self,
    ) -> None:
        source = (
            "docs/onlywhen/fixtures/statements/november-charges.csv"
        )
        for merchant in ("Studio 11", "Finding Co"):
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            charges = analyze_charges_csv_text(csv_text)
            finding = build_november_total_finding(
                charges, source_relpath=source
            )
            preview = build_november_recurring_preview(charges, finding=finding)
            self.assertEqual(
                preview.finding_id, compute_finding_id(finding)
            )
            self.assertEqual(len(preview.items), 3)

        # Excluded Gift shop 11 one-off must not collide with month ``11``.
        charges = _november_charges()
        finding = build_november_total_finding(charges, source_relpath=source)
        gift = ChargeRow(
            row_id="charge-gift-11",
            date="2026-11-24",
            merchant_alias="Gift shop 11",
            category="one-off",
            amount=Decimal("1.00"),
            currency="EUR",
            note="",
            raw_amount="1.00",
        )
        preview = build_november_recurring_preview(
            list(charges.rows) + [gift], finding=finding
        )
        self.assertEqual(preview.finding_id, compute_finding_id(finding))
        self.assertEqual(len(preview.items), 3)

        # PA Books prefix collision stays resolved for digit-bearing opaque ids.
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        opaque = "pa-ab12cd34ef56ab78cd90ef12ab34cd56"
        csv_pa = NOVEMBER.read_text(encoding="utf-8").replace(
            "Cafe Alba", "PA Books"
        )
        charges_pa = analyze_charges_csv_text(csv_pa)
        cloud = build_local_preview(
            charges_pa,
            preview_id=opaque,
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        self.assertEqual(cloud.preview_id, opaque)

    def test_p3_3_date_bearing_eight_digit_assertions_restored(self) -> None:
        self.assertTrue(text_looks_like_account_identifier("finding-20261103"))
        self.assertTrue(text_looks_like_account_identifier("pa-20261103"))
        self.assertTrue(text_looks_like_account_identifier("finding-41111111"))
        self.assertTrue(text_looks_like_account_identifier("pa-12345678"))
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        raw = build_november_recurring_preview(charges).to_dict()
        raw["finding"] = {"finding_id": "finding-20261103"}
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        self.assertIn("digest", str(ctx.exception).casefold())
        self.assertNotIn("20261103", str(ctx.exception))

    def test_p3_4_opaque_hex_finding_ids_accepted_without_merchant_embed(
        self,
    ) -> None:
        from runspecimen.onlywhen_private_answers import (
            _require_private_answers_finding_id,
        )

        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        digest_id = compute_finding_id(finding)
        self.assertEqual(_require_private_answers_finding_id(digest_id), digest_id)
        preview = build_november_recurring_preview(charges, finding=finding)
        self.assertEqual(preview.finding_id, digest_id)
        restored = preview_from_dict(preview.to_dict())
        self.assertEqual(restored.finding_id, digest_id)
        wire = preview.to_dict()
        for bad_id in (
            "finding-ab12cd34",
            "finding-deadcafe01",
            "finding-alba2026-11",
            "finding-november-total-2026-11",
        ):
            payload = dict(wire)
            payload["finding"] = {"finding_id": bad_id}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx.exception).casefold(), msg=bad_id)
            self.assertNotIn("cafe", str(ctx.exception).casefold(), msg=bad_id)
            self.assertNotIn("alba", str(ctx.exception).casefold(), msg=bad_id)


class PrivateAnswersAstraRun22FindingsTests(unittest.TestCase):
    """Codex Astra run22 DO-NOT-SHIP closures (0 P1 / 5 P2 / 6 P3)."""

    def test_p2_1_soft_hyphen_token_boundary_and_one_off_equals_stay_local(
        self,
    ) -> None:
        """In-word soft hyphen joins; token-boundary soft hyphen still excludes."""
        charges = _november_charges()
        notes = (
            "one-off\u00adbirthday dinner",
            "birthday\u00adone-off",
            "one-off=Yes",
            "one\u00adoff birthday",
            "non-recur\u00adring.",
            "gi\u00adft",
        )
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-shy-boundary",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(
                minimize_charge_rows([party]), (), msg=repr(note)
            )
            preview = build_november_recurring_preview(
                list(charges.rows) + [party]
            )
            self.assertEqual(len(preview.items), 3, msg=repr(note))
            self.assertNotIn(
                Decimal("87.00"), [i.amount for i in preview.items], msg=repr(note)
            )

    def test_p2_2_merchant_code_cloud_id_refused_on_all_paths(self) -> None:
        """``pa-ab12cd34`` refuses on fresh, wire, disclosure, and CloudDisclosure."""
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        opaque = "pa-a1b2c3d4e5f67890"
        bad_id = "pa-ab12cd34"
        for merchant in ("ab12cd34", "ab12"):
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            charges = analyze_charges_csv_text(csv_text)
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_fresh:
                build_local_preview(
                    charges,
                    preview_id=bad_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            self.assertIn("merchant", str(ctx_fresh.exception).casefold())
            self.assertNotIn(merchant, str(ctx_fresh.exception).casefold())

            payload = build_local_preview(
                charges,
                preview_id=opaque,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            ).to_dict()
            payload["preview_id"] = bad_id
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            self.assertIn("merchant", str(ctx_wire.exception).casefold())
            self.assertNotIn(merchant, str(ctx_wire.exception).casefold())

        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_disc:
            CloudDisclosure(
                schema_version=1,
                destination=dest,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                preview_id=bad_id,
            )
        self.assertIn("merchant", str(ctx_disc.exception).casefold())
        self.assertNotIn("ab12", str(ctx_disc.exception).casefold())

        # Longer mixed opaque hex still accepted without merchant context.
        ok = CloudDisclosure(
            schema_version=1,
            destination=dest,
            disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
            preview_id="pa-ab12cd34ef56ab78",
        )
        self.assertEqual(ok.preview_id, "pa-ab12cd34ef56ab78")

    def test_p2_3_finding_reconstruction_refuses_merchant_shaped_ids(
        self,
    ) -> None:
        charges = _november_charges()
        raw = build_november_recurring_preview(charges).to_dict()
        for fid in ("finding-deadcafe01", "finding-alba2026-11"):
            raw["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(raw)
            self.assertIn("digest", str(ctx.exception).casefold(), msg=fid)
            self.assertNotIn("cafe", str(ctx.exception).casefold(), msg=fid)
            self.assertNotIn("alba", str(ctx.exception).casefold(), msg=fid)

    def test_p2_4_local_preview_id_date_leak_without_pa_prefix(self) -> None:
        for sample in (
            "november-2026-11-03",
            "pa-2026-11-03",
            "2026-11-03",
        ):
            self.assertTrue(
                text_looks_like_account_identifier(sample), msg=sample
            )
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="november-2026-11-03",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
            )
        self.assertIn("account", str(ctx.exception).casefold())
        self.assertNotIn("2026-11-03", str(ctx.exception))
        payload = build_november_recurring_preview(charges).to_dict()
        payload["preview_id"] = "november-2026-11-03"
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(payload)
        # Ordinary dated prose still calendar-exempt.
        self.assertFalse(
            text_looks_like_account_identifier(
                "What did I spend on 2024-01-15?"
            )
        )

    def test_p2_5_grouped_iban_arbitrary_whitespace_refused(self) -> None:
        samples = (
            "Show RO77 AAAA AB12 CD34 EF56 GH78",
            "Show RO77 AAAA AB12  CD34 EF56 GH78",
            "Show RO77 AAAA AB12\r\nCD34 EF56 GH78",
            "Show RO77 AAAA AB12\t\tCD34 EF56 GH78",
        )
        charges = _november_charges()
        for prose in samples:
            self.assertTrue(
                text_looks_like_account_identifier(prose), msg=repr(prose)
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id="pa-iban-ws",
                    period_label="2026-11",
                    query=prose,
                )
            self.assertNotIn("RO77", str(ctx.exception))

    def test_p3_1_ordinary_recurring_queries_not_account_false_positive(
        self,
    ) -> None:
        charges = _november_charges()
        queries = (
            "My 12 recurring charges",
            "My 10 subscriptions",
            "In 10 months how much did I spend?",
        )
        for query in queries:
            self.assertFalse(
                text_looks_like_account_identifier(query), msg=query
            )
            preview = build_local_preview(
                charges,
                preview_id="pa-spend-q-ok",
                period_label="2026-11",
                query=query,
            )
            self.assertEqual(preview.query, query)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.query, query)

    def test_p3_2_fixed_uncertain_match_id_skips_merchant_collision(
        self,
    ) -> None:
        raw = build_november_recurring_preview(_november_charges()).to_dict()
        raw["finding"] = {"finding_id": "finding-uncertain-merchant-match"}
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        self.assertIn("digest", str(ctx.exception).casefold())

    def test_p3_3_opaque_hexspeak_cloud_ids_restored(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        for pid in ("pa-deadbeef01", "pa-abcdef12"):
            preview = build_local_preview(
                charges,
                preview_id=pid,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(preview.preview_id, pid)
            disclosure = build_cloud_disclosure(
                preview,
                destination=dest,
                disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
            )
            self.assertEqual(disclosure.preview_id, pid)
            self.assertEqual(disclosure.to_dict()["preview_id"], pid)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.preview_id, pid)
        # Merchant-root hex still refuses on reconstruction (no run20 regression).
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            CloudDisclosure(
                schema_version=1,
                destination=dest,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                preview_id="pa-deadcafe01",
            )
        self.assertIn("merchant", str(ctx.exception).casefold())
        self.assertNotIn("cafe", str(ctx.exception).casefold())

    def test_p3_4_long_opaque_hex_finding_ids_no_account_warning(
        self,
    ) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        digest_id = compute_finding_id(finding)
        preview = build_november_recurring_preview(charges, finding=finding)
        self.assertEqual(preview.finding_id, digest_id)
        restored = preview_from_dict(preview.to_dict())
        self.assertEqual(restored.finding_id, digest_id)

    def test_p3_5_descriptive_finding_ids_refused(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        raw = build_november_recurring_preview(charges).to_dict()
        for fid in (
            "finding-nov-total-2026-11",
            "finding-november-sum",
            "finding-astra-top-agg",
            "finding-astra-row-100",
        ):
            payload = dict(raw)
            payload["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx.exception).casefold(), msg=fid)

    def test_p3_6_traceback_path_assertions_use_posix_separators(
        self,
    ) -> None:
        """Traceback helpers normalize separators so Windows paths still match."""
        with _capture_raised(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )
        assert ctx.exception is not None
        needle = "/runspecimen/onlywhen_private_answers.py"
        self.assertIn(needle, _posix_path_text(ctx.traceback_text))
        self.assertIn(needle, _posix_path_text(ctx.production_traceback_text))
        # Synthetic Windows-style frame path still matches after normalization.
        windows_like = (
            r"C:\agent\repos\runspecimen\src\runspecimen"
            r"\onlywhen_private_answers.py"
        )
        self.assertIn(needle, _posix_path_text(windows_like))


class PrivateAnswersAstraRun24FindingsTests(unittest.TestCase):
    """Codex Astra run24 DO-NOT-SHIP closures (0 P1 / 7 P2 / 6 P3)."""

    def test_p2_1_mixed_soft_hyphen_and_one_time_notes_stay_local(self) -> None:
        charges = _november_charges()
        notes = (
            "non-recur\u00adring\u00adpayment",
            "one-o\u00adff\u00adbirthday dinner",
            "one-time purchase",
            "not recurring",
        )
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-mixed-shy",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(
                minimize_charge_rows([party]), (), msg=repr(note)
            )
            preview = build_november_recurring_preview(
                list(charges.rows) + [party]
            )
            self.assertEqual(len(preview.items), 3, msg=repr(note))
            self.assertNotIn(
                Decimal("87.00"),
                [item.amount for item in preview.items],
                msg=repr(note),
            )

    def test_p2_1_many_soft_hyphen_junctions_still_exclude(self) -> None:
        """Structural soft-hyphen match: >8 U+00AD must not fall back to all-join.

        Exact run24 follow-up leak: nine soft hyphens forced the old 2^8 cap
        into all-join / all-delim only, so ``non-recurring`` never surfaced as
        a hyphen-bounded segment and 87.00 dining leaked into November preview.
        """
        charges = _november_charges()
        # 9 soft hyphens (exact repro) + denser mixed-boundary / adversarial.
        notes = (
            # Exact 9-junction repro that leaked under the old 2^8 cap.
            "non-re\u00adcur\u00adring\u00ada\u00adb\u00adc\u00add\u00ade\u00adf\u00adpayment",
            # Soft hyphens inside every letter of ``recurring`` + delim before payment.
            "non-re"
            + "\u00ad".join(list("curring"))
            + ("\u00ad" * 3)
            + "payment",
            # 20+ soft hyphens with mixed join (inside token) / delim (before payment).
            "non"
            + ("\u00ad" * 20)
            + "recurring"
            + ("\u00ad" * 5)
            + "payment",
            "one"
            + "\u00ad".join(list("-off"))
            + ("\u00ad" * 10)
            + "birthday dinner",
            "not"
            + ("\u00ad" * 12)
            + "recurring"
            + ("\u00ad" * 40)
            + "x",
            "gi"
            + ("\u00ad" * 100)
            + "ft"
            + "\u00ad"
            + ("y" * 80),
        )
        for note in notes:
            self.assertGreaterEqual(
                note.count("\u00ad"), 9, msg=repr(note)
            )
            party = ChargeRow(
                row_id="charge-party-many-shy",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            self.assertEqual(
                minimize_charge_rows([party]), (), msg=repr(note)
            )
            preview = build_november_recurring_preview(
                list(charges.rows) + [party]
            )
            self.assertEqual(len(preview.items), 3, msg=repr(note))
            self.assertNotIn(
                Decimal("87.00"),
                [item.amount for item in preview.items],
                msg=repr(note),
            )

    def test_p2_2_merchant_derived_cloud_ids_refused_on_reconstruction(
        self,
    ) -> None:
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        charges = _november_charges()
        opaque = "pa-a1b2c3d4e5f67890"
        cases = (
            ("decaf", "pa-decaf2026"),
            ("ab12cd34", "pa-ab12cd34f"),
        )
        for merchant, bad_id in cases:
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            merchant_charges = analyze_charges_csv_text(csv_text)
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_fresh:
                build_local_preview(
                    merchant_charges,
                    preview_id=bad_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            self.assertIn("merchant", str(ctx_fresh.exception).casefold())
            self.assertNotIn(merchant, str(ctx_fresh.exception).casefold())

            payload = build_local_preview(
                charges,
                preview_id=opaque,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            ).to_dict()
            payload["preview_id"] = bad_id
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            self.assertIn("merchant", str(ctx_wire.exception).casefold())
            self.assertNotIn(merchant, str(ctx_wire.exception).casefold())

            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_disc:
                CloudDisclosure(
                    schema_version=1,
                    destination=dest,
                    disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                    preview_id=bad_id,
                )
            self.assertIn("merchant", str(ctx_disc.exception).casefold())
            self.assertNotIn(merchant, str(ctx_disc.exception).casefold())

    def test_p2_3_finding_reconstruction_refuses_merchant_name_segments(
        self,
    ) -> None:
        charges = _november_charges()
        raw = build_november_recurring_preview(charges).to_dict()
        for fid in (
            "finding-cafe-alba",
            "finding-alba-2026-11",
            "finding-alba-november",
            "finding-decaf2026",
        ):
            raw["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(raw)
            self.assertIn("digest", str(ctx.exception).casefold(), msg=fid)
            self.assertNotIn("alba", str(ctx.exception).casefold(), msg=fid)
            self.assertNotIn("cafe", str(ctx.exception).casefold(), msg=fid)
            self.assertNotIn("decaf", str(ctx.exception).casefold(), msg=fid)

    def test_p2_4_preview_id_calendar_and_adjacent_year_digits(self) -> None:
        charges = _november_charges()
        for preview_id in (
            "november 2026-11-03",
            "november-2026-11-03 ",
        ):
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id=preview_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                )
            self.assertIn("account", str(ctx.exception).casefold())
            self.assertNotIn("2026-11-03", str(ctx.exception))
            payload = build_november_recurring_preview(charges).to_dict()
            payload["preview_id"] = preview_id
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                preview_from_dict(payload)

        for query in (
            "Show account 1234 2026",
            "Account 2026 5678",
        ):
            self.assertTrue(
                text_looks_like_account_identifier(query), msg=query
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id="pa-acct-year",
                    period_label="2026-11",
                    query=query,
                )
            self.assertIn("account", str(ctx.exception).casefold())
            self.assertNotIn("1234", str(ctx.exception))
            self.assertNotIn("5678", str(ctx.exception))

    def test_p2_5_uneven_grouped_iban_and_trailing_prose_refused(self) -> None:
        samples = (
            "RO77 AAAA AB12CD34 EF56 GH78",
            "RO77 AAAAAB12CD34EF56GH78",
            "Show RO77 AAAA AB12 CD34 EF56 GH78 in the past year",
        )
        charges = _november_charges()
        for prose in samples:
            self.assertTrue(
                text_looks_like_account_identifier(prose), msg=repr(prose)
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                build_local_preview(
                    charges,
                    preview_id="pa-iban-uneven",
                    period_label="2026-11",
                    query=prose,
                )
            self.assertNotIn("RO77", str(ctx.exception))

    def test_p2_6_max_match_not_global_finding_exemptions(self) -> None:
        source = (
            "docs/onlywhen/fixtures/statements/november-charges.csv"
        )
        cases = (
            ("Max", "finding-max-2026-11"),
            ("Max", "finding-max-monthly"),
            ("Match", "finding-match-2026-11"),
        )
        charges = _november_charges()
        raw = build_november_recurring_preview(charges).to_dict()
        for _merchant, fid in cases:
            payload = dict(raw)
            payload["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx_wire.exception).casefold(), msg=fid)

        fixed_id = "finding-uncertain-merchant-match"
        raw["finding"] = {"finding_id": fixed_id}
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_fixed:
            preview_from_dict(raw)
        self.assertIn("digest", str(ctx_fixed.exception).casefold())

    def test_p2_7_unicode_guillemet_email_wrappers_detected(self) -> None:
        sample = "Show charges for «user@example.org.»"
        self.assertTrue(text_looks_like_account_identifier(sample))
        charges = _november_charges()
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-email-guillemet",
                period_label="2026-11",
                query=sample,
            )
        self.assertIn("account", str(ctx.exception).casefold())
        self.assertNotIn("user@example.org", str(ctx.exception))

    def test_p3_1_numeric_spending_questions_with_periods_accepted(
        self,
    ) -> None:
        charges = _november_charges()
        queries = (
            "My 10 subscriptions in 2026",
            "My 12 recurring charges in 2026-11",
        )
        for query in queries:
            self.assertFalse(
                text_looks_like_account_identifier(query), msg=query
            )
            preview = build_local_preview(
                charges,
                preview_id="pa-spend-period-ok",
                period_label="2026-11",
                query=query,
            )
            self.assertEqual(preview.query, query)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.query, query)

    def test_p3_2_opaque_cloud_ids_accepted_without_merchant_context(
        self,
    ) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        # Short low-entropy merchant-code shapes (``pa-ab12cd34``) refuse on
        # every path (run22 P2-2 / run27 P2-1). Longer opaque hex without
        # embedded merchant tokens stays accepted (run27 P3-2).
        for pid in (
            "pa-1be2fc390d27",
            "pa-09a6dcefb3972b14",
            "pa-deadbeef01",
            "pa-ab12cd34ef56ab78",
        ):
            preview = build_local_preview(
                charges,
                preview_id=pid,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(preview.preview_id, pid)
            disclosure = build_cloud_disclosure(
                preview,
                destination=dest,
                disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
            )
            self.assertEqual(disclosure.preview_id, pid)
            self.assertEqual(disclosure.to_dict()["preview_id"], pid)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.preview_id, pid)
            direct = CloudDisclosure(
                schema_version=1,
                destination=dest,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                preview_id=pid,
            )
            self.assertEqual(direct.preview_id, pid)

    def test_p3_3_descriptive_finding_ids_refused_on_fixture(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        raw = build_november_recurring_preview(charges).to_dict()
        for fid in (
            "finding-astra-note-ok",
            "finding-codex-qa-base",
            "finding-november-net",
            "finding-november2026-total",
            "finding-total2026-11",
        ):
            payload = dict(raw)
            payload["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx.exception).casefold(), msg=fid)

    def test_p3_4_negative_one_off_flags_keep_recurring_rows(self) -> None:
        charges = _november_charges()
        notes = (
            "recurring subscription, one-off=no",
            "gift=false",
            "non-recurring=false",
        )
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-neg-flag",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="dining",
                amount=Decimal("10.00"),
                currency="EUR",
                note=note,
                raw_amount="10.00",
            )
            preview = build_november_recurring_preview(
                list(charges.rows) + [party]
            )
            self.assertEqual(len(preview.items), 4, msg=repr(note))
            self.assertIn(
                Decimal("10.00"),
                [item.amount for item in preview.items],
                msg=repr(note),
            )

    def test_p3_5_opaque_cloud_id_serialization_assertion(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        preview = build_local_preview(
            charges,
            preview_id="pa-deadbeef01",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        )
        disclosure = build_cloud_disclosure(
            preview,
            destination=dest,
            disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
        )
        self.assertEqual(disclosure.to_dict()["preview_id"], "pa-deadbeef01")

    def test_p3_6_canonical_finding_renderer_independent_keys(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        preview = build_november_recurring_preview(charges, finding=finding)
        rendered = render_finding_for_private_answers(finding)
        keys = [key for key, _ in rendered]
        expected_keys = [
            "finding_id",
            "title",
            "summary",
            "labels",
            "expression",
            "step_labels",
            "step_labels",
            "step_labels",
            "step_labels",
        ]
        self.assertEqual(keys, expected_keys)
        self.assertEqual(keys.count("finding_id"), 1)
        preview_keys = [key for key, _ in preview.finding_prose_display_lines()]
        self.assertEqual(preview_keys, expected_keys)
        self.assertEqual(preview_keys.count("finding_id"), 1)


class PrivateAnswersAstraRun27FindingsTests(unittest.TestCase):
    """Codex Astra run27 DO-NOT-SHIP closures (0 P1 / 2 P2 / 6 P3)."""

    def test_p2_1_merchant_code_cloud_id_refused_on_reconstruction(self) -> None:
        """Restored run22 P2-2: merchant-matching ``pa-ab12cd34`` on all paths."""
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        opaque = "pa-a1b2c3d4e5f67890"
        bad_id = "pa-ab12cd34"
        for merchant in ("ab12cd34", "ab12"):
            csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
                "Cafe Alba", merchant
            )
            charges = analyze_charges_csv_text(csv_text)
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_fresh:
                build_local_preview(
                    charges,
                    preview_id=bad_id,
                    period_label="2026-11",
                    query=DEFAULT_RECURRING_QUERY,
                    model_destination=dest,
                )
            self.assertIn("merchant", str(ctx_fresh.exception).casefold())
            self.assertNotIn(merchant, str(ctx_fresh.exception).casefold())

            payload = build_local_preview(
                charges,
                preview_id=opaque,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            ).to_dict()
            payload["preview_id"] = bad_id
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_wire:
                preview_from_dict(payload)
            self.assertIn("merchant", str(ctx_wire.exception).casefold())
            self.assertNotIn(merchant, str(ctx_wire.exception).casefold())

        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx_disc:
            CloudDisclosure(
                schema_version=1,
                destination=dest,
                disclosed_fields=tuple(sorted(DISCLOSABLE_ITEM_FIELDS)),
                preview_id=bad_id,
            )
        self.assertIn("merchant", str(ctx_disc.exception).casefold())
        self.assertNotIn("ab12", str(ctx_disc.exception).casefold())

    def test_p2_2_stale_finding_refused_when_evidence_dates_diverge(
        self,
    ) -> None:
        """Corrected statement + original Finding must not attach for display."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        self.assertIn(
            "Evidence row 1 on 2026-11-03",
            [text for _, text in finding_prose_display_lines(finding)],
        )
        csv_text = NOVEMBER.read_text(encoding="utf-8").replace(
            "2026-11-03", "2026-11-04", 1
        )
        corrected = analyze_charges_csv_text(csv_text)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_november_recurring_preview(corrected, finding=finding)
        msg = str(ctx.exception).casefold()
        self.assertTrue("bound" in msg or "period_label" in msg, msg=msg)
        self.assertNotIn("Cafe Alba", str(ctx.exception))
        self.assertNotIn("2026-11-03", str(ctx.exception))
        # Matching statement still attaches.
        ok = build_november_recurring_preview(charges, finding=finding)
        self.assertEqual(ok.finding_id, finding.finding_id)
        self.assertIn(
            "Evidence row 1 on 2026-11-03",
            [text for _, text in ok.finding_prose_display_lines()],
        )
        self.assertNotIn(
            "Cafe Alba",
            json.dumps([t for _, t in ok.finding_prose_display_lines()]),
        )

    def test_p3_1_quarter_and_months_queries_are_not_account_ids(self) -> None:
        charges = _november_charges()
        for query in (
            "My 10 subscriptions in Q1 2026",
            "My 10 subscriptions over 12 months in 2026",
        ):
            self.assertFalse(
                text_looks_like_account_identifier(query), msg=query
            )
            preview = build_local_preview(
                charges,
                preview_id="pa-test",
                period_label="2026-11",
                query=query,
            )
            self.assertEqual(preview.query, query)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.query, query)

    def test_p3_2_opaque_hex_ids_accepted_unless_merchant_embedded(
        self,
    ) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        for pid in ("pa-1be2fc390d27", "pa-09a6dcefb3972b14"):
            preview = build_local_preview(
                charges,
                preview_id=pid,
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=dest,
            )
            self.assertEqual(preview.preview_id, pid)
            restored = preview_from_dict(preview.to_dict())
            self.assertEqual(restored.preview_id, pid)
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        digest_id = compute_finding_id(finding)
        preview = build_november_recurring_preview(charges, finding=finding)
        self.assertEqual(preview.finding_id, digest_id)
        restored = preview_from_dict(preview.to_dict())
        self.assertEqual(restored.finding_id, digest_id)

    def test_p3_3_november_descriptive_finding_ids_refused(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        raw = build_november_recurring_preview(charges).to_dict()
        for fid in (
            "finding-november-charges",
            "finding-november-observation",
            "finding-november-average",
            "finding-november-subscriptions",
        ):
            payload = dict(raw)
            payload["finding"] = {"finding_id": fid}
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            self.assertIn("digest", str(ctx.exception).casefold(), msg=fid)

    def test_p3_4_negated_one_time_and_soft_hyphen_false_keep_rows(
        self,
    ) -> None:
        charges = _november_charges()
        notes = (
            'recurring subscription, not a one-time purchase',
            "recurring subscription, gift=fa\u00adlse",
        )
        for note in notes:
            party = ChargeRow(
                row_id="charge-party-negated",
                date="2026-11-24",
                merchant_alias="Party Cafe",
                category="subscriptions",
                amount=Decimal("87.00"),
                currency="EUR",
                note=note,
                raw_amount="87.00",
            )
            mixed = list(charges.rows) + [party]
            self.assertEqual(
                len(minimize_charge_rows(mixed)), 4, msg=repr(note)
            )
            local = build_november_recurring_preview(mixed)
            self.assertEqual(len(local.items), 4, msg=repr(note))
            self.assertIn(
                Decimal("87.00"),
                [item.amount for item in local.items],
                msg=repr(note),
            )
            cloud = build_local_preview(
                mixed,
                preview_id="pa-1be2fc390d27",
                period_label="2026-11",
                query=DEFAULT_RECURRING_QUERY,
                model_destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
            )
            self.assertEqual(len(cloud.items), 4, msg=repr(note))

    def test_p3_5_display_helper_exact_key_sequence(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        expected_keys = [
            "finding_id",
            "title",
            "summary",
            "labels",
            "expression",
            "step_labels",
            "step_labels",
            "step_labels",
            "step_labels",
        ]
        rendered = render_finding_for_private_answers(finding)
        keys = [key for key, _ in rendered]
        self.assertEqual(keys, expected_keys)
        self.assertEqual(keys.count("finding_id"), 1)
        # A duplicated-first-entry helper would fail these exact assertions.
        duplicated = (rendered[0],) + rendered
        self.assertNotEqual(
            [key for key, _ in duplicated],
            expected_keys,
        )

    def test_p3_6_digit_cloud_ids_refused_on_preview_from_dict(self) -> None:
        charges = _november_charges()
        dest = ModelDestination(kind="cloud", label="Example Cloud Model")
        payload_base = build_local_preview(
            charges,
            preview_id="pa-ab12cd34ef56ab78cd90ef12ab34cd56",
            period_label="2026-11",
            query=DEFAULT_RECURRING_QUERY,
            model_destination=dest,
        ).to_dict()
        for stuffed in ("pa-12345678", "pa-20261103"):
            self.assertTrue(
                text_looks_like_account_identifier(stuffed), msg=stuffed
            )
            payload = dict(payload_base)
            payload["preview_id"] = stuffed
            with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
                preview_from_dict(payload)
            msg = str(ctx.exception).casefold()
            self.assertTrue(
                "opaque" in msg or "account" in msg, msg=msg
            )
            self.assertNotIn(stuffed.removeprefix("pa-"), str(ctx.exception))


class PrivateAnswersWorkspaceTests(unittest.TestCase):
    def test_november_preview_from_workspace_nofollow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ow-pa-") as raw:
            workspace = Path(raw)
            rel = Path("docs/onlywhen/fixtures/statements/november-charges.csv")
            dest = workspace / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(NOVEMBER.read_text(encoding="utf-8"), encoding="utf-8")
            preview = november_preview_from_workspace(
                workspace, charges_relpath=str(rel.as_posix())
            )
            self.assertEqual(len(preview.items), 3)
            self.assertEqual(
                preview.items[0].disclosure_alias, disclosure_alias_for_index(0)
            )
            self.assertEqual(tuple(preview.kept_local), DEFAULT_KEPT_LOCAL)

    def test_coverage_refusal_unchanged(self) -> None:
        status = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status.protected_session_badge)
        self.assertNotEqual(status.mode, MODE_PROTECTED)


if __name__ == "__main__":
    unittest.main()
