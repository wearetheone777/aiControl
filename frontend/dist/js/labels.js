// 任务 / 积分 / 凭据领域枚举的显示文案（中文原文集中在 JS 里，英文由 js/i18n-en.js 翻译）。
// 页面只引用这里的函数：遇到后端新增、前端还没登记的 code / reason / source，一律给兜底文案，
// 不能把原始 code 直接显示给用户。新增枚举时在这里补一行，并在 i18n-en.js 补英文。
(function () {
  const TASK_CODE_TEXT = {
    consume_cap: '任务消耗闸',
    not_worthwhile: '不划算跳过',
    pending_confirm: '等待平台确认',
    pending_check_failed: '库存查询失败',
    out_of_stock: '权益已领完',
    session_failed: '会话执行失败',
    not_confirmed: '平台暂未确认',
    no_session_id: '缺少会话 ID',
    auth_refreshed: '登录态已续期',
    write_result_unknown: '写入结果未知',
  };
  const AUDIT_REASON_TEXT = {
    no_snapshot: '今日无余额快照',
    no_prev_snapshot: '缺少上一快照',
    diff_over_threshold: '差额超阈值',
    has_adjust: '含余额校准',
  };
  const AUDIT_SOURCE_TEXT = {
    reported: '平台上报',
    balance_api: '余额接口',
    checkin: '签到后余额',
    balance_sample: '余额采样',
    snapshot: '历史快照',
    manual: '手工记录',
  };
  const RENEW_OWNER_TEXT = {
    aiControl: 'aiControl 自动续期',
    client: '客户端续期',
    none: '不自动续期',
  };
  const RENEW_CAPABILITY_TEXT = {
    auto: '自动续期',
    local_sync: '本地同步',
    client_managed: '客户端托管',
    read_only: '只读（多消费方）',
    unsupported: '不支持续期',
  };
  // 凭据来源类型（后端 session_source）：local 可续期 / 回写，external 与 import 只读
  const SESSION_SOURCE_TEXT = {
    local: '本项目登录',
    external: '外部会话（只读）',
    import: '导入快照（只读）',
  };
  // ZCode provider 对齐的状态（后端 zcode_provider_check.check 的 state）：面板 ZCode 卡片上显示
  const PROVIDER_ALIGN_TEXT = {
    aligned: '一致',
    misaligned: '错位',
    no_quota: '无法判定',
    not_installed: '未装客户端',
    skipped: '未检查',
    error: '检查出错',
  };
  const CREDENTIAL_STATE_TEXT = {
    ok: '正常',
    expiring_soon: '即将到期',
    expired: '已失效',
  };
  // 签到失败分类（后端 services/checkin_history.failure_kind）：
  // 临时失败（可重试）/ 终态失败（不再重试）/ 需重新登录 / 未知原因。
  // 没登记的 kind（后端以后新增的分类）一律显示「未知原因」，不把原始 code 丢给用户。
  const CHECKIN_FAILURE_TEXT = {
    temporary: '临时失败（可重试）',
    terminal: '终态失败（不再重试）',
    relogin: '需重新登录',
    unknown: '未知原因',
  };
  // 余额来源统一口径：积分中心「每日账目自检」与账号健康总览共用一个函数。
  // account_health 里那条「旧版没取到余额时写的 0」也在这张表里，界面才知道它是什么
  const BALANCE_SOURCE_TEXT = Object.assign({}, AUDIT_SOURCE_TEXT, {
    placeholder_zero: '旧版占位值',
  });
  const UNKNOWN_FAILURE = '未知原因';
  const UNKNOWN_REASON = '其他原因';
  const UNKNOWN_SOURCE = '其他来源';
  const UNKNOWN_OWNER = '未知归属';
  const UNKNOWN_STATE = '未知状态';

  function pick(map, code, fallback) {
    return Object.prototype.hasOwnProperty.call(map, code) ? map[code] : fallback;
  }

  window.AIC_LABELS = {
    taskCodeText: code => pick(TASK_CODE_TEXT, code, UNKNOWN_REASON),
    auditReasonText: code => pick(AUDIT_REASON_TEXT, code, UNKNOWN_REASON),
    auditSourceText: code => (code ? pick(AUDIT_SOURCE_TEXT, code, UNKNOWN_SOURCE) : '—'),
    // 余额来源（账号健康总览）：与上面的自检表同一套词，没登记的 code 走「其他来源」
    balanceSourceText: code => (code ? pick(BALANCE_SOURCE_TEXT, code, UNKNOWN_SOURCE) : UNKNOWN_SOURCE),
    renewOwnerText: code => pick(RENEW_OWNER_TEXT, code, UNKNOWN_OWNER),
    renewCapabilityText: code => pick(RENEW_CAPABILITY_TEXT, code, UNKNOWN_REASON),
    sessionSourceText: code => pick(SESSION_SOURCE_TEXT, code, UNKNOWN_SOURCE),
    providerAlignText: code => (code ? pick(PROVIDER_ALIGN_TEXT, code, UNKNOWN_STATE) : ''),
    credentialStateText: code => pick(CREDENTIAL_STATE_TEXT, code, UNKNOWN_STATE),
    checkinFailureText: kind => (kind ? pick(CHECKIN_FAILURE_TEXT, kind, UNKNOWN_FAILURE) : ''),
  };
})();
