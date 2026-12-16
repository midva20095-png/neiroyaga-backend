"""Server-side payment amounts. Browser-supplied credit counts are not a source of truth."""
from typing import NamedTuple

# Prices shown by the studio and cabinet. A captured payment of one of these
# amounts keeps these credits even if the live map no longer lists it.
PUBLIC_PACKS = {250.0: 250, 500.0: 525, 1000.0: 1060, 2500.0: 2750}


class CaptureDecision(NamedTuple):
    action: str
    credits: int | None
    reason: str


def package_credits(amount, packages, *, gift=False, gift_nominals=None, vip_amount=None, vip_credits=None):
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    if gift:
        nominals = gift_nominals or {}
        if int(amount) != amount or int(amount) not in nominals:
            return None
        return int(nominals[int(amount)])
    if vip_amount is not None and amount == float(vip_amount):
        return int(vip_credits)
    packages = packages or {}
    if amount in packages:
        credits = int(packages[amount])
        return credits if credits > 0 else None
    if amount in PUBLIC_PACKS:
        return int(PUBLIC_PACKS[amount])
    return None


def _paid_amount(amount):
    try:
        paid = round(float(amount), 2)
    except (TypeError, ValueError):
        return None
    return paid if paid > 0 else None


def _lookup_credits(mapping, paid):
    if not mapping or paid is None:
        return None
    if paid in mapping:
        value = mapping[paid]
    else:
        value = None
        for key, item in mapping.items():
            try:
                if round(float(key), 2) == paid:
                    value = item
                    break
            except (TypeError, ValueError):
                continue
    try:
        credits = int(value)
    except (TypeError, ValueError):
        return None
    return credits if credits > 0 else None


def _agreed_credits(metadata):
    try:
        credits = int((metadata or {}).get("credits"))
    except (TypeError, ValueError):
        return None
    return credits if credits > 0 else None


def resolve_captured_payment(amount, packages, metadata, *, gift=False, gift_nominals=None,
                             vip_amount=None, vip_credits=None, historical=None):
    """Credits for a captured payment.

    A count agreed at checkout is kept when it still matches the live map or
    the public price list. A stored count that matches neither is ignored:
    the paid amount is credited at the current server price, then the public
    price. Only an amount with no server price is a dispute. The caller stores
    that dispute and does not change the balance.
    """
    paid = _paid_amount(amount)
    agreed = _agreed_credits(metadata)
    if paid is None:
        return CaptureDecision("dispute", agreed, "amount")
    if gift:
        nominals = gift_nominals or {}
        nominal = nominals.get(int(paid)) if int(paid) == paid else None
        if nominal and (agreed is None or agreed == int(nominal)):
            return CaptureDecision("credit", int(nominal), "gift")
        return CaptureDecision("dispute", agreed, "gift-mismatch")
    if vip_amount is not None and paid == float(vip_amount):
        expected = _lookup_credits({float(vip_amount): vip_credits}, paid)
        if expected and (agreed is None or agreed == expected):
            return CaptureDecision("credit", expected, "vip")
        return CaptureDecision("dispute", agreed, "vip-mismatch")
    legitimate = set()
    current = _lookup_credits(packages, paid)
    past = _lookup_credits(PUBLIC_PACKS if historical is None else historical, paid)
    if current:
        legitimate.add(current)
    if past:
        legitimate.add(past)
    if agreed is not None and agreed in legitimate:
        return CaptureDecision("credit", agreed, "agreed")
    if current:
        return CaptureDecision("credit", current, "server-map")
    if past:
        return CaptureDecision("credit", past, "public-price")
    return CaptureDecision("dispute", agreed, "tariff-mismatch")


def credits_for_captured_payment(amount, packages, metadata, *, gift=False, gift_nominals=None,
                                 vip_amount=None, vip_credits=None, historical=None):
    """Credit count for a captured payment, or None when it must be recorded as a dispute."""
    decision = resolve_captured_payment(
        amount, packages, metadata, gift=gift, gift_nominals=gift_nominals,
        vip_amount=vip_amount, vip_credits=vip_credits, historical=historical)
    if decision.action != "credit":
        return None
    return decision.credits


def package_differences(packages, public=None):
    """Amounts whose configured credits differ from the public price list."""
    public = PUBLIC_PACKS if public is None else public
    packages = packages or {}
    return sorted(amount for amount, credits in public.items() if packages.get(amount) != credits)
