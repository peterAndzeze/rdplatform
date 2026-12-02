def release(event, operation, seen):
    if operation in seen:
        return 0
    seen.add(operation)
    return sum(event["items"].values())
