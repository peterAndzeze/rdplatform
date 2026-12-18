"""Independent reviewed delivery examples. These are requirement documents, not patch instructions."""

FREIGHT = """# 电商包裹运费
## freight
购物车达到 99 元包邮，不足时收 8 元。
## packing
仓储按整箱拣货，每箱装 6 件，零头另开一箱。
## 验收标准
- AC-01 运费仓 freight 的 service.py 中 shipping_fee，订单金额为 99 元时应返回 0。
- AC-02 运费仓 freight 的 service.py 中 shipping_fee，订单金额为 98 元时应返回 8。
- AC-03 包装仓 packing 的 service.py 中 box_count，商品数量为 7 件时应返回 2。
- AC-04 包装仓 packing 的 service.py 中 box_count，商品数量为 6 件时应返回 1。"""

ATTENDANCE = """# 工时结算
## attendance
每班前 480 分钟属于常规工时，仅超出部分计加班。
## allowance
每工作满 4 小时可领一张餐票，未满不计。
## 验收标准
- AC-01 考勤仓 attendance 的 service.py 中 overtime，工作时长为 510 分钟时应返回 30。
- AC-02 考勤仓 attendance 的 service.py 中 overtime，工作时长为 400 分钟时应返回 0。
- AC-03 餐补仓 allowance 的 service.py 中 meal_tickets，工作时长为 8 小时时应返回 2。
- AC-04 餐补仓 allowance 的 service.py 中 meal_tickets，工作时长为 7 小时时应返回 1。"""

CUSTOMER = """# 商场停车优惠与会员积分
## 验收标准
- 停车 30 分钟，仍在免费时段内，停车费为 0 元。
- 停车 31 分钟，已超过免费时段，按次收取停车费 5 元。
- 会员消费 19 元，按整十元计分并舍去零头，获得 1 分。
- 会员消费 20 元，按整十元计分，获得 2 分。"""
