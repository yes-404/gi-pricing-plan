"""A `separate_model` peril's cost on `Decimal` (FR-189).

`separate_model_cost` is the base part plus the excess model's rate per unit of exposure times
the quote's exposure, the exposure a required keyword argument with no default. It is checked
against hand values with no tolerance.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from pricing_core.rating.runtime import separate_model_cost

#: R-6's stubbed component predictions: frequency 8/7, capped severity 400, excess per unit 800/7.
FREQUENCY = Decimal(8) / Decimal(7)
CAPPED_SEVERITY = Decimal(400)
EXCESS_RATE = Decimal(800) / Decimal(7)


@pytest.mark.req("FR-189", "FR-188")
def test_a_separate_model_perils_cost_is_base_plus_the_excess_rate_times_exposure() -> None:
    """R-6: 8/7·400 + 800/7·1 = 4000/7. The base is frequency times the capped severity, with
    no restoration loading: the excess model replaces the restoration."""
    cost = separate_model_cost(
        FREQUENCY * CAPPED_SEVERITY, EXCESS_RATE, exposure=Decimal(1)
    )
    assert cost == FREQUENCY * CAPPED_SEVERITY + EXCESS_RATE
    assert abs(Fraction(cost) - Fraction(4000, 7)) < Fraction(1, 10**20)


@pytest.mark.req("FR-189")
def test_the_excess_term_is_a_rate_per_unit_of_exposure() -> None:
    """Exposure 0.5: 8/7·400 + 800/7·0.5. The per-unit reading (the excess added once, whatever
    the exposure) is the plant, and must not be the answer."""
    cost = separate_model_cost(
        FREQUENCY * CAPPED_SEVERITY, EXCESS_RATE, exposure=Decimal("0.5")
    )
    assert cost == FREQUENCY * CAPPED_SEVERITY + EXCESS_RATE * Decimal("0.5")
    assert cost != FREQUENCY * CAPPED_SEVERITY + EXCESS_RATE


@pytest.mark.req("FR-189")
def test_no_clamp_is_applied_to_the_excess_term() -> None:
    """D2: an excess rate far above any layer's top is returned unchanged."""
    cost = separate_model_cost(Decimal(0), Decimal(10**9), exposure=Decimal(1))
    assert cost == Decimal(10**9)


def test_the_exposure_has_no_default() -> None:
    """No caller prices the excess term without stating the quote's exposure."""
    with pytest.raises(TypeError):
        separate_model_cost(Decimal(1), Decimal(1))  # type: ignore[call-arg]
