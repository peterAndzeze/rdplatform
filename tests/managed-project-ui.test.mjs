import assert from "node:assert/strict";
import test from "node:test";
import * as design from "../web/requirement-design.js";

const managed = {mode: "new", delivery_repositories_accessible: true, repos: [
  {name: "orders", binding_status: "托管 Git 已绑定"},
  {name: "stock", binding_status: "托管 Git 已绑定"},
]};

test("the managed project can deliver without an administrator's workspace aliases", () => {
  assert.deepEqual(design.projectDeliverySetup(managed, []), {ready: true, message: ""});
  assert.deepEqual(design.projectDeliverySetup(managed, [], ["stock"]), {ready: true, message: ""});
});

test("a different project repository with the same alias never satisfies a missing managed binding", () => {
  const project = {...managed, repos: [managed.repos[0], {name: "stock", binding_status: "托管 Git 待修复"}]};
  const setup = design.projectDeliverySetup(project, ["orders", "stock"]);
  assert.equal(setup.ready, false);
  assert.match(setup.message, /stock/);
  assert.equal(design.projectDeliverySetup(project, ["orders", "stock"], ["orders"]).ready, true);
  assert.equal(design.projectDeliverySetup(project, [], ["outside"]).ready, false);
  assert.equal(design.projectDeliverySetup(project, [], []).ready, false);
});

test("the backend's complete repository access requirement applies to existing and managed projects", () => {
  const partial = {...managed, delivery_repositories_accessible: false, repos: [managed.repos[0]]};
  const setup = design.projectDeliverySetup(partial, [], ["orders"]);
  assert.equal(setup.ready, false);
  assert.match(setup.message, /全部仓库/);
  assert.equal(design.projectDeliverySetup({...partial, mode: "existing"}, ["orders"]).ready, false);
});

test("existing repository start behavior remains compatible with registered legacy aliases", () => {
  const existing = {mode: "existing", repos: [{name: "legacy-orders"}]};
  assert.equal(design.projectDeliverySetup(existing, ["legacy-orders"]).ready, true);
  assert.equal(design.projectDeliverySetup(existing, []).ready, false);
  existing.repos[0].binding_status = "Git 来源已变化";
  const changed = design.projectDeliverySetup(existing, ["legacy-orders"]);
  assert.equal(changed.ready, false);
  assert.match(changed.message, /legacy-orders/);
});
