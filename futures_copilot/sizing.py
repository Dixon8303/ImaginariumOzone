"""Stop distance, reward-to-risk and contract size.

The plan's formula, exactly:

    Contracts = floor(Max_Dollar_Risk / (Stop_Distance_Points * Point_Value))

All of it in whole ticks and whole cents.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Optional

from .config import MIN_REWARD_TO_RISK, Instrument


def favour(direction: str, ticks: int) -> int:
    """Map a price onto an axis where the trade wants the number to go UP.

    A long reads prices as they are; a short reads them negated. Every rule can
    then be written once: the stop is below the entry, the target above it.
    """
    return ticks if direction == "long" else -ticks


@dataclass(frozen=True)
class Sizing:
    instrument: str
    direction: str
    entry: int
    stop: int
    target: Optional[int]
    stop_ticks: int
    reward_ticks: Optional[int]
    risk_per_contract_cents: int
    cost_in_risk_cents: int  # per contract; zero unless sizing includes costs
    contracts: int
    total_risk_cents: int

    @property
    def reward_to_risk(self) -> Optional[Fraction]:
        if self.reward_ticks is None:
            return None
        return Fraction(self.reward_ticks, self.stop_ticks)

    @property
    def meets_minimum(self) -> Optional[bool]:
        if self.reward_ticks is None:
            return None
        return self.reward_ticks >= MIN_REWARD_TO_RISK * self.stop_ticks

    def level(self, multiple: int) -> int:
        """The price, in ticks, where the trade is `multiple` R in profit."""
        sign = 1 if self.direction == "long" else -1
        return self.entry + sign * multiple * self.stop_ticks


def compute(inst: Instrument, direction: str, entry: int, stop: int, target: Optional[int],
            max_risk_cents: Optional[int], *, cost_in_risk_cents: int = 0) -> Sizing:
    """Size a trade. Raises ValueError when the stop is not on the losing side
    of the entry."""
    stop_ticks = favour(direction, entry) - favour(direction, stop)
    if stop_ticks <= 0:
        side = "below" if direction == "long" else "above"
        raise ValueError(f"the stop must be {side} the entry for a {direction}")
    reward_ticks = None
    if target is not None:
        reward_ticks = favour(direction, target) - favour(direction, entry)
    risk_per_contract = stop_ticks * inst.tick_value_cents
    contracts = 0
    if max_risk_cents and max_risk_cents > 0:
        contracts = max_risk_cents // (risk_per_contract + cost_in_risk_cents)
    return Sizing(
        instrument=inst.symbol,
        direction=direction,
        entry=entry,
        stop=stop,
        target=target,
        stop_ticks=stop_ticks,
        reward_ticks=reward_ticks,
        risk_per_contract_cents=risk_per_contract,
        cost_in_risk_cents=cost_in_risk_cents,
        contracts=contracts,
        total_risk_cents=contracts * risk_per_contract,
    )


@dataclass(frozen=True)
class CostEstimate:
    """What one contract is expected to cost, from the calibration settings.

    The entry is a stop order and a losing exit is a stop order, so both slip.
    A winning exit at the target is a limit order and does not.
    """

    win_cents: int
    loss_cents: int
    risk_per_contract_cents: int
    reward_per_contract_cents: Optional[int]

    @property
    def share_of_r(self) -> Fraction:
        return Fraction(self.loss_cents, self.risk_per_contract_cents)

    @property
    def net_reward_to_risk(self) -> Optional[Fraction]:
        if self.reward_per_contract_cents is None:
            return None
        return Fraction(
            self.reward_per_contract_cents - self.win_cents,
            self.risk_per_contract_cents + self.loss_cents,
        )


def round_trip_cost_cents(inst: Instrument, commission_side_cents: int, slippage_ticks: int,
                          stop_fills: int) -> int:
    return 2 * commission_side_cents + stop_fills * slippage_ticks * inst.tick_value_cents


def estimate_costs(inst: Instrument, sizing: Sizing, commission_side_cents: int,
                   slippage_ticks: int) -> CostEstimate:
    reward = None
    if sizing.reward_ticks is not None:
        reward = sizing.reward_ticks * inst.tick_value_cents
    return CostEstimate(
        win_cents=round_trip_cost_cents(inst, commission_side_cents, slippage_ticks, 1),
        loss_cents=round_trip_cost_cents(inst, commission_side_cents, slippage_ticks, 2),
        risk_per_contract_cents=sizing.risk_per_contract_cents,
        reward_per_contract_cents=reward,
    )
