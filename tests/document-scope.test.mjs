import test from "node:test";
import assert from "node:assert/strict";
import {canKeepDocumentDraft} from "../web/documents.js";

function fixture() {
  const data = {workspace:"store", actor:{id:"lin",role:"editor"},
    projects:{orders:{}, promotions:{}}, document_projects:["orders", "promotions"],
    documents:[{id:"doc",project:"orders",can_edit:true},{id:"other",project:"promotions",can_edit:true}]};
  const editor = {data, dirty:true, noteDirty:false,
    draft:{id:"doc",project:"orders",can_edit:true,blocks:[{text:"待核对的规则"}]}};
  const updated = {...data, projects:{orders:{}, stock:{}}, document_projects:["orders", "stock"],
    documents:[{id:"doc",project:"orders",version:2,can_edit:true}]};
  return {data, editor, updated};
}

test("其他项目增删保留当前正文、未发送的评论和新文档", () => {
  const {data, editor, updated} = fixture();
  for (const flags of [{dirty:true}, {dirty:false,noteDirty:true}, {dirty:true,noteDirty:true}]) {
    assert.equal(canKeepDocumentDraft({...editor,...flags},data,updated),true);
  }
  delete editor.draft.id;
  assert.equal(canKeepDocumentDraft(editor,data,updated),true);
  assert.equal(canKeepDocumentDraft(editor,data,{...updated,document_projects:["stock"]}),false);
});

test("身份、权限、文档归属或可见范围变化，不能继续显示旧稿", () => {
  const {data, editor, updated} = fixture();
  for (const change of [{workspace:"other"}, {actor:{id:"other",role:"editor"}},
    {actor:{id:"lin",role:"viewer"}}, {projects:{stock:{}}}, {document_projects:["stock"]},
    {documents:[]}, {documents:[{id:"doc",project:"stock",can_edit:true}]},
    {documents:[{id:"doc",project:"orders",can_edit:false}]}]) {
    assert.equal(canKeepDocumentDraft(editor,data,{...updated,...change}),false);
  }
  assert.equal(canKeepDocumentDraft(undefined,data,updated),false);
  assert.equal(canKeepDocumentDraft(editor,{...data},updated),false);
  assert.equal(canKeepDocumentDraft({...editor,dirty:false},data,updated),false);
});

test("撤权后重新授权不得沿用旧授权的新稿", () => {
  const {data,editor,updated}=fixture();
  delete editor.draft.id;
  data.document_create_tokens={orders:"before"};
  updated.document_create_tokens={orders:"after"};
  assert.equal(canKeepDocumentDraft(editor,data,updated),false);
  updated.document_create_tokens.orders="before";
  assert.equal(canKeepDocumentDraft(editor,data,updated),true);
});
