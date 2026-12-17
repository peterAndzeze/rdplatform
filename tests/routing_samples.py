"""Synthetic documents and independently declared expectations. Never passed as a unit to the model."""
from rdplatform.domain import REPOS

# Each tuple gives title, visible repository identifiers, source rules, acceptance
# scenarios, expected owners (in order) and (1-based source, missing condition, reviewer answer).
HISTORY = [
    ("库存盘点差异处理", REPOS, ["已封存盘点单禁止再次提交。", "同一盘点号重复同步只入账一次。", "发现差异后尽快通知门店。"],
     ["AC-01 已封存拒绝重提", "AC-02 重试入账不重复"], ["stock-service", "stock-service"],
     [(3, "deadline", "盘点差异确认后五分钟内发送门店通知。")]),
    ("门店退款小票补印", REPOS, ["已完成退款的订单才可补印退款小票。", "同一请求号重复提交只生成一张小票。", "重印记录保留三十天。"],
     ["AC-01 退款未完成禁止补印", "AC-02 同请求号不重复出单"], ["store-order", "store-order"], []),
]

HOLDOUT = [
    ("发票作废和退款到账", ["refund-service", "invoice-service", "member-service"],
     ["已入账的发票不可直接作废。", "原路退款到账后应及时更新退款状态。"],
     ["AC-17 拒绝作废已入账发票", "AC-02 退款到账更新退款记录"], ["invoice-service", "refund-service"],
     [(2, "deadline", "从到账回调起三分钟内可查到退款状态。")]),
    ("课程报名与短信提醒", ["course-service", "sms-service", "payment-service"],
     ["同一学员同一课程只允许报名一次。", "开课前二十四小时发送短信。", "发送失败需重试若干次。"],
     ["AC-28 失败短信重试", "AC-13 课程报名去重"], ["sms-service", "course-service"],
     [(3, "count", "同一短信最多重试三次。")]),
    ("包裹签收与积分奖励", ["points-service", "shipping-service", "catalog-service"],
     ["签收后物流状态不可改回在途。", "积分按包裹号只发放一次。", "高额积分需要复核。"],
     ["AC-03 物流签收状态回退被拒绝", "AC-18 重复签收不重发积分"], ["shipping-service", "points-service"],
     [(3, "threshold", "单次奖励大于等于一千积分时转人工复核。")]),
    ("员工离职回收访问权限", ["payroll", "identity-service", "order-service"],
     ["离职生效后十分钟内停用登录账号。", "已停用的账号拒绝新登录。"],
     ["AC-01 离职后停用账号", "AC-02 已离职员工无法登录"], ["identity-service", "identity-service"], []),
    ("设备告警与工单派发", ["ticket-service", "device-service", "report-service"],
     ["设备温度超过八十摄氏度时产生高温告警。", "未处理工单每隔一段时间重新派发。"],
     ["AC-04 高温设备触发告警", "AC-05 未处理工单重新派发"], ["device-service", "ticket-service"],
     [(2, "interval", "工单未处理时每隔三十分钟重新派发。")]),
    ("图书借阅与逾期罚金", ["fine-service", "loan-service", "member-service"],
     ["每人最多同时借阅五本书。", "逾期罚金每天一元，累计上限十元。"],
     ["AC-09 借阅第六本书被拒绝", "AC-11 罚金封顶十元"], ["loan-service", "fine-service"], []),
]
