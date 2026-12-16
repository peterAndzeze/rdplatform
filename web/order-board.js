// REQ-042 v2. Keep these branches in step with CASE_V2 and the local
// store-order, promotion-service and stock-service acceptance scenarios.
export function orderBoard() {
  const nodes=[], edges=[];
  const add=(n,label,x,y,kind,color,width=220,height=104)=>{
    nodes.push({id:"n"+n,label,x,y,kind,color,width,height});
  };
  const link=(from,to,label="",route,ports={})=>{
    edges.push({from:"n"+from,to:"n"+to,label,...(route?{route}:{}),...ports});
  };

  // An already accepted operation is checked before any remaining-quantity
  // validation. A later retry must never replace its acceptance time.
  add(1,"门店按行申请取消",110,50,"terminator","blue");
  add(2,"AC-04 重复操作号？",390,50,"diamond","orange",290,124);
  add(3,"行与数量相同？",390,230,"diamond","orange",214,116);
  add(4,"重复请求沿用原记录",110,230,"terminator","gray");
  add(5,"拒绝冲突请求",635,230,"terminator","red",186);
  add(6,"已占库且未履约？",720,50,"diamond","orange",234,124);
  add(7,"各行数量为正整数且未超余量？",1070,50,"diamond","orange",254,130);
  add(8,"AC-05 拒绝取消",895,230,"terminator","red",246);
  add(9,"订单按行扣减剩余数量",1370,50,"rect","blue");
  add(10,"记录首次受理与到期时间",1660,50,"database","blue",244,124);
  add(11,"订单发布取消事件",1660,230,"document","blue");
  link(1,2); link(2,3,"是"); link(3,4,"是"); link(3,5,"否");
  link(2,6,"否"); link(6,7,"是"); link(6,8,"否"); link(7,8,"否");
  link(7,9,"是"); link(9,10); link(10,11);

  // The two consumers may process the same operation in either order.
  add(12,"营销按操作号去重",1370,230,"process","purple");
  add(13,"核对取消后剩余数量",1370,410,"rect","purple",238);
  add(14,"取消最后一件？",1060,410,"diamond","orange",224,124);
  add(15,"AC-01 保留原券绑定",390,410,"rect","purple",240);
  add(16,"首次受理时间早于券到期时间？",720,590,"diamond","orange",244,146);
  add(17,"AC-02 有效券返还一次",390,590,"rect","teal",240);
  add(18,"AC-03 过期券关闭绑定",390,770,"rect","red",240);
  add(19,"营销确认处理结果",110,590,"document","purple");
  link(11,12,"营销"); link(12,13); link(13,14);
  link(14,15,"否"); link(14,16,"是");
  link(16,17,"早于"); link(16,18,"等于或晚于");
  link(15,19); link(17,19); link(18,19);

  add(20,"库存按操作号去重",1660,410,"process","teal");
  add(21,"仅释放本次取消的数量",1660,590,"rect","teal");
  add(22,"库存确认释放结果",1370,590,"document","teal");
  add(23,"按操作号核对回执",1060,590,"process","blue");
  link(11,20,"库存"); link(20,21); link(21,22); link(22,23);

  add(24,"两方回执齐全？",1060,950,"diamond","orange",246,128);
  add(25,"AC-06 延迟或乱序保持待完成状态",1370,950,"delay","orange",214,108);
  add(26,"三方对账",1660,950,"process","orange");
  add(27,"取消完成",1370,770,"terminator","teal");
  link(19,24,"营销回执","elbow",{fromPort:"bottom",toPort:"left"});
  link(23,24,"库存回执"); link(24,27,"是");
  link(24,25,"否"); link(25,26,"超时");
  link(25,27,"回执到齐"); link(26,27,"补齐确认");
  return {version:2,nodes,edges};
}
