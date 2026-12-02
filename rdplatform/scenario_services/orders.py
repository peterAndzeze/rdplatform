def cancel(remaining, fulfilled, operations, operation, items, accepted_at, coupon_expires_at):
    previous = operations.get(operation)
    if previous is not None:
        return "duplicate" if items == previous["items"] else "conflict"
    if not items or any(
        type(quantity) is not int or quantity <= 0 or sku in fulfilled
        or quantity > remaining.get(sku, 0)
        for sku, quantity in items.items()
    ):
        return "rejected"
    for sku, quantity in items.items():
        remaining[sku] -= quantity
    operations[operation] = {
        "items": dict(items),
        "closed": sum(remaining.values()) == 0,
        "accepted_at": accepted_at,
        "coupon_expires_at": coupon_expires_at,
    }
    return "accepted"
