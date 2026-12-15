"""In-process provider used for the isolated receipt compatibility exercise."""
BATCH_LIMIT = 7


class Router:
    def __init__(self):
        self.routes = {}

    def get(self, path, **params):
        if params:
            return self.routes[path](**params)

        def register(handler):
            self.routes[path] = handler
            return handler
        return register


router = Router()


@router.get("/api/receipts")
def receipts(limit):
    if type(limit) is not int or not 1 <= limit <= BATCH_LIMIT:
        raise ValueError("invalid receipt batch")
    return [{"id": i + 1} for i in range(limit)]
