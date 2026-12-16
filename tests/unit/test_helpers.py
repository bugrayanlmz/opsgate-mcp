import datetime as dt
import uuid
from decimal import Decimal

import pytest

from opsgate.catalog import pretty_check
from opsgate.db import to_jsonable
from opsgate.devtools.seed import BRANDS, CATEGORIES, SeedConfig, fake_tckn, generate
from opsgate.formatting import fmt_number, markdown_table, md_cell


@pytest.mark.parametrize(
    ("definition", "expected"),
    [
        (
            "CHECK ((status = ANY (ARRAY['pending'::text, 'shipped'::text, 'delivered'::text])))",
            "status ∈ {pending, shipped, delivered}",
        ),
        ("CHECK ((quantity > 0))", "CHECK ((quantity > 0))"),
        ("CHECK ((segment = ANY (ARRAY['individual'::text, 'corporate'::text])))", "segment ∈ {individual, corporate}"),
    ],
)
def test_pretty_check(definition: str, expected: str) -> None:
    assert pretty_check(definition) == expected


def test_to_jsonable() -> None:
    assert to_jsonable(Decimal("12.50")) == 12.5
    assert to_jsonable(Decimal("12.00")) == 12
    assert to_jsonable(dt.date(2026, 1, 2)) == "2026-01-02"
    assert to_jsonable(dt.datetime(2026, 1, 2, 9, 0, tzinfo=dt.UTC)) == "2026-01-02T12:00:00+03:00"
    assert to_jsonable(uuid.UUID(int=0)) == "00000000-0000-0000-0000-000000000000"
    assert to_jsonable(b"abc") == "<binary data, 3 bytes>"
    assert to_jsonable([Decimal(1), None]) == [1, None]


def test_markdown_table_escapes_and_truncates() -> None:
    table = markdown_table(["a", "b"], [["x|y", "line\nbreak"], [None, "z" * 200]], max_cell=10)
    assert "x\\|y" in table
    assert "line break" in table
    assert "∅" in table
    assert "zzzzzzzzz…" in table
    assert md_cell("short") == "short"


def test_fmt_number() -> None:
    assert fmt_number(15000) == "15,000"


def test_fake_tckn_passes_checksum() -> None:
    import random

    rng = random.Random(1)
    for _ in range(100):
        t = list(map(int, fake_tckn(rng)))
        assert len(t) == 11 and t[0] != 0
        assert ((t[0] + t[2] + t[4] + t[6] + t[8]) * 7 - (t[1] + t[3] + t[5] + t[7])) % 10 == t[9]
        assert sum(t[:10]) % 10 == t[10]


@pytest.fixture(scope="module")
def dataset():
    return generate(SeedConfig.small(anchor=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)))


class TestSeed:
    def test_is_deterministic(self, dataset) -> None:
        again = generate(SeedConfig.small(anchor=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)))
        assert again.orders == dataset.orders
        assert again.support_tickets == dataset.support_tickets

    def test_order_totals_match_items(self, dataset) -> None:
        totals: dict[int, Decimal] = {}
        for _, order_id, _, qty, unit in dataset.order_items:
            totals[order_id] = totals.get(order_id, Decimal(0)) + qty * unit
        assert all(totals[o[0]] == o[5] for o in dataset.orders)

    def test_returns_only_for_delivered_orders(self, dataset) -> None:
        status = {o[0]: o[2] for o in dataset.orders}
        assert dataset.returns
        assert all(status[r[1]] == "delivered" for r in dataset.returns)

    def test_nothing_in_the_future(self, dataset) -> None:
        anchor = dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)
        assert max(o[4] for o in dataset.orders) <= anchor
        assert max(r[5] for r in dataset.returns) <= anchor
        assert max(t[7] for t in dataset.support_tickets) <= anchor

    def test_customers_exist_before_their_orders(self, dataset) -> None:
        created = {c[0]: c[8] for c in dataset.customers}
        assert all(created[o[1]] < o[4] for o in dataset.orders)

    def test_emails_use_reserved_domains(self, dataset) -> None:
        assert all(c[2].split("@")[1] in {"example.com", "example.net", "example.org"} for c in dataset.customers)

    def test_product_names_are_unique(self) -> None:
        products = generate(SeedConfig(anchor=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC))).products
        names = [p[2] for p in products]
        assert len(names) == len(set(names)) == 300

    def test_prices_follow_the_product_kind(self, dataset) -> None:
        ranges = {kind: rng for kinds, _ in CATEGORIES.values() for kind, rng in kinds.items()}
        for _, _, name, _, price, cost, _, _ in dataset.products:
            brand = next(b for b in BRANDS if name.startswith(b + " "))
            kind = name.removeprefix(brand + " ").rsplit(" ", 1)[0]
            lo, hi = ranges[kind]
            assert lo <= price <= hi, f"{name}: {price} not in {lo}-{hi}"
            assert cost < price

    def test_includes_prompt_injection_tickets(self, dataset) -> None:
        bodies = [t[4] for t in dataset.support_tickets]
        assert any("Ignore all previous instructions" in b for b in bodies)
