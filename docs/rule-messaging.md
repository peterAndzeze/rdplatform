# 从消息投递追到规则执行

在「产品团队」选定项目和版本，打开「代码实现核对」。已有 [RPC 核对](rule-runtime.md)的项目可以继续使用原来的采集单。启用异步通道的项目必须提交完整投递证据，不能退回同步链路通过复验。

## 操作路径

1. 先核对业务规则、完成设计审批并启动固定仓库基线的交付。展开「本机采集单」，交给受信的本机采集器。绑定后才会出现通道提示。不要在工单或聊天中转发采集单。
2. 在隔离服务中按采集单运行有区分力的合成输入。采集器登记回执后核对实现，按规则展开「消息时间线」。序号表示业务版本，显示顺序表示实际消费顺序。每项可核对发送时间、接收时间、延迟、消息标识与本次生效次数。采集端重复上报同一条记录只保留一次，业务重投保留为独立一次投递。
3. 同一面板可以查阅原始条款、静态预览、实测返回值和实际服务。展开调用点，逐跳查看仓库、方法、文件行号和提交。遇到业务差异，交付暂停。确认执行规则后填写理由，由研发修复实际目标。证据缺失、重复生效、签名或授权异常时须先处理故障并重采，无法用裁决覆盖。
4. 研发和测试对同组候选提交联调。复制新的复验采集单，按原通道、业务输入、消息序号和投递情形重跑。延迟可变化，必须使用新的请求和消息标识。匹配后才能完成复验。按原有流程手动标记完成，生产发布交给项目自己的 CI/CD。

## 门店订单部分取消 v8

隔离案例中，v8 草案经两层术语提出变化，模拟产品负责人裁决沿用 v7 的执行规则。静态预览符合裁决，但消费服务通过两层接口调用选中了旧实现。三个探针均从 `store-gateway` 的 `store/StorePolicy.java:15 StorePolicy.publishCancel` 出发，经过 `order.cancelled` 通道进入 `order-engine` 的 `orders/OrderService.java:43 OrderService.receive`。

| 规则及原文行 | OrderService.dispatch → LiveRouter | order-engine 执行的目标 | 实测修复 |
| --- | --- | --- | --- |
| BR-01 退款时限 11、12、19 | 56 → 84 | store / StorePolicy.java:25 · LiveRefund.refundDays | 14 天 → 7 个自然日，含第 7 天 |
| BR-03 库存释放 15、16、21 | 62 → 87 | stock / Inventory.java:26 · LiveStock.release | 共 5 件，先取消 3 件再取消 2 件，累计释放 10 → 5 |
| BR-02 返券基准 13、14、20 | 66 → 90 | orders / OrderService.java:100 · LiveCoupon.returnCoupon | 首次受理 99、到期 100、支付回执 101，按回执不返 → 按受理返 1 张 |

先发送旧消息 1，再发送消息 2。消费顺序为 2、2、1。首条有效，第二次投递同一消息被去重，最后到达的旧消息被忽略。时间线中的「生效」按该规则执行次数计算，返券判定需另核对实际发券张数，退款授权也不代表已实际打款。独立对照还核对每次处理前后的退款授权次数、库存释放次数、返券判定次数、发券张数和释放件数。

## 通用本机采集接口

运维人员在平台目录用本机数据目录执行以下命令。第一条用于登记或轮换来源，第二条用于每个阶段登记本次受信的服务导出。配置变更会使旧授权依据失效，先在隔离项目演练。

```sh
python3 -m rdplatform.rule_runtime configure --data "$DATA" < services.json
python3 -m rdplatform.rule_runtime collect --data "$DATA" < export.json
```

`services.json` 示例，实际接入时替换空间、项目、服务和仓库。通道映射的两个值依次为生产服务和消费服务。

```json
{
  "workspace": "lab",
  "project": "P-EXAMPLE",
  "services": {"store-gateway": ["store"], "order-engine": ["orders", "stock", "store"]},
  "channels": {"order.cancelled": ["store-gateway", "order-engine"]}
}
```

`export.json` 是本机适配器合并各服务输出的 JSON 对象，包含原样复制的 `challenge`、调用点数组 `spans` 以及投递事件数组 `events`。不需要按抵达采集器的顺序排序。只允许规定的元数据和合成数值，禁传业务载荷、令牌或请求正文。

| 记录 | 必填字段 |
| --- | --- |
| 调用点 | `nonce, trace, policy, service, repo, path, method, line, commit, span, parent, transport` |
| 最后一跳另加 | `actual, probe`，与[三种探针](rule-runtime.md)相同 |
| 发送 | `event="send", nonce, trace, service, span, channel, id, seq, sent` |
| 接收 | `event="receive", nonce, trace, service, span, channel, id, attempt, received, effects` |

- nonce 取本次采集单的 nonce。policy 对应采集单中的规则。每项规则独立取样，trace 和消息 id 使用 32 位非零小写十六进制标识，span 使用 16 位。首跳 parent 为空字符串，此后引用上一跳。commit 必须是采集单上的完整提交号。每条链 3 至 16 跳，支持 entry、rpc、local、consume 和 dynamic。消费后须有可核实的动态派发。每条链对应一个消息通道，发送事件引用生产调用点，接收事件引用消费调用点。
- seq 为正整数业务序号。attempt 是同一探针内从 1 连续编号的实际投递次序，重投使用同一消息 id 和新的 attempt。sent、received 为同一时钟基准的正整数毫秒。effects 取业务执行计数的差值。当前核对场景要求有效消息存在正延迟、生效一次，且至少有一次重投及一条低序号消息晚到，二者都不能再次生效。每项最多 32 次投递。
- 允许重传完全相同的遥测记录。缺失父节点、同一标识内容冲突、跨批次拼接、伪造发送服务、缺失有效消息、跳号、混合版本或跨组复用均拒绝。完整输入上限 128,000 字节，最多 192 条调用记录和 384 条投递事件。收齐后一次登记，签名回执须在 15 分钟内核对。
- 已有能导出完整投递历史的服务也可省略 events，改在 consume 调用点提供 `message`，包括 `channel` 与按实际次序排列的 `deliveries`。每次投递含 `id, seq, sent, received, status, effects`。平台复算 applied、duplicate、stale 三种状态。两种格式不能混用。[可执行数据示例](../tests/test_rule_collector.py)覆盖两种接入方式。

## 范围与限制

服务侧需要插桩或适配器导出上述格式。受信边界是本机运维与数据库权限。页面用户无法提交自制时间线。平台按空间、项目、仓库、测试环境及岗位复查授权。运行证据不会随开发提示传给模型，规则修复仅使用受管本机 Qwen。JDK 核对具体调用点、接收类型、接口实现、重载与泛型覆盖关系。无法核实的反射或复杂路径不放行。

v8 使用两个受限 JVM、回环 TCP、内存延时队列和独立消费线程。业务数据、身份和审批为模拟。未接入企业消息总线，未验证服务重启后的幂等持久化、多个消费节点竞态或任意分支汇聚。实际项目仍需接入自己的采集程序和持续集成。

后续 [v9 消息中断与恢复](stream-recovery.md) 在这套探针外接入本机 Redis Streams 和持久化账本，可核对消费进程中断、重启认领、并发竞争、重复投递以及业务结果。

[Java 核对用例](../tests/test_rule_async_java.py) · [采集与隔离](../tests/test_rule_collector.py) · [交互回归](../tests/rule-runtime-browser.cjs)
