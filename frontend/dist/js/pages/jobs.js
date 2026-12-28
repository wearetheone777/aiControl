// 定时作业（2026-12-28）：GET /api/jobs/overview——周期 / 下次运行 / 上次结果与耗时 / 连续失败。
// 口径：
//   - 作业清单与下次运行时间取调度器自己排出来的那份（后端 Scheduler.job_snapshots），面板不另算一套；
//   - 从未运行过（last_run = null）就写「从未运行」，不编时间、不写 0 秒、不写 1970；
//   - 连续失败达到阈值（后端 attention_failures）的行标红，并写出原因（带最近一次的错误摘要）。
const JOB_THRESHOLD_DEFAULT = 3;
// 常驻作业的中文名（与后端 job_overview.SYSTEM_LABELS 一致）。没登记的作业显示「未知作业」
const JOB_LABELS = {
  report: ['jobs_label_report', '日报'],
  cred_patrol: ['jobs_label_cred_patrol', '凭据巡视'],
  credential_watch: ['jobs_label_credential_watch', '凭据到期前瞻'],
  auto_backup: ['jobs_label_auto_backup', '定时自动备份'],
  daily_digest: ['jobs_label_daily_digest', '每日异常汇总'],
  gw_probe: ['jobs_label_gw_probe', '网关冷却测活'],
  notify_retry: ['jobs_label_notify_retry', '通知失败重发'],
};
// 上一次结果的状态码 → 色调 / 词条 code / 中文兜底
const JOB_STATUS = {
  success: { tone: 'ok', code: 'jobs_status_success', zh: '成功' },
  partial: { tone: 'orange', code: 'jobs_status_partial', zh: '部分成功' },
  failed: { tone: 'failed', code: 'jobs_status_failed', zh: '失败' },
  skipped: { tone: 'gray', code: 'jobs_status_skipped', zh: '跳过' },
};

let _jobsData = null;

// 状态码 → { tone, text }：text 已经是给界面的文案（认得就翻译，认不得就「未知状态」）
function jobsStatusInfo(status) {
  const key = String(status || '');
  const hit = Object.prototype.hasOwnProperty.call(JOB_STATUS, key) ? JOB_STATUS[key]
    : { tone: 'gray', code: 'jobs_status_unknown', zh: '未知状态' };
  return { tone: hit.tone, code: hit.code, text: aicText(hit.code) || hit.zh };
}

function jobsStatusTag(status) {
  const info = jobsStatusInfo(status);
  return tag(info.tone, info.text);
}

// 作业名：常驻作业按 id 查登记表；用户任务的名前缀由后端拼成「任务：xxx」，这里只留任务名（用户起的，不翻）
function jobsLabel(job) {
  const j = job || {};
  if (j.kind === 'task') {
    const label = String(j.label || '').trim();
    const name = label.replace(/^任务：/, '').trim()
      || (j.task_id !== null && j.task_id !== undefined ? '#' + j.task_id : '');
    return name || (aicText('jobs_unknown_label') || '未知作业');
  }
  const known = JOB_LABELS[String(j.id || '')];
  if (known) return aicText(known[0]) || known[1];
  const label = String(j.label || '').trim();
  // 没登记的系统作业：后端拿 id 当名字，宁可说「未知作业」也不把 id 当名称显示
  if (label && label !== String(j.id || '')) return label;
  return aicText('jobs_unknown_label') || '未知作业';
}

// 耗时：毫秒 → 人话；未知（null）就是「未知」，不写 0 秒
function jobsDurationText(ms) {
  const raw = (ms === null || ms === undefined || ms === '') ? NaN : Number(ms);
  if (!Number.isFinite(raw) || raw < 0) return aicText('value_unknown') || '未知';
  if (raw < 1000) {
    const n = Math.max(0, Math.round(raw));
    return aicText('jobs_dur_ms', { n }) || fillTpl('{n} 毫秒', { n });
  }
  const total = Math.round(raw / 1000);
  if (total < 60) return aicText('jobs_dur_sec', { n: total }) || fillTpl('{n} 秒', { n: total });
  const m = Math.floor(total / 60), s = total % 60;
  return aicText('jobs_dur_min_sec', { m, s }) || fillTpl('{m} 分 {s} 秒', { m, s });
}

// 周期：从结构化字段自己说人话（interval 秒数 / cron 表达式），不依赖后端那句话是中文还是英文
function jobsScheduleText(schedule) {
  const s = schedule || {};
  const sec = Number(s.seconds);
  if (s.type === 'interval' && Number.isFinite(sec) && sec > 0) {
    if (sec % 86400 === 0) return aicText('jobs_every_days', { n: sec / 86400 }) || fillTpl('每 {n} 天', { n: sec / 86400 });
    if (sec % 3600 === 0) return aicText('jobs_every_hours', { n: sec / 3600 }) || fillTpl('每 {n} 小时', { n: sec / 3600 });
    if (sec % 60 === 0) return aicText('jobs_every_minutes', { n: sec / 60 }) || fillTpl('每 {n} 分钟', { n: sec / 60 });
    return aicText('jobs_every_seconds', { n: sec }) || fillTpl('每 {n} 秒', { n: sec });
  }
  if (s.type === 'cron' && s.cron) {
    const daily = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(String(s.cron).trim());
    if (daily) {
      const at = pad(daily[2]) + ':' + pad(daily[1]);
      return aicText('jobs_daily_at', { at }) || fillTpl('每天 {at}', { at });
    }
    return aicText('jobs_cron_schedule', { cron: s.cron }) || fillTpl('按 cron 排期：{cron}', { cron: s.cron });
  }
  return aicText('jobs_sched_none') || '未排期';
}

// 下次运行：相对时间（今天 10:25 / 昨天…按 fmtRel 的口径）；没有就是「未知」
function jobsNextText(job, nowMs) {
  const at = (job || {}).next_run;
  const placeholder = aicText('value_unknown') || '未知';
  if (!at) return placeholder;
  return fmtRel(at, { now: nowMs, placeholder });
}

// 下次运行的单元格：跨天时 fmtRel 只给日期，这里补上 fmtDT 的钟点（03:30），悬停看完整时刻
function jobsNextHtml(job, nowMs) {
  const at = (job || {}).next_run;
  if (!at) return esc(jobsNextText(job, nowMs));
  const ms = parseDateMs(at);
  const rel = jobsNextText(job, nowMs);
  // 只有 fmtRel 只给出「纯日期」（跨天的日子）时才补钟点；今天 / 刚刚 / 昨天 这类已经带钟点或本来就不该补
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(rel);
  const text = (ms !== null && dateOnly) ? rel + ' ' + fmtDT(ms).slice(11) : rel;
  return '<span title="' + esc(ms === null ? '' : fmtDT(ms)) + '">' + esc(text) + '</span>';
}

// 连续失败的说明：达到阈值的行才写，带最近一次的错误摘要（后端 last_error，已脱敏截断）
function jobsAttentionReason(job, threshold) {
  const j = job || {};
  const t = Number.isFinite(Number(threshold)) ? Number(threshold) : JOB_THRESHOLD_DEFAULT;
  const n = Number.isFinite(Number(j.consecutive_failures)) ? Number(j.consecutive_failures) : 0;
  const err = String(j.last_error || '').trim();
  if (!err) return aicText('jobs_attention_basic', { n, t }) || fillTpl('连续失败 {n} 次，达到阈值 {t} 次', { n, t });
  return aicText('jobs_attention_detail', { n, t, e: err })
    || fillTpl('连续失败 {n} 次，达到阈值 {t} 次（最近一次：{e}）', { n, t, e: err });
}

// 上次结果与耗时：从未运行就说从未运行；跑过就说状态 + 耗时 + 什么时候跑的
function jobsLastHtml(job, nowMs) {
  const j = job || {};
  const last = j.last_run;
  if (j.never_run || !last) {
    return '<span class="tag dashed">' + esc(aicText('jobs_never_run') || '从未运行') + '</span>';
  }
  const info = jobsStatusInfo(last.status);
  const dur = jobsDurationText(last.duration_ms);
  const startedMs = parseDateMs(last.started_at);
  const when = startedMs === null ? ''
    : '<small class="jobs-when" title="' + esc(fmtDT(startedMs)) + '">' + esc(fmtRel(startedMs, { now: nowMs })) + '</small>';
  return jobsStatusTag(last.status) + ' <span class="hint">'
    + esc(aicText('jobs_duration', { d: dur }) || fillTpl('耗时 {d}', { d: dur })) + '</span>' + when;
}

function jobsRowHtml(job, threshold, nowMs) {
  const j = job || {};
  const alert = !!j.needs_attention;
  const streak = Number.isFinite(Number(j.consecutive_failures)) ? Number(j.consecutive_failures) : 0;
  const reason = alert ? jobsAttentionReason(j, threshold) : '';
  const taskChip = (j.kind === 'task' && j.task_id !== null && j.task_id !== undefined)
    ? ' <span class="chip mono">#' + esc(j.task_id) + '</span>' : '';
  return '<tr class="jobs-row' + (alert ? ' jobs-alert' : '') + '" data-id="' + esc(j.id) + '" data-kind="' + esc(j.kind) + '">'
    + '<td><div class="cell-inline"><b>' + esc(jobsLabel(j)) + '</b>' + taskChip + '</div>'
      + (alert ? '<div class="jobs-why">' + tag('failed', aicText('jobs_attention_tag') || '需要关注')
        + ' <span class="danger-text">' + esc(reason) + '</span></div>' : '') + '</td>'
    + '<td>' + esc(jobsScheduleText(j.schedule)) + '</td>'
    + '<td class="num">' + jobsNextHtml(j, nowMs) + '</td>'
    + '<td>' + jobsLastHtml(j, nowMs) + '</td>'
    + '<td class="num">' + (alert ? tag('failed', String(streak)) : String(streak)) + '</td>'
    + '</tr>';
}

function jobsTableHtml(overview, nowMs) {
  const data = overview || {};
  const jobs = data.jobs || [];
  const anchor = Number.isFinite(nowMs) ? nowMs : parseDateMs(data.generated_at);
  const now = anchor === null || anchor === undefined ? Date.now() : anchor;
  if (!jobs.length) return emptyRow(5, aicText('jobs_empty') || '调度器里还没有作业', 'tasks');
  return jobs.map(job => jobsRowHtml(job, data.attention_failures, now)).join('');
}

async function pageJobs() {
  const r = await API.jobsOverview();
  _jobsData = r || {};
  const s = _jobsData.summary || {};
  const chip = (label, code, value) => '<span class="chip">' + esc(aicText(code) || label) + ' <b>'
    + esc(fmtInt(value, unknownText())) + '</b></span>';
  const threshold = Number.isFinite(Number(_jobsData.attention_failures))
    ? Number(_jobsData.attention_failures) : JOB_THRESHOLD_DEFAULT;
  const generated = parseDateMs(_jobsData.generated_at);
  const generatedHtml = generated === null ? ''
    : ' <span class="hint">' + esc(aicText('jobs_generated_at', { at: fmtRel(generated) })
      || fillTpl('数据生成于 {at}', { at: fmtRel(generated) })) + '</span>';
  return {
    html: '<div class="card">'
      + '<div class="card-h"><span class="card-title">' + esc(aicText('jobs_title') || '定时作业') + '</span>'
      + '<span class="card-hint">' + esc(aicText('jobs_hint')
        || '常驻作业与用户任务的排期') + '</span>'
      + '<span class="card-h-actions">'
      + chip('作业总数', 'jobs_sum_total', s.total)
      + chip('从未运行', 'jobs_never_run', s.never_run)
      + chip('需要关注', 'jobs_attention_tag', s.needs_attention)
      + generatedHtml
      + '<button class="btn sm" type="button" data-act="jobs-refresh">'
      + Icon('refresh', 13) + esc(aicText('jobs_refresh') || '刷新') + '</button></span></div>'
      + '<div class="card-b">'
      // 作业表：1440 宽下原先 overflow（.table-wrap client 1088 / scroll 1405），「上次结果」
      // 「连续失败」被推出可视区。固定布局 + 百分比列宽让表宽恒等于容器；首列 sticky 冻结，
      // 窄屏真横滚时作业名也留在原地（2026-12-28 真实界面验收）。
      + '<div class="table-wrap jobs-wrap"><table class="jobs-table">'
      + '<colgroup><col class="jobs-c-job"><col class="jobs-c-schedule"><col class="jobs-c-next">'
      + '<col class="jobs-c-last"><col class="jobs-c-streak"></colgroup>'
      + '<thead><tr><th>' + esc(aicText('jobs_col_job') || '作业') + '</th>'
      + '<th>' + esc(aicText('jobs_col_schedule') || '周期') + '</th>'
      + '<th>' + esc(aicText('jobs_col_next') || '下次运行') + '</th>'
      + '<th>' + esc(aicText('jobs_col_last') || '上次结果') + '</th>'
      + '<th>' + esc(aicText('jobs_col_streak') || '连续失败') + '</th></tr></thead>'
      + '<tbody id="jobs-tbody">' + jobsTableHtml(_jobsData) + '</tbody>'
      + '</table></div>'
      + '<p class="hint">' + esc(aicText('jobs_threshold_hint', { n: threshold })
        || fillTpl('连续失败达到 {n} 次的作业标红', { n: threshold })) + '</p>'
      + '<p class="hint">' + esc(aicText('jobs_note')
        || '常驻作业的上一次结果记在进程内的账本里，面板重启后从「从未运行」重新开始；用户任务的上一次结果读的是落库的执行记录。') + '</p>'
      + '</div></div>',
    after() {},
  };
}
