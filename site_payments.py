"""Server-side payment amounts. Browser-supplied credit counts are not a source of truth."""

# Prices shown by the studio and cabinet. A captured payment of one of these
# amounts keeps these credits even if the live map no longer lists it.
PUBLIC_PACKS = {250.0: 250, 500.0: 525, 1000.0: 1060, 2500.0: 2750}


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
    if amount not in packages:
        return None
    credits = int(packages[amount])
    return credits if credits > 0 else None


def credits_for_captured_payment(amount, packages, metadata, *, gift=False, gift_nominals=None,
                                 vip_amount=None, vip_credits=None, historical=None):
    """Current server map wins. A missing amount can still match a known public price."""
    current = package_credits(
        amount, packages, gift=gift, gift_nominals=gift_nominals,
        vip_amount=vip_amount, vip_credits=vip_credits)
    if current is not None:
        return current
    if gift:
        return None
    try:
        paid = round(float(amount), 2)
        claimed = int((metadata or {}).get("credits"))
    except (TypeError, ValueError):
        return None
    expected = (PUBLIC_PACKS if historical is None else historical).get(paid)
    if expected is None or claimed != int(expected):
        return None
    return int(expected)


def package_differences(packages, public=None):
    """Amounts whose configured credits differ from the public price list."""
    public = PUBLIC_PACKS if public is None else public
    packages = packages or {}
    return sorted(amount for amount, credits in public.items() if packages.get(amount) != credits)
