from pathlib import Path

from . import orders, promotion, stock


_SERVICES = {
    "store-order": (orders, "cancel"),
    "stock-service": (stock, "release"),
    "promotion-service": (promotion, "settle"),
}


def fixture_source(repo):
    return Path(_SERVICES[repo][0].__file__).read_text(encoding="utf-8")


def run_fixture(repo, source):
    """Run only matching code shipped with this local acceptance scenario."""
    if source != fixture_source(repo):
        raise ValueError(f"{repo} 的制品与可信案例版本不同")
    namespace = {"__builtins__": {"any": any, "dict": dict, "int": int, "sum": sum, "type": type}}
    exec(compile(source, f"<local fixture {repo}>", "exec"), namespace)
    return namespace[_SERVICES[repo][1]]


DEFAULT = {
    "store-order": orders.cancel,
    "stock-service": stock.release,
    "promotion-service": promotion.settle,
}
