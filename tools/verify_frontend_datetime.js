#!/usr/bin/env node
/**
 * 前端安全日期格式化自检（纯 node + vm，不启动后端、不读写数据目录）。
 *
 * 用法：node tools/verify_frontend_datetime.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ROOT = path.resolve(__dirname, '..');
const DIST = path.join(ROOT, 'frontend', 'dist');

function makeCtx() {
  const ctx = {
    console,
    setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    navigator: { language: 'zh-CN' },
    location: { reload() {} },
    document: {
      querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
      removeEventListener() {}, getElementById: () => null,
      createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, querySelector: () => null }),
    },
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  ctx.Icon = () => '';
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(DIST, 'js', 'ui.js'), 'utf8'), ctx, { filename: 'ui.js' });
  return ctx;
}

const failures = [];
function check(name, fn) {
  try {
    fn();
    console.log('  PASS ' + name);
  } catch (e) {
    failures.push(name + ': ' + e.message);
    console.log('  FAIL ' + name + ' -> ' + e.message);
  }
}

const ctx = makeCtx();
// 2026-12-28：秒级时间戳（1766745600）从「非法」挪到「合法」—— 前端现在按绝对值自动识别秒 / 毫秒，
// 这正是这次修掉的错位。0 仍然是非法的（脏值，不是 1970）。
const INVALID_EXPRS = ['undefined', 'null', "''", '0', "'not-a-date'"];

check('六类非法输入 fmtDT / fmtDate 不抛错且返回占位 —', () => {
  for (const expr of INVALID_EXPRS) {
    const dt = vm.runInContext('fmtDT(' + expr + ')', ctx);
    assert.strictEqual(dt, '—', 'fmtDT(' + expr + ') 应返回占位，实际 ' + JSON.stringify(dt));
    const day = vm.runInContext('fmtDate(' + expr + ')', ctx);
    assert.strictEqual(day, '—', 'fmtDate(' + expr + ') 应返回占位，实际 ' + JSON.stringify(day));
  }
});

check('六类非法输入 toSafeISOString 不抛 RangeError 并返回 null', () => {
  for (const expr of INVALID_EXPRS) {
    const iso = vm.runInContext('toSafeISOString(' + expr + ')', ctx);
    assert.strictEqual(iso, null, 'toSafeISOString(' + expr + ') 应返回 null，实际 ' + JSON.stringify(iso));
  }
  // 自定义占位
  assert.strictEqual(vm.runInContext('fmtDT(null, "无")', ctx), '无');
});

check('额外脏值（NaN/Infinity/false/越界日期/数组/对象）同样回落占位', () => {
  for (const expr of ['NaN', 'Infinity', '-Infinity', 'false', 'true', '99999999999999999999', "'99999-99-99'", '[]', '{}']) {
    assert.strictEqual(vm.runInContext('fmtDT(' + expr + ')', ctx), '—', expr);
    assert.strictEqual(vm.runInContext('toSafeISOString(' + expr + ')', ctx), null, expr);
  }
});

check('合法 ISO 与毫秒时间戳仍正确格式化', () => {
  assert.strictEqual(vm.runInContext('fmtDT("2026-12-25T08:05:00")', ctx), '2026-12-25 08:05');
  assert.strictEqual(vm.runInContext('fmtDate("2026-12-25T08:05:00")', ctx), '2026-12-25');
  assert.strictEqual(vm.runInContext('fmtDT("2026-12-25 08:05:00")', ctx), '2026-12-25 08:05');
  const ms = Date.parse('2026-12-25T00:00:00.000Z');
  const expectedLocal = vm.runInContext('fmtDT(new Date(' + ms + ').toISOString())', ctx);
  assert.strictEqual(vm.runInContext('fmtDT(' + ms + ')', ctx), expectedLocal, '毫秒时间戳应按本地时间格式化');
  assert.strictEqual(vm.runInContext('toSafeISOString("' + '2026-12-25T08:05:00' + '")', ctx), new Date('2026-12-25T08:05:00').toISOString());
  assert.strictEqual(vm.runInContext('toSafeISOString(' + ms + ')', ctx), new Date(ms).toISOString());
});

check('秒级与毫秒级时间戳解析成同一时刻', () => {
  const sec = 1766745600;
  const dtSec = vm.runInContext('fmtDT(' + sec + ')', ctx);
  assert.strictEqual(dtSec, vm.runInContext('fmtDT(' + sec * 1000 + ')', ctx), '秒与毫秒应当同一结果');
  assert.strictEqual(vm.runInContext('parseDateMs(' + sec + ')', ctx), sec * 1000);
  assert.ok(dtSec.startsWith('202'), '秒级不能再被当成毫秒算成 1970：' + dtSec);
});

check('fmtDT(x).slice(11) 与倒计时不暴露 Invalid Date / NaN', () => {
  for (const expr of INVALID_EXPRS) {
    assert.strictEqual(vm.runInContext('fmtDT(' + expr + ').slice(11)', ctx), '', expr);
  }
});

if (failures.length) {
  console.error('\n自检失败 ' + failures.length + ' 项');
  process.exit(1);
}
console.log('\n全部日期自检通过');
