from tests.transaction_scenario import SOURCE as ORIGINAL

SOURCE = ORIGINAL.replace("Java 事务验收", "Spring Boot 事务验收").replace(
    "请求重发或接口超时", "服务重启、并发重试、事务回滚或接口超时")
