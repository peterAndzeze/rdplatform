# 从原文到实际执行的 Java 规则

在「产品团队」选定项目、需求和版本，打开「代码实现核对」。已绑定本机采集器的项目会并排保留需求依据、静态结果和运行证据。查阅时先看哪条规则不一致，再展开对应的调用路径与探针输入。点击短提交号可以核对完整 Git 版本。

若需要关联生产者、消息重投、延迟、乱序和消费者的多层派发，请参见[异步消息与通用采集指南](rule-messaging.md)。以下说明保留 v7 同步模式的接入约定。

## 门店订单部分取消 v7

隔离样例中，三个仓库的静态预览都符合已裁决规则，但服务处理请求时选择了不同的实现。以下为实际执行位置。行号只对该次固定的提交有效。

| 规则和 v7 原文行 | 服务调用中的分派位置 | 实际执行的仓库、文件和方法 | 修复前 → 复验 |
| --- | --- | --- | --- |
| 退款时限 10、11、18 | OrderService.dispatch 第 38 行 | store / StorePolicy.java:25 · LiveRefund.refundDays | 14 天 → 7 个自然日，含第 7 天 |
| 库存释放 14、15、20 | OrderService.dispatch 第 43 行 | stock / Inventory.java:26 · LiveStock.release | 共 5 件，先取消 3 件，再取消最后 2 件，本次释放 5 → 2 |
| 返券时点 12、13、19 | OrderService.dispatch 第 47 行 | orders / OrderService.java:62 · LiveCoupon.returnCoupon | 受理 99、到期 100、回执 101，按回执时间不返 → 按首次受理时间返券 |

三条请求均从 `store-gateway` 的 `store/StorePolicy.java:15 StorePolicy.rpcCancel` 通过 RPC 到达 `order-engine` 的 `orders/OrderService.java:30 OrderService.receive`，随后由该服务派发到上表中的实际实现。部署服务和源码仓库分别核对。

## 把差异交给研发和测试

1. 先关联产品团队，完成业务规则裁决、设计审批并启动有固定 Git 基线的仓库交付。核对人须为有项目、相关仓库和测试执行权限的编辑或负责人，开发、研发和测试岗位也须具备本轮所需授权。
2. 展开「本机采集单」，复制基线采集单交给受信采集器。登记完成后核对实现。界面只接收操作和当前版本令牌，不接受用户直接填写运行结果。
3. 任一实现和业务规则不符，交付暂停。对照原文、静态路径、实际执行路径和返回值。填写确认理由，选择「以裁决规则修复实际执行路径」。若业务规则本身有误，返回业务规则评审，不可在这里放行差异。
4. 研发按差异位置修复并提交。开发建议限于授权的实现位置。研发和测试用同一组提交做跨仓联调，检查契约和验收场景。再复制**复验提交**采集单，使用同一组探针输入、全新的链路和候选提交重测。静态结果与执行结果均须符合规则。换组、缺失证据、授权变化或旧表单都不能替代本轮复验。

## 给本机采集器接入一个项目

仅限能直接访问本机平台数据库的运维人员操作。`DATA` 指向包含 `platform.sqlite3` 的平台数据目录。先在隔离项目演练。未绑定的项目仍使用[静态核对](rule-java.md)，不能据此宣称验证了运行行为。

```sh
python3 -m rdplatform.rule_runtime configure --data "$DATA" < services.json
python3 -m rdplatform.rule_runtime publish --data "$DATA" < capture.json
```

第一条命令登记服务与仓库的关系。下例需替换为空间、项目及其真实仓库标识。重复登记会轮换该项目的采集身份，原采集单失效。第二条命令在测试服务完成采集后运行。

```json
{
  "workspace": "lab",
  "project": "P-EXAMPLE",
  "services": {
    "store-gateway": ["store"],
    "order-engine": ["orders", "stock", "store"]
  }
}
```

`capture.json` 包含原样复制的 `challenge` 和按采集单所有规则索引的 `traces`。每条记录只含 `trace`、`actual`、`probe`、`chain`。使用合成输入，禁止传入订单、请求原文、密钥或用户信息。

| 规则 | 可区分口径的探针示例 | 对应 actual 字符串 |
| --- | --- | --- |
| refund | `{"result":7}` | `7` |
| stock | `{"orderQty":5,"cancelledQty":2,"result":2}` | `cancelledQty` |
| coupon | `{"acceptedAt":99,"paidAt":101,"expiresAt":100,"result":1}` | `acceptedAt` |

- 每条 trace 使用 32 位非零小写十六进制标识。chain 顺序列出 3 至 16 个调用点，每个包含 `service, repo, path, method, line, commit, transport, span, parent`。仓库相对路径、类名与方法、行号和完整提交须能回到指定 Git 对象。span 为链内唯一的 16 位非零小写十六进制标识，首个 parent 为空串，后续指向上一跳。
- 首跳为 entry，服务切换使用 rpc，服务内使用 local 或 dynamic。至少跨两个仓库、发生一次跨服务 RPC 和一次动态派发。JDK 17 或以上验证调用点及目标方法。结果无法区分两种规则、路径不唯一或源码无法验证时，不给出通过结论。
- 采集单与项目、需求版本、任务、基线或提交组和授权范围绑定。本机签名回执自登记起 15 分钟内有效。归档后不能重复消费。采集单、数据库和原始运行材料不进入代码仓库。签名依赖受信采集器及本机数据库权限，业务系统仍需自行提供可信的服务插桩和版本映射。

## 验收范围

v7 使用模拟成员和审批、真实本机 Qwen、三个隔离 Git 仓及两个通过回环 TCP 通信的独立 JVM。受控探针采集实际执行位置和返回值。七个场景由基线通过两项提高至修复后全部通过。预先执行三处修改的八种组合，受限联调脚本校验固定的源码摘要与场景结果，未知源码不放行。另从基线和候选提交独立提取、编译并执行，再复跑八种组合。业务项目仍须接入自己的测试和采集程序。

当前覆盖这三类可判定的 Java 规则及可核实的动态派发。同步模式不会自动发现线上服务，也不通用解析任意反射或 RPC 框架。代码核对仅使用本机 Qwen，失败时不切换云端。运行回执不作为模型输入。

[真实 JVM 用例](../tests/test_rpc_execution.py) · [授权与复验](../tests/test_rule_runtime.py) · [页面操作](../tests/rule-runtime-browser.cjs)
