def settle(event, operation, seen):
    if operation in seen:
        return None
    seen.add(operation)
    if event["closed"]:
        return "returned" if event["accepted_at"] < event["coupon_expires_at"] else "expired"
    return None
