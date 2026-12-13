"""登录态切换模块（P9）：快照库、客户端定位配置、六步切换流程、快照同步。

入口是 flow.py 的 switch() / save_current() / rollback()；客户端登录态位置与校验方式
全部外置在 switcher/clients/*.json，客户端升级后改配置即可，不用改代码。
"""
