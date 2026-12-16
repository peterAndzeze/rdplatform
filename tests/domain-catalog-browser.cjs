// Opt in to the two-session order-board journey with a domain, two systems,
// independent classification history, local Qwen, a delivery and a later edit.
// Run with the same local-only environment as document-collaboration-browser.cjs.
const assert = require("node:assert/strict");
const catalog = page => page.locator(".catalog-dialog");
const form = (page,name) => catalog(page).locator('[data-catalog-form="'+name+'"]');
const field = (parent,name) => parent.locator('[name="'+name+'"]');
const submit = parent => parent.locator("button[type=submit]").click();
const record = (page,id) => catalog(page).locator('[data-catalog-open="'+id+'"]');
const domain = (page,id) => catalog(page).locator('[data-catalog-domain="'+id+'"]');
const viewport = (page,width) => page.setViewportSize({width,height:width<500?880:970});
const label = "门店交易";

async function capture(page,dialog,name,shot) {
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
  assert.ok(await dialog.evaluate(el=>el.open && el.scrollWidth<=el.clientWidth+1),name);
  await shot(page,name);
}

async function classify(page,kind,setup,{call,doc}) {
  await doc(page,"classify").click();
  const box=form(page,"classify");
  await field(box,"domain").selectOption(setup.domain);
  await field(box,"system").selectOption(setup.orders);
  await field(box,"type").selectOption(kind);
  await box.locator('input[name=related][value="'+setup.promotion+'"]').check();
  const saved=await call(page,"classify_document",()=>submit(box));
  await catalog(page).waitFor({state:"hidden"});
  assert.equal(saved.catalog.domain,setup.domain);
  assert.equal(saved.catalog.system,setup.orders);
  assert.deepEqual(saved.catalog.related,[setup.promotion]);
  assert.equal(saved.catalog.type,kind);
  assert.equal(saved.catalog.restricted,false);
  return saved;
}

async function register(page,initial,helpers) {
  const {call,shot,doc,version}=helpers;
  const dialog=catalog(page);
  await doc(page,"domain").click();
  await domain(page,"unfiled").click();
  await record(page,initial.id).waitFor();
  await dialog.locator('[data-catalog-new=domain]').click();
  const create=form(page,"domain");
  await field(create,"name").fill(label);
  const view=await call(page,"create_document_domain",()=>submit(create));
  const key=view.domains.find(d=>d.name===label).id;
  async function system(name,repos) {
    await dialog.locator('[data-catalog-new=system]').click();
    const box=form(page,"system");
    await field(box,"name").fill(name);
    await field(box,"domain").selectOption(key);
    await field(box,"project").selectOption("P-01");
    for(const repo of repos) await box.locator('input[name=repos][value="'+repo+'"]').check();
    const result=await call(page,"create_document_system",()=>submit(box));
    const added=result.systems.find(d=>d.name===name);
    assert.equal(added.domain,key);
    assert.equal(added.project,"P-01");
    assert.deepEqual(added.repos.slice().sort(),repos.slice().sort());
    return added.id;
  }
  const orders=await system("订单履约",["store-order","stock-service"]);
  const promotion=await system("营销权益",["promotion-service"]);
  assert.notEqual(orders,promotion);
  await dialog.locator("[data-catalog-close]").click();
  const setup={domain:key,orders,promotion};
  const saved=await classify(page,"requirement",setup,helpers);
  await version(page,1);
  assert.equal(saved.version,initial.version);
  assert.deepEqual(saved.history,initial.history);
  assert.deepEqual(saved.blocks,initial.blocks);
  assert.deepEqual(saved.block_ids,initial.block_ids);
  assert.equal(saved.catalog.revision,1);
  await shot(page,"classified");
  return {...setup,document:saved.id};
}

async function compare(page,updated,{doc,shot,expiredLabel}) {
  await doc(page,"more").click();
  await doc(page,"history").click();
  const history=page.locator(".docs-dialog[open]");
  await history.locator("#docs-versions").selectOption("1");
  await history.locator("#docs-compare-to").selectOption(String(updated.version));
  await doc(page,"show-diff").click();
  const diff=history.locator("[data-version-diff]");
  await diff.waitFor();
  assert.equal(await history.locator("#docs-compare-to").inputValue(),String(updated.version));
  assert.match(await diff.innerText(),/v1 → v3/);
  assert.match(await diff.textContent(),/首次受理时间/);
  const details=await diff.locator(".dv-details").textContent();
  assert.ok(details.includes("AC-03 过期券关闭绑定") && details.includes(expiredLabel));
  assert.equal(await diff.locator("svg").count(),2);
  assert.equal(await diff.locator("svg [data-node]").count(),54);
  assert.equal(await diff.locator("svg [data-edge]").count(),64);
  await diff.locator(".dv-details").scrollIntoViewIfNeeded();
  await capture(page,history,"diff",shot);
  for (const width of [390,320]) {
    await viewport(page,width);
    await diff.locator(".dv-details").scrollIntoViewIfNeeded();
    await capture(page,history,"diff-"+width,shot);
  }
  await viewport(page,1440);
  await doc(page,"close").click();
  await history.waitFor({state:"hidden"});
}

// Delay the writer's save response until a second authorized session has
// already read the committed document. A follow-up classify request cannot
// conceal an unfiled first save from that session.
async function firstSave(page,peer,setup,{doc,version,call,shot,world},direct) {
  const title=direct?"过期券解绑结果查询":"门店订单按行取消原因";
  const text=direct?"营销人员可按操作号查找过期券解绑结果。":"门店取消商品时记录每个订单行的原因。";
  const primary=direct?setup.promotion:setup.orders;
  const related=direct?setup.orders:setup.promotion;
  const before=(await world(peer)).documents;
  const dialog=catalog(page);
  if (direct) {
    await doc(page,"new-requirement").click();
  } else {
    await doc(page,"domain").click();
    await domain(page,setup.domain).click();
    await dialog.locator('[data-catalog-filter-system="'+primary+'"]').click();
    await dialog.locator("[data-catalog-draft]").click();
  }
  const box=form(page,"draft");
  await box.waitFor();
  if (direct) {
    await field(box,"domain").selectOption(setup.domain);
    await field(box,"project").selectOption("P-01");
    await field(box,"system").selectOption(primary);
  }
  assert.equal(await field(box,"domain").inputValue(),setup.domain);
  assert.equal(await field(box,"project").inputValue(),"P-01");
  assert.equal(await field(box,"system").inputValue(),primary);
  assert.equal(await field(box,"type").inputValue(),"requirement");
  await box.locator('input[name=related][value="'+related+'"]').check();
  await capture(page,dialog,direct?"entry-direct":"entry-domain",shot);
  await submit(box);
  await dialog.waitFor({state:"hidden"});
  await page.locator(".docs-title").fill(title);
  await page.locator(".docs-text").first().fill(text);
  assert.equal((await world(peer)).documents.length,before.length);

  const writes=[];
  let visible, submitted;
  const endpoint=new URL("/api/actions",page.url()).href;
  async function observe(route) {
    const {action,payload}=route.request().postDataJSON();
    if (action==="classify_document") writes.push(action);
    if (action!=="save_document") return route.fallback();
    writes.push(action);
    submitted=payload;
    const response=await route.fetch({maxRedirects:0});
    visible=(await world(peer)).documents;
    await route.fulfill({response});
  }
  await page.route(endpoint,observe);
  try {
    const saved=await call(page,"save_document",()=>doc(page,"save").click());
    await version(page,1);
    assert.equal(saved.title,title);
    assert.equal(saved.project,"P-01");
    assert.equal(saved.blocks[0].text,text);
    assert.equal(saved.version,1);
    assert.equal(saved.history.length,1);
    assert.equal(saved.catalog_history.length,1);
    assert.equal(saved.catalog.revision,1);
    assert.equal(saved.catalog.version,1);
    assert.equal(visible.length,before.length+1);
    const first=visible.find(row=>row.id===saved.id);
    assert.equal(first.version,1);
    assert.equal(first.title,title);
    assert.equal(submitted.expected_version,0);
    assert.ok(submitted.catalog.proof);
    for (const c of [submitted.catalog,saved.catalog,first.catalog]) {
      assert.equal(c.domain,setup.domain);
      assert.equal(c.system,primary);
      assert.deepEqual(c.related,[related]);
      assert.equal(c.type,"requirement");
    }
    await shot(page,direct?"created-direct":"created-domain");
    await doc(page,"domain").click();
    await domain(page,"unfiled").click();
    await record(page,saved.id).waitFor({state:"hidden"});
    await domain(page,setup.domain).click();
    await dialog.locator('[data-catalog-filter-system="'+related+'"]').click();
    await record(page,saved.id).waitFor();
    await dialog.locator("[data-catalog-close]").click();
    assert.deepEqual(writes,["save_document"]);
    return {document:saved.id,primary,related,version:first.version,filing:first.catalog.revision,
      actions:writes,peerReadBeforeReply:true};
  } finally {
    await page.unroute(endpoint,observe);
  }
}

async function verify(page,updated,setup,helpers) {
  const {call,shot,doc,version,world,expiredLabel}=helpers;
  await viewport(page,1440);
  const frozen=(await world(page)).document_links["REQ-042/2"];
  assert.equal(frozen.version,3);
  assert.equal(frozen.document,updated.id);
  assert.equal(frozen.catalog.revision,1);
  assert.equal(frozen.catalog.domain,setup.domain);
  assert.equal(frozen.catalog.type,"requirement");
  assert.equal(frozen.catalog.system,setup.orders);
  assert.deepEqual(frozen.catalog.related,[setup.promotion]);
  await page.locator('.doc-actions a[href="#documents/'+updated.id+'"]').click();
  await version(page,3);
  await compare(page,updated,helpers);

  // Re-filing changes the catalog revision. Text, drawing and signed
  // classification in the already-confirmed requirement must remain intact.
  const filed=await classify(page,"process",setup,helpers);
  assert.equal(filed.catalog.revision,2);
  assert.equal(filed.version,3);
  assert.deepEqual(filed.blocks,updated.blocks);
  assert.deepEqual(filed.history,updated.history);
  await page.locator(".docs-title").fill("门店订单部分取消 · 后续流程草稿");
  const draft=await call(page,"save_document",()=>doc(page,"save").click());
  await version(page,4);
  assert.equal(draft.version,4);
  assert.equal(draft.catalog.type,"process");
  assert.equal(draft.catalog.revision,2);
  const current=await world(page);
  assert.deepEqual(current.document_links["REQ-042/2"],frozen);

  const view=await call(page,"get_document_catalog",()=>doc(page,"domain").click());
  const item=view.documents.find(row=>row.id===updated.id);
  assert.deepEqual(item.source,{requirement:"REQ-042",version:1});
  const link=item.links.find(row=>row.requirement==="REQ-042" && row.version===2);
  assert.equal(link.document_version,3);
  assert.equal(link.status,"confirmed");
  assert.equal(link.run,"req-042-v2");
  const dialog=catalog(page);
  const match=record(page,updated.id);
  await domain(page,"unfiled").click();
  await match.waitFor({state:"hidden"});
  await domain(page,setup.domain).click();
  await match.waitFor();
  await dialog.locator('[data-catalog-filter-system="'+setup.promotion+'"]').click();
  await match.waitFor();
  await dialog.locator("#doc-catalog-kind").selectOption("requirement");
  await match.waitFor({state:"hidden"});
  await dialog.locator("#doc-catalog-kind").selectOption("process");
  await match.waitFor();
  const search=dialog.locator("#doc-catalog-search");
  await search.fill("查无此文档");
  await match.waitFor({state:"hidden"});
  await search.fill("REQ-042");
  await match.waitFor();
  await dialog.locator('a[href^="#requirements/REQ-042/2"]').first().waitFor();
  await dialog.locator('a[href^="#delivery/req-042-v2"]').first().waitFor();
  await capture(page,dialog,"library",shot);
  for(const width of [390,320]) {
    await viewport(page,width);
    await match.scrollIntoViewIfNeeded();
    await capture(page,dialog,"library-"+width,shot);
  }
  await viewport(page,1440);
  await match.click();
  await dialog.waitFor({state:"hidden"});
  await version(page,4);
  await doc(page,"domain").click();
  await domain(page,setup.domain).click();
  await dialog.locator('[data-catalog-snapshot="'+updated.id+'"][data-version="3"]').click();
  await page.waitForURL("**/#documents/"+updated.id+"/v/3");
  await page.locator(".docs-version").filter({hasText:"只读"}).waitFor();
  assert.equal(await page.locator(".docs-title").inputValue(),updated.title);
  assert.equal(await page.locator("[data-diagram] [data-node=n18] title").textContent(),expiredLabel);
  await doc(page,"domain").click();
  await domain(page,setup.domain).click();
  await dialog.locator('a[href^="#requirements/REQ-042/2"]').first().click();
  await page.locator("[data-origin-catalog]").first().waitFor();
  const origin=await page.locator("[data-origin-catalog]").first().textContent();
  assert.ok(origin.includes(label) && origin.includes("订单履约"));
  await shot(page,"frozen");

  await page.goto(new URL("/#documents/"+updated.id,page.url()).href);
  await version(page,4);
  setup.fromDomain=await firstSave(page,helpers.peer,setup,helpers,false);
  setup.fromShortcut=await firstSave(page,helpers.peer,setup,helpers,true);
  assert.notEqual(setup.fromDomain.document,setup.fromShortcut.document);
  assert.deepEqual((await world(page)).document_links["REQ-042/2"],frozen);
  Object.assign(setup,{systems:2,diff:[1,3],classification:[1,2],draft:4,frozen:3,
    requirement:2,run:link.run,widths:[1440,390,320],snapshot:true,reopened:true});
}

module.exports={register,verify};
if (require.main===module) {
  process.argv.push("--catalog");
  require("./document-collaboration-browser.cjs");
}
