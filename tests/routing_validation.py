"""Independent business cases frozen after calibration, without the expected owners in the inputs."""
VALIDATION = [
    ("酒店退房和客房清扫", ["cleaning-service", "reservation-service", "room-service"],
     ["退房后的客房状态必须为待清扫。", "保洁人员应尽快接收清扫任务。"],
     ["AC-31 退房后客房状态变为待清扫", "AC-08 保洁人员收到清扫任务"], ["room-service", "cleaning-service"],
     [(2, "deadline", "自客房变为待清扫起两分钟内送达保洁人员。")]),
    ("合同签署与归档", ["archive-service", "signature-service", "search-service"],
     ["所有签署人完成签名后合同方可标记为已签署。", "同一合同版本只能生成一份归档文件。"],
     ["AC-20 重复请求不得产生第二份归档文件", "AC-11 缺少任一签名时禁止标记为已签署"],
     ["archive-service", "signature-service"], []),
    ("停车缴费和抬杆", ["parking-service", "payment-service", "barrier-service"],
     ["缴费流水按支付单号去重。", "缴费成功后若抬杆失败，应重试若干次。"],
     ["AC-06 相同支付单号只能生成一笔缴费流水", "AC-29 抬杆失败触发重试"], ["payment-service", "barrier-service"],
     [(2, "count", "同一出口抬杆失败后最多重试两次。")]),
    ("门诊挂号和就诊短信", ["appointment-service", "billing-service", "sms-service"],
     ["同一患者同一天同一科室只能挂号一次。", "短信发送记录需要定期清理。"],
     ["AC-19 短信发送记录按周期清理", "AC-03 拒绝同一患者当天重复挂号"], ["sms-service", "appointment-service"],
     [(2, "interval", "每日凌晨三点清理三十天前的短信发送记录。")]),
    ("差旅报销与审计", ["audit-service", "travel-service", "expense-service"],
     ["已报销票据禁止重复报销。", "大额报销需要生成专项审计记录。"],
     ["AC-04 拒绝重复报销同一票据", "AC-14 生成专项审计记录"], ["expense-service", "audit-service"],
     [(2, "threshold", "单笔报销金额大于等于五千元时生成审计记录。")]),
    ("采购单锁定", ["supplier-service", "purchase-service", "shipment-service"],
     ["已锁定的采购单禁止修改采购数量。", "采购单解锁后允许再次调整数量。"],
     ["AC-01 已锁定采购单不能修改数量", "AC-12 解锁后允许修改采购数量"], ["purchase-service", "purchase-service"], []),
]

# Independently specify which scenario owner the simulated reviewer chooses for each rule.
RULE_SCENARIOS = {
    "库存盘点差异处理": [0, 1, 0], "门店退款小票补印": [0, 1, 0],
    "发票作废和退款到账": [0, 1], "课程报名与短信提醒": [1, 0, 0],
    "包裹签收与积分奖励": [0, 1, 1], "员工离职回收访问权限": [0, 1],
    "设备告警与工单派发": [0, 1], "图书借阅与逾期罚金": [0, 1],
    "酒店退房和客房清扫": [0, 1], "合同签署与归档": [1, 0],
    "停车缴费和抬杆": [0, 1], "门诊挂号和就诊短信": [1, 0],
    "差旅报销与审计": [0, 1], "采购单锁定": [0, 1],
}
