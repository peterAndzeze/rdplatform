from copy import deepcopy
from subprocess import SubprocessError

from .case_journey import model_context
from .cases import run_acceptance
from .domain import CASE_SOURCE, CASE_V2, REPOS, SAMPLE_RULE, PlatformError, activity, entity, now, text
from .models import ModelQuota, ScenarioModels
from .scenario_services.runtime import fixture_source, run_fixture


class Delivery:
    def __init__(self, git):
        self.git = git
        self.models = ScenarioModels()

    @staticmethod
    def _find(state, payload, current=True):
        run = entity(state["runs"], payload.get("run"), "交付")
        if run.get("kind") == "tracked":
            raise PlatformError("请使用真实项目交付操作")
        if current and run["status"] == "superseded":
            raise PlatformError("该轮交付已归档，请切换到当前需求版本")
        return run

    def start_delivery(self, state, payload):
        req = entity(state["requirements"], payload.get("requirement"), "需求")
        if req["active"] is None:
            raise PlatformError("请先确认需求版本")
        if not req["sample"]:
            raise PlatformError("此需求已保存。自动交付需先为项目接入执行器与验收场景")
        version = req["active"]
        if type(payload.get("version")) is not int or payload["version"] != version:
            raise PlatformError("需求版本已变化，请刷新后重新启动")
        expected = {1: CASE_SOURCE, 2: CASE_V2}.get(version)
        current = next(rev for rev in req["revisions"] if rev["number"] == version)
        if expected != current["source"]:
            raise PlatformError("当前需求已改为自定义规则，需要独立验收与执行配置")
        namespace = state["workspace"]
        key = f"req-042-v{version}"
        if key in state["runs"]:
            return state["runs"][key]
        previous = state["runs"].get("req-042-v1")
        tasks = []
        for i, repo in enumerate(REPOS, 1):
            task = {"id": f"T-0{i}", "repo": repo, "status": "ready", "change": None, "reused": False}
            if i < 3:
                if previous is not None and version == 2:
                    task.update(status="ready", change=previous["tasks"][i - 1]["change"], reused=True)
                else:
                    title = "取消事件记录首次受理时间" if i == 1 else "库存按操作标识去重释放"
                    change = self.git.change(namespace, repo, key, title + "\n", f"PR-10{i}", fixture_source(repo))
                    task.update(change=change)
            tasks.append(task)
        run = {"id": "D-042", "key": key, "requirement": req["id"], "version": version,
               "status": "ready", "tasks": tasks, "checkpoint": None, "model_history": [],
               "receipts": [], "tests": [], "release": None, "created": now()}
        state["runs"][key] = run
        activity(state, "交付已启动", f"需求 v{version} · {len(tasks)} 个仓库任务已登记", key)
        return run

    def observe_receipt(self, state, payload):
        run = self._find(state, payload, current=False)
        receipt = text(payload, "receipt", 120)
        message = text(payload, "message", 300)
        previous = next((item for item in run["receipts"] if item["id"] == receipt), None)
        if previous is None:
            run["receipts"].append({"id": receipt, "message": message, "at": now()})
            activity(state, "流水线回执已归档", f"v{run['version']} · {receipt}", run["key"])
        elif previous["message"] != message:
            raise PlatformError("同一回执标识的内容不同")
        return run

    def run_model(self, state, payload):
        run = self._find(state, payload)
        if run["version"] != 2:
            raise PlatformError("先确认包含过期券口径的 v2，再运行接力案例")
        if run["checkpoint"]:
            return run
        task = run["tasks"][2]
        change = self.git.change(state["workspace"], task["repo"], run["key"],
                                 f"营销服务按{SAMPLE_RULE}校验券的有效期，返券按操作标识去重。\n", "PR-103", fixture_source(task["repo"]))
        task.update(change=change, status="paused")
        try:
            self.models.primary()
        except ModelQuota as error:
            run["checkpoint"] = {**change, "rule": SAMPLE_RULE, "requirement_version": run["version"],
                                 "next_step": "核对原提交并完成营销侧 AC-03 验证"}
            run["model_history"].append({"model": "A", "state": "quota", "detail": str(error), "at": now()})
            run["status"] = "paused"
            activity(state, "模型 A 额度用尽", f"{change['review']} 已保存，检查点可接棒", run["key"])
        return run

    def preview_case_context(self, state, payload):
        run = self._find(state, payload)
        if not run["checkpoint"]:
            raise PlatformError("尚无可恢复检查点")
        return model_context(run["checkpoint"], payload.get("model", "B"), payload.get("used_window", 95))

    def handoff(self, state, payload):
        run = self._find(state, payload)
        context = self.preview_case_context(state, payload)
        model = context["model"]
        if len(run["model_history"]) > 1:
            return run
        task = run["tasks"][2]
        verification = self.models.resume(self.git, state["workspace"], run["checkpoint"], task["change"], context)
        task["verification"] = verification
        if not verification["passed"]:
            run["status"] = "paused"
            return run
        note = "已核对原评审提交，实际执行的营销侧 AC-03 已通过"
        run["model_history"].append({"model": model, "state": "resumed", "detail": note, "at": now(),
                                     "context": context, "review": task["change"]["review"],
                                     "commit": task["change"]["commit"]})
        run["tasks"][2]["status"] = "verified"
        run["status"] = "ready_for_tests"
        activity(state, "模型 B 接棒" if model == "B" else "模型 A 在新窗口续跑", note, run["key"])
        return run

    @staticmethod
    def _commits(run):
        return {task["repo"]: task["change"]["commit"] for task in run["tasks"]}

    def preview_case(self, state, payload):
        run = self._find(state, payload)
        if not all(task.get("change") for task in run["tasks"]):
            raise PlatformError("需要三个仓库提交才能试跑场景")
        result = next((item for item in self._acceptance(state, run) if item["id"] == payload.get("case")), None)
        if result is None:
            raise PlatformError("当前版本没有这个验收场景", 404)
        return {"result": result, "commits": self._commits(run)}

    def validate(self, state, payload):
        run = self._find(state, payload)
        if run["tests"]:
            return run
        if run["status"] != "ready_for_tests":
            raise PlatformError("接棒完成后可以执行集成验证")
        run["tests"] = self._acceptance(state, run)
        run["test_commits"] = self._commits(run)
        if all(case["passed"] for case in run["tests"]):
            run["status"] = "validated"
            for task in run["tasks"]:
                task["status"] = "verified"
        else:
            run["status"] = "validation_failed"
        activity(state, "案例联调已执行",
                 f"{sum(case['passed'] for case in run['tests'])}/{len(run['tests'])} 项通过", run["key"])
        return run

    def prepare_release(self, state, payload):
        run = self._find(state, payload)
        if run["release"] is None:
            if run["status"] != "validated":
                raise PlatformError("部署前需要通过集成验证")
            run["release"] = {"id": f"REL-042-v{run['version']}", "status": "deploying",
                              "environment": "本地案例测试环境", "flag_open": False,
                              "commits": dict(run["test_commits"]),
                              "services": {repo: {"state": "pending"} for repo in REPOS}}
            self._release_event(run["release"])
            run["status"] = "deploying"
            activity(state, "发布计划已保存", "按仓库顺序写入可复查的制品回执", run["key"])
        return run

    @staticmethod
    def _release_event(release, verification=None, *, historical=False):
        release.setdefault("history", []).append({
            "at": None if historical else now(), "status": release["status"], "flag": release["flag_open"],
            "services": deepcopy(release["services"]), "verification": verification or [],
        })

    def _install(self, state, run, index):
        change = run["tasks"][index]["change"]
        try:
            result = self.git.install(state["workspace"], run["key"], change)
        except (OSError, SubprocessError, ValueError):
            result = {"state": "failed", "commit": change["commit"], "reason": "制品写入或一致性校验失败"}
        run["release"]["services"][change["repo"]] = result
        return result["state"] == "installed"

    def deploy(self, state, payload):
        run = self._find(state, payload)
        if run["release"]["status"] != "deploying":
            return run
        if self._install(state, run, 1) and self._install(state, run, 0):
            run["release"]["services"][REPOS[2]] = {
                "state": "failed", "commit": run["tasks"][2]["change"]["commit"],
                "reason": "演示故障：营销部署未确认"
            }
        run["release"]["status"] = run["status"] = "partial"
        self._release_event(run["release"])
        activity(state, "本地发布待恢复", "已记录实际写入与失败的服务，门店入口关闭", run["key"])
        return run

    def retry_release(self, state, payload):
        run = self._find(state, payload)
        release = run["release"]
        if release is None:
            raise PlatformError("尚无可恢复发布")
        if release["status"] == "verified":
            return run
        if release["status"] not in {"partial", "validation_failed"}:
            raise PlatformError("请先执行发布，再进行恢复")
        if not release.get("history"):
            self._release_event(release, release.get("recovery_tests"), historical=True)
        release.setdefault("id", f"REL-042-v{run['version']}")
        release.setdefault("environment", "本地案例测试环境")
        release.setdefault("commits", dict(run["test_commits"]))
        release["flag_open"] = False
        for index in (1, 0, 2):
            if not self._install(state, run, index):
                release["status"] = run["status"] = "partial"
                self._release_event(release)
                activity(state, "发布恢复遇到阻塞", run["tasks"][index]["repo"], run["key"])
                return run
        try:
            recovery_tests = self._acceptance(state, run, deployed=True)
        except (OSError, SubprocessError, ValueError):
            release["status"], run["status"] = "validation_failed", "partial"
            self._release_event(release)
            activity(state, "发布制品校验失败", "请检查部署目录与验收提交的一致性", run["key"])
            return run
        release["recovery_tests"] = recovery_tests
        if all(test["passed"] for test in recovery_tests):
            release.update(status="verified", flag_open=True, verified_at=now())
            run["status"] = "released"
        else:
            release["status"] = "validation_failed"
            run["status"] = "partial"
        self._release_event(release, recovery_tests)
        activity(state, "本地发布复验完成", "三项制品回执和场景结果已记录", run["key"])
        return run

    def _acceptance(self, state, run, deployed=False):
        services = {}
        for task in run["tasks"]:
            repo = task["repo"]
            if deployed:
                code = self.git.read_install(state["workspace"], run["key"], task["change"])
            else:
                code = self.git.read(state["workspace"], repo, task["change"]["commit"], "service.py")
            services[repo] = run_fixture(repo, code)
        return run_acceptance(services)
