// 总览
const TODO_ICON = { no_session: 'user', restricted: 'alert', not_run: 'tasks', checkin_failed: 'alert',
  retry_pending: 'clock', expire: 'coins', cred_expiring: 'refresh', no_channel: 'bell' };

// ---------------------------------------------------------------- 今日健康摘要（2026-12-28）
// 总览页顶部四格：凭据 / 签到 / 到期 / 作业各一句结论，异常时整卡醒目，四格都能点进对应页面。
// 数据全部来自已经合入的只读接口，面板不另算一套：
//   /api/health/accounts        counts.total / counts.needs_attention + 第一条需关注的 attention_reason
//   /api/checkins/quality?days=1  summary.success_rate / failed / no_data（口径与签到质量区一致）
//   /api/credits/expiry-forecast?days=1  total.count / points / unknown_count / unknown_accounts
//   /api/jobs/overview          summary.needs_attention / partial_count + 最早的一个 next_run
// 口径：未知就是「未知」——没有样本不写 0%，金额未知不按 0 计；时间一律走 fmtRel；partial 单独说，不当失败。
const DH_CELLS = [['cred', 'health', 'user'], ['checkin', 'checkins', 'tasks'],
  ['expiry', 'expiry', 'coins'], ['jobs', 'jobs', 'clock']];

// 词条：中文原文集中在 js/i18n.js 的 TEXT 表，英文由 js/i18n-en.js 翻；没登记的 code 用模板兜底
function dhText(code, tpl, params) {
  return aicText(code, params) || fillTpl(tpl, params);
}
const dhUnknown = () => dhText('value_unknown', '未知');
// 待办行的文案：后端已经给成品（title / detail 中文，title_en / detail_en 英文，口径见
// services/report_text.MESSAGES 的 todo.*），这里只挑语言、不再让 DOM 层正则二次加工——
// 2026-12-29 英文界面就是在这里半翻的（「Total 14264 分，最早 …」「next …; 午间补跑 + expires检查」）。
const dashTodoEn = () => !!(window.I18N && window.I18N.lang === 'en');
function dashTodoText(item, key) {
  const row = item || {};
  const zh = String(row[key] || '');
  const en = row[key + '_en'];
  return dashTodoEn() && en ? String(en) : zh;
}
// 数字或 null：0 是有效值（真的没有），只有缺字段 / 空串 / 非数字才算未知
function dhNum(value) {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
// 作业格「下一次运行」：取调度器给的 next_run 里最早的那个；全部为 null 就是未知（不编时间）
function dhNextRunMs(jobs) {
  let best = null;
  for (const job of ((jobs && jobs.jobs) || [])) {
    const ms = parseDateMs(job && job.next_run);
    if (ms !== null && (best === null || ms < best)) best = ms;
  }
  return best;
}

function dashHealthModel(data, nowMs) {
  const src = data || {};
  const errors = src.errors || {};
  const unknown = dhUnknown();
  const cell = (key, page, icon, label, value, sub, extra) =>
    ({ key, page, icon, label, value, sub, title: '', alert: false, unknown: false, extra: '', ...(extra || {}) });
  const failed = (key, page, icon, label, reason) =>
    cell(key, page, icon, label, unknown,
      dhText('dh_read_failed', '读取失败：{reason}', { reason: reason || unknown }), { unknown: true });
  const cells = {};

  // ① 凭据：多少个要人管；要人管时把第一条的具体原因给出来（后端已经写成带天数的句子）
  const credLabel = dhText('dh_cell_cred', '凭据');
  {
    const health = src.health || {};
    const counts = health.counts || {};
    const total = dhNum(counts.total), needs = dhNum(counts.needs_attention);
    if (errors.health || total === null || needs === null) {
      cells.cred = failed('cred', 'health', 'user', credLabel, errors.health);
    } else if (!total) {
      cells.cred = cell('cred', 'health', 'user', credLabel, '0', dhText('dh_cred_empty', '还没有账号'));
    } else if (needs > 0) {
      const first = (health.accounts || []).find(a => a && a.needs_attention) || {};
      const reason = String(first.attention_reason || '').trim();
      cells.cred = cell('cred', 'health', 'user', credLabel,
        dhText('dh_cred_alert_value', '需关注 {n}', { n: needs }),
        reason || dhText('dh_cred_alert_sub', '共 {n} 个账号需处理', { n: needs }),
        { title: reason, alert: true });
    } else {
      cells.cred = cell('cred', 'health', 'user', credLabel, dhText('dh_cred_ok_value', '正常'),
        dhText('dh_cred_ok_sub', '{n} 个账号都正常', { n: total }));
    }
  }

  // ② 签到：今日成功率与失败数；没有可判定的记录（no_data / success_rate=null）就是未知，不是 0%
  const ckLabel = dhText('dh_cell_checkin', '签到');
  {
    const summary = (src.quality || {}).summary || {};
    const rate = dhNum(summary.success_rate), failedCount = dhNum(summary.failed);
    const noData = summary.no_data === true;
    if (errors.quality || (!noData && rate === null)) {
      cells.checkin = failed('checkin', 'checkins', 'tasks', ckLabel, errors.quality);
    } else if (noData) {
      cells.checkin = cell('checkin', 'checkins', 'tasks', ckLabel, unknown,
        dhText('dh_checkin_no_data', '今日没有可判定的签到'), { unknown: true });
    } else {
      const pct = fmtPct(rate * 100, 1, unknown);
      const bad = failedCount !== null && failedCount > 0;
      cells.checkin = cell('checkin', 'checkins', 'tasks', ckLabel, pct,
        bad ? dhText('dh_checkin_failed_sub', '失败 {n} 次', { n: failedCount })
          : dhText('dh_checkin_ok_sub', '今日没有失败'),
        { alert: bad });
    }
  }

  // ③ 到期：24 小时内（今天到明天，与到期面板「N 天内」同口径）。金额未知的条目只算已知部分，
  //    整账号没有到期数据时给「未知」，绝不写「0 积分 / 0 笔」
  const expLabel = dhText('dh_cell_expiry', '积分到期');
  {
    const total = (src.expiry || {}).total || {};
    const count = dhNum(total.count), points = dhNum(total.points);
    const unknownItems = dhNum(total.unknown_count), unknownAccounts = dhNum(total.unknown_accounts);
    if (errors.expiry || count === null || unknownItems === null) {
      cells.expiry = failed('expiry', 'expiry', 'coins', expLabel, errors.expiry);
    } else if (!count) {
      if (unknownAccounts !== null && unknownAccounts > 0) {
        cells.expiry = cell('expiry', 'expiry', 'coins', expLabel, unknown,
          dhText('dh_expiry_unknown_sub', '{n} 个账号没有到期数据', { n: unknownAccounts }), { unknown: true });
      } else {
        cells.expiry = cell('expiry', 'expiry', 'coins', expLabel,
          dhText('dh_expiry_none_value', '没有到期'), dhText('dh_expiry_none_sub', '24 小时内没有到期'));
      }
    } else {
      const allUnknown = points === null || unknownItems >= count;
      const pointsText = allUnknown ? dhText('dh_expiry_unknown_value', '金额未知')
        : dhText('dh_expiry_points_value', '{points} 积分', { points: fmtGroup(points, unknown) });
      const sub = unknownItems > 0
        ? dhText('dh_expiry_partial_sub', '{n} 笔（{unknown} 笔金额未知）', { n: count, unknown: unknownItems })
        : dhText('dh_expiry_count_sub', '{n} 笔将在 24 小时内到期', { n: count });
      // 接口还给了 total.unknown_accounts / partial：有些账号根本没有到期数据。
      // 只报「12 笔」会让人以为 12 笔就是全部——格子里再补一句，绝不把无数据的账号咽下去
      // （2026-12-28 真实界面验收：unknown_accounts=7 没出现在界面上）。
      const moreUnknown = (unknownAccounts !== null && unknownAccounts > 0)
        ? dhText('dh_expiry_unknown_accounts_more', '另有 {n} 个账号没有到期数据', { n: unknownAccounts })
        : '';
      cells.expiry = cell('expiry', 'expiry', 'coins', expLabel, pointsText, sub,
        { alert: true, extra: moreUnknown });
    }
  }

  // ④ 作业：需关注个数 + 下一次运行；部分成功（partial）单独说一句，不并进失败
  const jobLabel = dhText('dh_cell_jobs', '作业');
  {
    const jobs = src.jobs || {};
    const summary = jobs.summary || {};
    const total = dhNum(summary.total), needs = dhNum(summary.needs_attention);
    const partial = dhNum(summary.partial_count);
    const nextMs = dhNextRunMs(jobs);
    if (errors.jobs || total === null || needs === null) {
      cells.jobs = failed('jobs', 'jobs', 'clock', jobLabel, errors.jobs);
    } else {
      const nextText = nextMs === null
        ? dhText('dh_jobs_no_next', '下次运行未知')
        : dhText('dh_jobs_next', '下次运行 {rel}', { rel: fmtRel(nextMs, { now: nowMs, placeholder: unknown }) });
      const sub = partial > 0
        ? nextText + ' · ' + dhText('dh_jobs_partial', '部分成功 {n} 个（不算失败）', { n: partial })
        : nextText;
      cells.jobs = cell('jobs', 'jobs', 'clock', jobLabel,
        needs > 0 ? dhText('dh_jobs_alert_value', '需关注 {n}', { n: needs }) : dhText('dh_jobs_ok_value', '正常'),
        sub, { alert: needs > 0 });
    }
  }

  const list = DH_CELLS.map(([key]) => cells[key]);
  const alerts = list.filter(item => item.alert).length;
  const unknowns = list.filter(item => item.unknown).length;
  const hint = alerts
    ? dhText('dh_hint_alert', '发现 {n} 处需要关注', { n: alerts })
    : unknowns
      ? dhText('dh_hint_unknown', '有 {n} 项读不到（未知），其余正常', { n: unknowns })
      : dhText('dh_hint_ok', '今天没有需要处理的事');
  return { cells: list, alerts, unknowns, hint };
}

function dashHealthCardHtml(model) {
  const m = model || { cells: [], alerts: 0, hint: '' };
  const cells = (m.cells || []).map(item => `
      <button type="button" class="dh-cell${item.alert ? ' dh-alert-cell' : ''}"
        data-act="go" data-arg="${esc(item.page)}" data-role="dh-cell" data-key="${esc(item.key)}"
        title="${esc(item.title || item.sub || '')}">
        <span class="dh-h">${Icon(item.icon, 14)}<span>${esc(item.label)}</span></span>
        <b class="dh-v${item.alert ? ' danger' : ''}${item.unknown ? ' unknown' : ''}">${esc(item.value)}</b>
        <small class="dh-s">${esc(item.sub)}</small>
        ${item.extra ? `<small class="dh-s dh-s-extra" data-role="dh-extra">${esc(item.extra)}</small>` : ''}
      </button>`).join('');
  return `<div class="card dh wide${m.alerts ? ' dh-alert' : ''}" data-role="dash-health" data-alerts="${m.alerts || 0}">
        <div class="card-h"><span class="card-title">${esc(dhText('dh_title', '今日健康摘要'))}</span>
          <span class="card-hint" data-role="dh-hint">${esc(m.hint || '')}</span>
          <button class="btn sm ghost" type="button" data-act="doc-open"
            title="${esc(aicText('doc_sub') || '凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条结论，可复制成 Markdown')}">${esc(aicText('doc_title') || '一键诊断')}</button></div>
        <div class="card-b" style="padding-top:4px"><div class="dh-grid">${cells}</div></div>
      </div>`;
}

// ---------------------------------------------------------------- 凭据告警条（2026-12-29）
// 为什么要在首页顶上：12-28 用户定了「通知渠道先不配」，千问 #39 的两条到期预警（提前 42.6h / 18.6h）
// 全部按 skipped 落库，面板上没有任何出口，账号在 12-29 02:05 静默过期。没有通知渠道时，这张条就是唯一出口。
// 数据源是后端未读台账（/api/credential-alerts，按 账号+事件类型+日期 去重、落库、重启不丢），
// 这里只做展示与「点掉」：跳转复用账号详情（里面就是续期 / 重新导入登录态的入口）。
// 口径：没有未读就整块不渲染（不占空间）；接口读不到也不渲染，绝不让首页开天窗或报错。
const CRED_ALERT_KIND_TAG = { no_session: 'failed', expired: 'failed', renew_failed: 'orange', expiring_soon: 'warn',
  // 备份演练的结论也进这个台账（同一个去重口径、同一个未读出口），但它不是账号问题
  backup_drill_inconsistent: 'failed', backup_drill_failed: 'failed',
  // 签到同根因连续失败（2026-12-29）：有账号可跳、要人去看失败明细，所以是需关注而不是失败
  checkin_failure_streak: 'orange',
  // 签到积分对账差异（2026-12-30）：账目对不上，要人去核签到记录与流水；不是凭据问题
  ledger_recon_diff: 'orange' };
// 系统级告警（没有对应账号）：不给「去处理」（没有账号详情可跳）
const CRED_ALERT_SYSTEM_KINDS = { backup_drill_inconsistent: 1, backup_drill_failed: 1 };
// 没有到期时间的类型：不显示「还剩多久」。签到连续失败说的是签到，跟 token 到期没有关系，
// 写成「到期时间未知」会让人以为凭据出了问题
const CRED_ALERT_NO_EXPIRY = { backup_drill_inconsistent: 1, backup_drill_failed: 1,
  checkin_failure_streak: 1,
  // 对账差异说的是账目，跟 token 到期没关系：写「到期时间未知」会把人带到凭据上去
  ledger_recon_diff: 1 };
// 原因认不出时的兜底句按 kind 选：对着签到告警说「凭据需要处理」是错的
const CRED_ALERT_REASON_FALLBACK = {
  backup_drill_inconsistent: 'cred_alert_reason_system_unknown',
  backup_drill_failed: 'cred_alert_reason_system_unknown',
  checkin_failure_streak: 'cred_alert_reason_checkin_failure_streak',
  ledger_recon_diff: 'cred_alert_reason_ledger_recon_diff',
};

// 告警条的全部文案走 code（js/i18n.js 的 ALERT_TEXT 中英各一份）：标题、数量单位、列名、
// 类型标签、原因与剩余时间都不在这里拼中文——英文界面曾出现「13 items凭据告警未读」，
// 根因就是「中文整句 + DOM 层正则翻译」只翻掉了数字那半句。
function credAlertText(code, params) {
  return (window.I18N && I18N.alertText) ? I18N.alertText(code, params) : '';
}
const credAlertEn = () => !!(window.I18N && I18N.lang === 'en');

// 类型标签：中文沿用后端 kind_label（与改动前一致），英文按 kind 码出英文；未知 kind 走兜底
function credAlertKindText(item) {
  const kind = String((item && item.kind) || '');
  const code = 'cred_alert_kind_' + kind;
  // 登记过才用这条；没登记的 kind 走「Credential alert / 凭据告警」短标签，
  // 不拿 alertText 的兜底长句（那是「原因」用的句子，摆在标签位置读不通）
  const known = !!(window.I18N && I18N.hasAlertText && I18N.hasAlertText(code));
  const label = known ? credAlertText(code) : '';
  if (credAlertEn()) return label || credAlertText('cred_alert_kind_unknown');
  return String((item && item.kind_label) || '') || label || '凭据告警';
}

// 原因：后端给的是 {code, params} 结构化消息 + 中文原文。
// 中文界面用后端原文（逐字与改动前一致）；英文界面按 code 渲染英文，
// 认不出的 code 走英文兜底——绝不把后端的中文长句丢给英文界面。
function credAlertReasonText(item) {
  const row = item || {};
  const msg = row.reason;
  const detail = row.reason_detail;
  const codeOf = node => (node && typeof node === 'object' && node.code) ? node.code : '';
  if (!credAlertEn()) {
    if (row.reason_text) return String(row.reason_text);
    if (typeof msg === 'string') return msg;
    const text = codeOf(msg) ? credAlertText(codeOf(msg), msg.params) : '';
    return text;
  }
  // 老接口 / 老库只有字符串原因时没有 code 可用：给英文兜底句，不回落到中文
  // 系统级告警（备份演练）写台账时只给中文原文，没有结构化码：兜底句不能说「凭据」
  const unknownCode = CRED_ALERT_REASON_FALLBACK[row.kind] || 'cred_alert_reason_unknown';
  const code = codeOf(msg);
  const main = code && code !== 'unknown' ? credAlertText(code, msg.params) : credAlertText(unknownCode);
  return codeOf(detail) ? main + '; ' + credAlertText(codeOf(detail), detail.params) : main;
}

function credAlertRelativeText(item) {
  const row = item || {};
  const rel = row.relative;
  const codeOf = node => (node && typeof node === 'object' && node.code) ? node.code : '';
  if (!credAlertEn()) {
    if (row.relative_text) return String(row.relative_text);
    if (typeof rel === 'string') return rel;
    return codeOf(rel) ? credAlertText(codeOf(rel), rel.params) : '';
  }
  return codeOf(rel) ? credAlertText(codeOf(rel), rel.params) : credAlertText('relative.unknown');
}

// 一键处理（2026-12-29）：每一行给「主按钮 + 次按钮」，动作与落点都由后端按 kind 给
// （映射只在 services/alert_actions.ACTION_PLANS 一处，面板不自己猜该做什么）。
// 按钮点下去只做两件事：把这次动作登记到后端（并只读重查），然后把用户送到对应入口——
// 不重登、不改凭据、不签到、不跑演练；那些写操作仍由用户本人或页内的显式按钮完成。
function credAlertActionBtn(item, node, ghost) {
  if (!node || !node.action) return '';
  const route = node.route || {};
  const text = credAlertText(node.label || ('cred_alert_act_' + node.action));
  return `<button class="btn sm${ghost ? ' ghost' : ''}" type="button" data-act="cred-alert-act"
        data-id="${esc(String(item.id || ''))}" data-action="${esc(node.action)}"
        data-page="${esc(route.page || '')}" data-go="${esc(route.act || '')}"
        data-account-id="${esc(String(route.account_id || ''))}">${esc(text)}</button>`;
}

// 「上次尝试」：解决了的那条已经归档，所以这里只会出现「还没解决」的尝试记录；
// 让下一次点开的人看见「试过什么、什么时候、结果如何」，不用从头猜。
function credAlertAttemptText(item) {
  const attempt = (item || {}).attempt;
  if (!attempt || !attempt.at) return '';
  return credAlertText('cred_alert_attempt_line', {
    at: String(attempt.at).replace('T', ' ').slice(0, 16),
    action: attempt.label ? credAlertText(attempt.label) : '',
    result: credAlertText('cred_alert_attempt_' + (attempt.result || 'unknown')),
  });
}

function credAlertRowHtml(item) {
  const id = esc(String(item.id || ''));
  const accountId = esc(String(item.account_id || ''));
  const cls = CRED_ALERT_KIND_TAG[item.kind] || 'warn';
  // 系统级告警（备份演练结论）：不给「去处理」（没有账号详情可跳）；「还剩多久」另看 CRED_ALERT_NO_EXPIRY
  const system = !!CRED_ALERT_SYSTEM_KINDS[item.kind];
  const rel = CRED_ALERT_NO_EXPIRY[item.kind] ? '' : credAlertRelativeText(item);
  const tail = rel ? ` · <span data-role="cred-alert-relative">${esc(rel)}</span>` : '';
  const attempt = credAlertAttemptText(item);
  // 老接口（没有 actions）时退回改动前的单个「去处理」：面板升级不该让行变成没有出口
  const plan = item.actions || null;
  const actions = plan
    ? credAlertActionBtn(item, plan.primary, false) + credAlertActionBtn(item, plan.secondary, true)
    : (system ? '' : `<button class="btn sm" type="button" data-act="detail" data-id="${accountId}">${esc(credAlertText('cred_alert_btn_detail'))}</button>`);
  return `<div class="row cred-alert-row" data-role="cred-alert-row" data-id="${id}" data-kind="${esc(item.kind || '')}">
      <span class="cred-alert-acct">${avatar(item.alias, String(item.account_id))}
        <b data-i18n-skip title="${esc(item.alias)}">${esc(item.alias)}</b></span>
      <div class="row-main">
        <small><span class="tag ${esc(cls)}">${esc(credAlertKindText(item))}</span>
          <span data-role="cred-alert-reason">${esc(credAlertReasonText(item))}</span>${tail}</small>
        ${attempt ? `<small class="cred-alert-attempt" data-role="cred-alert-attempt">${esc(attempt)}</small>` : ''}
      </div>
      <span class="cred-alert-acts">
        ${actions}
        <button class="btn sm ghost" type="button" data-act="cred-alert-read" data-id="${id}">${esc(credAlertText('cred_alert_btn_read'))}</button>
      </span>
    </div>`;
}

function credAlertBarHtml(alerts) {
  const count = dhNum(alerts && alerts.unread);
  if (!count) return '';
  const items = (alerts.items || []).slice(0, 20);
  const first = items[0] || {};
  // 副标题同样走整句模板：中文用「：」、英文用「: 」，不在页面里拼半句
  const sub = first.alias
    ? credAlertText('cred_alerts_sub', { alias: first.alias, kind: credAlertKindText(first), reason: credAlertReasonText(first) })
    : '';
  // 数量与单位一起走词条：英文按 1 alert / 13 alerts 选单复数，数字与文字之间有空格
  const title = credAlertText('cred_alerts_title', { n: count });
  // 展开列表的列名（三层：账号 / 类型与原因 / 操作），与行内的三列对齐
  const head = `<div class="cred-alerts-head" data-role="cred-alerts-head">
        <span>${esc(credAlertText('cred_alerts_head_account'))}</span>
        <span>${esc(credAlertText('cred_alerts_head_reason'))}</span>
        <span>${esc(credAlertText('cred_alerts_head_actions'))}</span>
      </div>`;
  // 超过上限时不再堆长句，给一句固定文案指路（未读总量由角标给）
  const more = count > items.length
    ? `<div class="hint" data-role="cred-alerts-more">${esc(credAlertText('cred_alerts_more'))}</div>`
    : '';
  return `<details class="card wide cred-alerts" data-role="dash-cred-alerts" data-unread="${count}">
      <summary class="cred-alerts-sum" data-act="cred-alert-open">
        <span class="cred-alerts-badge" data-role="cred-alerts-badge">${count}</span>
        <span class="row-main">
          <b data-role="cred-alerts-title">${esc(title)}</b>
          <small data-role="cred-alerts-sub" data-i18n-skip>${esc(sub)}</small>
        </span>
        <span class="hint">${esc(credAlertText('cred_alerts_hint'))}</span>
      </summary>
      <div class="cred-alerts-list" data-role="cred-alerts-list">${head}${items.map(credAlertRowHtml).join('')}${more}
        <div class="cred-alerts-foot">
          <button class="btn sm ghost" type="button" data-act="cred-alerts-read-all">${esc(credAlertText('cred_alerts_read_all'))}</button>
        </div>
      </div>
    </details>`;
}

// 角标就地同步：数剩下的行，别整页重绘（重绘会把刚展开的清单收起来，用户正要点「去处理」）
function credAlertSyncBadge(root) {
  if (!root) return 0;
  const left = root.querySelectorAll('[data-role="cred-alert-row"]').length;
  root.dataset.unread = String(left);
  const badge = root.querySelector('[data-role="cred-alerts-badge"]');
  if (badge) badge.textContent = String(left);
  const title = root.querySelector('[data-role="cred-alerts-title"]');
  if (title) title.textContent = left ? credAlertText('cred_alerts_title', { n: left }) : credAlertText('cred_alerts_all_read');
  const hint = root.querySelector('.cred-alerts-sum .hint');
  if (hint && !left) hint.textContent = credAlertText('cred_alerts_read_hint');
  return left;
}

async function credAlertMarkAllRead(el, drop) {
  const root = (el && el.closest && el.closest('[data-role="dash-cred-alerts"]'))
    || document.querySelector('[data-role="dash-cred-alerts"]');
  try {
    const out = await API.credAlertsRead({ all: true });
    if (root) {
      if (drop) root.remove();
      else {
        root.dataset.unread = '0';
        const badge = root.querySelector('[data-role="cred-alerts-badge"]');
        if (badge) badge.textContent = '0';
        const title = root.querySelector('[data-role="cred-alerts-title"]');
        if (title) title.textContent = credAlertText('cred_alerts_all_read');
        const hint = root.querySelector('.cred-alerts-sum .hint');
        if (hint) hint.textContent = credAlertText('cred_alerts_read_hint');
      }
    }
    const left = dhNum(out && out.unread);
    toast(left ? credAlertText('cred_alerts_title', { n: left }) : credAlertText('cred_alerts_all_read'), 'ok');
    return out;
  } catch (err) {
    toast(credAlertText('cred_alert_read_failed', { reason: (err && err.message) || '' }), 'err');
    throw err;
  }
}

async function credAlertReadOne(el) {
  const row = el.closest('[data-role="cred-alert-row"]');
  const root = el.closest('[data-role="dash-cred-alerts"]');
  try {
    await API.credAlertsRead({ ids: [Number(el.dataset.id)] });
    if (row) row.remove();
    credAlertSyncBadge(root);
    toast(credAlertText('cred_alert_marked_read'), 'ok');
  } catch (err) {
    toast(credAlertText('cred_alert_read_failed', { reason: (err && err.message) || '' }), 'err');
    throw err;
  }
}

// ---------------------------------------------------------------- 一键处理（2026-12-29）
// 一条告警点下去的顺序：① 登记这次动作（后端只读重查，解决就归档）② 把人送到该类型的入口。
// 落点（页面 / 页内动作 / 账号）全部由后端给，面板只解释，不自己判断「该做什么」——
// 映射只写一处，英文界面与中文界面走的也是同一份。
function credAlertRoute(el) {
  const d = (el && el.dataset) || {};
  const route = { page: String(d.page || '') };
  if (d.go) route.act = String(d.go);
  if (d.accountId) route.account_id = Number(d.accountId);
  return route;
}

// 送到入口：账号类落点直接开详情 / 凭据编辑器，演练详情直接开弹窗；其余就是切到那个页面，
// 页内的按钮才是真正的写入口（重跑演练、重跑签到都由用户点）。
async function credAlertGo(route) {
  const r = route || {};
  const page = String(r.page || '');
  const here = (typeof current === 'string') ? current : '';
  if (page && page !== here && typeof render === 'function') await render(page);
  const id = Number(r.account_id || 0);
  if (r.act === 'detail' && id && typeof openAccountDetail === 'function') return openAccountDetail(id);
  if (r.act === 'credential' && id && typeof openCredentialEditor === 'function') return openCredentialEditor(id);
  if (r.act === 'drill_detail' && typeof showJobsDrillDetail === 'function') return showJobsDrillDetail();
  return page;
}

// 行内就地改写「上次尝试」：已解决的那条整行收掉，没解决的把本次结果写上去（不整页重绘）
function credAlertAttemptInto(row, attempt) {
  if (!row || !attempt || !attempt.at) return;
  let line = row.querySelector('[data-role="cred-alert-attempt"]');
  if (!line) {
    const main = row.querySelector('.row-main');
    if (!main) return;
    line = document.createElement('small');
    line.className = 'cred-alert-attempt';
    line.setAttribute('data-role', 'cred-alert-attempt');
    main.appendChild(line);
  }
  line.textContent = credAlertAttemptText({ attempt });
}

async function credAlertAct(el) {
  const row = (el && el.closest) ? el.closest('[data-role="cred-alert-row"]') : null;
  const id = Number((el && el.dataset && el.dataset.id) || (row && row.dataset.id) || 0);
  const action = String((el && el.dataset && el.dataset.action) || '');
  const route = credAlertRoute(el);
  let out = null;
  try {
    out = await API.credAlertAct({ id, action });
  } catch (err) {
    toast(credAlertText('cred_alert_act_failed', { reason: (err && err.message) || '' }), 'err');
    return null;
  }
  const at = String((out && out.attempt && out.attempt.at) || '').replace('T', ' ').slice(0, 16);
  if (out && out.resolved) {
    const root = (row && row.closest) ? row.closest('[data-role="dash-cred-alerts"]') : null;
    if (row && typeof row.remove === 'function') row.remove();
    credAlertSyncBadge(root || document.querySelector('[data-role="dash-cred-alerts"]'));
    toast(credAlertText('cred_alert_act_resolved', { at }), 'ok');
  } else {
    credAlertAttemptInto(row, out && out.attempt);
    toast(credAlertText('cred_alert_act_unresolved', { at }), 'ok');
  }
  await credAlertGo(route);
  return out;
}

// 待办行整块抽出来：英文界面要在真页面渲染里断言这几条不再半翻（tests/test_en_residue_two.py）。
// 文案只按语言挑成品（dashTodoText），子件（图标 / 计数 / 按钮）照旧。
function dashTodoRowsHtml(todos, todosErr) {
  if (todosErr) return emptyBlock('待办加载失败：' + todosErr, 'alert') + retryBlock();
  const items = (todos && todos.items) || [];
  if (!items.length) return `<div class="all-clear">${Icon('check', 16)}一切正常，没有要处理的事</div>`;
  return items.map(x => `
    <div class="row todo ${x.level}">
      ${Icon(TODO_ICON[x.key] || 'bell', 15)}
      <div class="row-main"><b>${esc(dashTodoText(x, 'title'))}</b><small>${esc(dashTodoText(x, 'detail'))}</small></div>
      ${x.count ? `<span class="pts">${x.count}<small>项</small></span>` : ''}
      <button class="btn sm ghost" data-act="${x.action === 'checkin' ? 'checkin-now' : 'go'}"
        ${x.action === 'checkin' ? '' : `data-arg="${x.page}"`}>${x.action === 'checkin' ? '去签到' : '查看'}</button>
    </div>`).join('');
}

async function pageDashboard() {
  // 待办 / 余额趋势 / 健康摘要四路失败要单独记下来：失败不能被当成「一切正常」或「还没有快照」的空态
  let todosErr = '', trendErr = '', healthErr = '', qualityErr = '', expiryErr = '', jobsErr = '';
  const errMsg = err => (err && err.message) || '请求失败';
  const [d, todos, trend, health, quality, expiry, jobs, alerts] = await Promise.all([
    API.dashboard(),
    API.todos().catch(err => { todosErr = errMsg(err); return { items: [], count: 0, issues: 0 }; }),
    API.creditTrend(null, 14).catch(err => { trendErr = errMsg(err); return null; }),
    API.healthAccounts({ sort: 'severity', days: 7 }).catch(err => { healthErr = errMsg(err); return null; }),
    API.checkinsQuality({ days: 1 }).catch(err => { qualityErr = errMsg(err); return null; }),
    API.expiryForecast(1).catch(err => { expiryErr = errMsg(err); return null; }),
    API.jobsOverview().catch(err => { jobsErr = errMsg(err); return null; }),
    // 凭据告警条：读不到就当没有未读（返回 null → 整块不渲染），首页其余卡片照旧
    (API.credAlerts ? API.credAlerts().catch(() => null) : Promise.resolve(null))]);
  const t = d.today, e = d.expiring;
  const items = e.items || [];
  // 金额未知的到期条目（库里是占位 0）不能写成「0 积分」：读着像「到期也不心疼」
  const expRows = items.length ? items.map(x => {
    const known = dhNum(x.points) !== null && dhNum(x.points) > 0;
    return `
    <div class="row">
      ${avatar(x.alias, String(x.account_id))}
      <div class="row-main"><b title="${esc(x.alias)}">${esc(x.alias)}</b><small>${esc(fmtDate(x.expire_at))} 过期${x.estimated ? '（按平台规则估算）' : ''}</small></div>
      <span class="pts${x.days_left <= 3 ? ' danger' : ''}">${known ? esc(x.points) : esc(dhUnknown())}${known ? '<small>积分</small>' : ''}</span>
      ${tag(x.level, x.days_left <= 0 ? '今天到期' : x.days_left + ' 天后')}
    </div>`;
  }).join('') : emptyBlock('暂无即将过期的积分', 'check');
  const more = e.count > items.length
    ? `<div class="hint" style="text-align:center;padding-top:10px">还有 ${e.count - items.length} 项，见积分中心</div>` : '';

  const todoRows = dashTodoRowsHtml(todos, todosErr);

  // 未知日（known=false，一个快照都没有）给 null：renderChart 会断开，不再把「没快照」画成余额 0
  const balancePoints = (trend?.points || []).map(p => ({
    label: p.date.slice(5),
    value: p.known === false ? null : p.balance,
    known: p.known !== false,
    observed: p.observed,
  }));
  // 近 7 日签到趋势：当天一条签到记录都没有就是未知（那天没跑），不是「成功 0 次」
  const signinPoints = (d.trend || []).map(x => ({
    label: x.date.slice(5),
    value: x.records ? x.success : null,
    known: !!x.records,
    records: x.records || 0,
  }));
  const change = trend?.change;
  const balanceCard = trendErr ? emptyBlock('余额趋势加载失败：' + trendErr, 'alert') + retryBlock() : trend && !trend.empty ? `
    <div class="chart" id="balance-chart"></div>
    <p class="hint">余额取平台回读到的真实值，${trend.coverage.observed}/${trend.coverage.days} 天有快照${trend.coverage.observed === trend.coverage.days ? '' : '，其余沿用上一次（图上空心点）'}。
      ${change ? `两周内${change > 0 ? '多了 ' + change : '少了 ' + Math.abs(change)} 分。` : ''}</p>`
    : `${emptyBlock('还没有余额快照', 'coins')}<p class="hint" style="text-align:center">给账号加一个「刷新余额」动作，或在任务里勾上它，就会开始记录每天的真实余额。</p>`;

  // 今日健康摘要：固定放在最上面（不受首页卡片显隐 / 排序影响），第一眼就能看出今天有没有事
  const healthModel = dashHealthModel({
    health, quality, expiry, jobs,
    errors: { health: healthErr, quality: qualityErr, expiry: expiryErr, jobs: jobsErr },
  }, Date.now());
  const healthCard = dashHealthCardHtml(healthModel);

  // F78 首页卡片显隐：被隐藏的卡片直接不出现在 HTML 里（偏好存 localStorage）；排序在下面按 dashCardOrder() 放进同一个网格
  const show = dashCardVisible;
  const statsHtml = show('stats') ? `<div class="stats wide">
        ${statCard('账号总数', 'user', '', d.accounts.total, `启用中 ${d.accounts.active}`)}
        ${statCard('今日签到成功', 'tasks', 'ok', t.success, `已签到 ${t.already} · 失败 ${t.failed}`)}
        ${statCard('今日获得积分', 'coins', 'accent', `+${fmtInt(t.gained_points, dhUnknown())}`, `流水累计 ${fmtInt(t.ledger_points, dhUnknown())}`)}
        ${statCard('待处理', 'alert', todosErr ? 'warn' : (todos.count ? 'warn' : 'ok'), todosErr ? '—' : todos.count,
          todosErr ? esc('待办读取失败：' + todosErr) : (todos.count ? `共 ${todos.issues} 件事 · 7 天内过期 ${fmtInt(e.points_7d, dhUnknown())} 分` : '一切正常'), !!todosErr)}
      </div>` : '';
  const trendCard = `<div class="card">
          <div class="card-h"><span class="card-title">近 7 日签到趋势</span><span class="card-hint">${esc(dhText('dash_trend_hint', '成功次数 · 空白=当天没有签到记录'))}</span></div>
          <div class="card-b"><div class="chart" id="trend-chart"></div></div>
        </div>`;
  const balanceCardHtml = `<div class="card">
          <div class="card-h"><span class="card-title">近 14 日余额</span><span class="card-hint">全部账号合计</span></div>
          <div class="card-b">${balanceCard}</div>
        </div>`;
  const todoCard = `<div class="card">
          <div class="card-h"><span class="card-title">待办</span><span class="card-hint">${todos.count ? todos.count + ' 项要处理' : '出问题时才出现'}</span>
            <button class="btn sm ghost" data-act="go" data-arg="settings" style="margin-left:auto">通知设置</button></div>
          <div class="card-b" style="padding-top:4px">${todoRows}</div>
        </div>`;
  const expiringCard = `<div class="card">
          <div class="card-h"><span class="card-title">即将过期</span><span class="card-hint">按剩余天数排序</span></div>
          <div class="card-b" style="padding-top:4px">${expRows}${more}</div>
        </div>`;
  const stripHtml = show('tasks') ? `<div class="card strip wide">
        <span class="strip-item">任务总数<b>${d.tasks.total}</b></span>
        <span class="strip-item">启用中<b>${d.tasks.enabled}</b></span>
        <span class="strip-item">上次执行<b>${d.tasks.last_run ? fmtDT(d.tasks.last_run) : '尚未运行'}</b></span>
        <button class="btn sm" data-act="go" data-arg="tasks" style="margin-left:auto">查看任务</button>
      </div>` : '';
  // F78 排序：六块按设置的先后放进同一个两列网格，指标卡和任务条占满整行；全部隐藏时给兜底提示
  const blocks = { stats: statsHtml, trend: show('trend') ? trendCard : '', balance: show('balance') ? balanceCardHtml : '',
    todo: show('todo') ? todoCard : '', expiring: show('expiring') ? expiringCard : '', tasks: stripHtml };
  const shown = dashCardOrder().map(key => blocks[key]).filter(Boolean);
  const allHidden = shown.length ? '' : `<div class="card"><div class="card-b">${emptyBlock('首页卡片都已隐藏', 'inbox')}
        <p class="hint" style="text-align:center">到「通知与平台 → 外观 → 首页卡片」里可以把它们重新打开。</p></div></div>`;
  // 告警条固定在最上面（不受首页卡片显隐 / 排序影响）：有未读就必须第一眼看到
  const credAlerts = credAlertBarHtml(alerts);
  return {
    html: `<div class="dash-grid">${credAlerts}${healthCard}${shown.join('')}${allHidden}</div>`,
    after: () => {
      renderChart(document.getElementById('trend-chart'), signinPoints, {
        unit: '次成功',
        empty: dhText('dash_trend_empty', '这 7 天还没有签到记录'),
        tip: p => (p.known === false || p.value === null
          ? `${esc(p.label)} · ${esc(dhText('dash_trend_unknown', '未知（当天没有签到记录）'))}`
          : `<b>${p.value}</b> 次成功 · ${esc(p.label)} · ${p.records} 条记录`),
      });
      if (balancePoints.length) {
        renderChart(document.getElementById('balance-chart'), balancePoints, {
          empty: dhText('dash_balance_empty_window', '这段窗口里还没有余额快照'),
          tip: p => (p.known === false || p.value === null
            ? `${esc(p.label)} · ${esc(dhText('dash_balance_unknown', '未知（当天及之前没有快照）'))}`
            : `<b>${p.value}</b> 积分 · ${esc(p.label)}${p.observed ? '' : '（沿用上次快照）'}`),
        });
      }
    },
  };
}
