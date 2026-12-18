"""Business input for the cross-service transaction acceptance rehearsal."""

SOURCE = """# 门店订单部分取消
## Java 事务验收
顾客取消一笔门店订单中尚未履约的两件商品。这次取消已确认，优惠券仍有效。
同一笔取消即使请求重发或接口超时，最终也不能多退或漏退。不同取消单必须独立处理。

## 验收标准
- AC-01 支付仓 refund 应退款 1200 分。
- AC-02 仓储仓 stock 应释放库存 2 件。
- AC-03 营销仓 coupon 应返券 1 张。"""
