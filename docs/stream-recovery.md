# 消息中断与恢复

在「产品团队」选中项目和需求版本，打开「代码实现核对」。先看待确认数、入账次数和业务合计，展开「消费与恢复」查看每个节点的消息标识、进程启动标识、流条目及确认状态。再展开对应规则，把需求原文与消息时间线、动态调用栈、仓库提交和实际执行行对照。基线和复验可分别展开。

需要验证跨主机接管、消息主从切换和业务接口超时，可继续查看 [v10 外部对账](cluster-recovery.md)。

## 门店订单部分取消 v9

五件商品先取消三件，再取消两件。两次有效取消各有一次退款授权和一次库存释放，最后一件才判定是否返券。退款时限为七天，含截止日。券到期时刻为 100，首次受理为 99，支付回执为 101。按首次受理时刻判断。

| 原文行 | 动态执行位置 | 基线 → 复验 |
| --- | --- | --- |
| 12、13、20 | store · StorePolicy.java:25 · LiveRefund.refundDays | 14 天 → 7 天 |
| 16、17、22 | stock · Inventory.java:26 · LiveStock.release | 累计释放 10 件 → 5 件 |
| 14、15、21 | orders · OrderService.java:100 · LiveCoupon.returnCoupon | 返券 0 张 → 1 张 |

基线错误来自动态实现。核对后由模拟负责人确认执行规则，本机 Qwen 按授权位置修复。研发与测试使用同组三仓提交，复验重新采集。四项契约和九项场景通过后，按原流程手动标记完成。权限、签名、证据缺失或重复入账问题不能靠业务裁决放行。

### AC-09 故障演练

每轮外层 4 条 Redis Streams 记录、6 次消费尝试，仅允许 1 次业务事务提交。两个阶段各自使用独立的采集单和操作号。

| 步骤 | 注入及观察 | 业务结果 |
| --- | --- | --- |
| 提交前中断 | A 写入首笔退款后退出，原消息仍待确认 | 未提交明细全部回滚 |
| 提交后中断 | B 认领原条目，在写事务内运行三仓探针，提交后、确认前退出 | 业务明细和幂等结果一起保存 |
| 并发去重 | B 持锁时 C 收到相同消息标识的副本，等待事务结束 | 复用结果，确认副本 |
| 重启接管 | 从 AOF 重启 Redis，A 用新进程认领原条目 | 补确认，待确认归零 |
| 同业务去重 | 不同消息标识，相同操作号、版本和载荷 | 返回上次结果 |
| 旧消息拦截 | 较低序号携带不同件数晚到 | 不覆盖既有结果 |

同一业务事务内有两笔退款授权、两笔库存释放和一次返券判定。内层双 JVM 沿用[异步规则探针](rule-messaging.md)，三个规则各有首次到达、重投、旧版本晚到三个事件。内层 9 次投递与外层 6 次消费尝试分开统计。

## 运行与接入

本机运维在隔离目录启动支持 `XAUTOCLAIM` 的 Redis，验收使用 7.2.17，关闭 TCP，使用当前用户独占的 Unix 套接字、AOF 和逐次同步。保留数据目录、待确认记录和消费组。页面不可指定连接地址或运行命令。运行集成测试时显式提供可执行文件，并确认真实 Redis 用例没有跳过。

```sh
RD_TEST_REDIS_SERVER=/absolute/path/to/redis-server python3 -m unittest -v tests.test_stream_inbox tests.test_stream_proof
```

各进程连接同一本机数据库。运维按空间、项目及环境分配稳定、独立的 64 位小写十六进制范围标识。不要用会变化的进程号、采集单或消息号作为账本范围。通道和消费组也参与分区，换组前需处理存量幂等记录。

```python
from rdplatform.stream_inbox import Ledger, Streams

def consume_one(socket_path, db_path, scope, node, process):
    args = scope, "order.cancelled", "order-workers"
    stream = Streams(socket_path, *args)
    ledger = Ledger(db_path, *args)
    stream.prepare()
    recovered = stream.consume(ledger, node, process, idle_ms=30_000)
    return recovered or stream.consume(ledger, node, process, block_ms=1000)
```

- 生产端调用 `stream.send({"id": mid, "operation": op, "seq": seq, "payload": payload})`。两个标识均为非全零的 32 位小写十六进制串。操作号代表一次不可重复执行的业务操作。序号为正整数，载荷为 JSON 对象。合法的新操作使用新的操作号。
- 回调 `process(db, body)` 仅用传入的 SQLite 连接写明细，返回 JSON 对象。不要自行提交、回滚或调用 executescript。失败抛异常，待后续认领。提交成功才确认。生产服务应循环处理并按实际耗时设置空闲阈值，处理异常时做退避并告警。标识冲突或已执行操作被改写时应排查源端。
- 验收使用同机多进程和本地磁盘。外部支付、库存或发券接口不在 SQLite 事务内，需要下游幂等键或可靠发件箱与对账。此验证不涵盖多主机共享账本、企业集群故障转移或真实资金操作。

### 接入团队核对页

在[服务与通道配置](rule-messaging.md)中增加同级 `stream` 字段。未绑定时继续使用原采集格式。启用后，消费证据必填。配置变化后重新签发采集单。

```json
{
  "workspace": "lab",
  "project": "P-EXAMPLE",
  "services": {"store-gateway": ["store"], "order-engine": ["orders", "stock", "store"]},
  "channels": {"order.cancelled": ["store-gateway", "order-engine"]},
  "stream": {"channel": "order.cancelled", "group": "order-workers", "nodes": ["worker-a", "worker-b", "worker-c"]}
}
```

```sh
python3 -m rdplatform.rule_runtime configure --data "$DATA" < services.json
python3 -m rdplatform.rule_runtime collect --data "$DATA" < export.json
```

受信本机适配器将 `broker` 附在 `challenge, spans, events` 同级，或在逐链导出中放入 `message.broker`。本轮演练的证据范围 `broker.scope` 必须等于采集单 nonce。它只绑定本次采集。所有规则共享同一份业务操作、链标识映射、六步记录、计数和账本摘要。严禁提交实际业务载荷或密钥。具体字段和校验见[校验器](../rdplatform/stream_proof.py)与[测试样例](../tests/test_stream_proof.py)。

验收模板针对以上六步和固定的两次取消。其他业务可使用通用消费接口，按各自业务设计验证模板。平台校验登记来源、回执一致性与访问授权，依赖受信的本机采集器如实报告，不直接探查外部服务。
