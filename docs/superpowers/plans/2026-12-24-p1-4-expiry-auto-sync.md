# P1-4 实施计划

1. 写失败用例：自动同步节流/预算/401 不刷新/失败隔离/owner 作用域；balance_sync 触发 WorkBuddy 逐包；expire_check 扫描前同步；keepalive 不拉逐包；豆包剩余口径与标注。
2. 改 `credit_service`（节流状态、自动模式、预算、失败落库、WorkBuddy no_session、owner 作用域）。
3. 改 `runner`（balance_sync 末尾同步 + 选项）、`task_templates`（keepalive 选项）、`task_service` / `api/checkins.py`（expire_check 前同步）。
4. 改 `doubao` / `qwenwork` / `base` 与前端口径提示、i18n、动作名。
5. 扩展 `tools/verify_expiry_board.py` 定时同步 24h 卡变化检查。
6. 跑相关测试、全量 pytest、更新 ITERATION/README/BACKLOG/FEATURE/REAL-WORLD 记录。
