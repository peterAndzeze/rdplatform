# 跨主机接管与外部业务对账

在「产品团队」选择项目和需求版本，打开「代码实现核对」。先对照业务总量，再展开「复验 · 外部对账」。点「接管原消息」可查看原主机、接管主机、启动标识、主节点变化和待确认数。点任一明细可查看幂等键和接口回执。下方保留基线、[原有六步消费记录](stream-recovery.md)和从需求条款到实际代码行的链路。

**对账一致只表示接口按计划执行。** 计划本身仍须与业务裁决核对。v10 旧实现的接口明细完全一致，但库存累计释放 10 件、未返券，仍需修复。

## 门店订单部分取消 v10

五件商品分别取消三件、两件。退款窗口为七天，含截止日。按首次受理时间判断原券是否有效。静态预览指向新规则，动态调用却选中旧实现。按模拟裁决在三个隔离 Git 仓库修复后，研发和测试核对同组提交。

| 条款与原文行 | 实际方法 | 复验口径 |
| --- | --- | --- |
| BR-01 第 13、14、21 行 | store / StorePolicy.java:25 · LiveRefund.refundDays | 七天，两次授权 |
| BR-03 第 17、18、23 行 | stock / Inventory.java:26 · LiveStock.release | 分别释放 3、2 件 |
| BR-02 第 15、16、22 行 | orders / OrderService.java:100 · LiveCoupon.returnCoupon | 最后一件取消后返券一次 |

### AC-10 如何判定

同一业务操作以实际 Java 探针输出生成明细。保留 AC-09 本机事务，并将其账本摘要与业务计划绑定。外部接口拥有自己的持久化存储和幂等记录，两个消费者之间不共享数据库文件。每个阶段单独执行。

| 注入位置 | 观察与恢复 |
| --- | --- |
| 第一次退款授权写入，响应未返回 | 强制终止第一台 Linux 客机。保留一笔授权和一条待确认消息 |
| 停止 Redis 主节点 | Sentinel 选主，核对原条目仍待确认。第二台客机认领该条目，先查单，再继续 |
| 首次库存释放已入账，响应超时 | 查到已有回执，跳过重写 |
| 第二次退款授权已入账，连接关闭 | 按业务操作号查回原回执 |
| 第二次库存释放在入账前超时 | 查单确认缺失后，使用相同幂等键重试 |
| 返券判定后，换消息号重投同一业务 | 五笔明细与首次回执逐项相同，重投新增写请求为零，待确认数归零 |

每轮合计六次明细写请求，五笔生效。写请求不含冻结计划。查单包含初次查询、故障后查询、完成后对账和重投复核。AC-10 同时要求 AC-09 通过和业务结果正确。演练真实启动两台独立内核的 Linux 虚拟机，宿主为同一台 Mac。Redis 一主两副本、三个 Sentinel 和独立 HTTP 测试服务在宿主运行，客机通过受限 VSOCK 中继访问。使用合成数据，未调真实支付、库存或营销系统。没有覆盖物理机房故障或整网分区。

## 接入方式

已有 v9 项目保留原配置。启用时由运维在 [服务登记文件](stream-recovery.md)的 `stream` 中增加 `recovery`。只登记别名。站内不接受连接地址、密钥或启动指令。

```json
{
  "channel": "order.cancelled",
  "group": "order-workers",
  "nodes": ["worker-a", "worker-b", "worker-c"],
  "recovery": {
    "cluster": "orders-ha",
    "provider": "fulfilment",
    "hosts": {"worker-a": "linux-a", "worker-b": "linux-b"}
  }
}
```

1. 使用 `python3 -m rdplatform.rule_runtime configure --data "$DATA" < services.json` 登记。重新取得本轮采集单。更改登记会使原依据失效。
2. 消费者由受信服务运行。按空间、项目、通道、消费组、业务服务别名派生稳定范围。主机、启动号、消息号、采集单、当选主节点均不参与业务范围。更改组或服务别名前须迁移在途操作和幂等记录。密钥由本机运维管理。
3. 运维提供固定的 Sentinel 与 Redis IPv4 地址清单、分别授权的账号和密码。远程连接验证 TLS 证书及 IP，业务接口走 HTTPS。仅回环隔离试验允许明文。至少三个 Sentinel，过半数对选举轮次、地址和进程标识达成一致，且角色与运行标识匹配才使用。涉及状态变更的命令按配置等待副本确认。不可手动推进组游标或删除待确认条目。
4. 采集器在 `broker.recovery` 提交本轮接管和逐笔对账证据，沿用 `rule_runtime collect`。绑定后不能降级。平台核对授权、采集单、仓库提交组、主机登记、原条目、故障记录、计划摘要、五个独立回执和重投复核结果。重复回执或对账失败不可通过人工裁决跳过。字段示例见[回执测试](../tests/test_stream_recovery.py)。

### 消费服务示意

```python
from rdplatform.stream_cluster import SentinelStreams
from rdplatform.stream_effects import Effects
from rdplatform.stream_inbox import DeliveryKey
from rdplatform.stream_proof import business_scope
from rdplatform.stream_worker import process

def consume_one(ticket, redis_options, api_url, token, secret, node, check_grant):
    binding = ticket["stream"]
    scope = business_scope(ticket)
    args = scope, binding["channel"], binding["group"]
    stream = SentinelStreams(*args, **redis_options)
    provider = Effects(api_url, token, scope)
    key = DeliveryKey(*args, secret)
    return process(stream, provider, key, node, authorize=check_grant, idle_ms=30_000)
```

- 初始化时由运维调用 `stream.prepare()`。生产者使用 `stream.send(key.issue(mid, operation, seq, data, plan))`。消息号与业务操作号均为非全零的 32 位小写十六进制标识。业务操作号来自原业务，重投时保持稳定。演练中 `data` 仅含 `ledger` 摘要。
- 各节点循环调用消费函数。授权回调须实时核对节点与项目权限，显式返回 True 才能继续。每次查单、写入及消息确认前重查。中断后已生效的操作保留，只有获得授权的节点才能继续处理。空闲阈值按最长处理时间设置。暂时故障有界重试，耗尽后保留待确认项，由服务调度稍后接管。授权失效、摘要冲突或回执错位须先排查，禁止盲目重发。
- 业务服务实现 `GET /v1/operations/{scope}/{operation}` 查单、同路径 PUT 冻结计划、子路径 `/{key}` PUT 写明细。服务端将访问凭证绑定范围，将计划和有序明细持久化，对同键重投返回原回执，拒绝改写计划。每笔真实业务动作和相应幂等记录须在下游原子提交。接口契约与可运行样例见[外部接口测试](../tests/test_stream_effects.py)。
- 消息确认响应丢失时，先复查下游，再核实条目内容、组投递位置以及待确认状态。Redis 复制和等待副本不提供端到端的零丢失保证。企业接入仍需可靠的业务源记录、投递补偿、保留策略和跨物理主机演练。平台依赖受信采集器的报告，不能独立证明采集器所在机器的物理身份。

### 复验命令

```sh
RD_TEST_REDIS_SERVER=/absolute/path/to/redis-server python3 -m unittest -v \
  tests.test_stream_cluster tests.test_stream_effects tests.test_stream_worker \
  tests.test_stream_recovery tests.test_stream_inbox tests.test_stream_proof
```

该命令运行隔离的本机集成回归。完整双虚拟机故障演练另需准备两台客机，按上表在独立服务中注入故障。验收通过后仍由有权人员手动标记完成，发布沿用项目 CI/CD。
