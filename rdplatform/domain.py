import re
from dataclasses import dataclass
from datetime import UTC, datetime


REPOS = ("store-order", "stock-service", "promotion-service")
CASE_SOURCE = """# 业务规则
允许门店对已占库存、尚未履约的订单按行取消。部分取消保留原券绑定，最后一件取消时返券。
## 验收
订单、库存、营销确认操作最终状态。库存只释放已取消数量。"""
CASE_V2 = """# 业务规则
允许门店对已占库存、尚未履约的订单按行取消。部分取消保留原券绑定。
最后一件取消时以首次受理时间判断券有效期。有有效券时返还一次，过期券关闭绑定。
## 验收
AC-01 部分取消；AC-02 有效券返还；AC-03 过期券；AC-04 重复与冲突；AC-05 履约约束；AC-06 延迟与乱序。"""
SAMPLE_RULE = "首次受理时间"
DEFAULT_EMPLOYEES = (
    {"name": "需求分析员", "role": "产品", "soul": "保留规则出处，歧义及时澄清", "skill": "需求归类与版本对照"},
    {"name": "业务开发工程师", "role": "业务系统开发", "soul": "绑定实际代码证据，交接前核对副作用", "skill": "跨仓影响与 Git 变更"},
    {"name": "交付工程师", "role": "研发", "soul": "以环境回执与版本组合确认发布结果", "skill": "多仓联调与发布恢复"},
    {"name": "测试工程师", "role": "测试", "soul": "以独立用例验证规则，标明证据边界", "skill": "业务验收与对账探索"},
)


class PlatformError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Actor:
    name: str
    workspace: str
    role: str
    principal: str | None = None

    @property
    def identity(self):
        return self.principal or self.name


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def text(payload, key, maximum=20_000):
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PlatformError(f"请提供有效字段 {key}，长度上限 {maximum}", 400)
    return value.strip()


def revision(number, source, filename="", status="draft"):
    parts = [{"title": "原始内容", "lines": []}]
    for line in source.splitlines():
        heading = re.fullmatch(r"\s*#{1,6}\s+(.+)", line)
        if heading:
            parts.append({"title": heading[1].strip(), "lines": []})
        elif line.strip():
            parts[-1]["lines"].append(line)
    sections = [
        {"title": part["title"], "body": "\n".join(part["lines"])}
        for part in parts if part["lines"]
    ]
    return {"number": number, "source": source, "filename": filename, "sections": sections,
            "status": status, "created": now()}


def project(name, mode, repos, identifier, evidence=""):
    return {"id": identifier, "name": name, "mode": mode,
            "repos": [{"name": repo, "baseline": evidence, "branch": "main"} for repo in repos]}


def seed(workspace):
    state = {"workspace": workspace, "projects": {}, "requirements": {}, "runs": {},
             "activity": [], "agents": [], "evolution": None, "auto_promote": False,
             "template": {"version": 1, "global": "联调确认接口契约与用例结果",
                          "override": None, "effective": "联调确认接口契约与用例结果",
                          "conflict": False, "history": []}}
    if workspace == "store-demo":
        state["projects"]["P-01"] = project("门店订单", "existing", REPOS, "P-01", "托管案例仓库")
        state["requirements"]["REQ-042"] = {
            "id": "REQ-042", "project": "P-01", "title": "门店订单部分取消",
            "active": 1, "sample": True,
            "revisions": [revision(1, CASE_SOURCE, "门店订单部分取消.md", "confirmed")],
        }
        state["agents"] = [dict(employee) for employee in DEFAULT_EMPLOYEES]
    return state


def activity(state, title, detail, target="", *, actor=None):
    event = {"title": title, "detail": detail, "target": target, "at": now()}
    if actor is not None:
        event["actor"] = {"id": actor.identity, "name": actor.name, "role": actor.role}
    state["activity"].append(event)
    if len(state["activity"]) > 300:
        state["activity"] = state["activity"][-300:]


def entity(mapping, key, label):
    if not isinstance(key, str) or key not in mapping:
        raise PlatformError(f"{label}不存在或超出当前范围", 404)
    return mapping[key]
