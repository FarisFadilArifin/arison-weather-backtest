"""Price-capped add-ons to existing single- and two-leg positions."""

from dataclasses import dataclass, field

from .model import LOT, ONE, ZERO, D, Intent, costs, walk

MAX_SIZE_MULTIPLE = 5
MIN_BUY_NOTIONAL = ONE


@dataclass
class SliceLeg:
    base_shares: D
    unit_cost: D
    worst_base_price: D
    added: D = ZERO

    @property
    def size_multiple(self):
        return ONE + self.added / self.base_shares

    @property
    def remaining(self):
        return (MAX_SIZE_MULTIPLE - 1) * self.base_shares - self.added


@dataclass
class SlicedEntry:
    legs: dict[str, SliceLeg] = field(default_factory=dict)
    consumed: dict[str, dict[D, D]] = field(default_factory=dict)

    def note_fill(self, asset, fill, *, add_on):
        shares, levels, paid = fill
        if add_on:
            self.legs[asset].added += shares
        else:
            self.legs[asset] = SliceLeg(shares, sum(paid) / shares, levels[-1][0])
        used = self.consumed.setdefault(asset, {})
        for price, qty in levels:
            used[price] = used.get(price, ZERO) + qty

    def observe(self, book):
        used = self.consumed.get(book.asset)
        if not used or book.asks is None:
            return
        # An unchanged level offers no new capacity. An observed decrease removes
        # untaken liquidity first. A subsequent increase can then be consumed.
        highest = max(used)
        visible = {}
        for price, size in book.asks:
            if price > highest:
                break
            if price in used:
                visible[price] = min(used[price], size)
        self.consumed[book.asset] = visible

    def available(self, book, limit):
        used = self.consumed.get(book.asset, {})
        for price, size in book.asks:
            if price > limit:
                break
            remaining = size - used.get(price, ZERO)
            if remaining > ZERO:
                yield price, remaining

    def quote(self, token, book, slowest):
        leg = self.legs[token.asset]
        lead = leg.size_multiple - slowest
        if lead >= ONE:
            return None
        # Usually take up to one baseline-sized clip. Allow a larger clip only
        # to clear the minimum buy value, and keep the lead below two clips.
        maximum = min(leg.remaining, (2 - lead) * leg.base_shares)
        if maximum < token.terms.minimum:
            return None
        preferred = (ONE - lead) * leg.base_shares
        # The original worst price on each leg preserves the original combined cap.
        # The actual fee-inclusive cost check below can be tighter.
        limit = min(leg.worst_base_price, leg.unit_cost)
        affordable = []
        shares = ZERO
        for price, size in self.available(book, limit):
            shares += min(maximum - shares, size)
            affordable.append((price, size))
            if shares >= maximum:
                break
        minimum_levels = walk(affordable, budget=MIN_BUY_NOTIONAL)
        if not minimum_levels:
            return None
        minimum = max(token.terms.minimum, sum(qty for _, qty in minimum_levels))
        minimum = minimum.quantize(LOT, rounding="ROUND_CEILING")
        target = max(minimum, preferred)
        while affordable and shares >= minimum:
            qty = min(shares, target).quantize(LOT, rounding="ROUND_FLOOR")
            if qty < minimum:
                break
            levels = walk(affordable, shares=qty)
            worst = levels[-1][0]
            notional, fee = costs(levels, token.terms.fee_rate)
            paid = notional + fee
            maximum_cost = sum(costs(((worst, qty),), token.terms.fee_rate))
            if (
                worst % token.terms.tick == ZERO
                and notional >= MIN_BUY_NOTIONAL
                and max(paid, maximum_cost) <= leg.unit_cost * qty
            ):
                return Intent(token, qty, worst, notional, leg.unit_cost * qty, paid)
            affordable.pop()
            shares = min(maximum, sum((size for _, size in affordable), ZERO))
        return None

    def execute(self, intent, book):
        levels = walk(self.available(book, intent.price), shares=intent.shares)
        if not levels:
            return None
        paid = costs(levels, intent.token.terms.fee_rate)
        if sum(paid) > intent.reserve:
            return None
        return intent.shares, levels, paid


def slice_summary(packages, fills):
    positions = [p.slices for p in packages if p.adding()]
    pairs = [position for position in positions if len(position.legs) == 2]
    add_ons = [row for row in fills if row["entry_stage"] == "add_on"]
    legs = [leg for position in positions for leg in position.legs.values()]
    return {
        "eligible_positions": len(positions),
        "eligible_pairs": len(pairs),
        "days_with_add_ons": sum(
            any(leg.added > ZERO for leg in position.legs.values()) for position in positions
        ),
        "positions_at_least_2x": sum(
            all(leg.size_multiple >= 2 for leg in position.legs.values()) for position in positions
        ),
        "pairs_at_least_2x": sum(
            all(leg.size_multiple >= 2 for leg in pair.legs.values()) for pair in pairs
        ),
        "pairs_with_only_one_leg_scaled": sum(
            sum(leg.added > ZERO for leg in pair.legs.values()) == 1 for pair in pairs
        ),
        "mean_leg_size_multiple": sum((leg.size_multiple for leg in legs), ZERO) / len(legs)
        if legs
        else None,
        "mean_fraction_of_add_on_share_target": sum(
            (leg.added / ((MAX_SIZE_MULTIPLE - 1) * leg.base_shares) for leg in legs), ZERO
        )
        / len(legs)
        if legs
        else None,
        "add_on_buys": len(add_ons),
        "add_on_resolved_pnl": sum((row["net"] for row in add_ons if row["net"] is not None), ZERO),
    }
