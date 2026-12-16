"""Server-side payment amounts. Browser-supplied credit counts are not a source of truth."""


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
