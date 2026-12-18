"""Run the same worker on independent hosts, with no shared application files."""
import time

from .domain import PlatformError


def process(stream, provider, key, node, *, authorize, idle_ms=30_000, block_ms=1000, attempts=8):
    """Consume one entry. Leave ambiguous outcomes pending for automatic takeover.

    Only transport errors are retried. The provider owns durable idempotency.
    A mismatch or a revoked grant must never be resolved by ACKing the entry.
    """
    if (stream.stream != key.stream or provider.scope != key.scope
            or type(attempts) is not int or not 1 <= attempts <= 100):
        raise PlatformError("外部接口或消费范围不符")

    def check():
        if authorize() is not True:
            raise PlatformError("当前节点没有处理这批消息的权限", 403)

    delivery = None
    ack_uncertain = False
    for n in range(attempts):
        check()
        try:
            if delivery is None:
                delivery = stream.claim(node, idle_ms) or stream.read(node, block_ms)
                if not delivery:
                    return None
            entry, body = delivery
            args = key.open(body)
            check()
            applied = provider.apply(*args, authorize=authorize)
            check()
            verified = provider.reconcile(*args, authorize=authorize)
            if (verified.get("reconciled") is not True or applied.get("reconciled") is not True
                    or verified["digest"] != applied["digest"] or verified["rows"] != applied["rows"]):
                raise PlatformError("逐笔对账不一致，保留待确认消息")
            check()
            try:
                confirmed = stream.ack(entry)
            except OSError:
                ack_uncertain = True
                raise
            if not confirmed and not (ack_uncertain and stream.acknowledged(entry, body)):
                raise PlatformError("未取得本次确认回执，请重新核对消费组")
            return dict(entry=entry, id=body["id"], operation=body["operation"], result=verified,
                        writes=applied["writes"], retries=n, provider_retries=applied["retries"] + verified["retries"])
        except (OSError, PlatformError) as exc:
            if isinstance(exc, PlatformError) and exc.status != 503:
                raise
            if n + 1 == attempts:
                raise
            time.sleep(min(0.1 * 2**n, 1.0))
