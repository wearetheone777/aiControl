# 前端加固 · 实施计划（TDD 先红后绿，2026-12-25）

> 编号标注：本计划四条对应 FEATURE-BACKLOG **F171–F174**——注入面转义→F171、脏值兜底→F172、i18n 核验→F173、事件绑定一次性→F174（2026-12-25 第九十三轮补登记）。
工作树：`.worktrees/feat-frontend-hardening-20261225`，分支 `feat/frontend-hardening-20261225`（基于 dev f46dad4）。
全程只在工作树内跑 pytest，AICTRL_DATA_DIR 用 conftest 默认的 `.testdata`；不设 AICTRL_ALLOW_DATA_RESET。

## 步骤
1. 先写测试（红）：
   - `test_frontend_robustness_injection.py`：恶意 alias/message/source 经 compositionBody / runlogLine 必须转义；
     静态断言 expire_at 不再裸插。
   - `test_frontend_robustness_format.py`：fmtNum/fmtInt/fmtPct/fmtDT/expRel/expDayRel/streakText 对
     null/undefined/NaN/''/负数/超大数/Infinity 的兜底。
   - `test_frontend_robustness_i18n.py`：F165 条目翻译 + 2 条正则边界 + 回退。
   - `test_frontend_robustness_events.py`：监听一次性（静态）+ checkins 加载恰好 3 个委托（动态）。
2. 实现（绿）：
   - `ui.js`：fmtDT 改函数声明并加 Invalid Date 守卫；新增 fmtNum/fmtInt/fmtPct。
   - `pages/credits.js` / `pages/dashboard.js`：expire_at 加 esc。
   - `pages/expiry.js`：expRel/expDayRel 非有限数守卫。
   - `pages/accounts.js`：详情头部与行 points/streak/total 走 fmtNum/fmtInt；streakText 用 fmtInt。
   - `pages/dashboard.js`：gained_points 兜底。
3. 逐个 JS 文件 `node --check`。
4. 跑新增测试（4 个文件）→ 全绿；再跑全量 pytest（工作树内），只允许已知环境失败：
   test_deploy_template::test_install_script_syntax_and_wiring、
   test_codearts_officeace_cloud::test_officeace_cloud_probe_balance_signature_headers、
   test_autostart::test_windows_registry_run_entry_toggle。
5. 每完成一条目读一次 `magpie quota codearts --json`，本会话账号 hw150account3 余量 < 60 即停。
6. 本地 commit（分条或单条聚合），fast-forward 合回本地 dev（dev 若推进先 rebase），只提交不 push。
