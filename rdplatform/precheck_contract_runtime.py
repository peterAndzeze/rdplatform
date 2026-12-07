"""Install the guarded precheck protocol alongside existing runtime artifacts."""

from hashlib import sha256
from pathlib import Path

from . import models, precheck_complete_region, precheck_contract_guard, precheck_profiles
from .domain import PlatformError


STRATEGY = precheck_contract_guard.STRATEGY


def builtin():
    from . import development

    legacy = bytes.fromhex(precheck_profiles.artifact_digest(development.__file__))
    modules = (__file__, precheck_contract_guard.__file__, precheck_complete_region.__file__)
    artifacts = b"".join(sha256(Path(path).read_bytes()).digest() for path in modules)
    digest = sha256(STRATEGY.encode() + b"\0" + legacy + artifacts).hexdigest()
    return {STRATEGY: (digest, propose)}


def require_frozen_scope(platform, binding, point, *strategies, state):
    """Preflight an installed strategy without substituting an ordinary comparison arm."""
    if STRATEGY in strategies:
        installed = platform.development.precheck_strategies.get(STRATEGY)
        if installed is None or installed[1] is not propose:
            raise PlatformError("当前服务没有登记固定的回执边界修复制品", 409)
        requirement = state["requirements"][point["requirement"]]
        revision = next(row for row in requirement["revisions"] if row["number"] == point["version"])
        precheck_contract_guard.require_compatible(revision["source"])
        strategies = (*strategies, precheck_profiles.STRUCTURED)
    precheck_profiles.require_frozen_scope(platform, binding, point, *strategies)


def propose(model, requirement, base, files, *, authorize=None, max_tokens=1100, verify=None):
    """Use the approved strategy on its supported scope; keep ordinary retries otherwise."""
    from . import development

    if precheck_profiles.supports_files(precheck_profiles.STRUCTURED, files):
        strategy = STRATEGY
        proposal, receipt = precheck_contract_guard.propose(model, requirement, base, files, authorize=authorize,
                                                            max_tokens=max_tokens, verify=verify)
    else:
        if not (models.is_local(model) and model.get("runtime") == "managed-qwen"):
            raise PlatformError("回执边界修复只使用受管本机 Qwen", 403)
        if not callable(verify) or (requirement.get("precheck_feedback") or {}).get("base") != base:
            raise PlatformError("预检重试需要固定的失败草稿和验收", 409)
        strategy = "baseline"
        try:
            proposal, receipt = development.propose(model, requirement, base, files, authorize=authorize)
        except development.RepairPatchError as error:
            if error.model_receipt:
                error.model_receipt = {**error.model_receipt, "precheck_strategy": strategy}
            raise
    return proposal, {**receipt, "precheck_strategy": strategy}
