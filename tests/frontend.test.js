// ทดสอบกฎการแสดงผลของ static/index.html โดยไม่ต้องเปิดเบราว์เซอร์
// รัน: node --test tests/
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");
const script = html.split("<script>")[1].split("</script>")[0].replace(/\ninit\(\);\s*$/, "");
const page = new Function(script + "\nreturn { esc, shortDate, renderAnalysis, GAMBLE_NOTE, fold, parlaySummary };")();

const EMOJI = /\p{Extended_Pictographic}/u;

const side = (name) => ({
  name,
  form: {
    matches: [{ date: "2026-12-01", venue: "H", opponent: "X", gf: 2, ga: 1, xg: 1.5, xga: 0.8, res: "W" }],
    form: "WDL", w: 1, d: 1, l: 1, n: 3,
  },
  rest_days: 4, standing: null, venue_form: null,
});
const analysis = {
  home: { ...side("Home FC"), id: 1 }, away: { ...side("Away FC"), id: 2 },
  h2h: { n: 0, matches: [] }, comments: ["📅 ข้อความทดสอบ", "🚩 อีกบรรทัด"],
  picks: null, market: null, model: null, predicted_xi: null, warnings: [], tip: null,
  injuries: { home: [], away: [] }, confidence: null,
};
const fixture = { date: "2026-12-12T12:00:00+07:00", league: "Test League" };

test("esc() removes emoji and escapes HTML", () => {
  const out = page.esc("📅 <b>ทดสอบ</b>");
  assert.equal(EMOJI.test(out), false);
  assert.ok(out.includes("&lt;b&gt;"));
  assert.ok(out.includes("ทดสอบ"));
});

test("shortDate() gives a Thai short date, and passes unreadable text through", () => {
  assert.ok(page.shortDate("2026-12-06").includes("ธ.ค."));
  assert.equal(page.shortDate(null), "–");
});

test("renderAnalysis() shows the gambling note and five collapsible sections", () => {
  const out = page.renderAnalysis(fixture, analysis);
  assert.ok(out.includes('class="gamble"'), "gambling note missing");
  assert.equal((out.match(/<details class="fold"/g) || []).length, 5);
});

test("renderAnalysis() output has no emoji, even when the server text has them", () => {
  const out = page.renderAnalysis(fixture, analysis);
  assert.equal(EMOJI.test(out), false);
});

test("fold() wraps content in a closed details element", () => {
  const out = page.fold("หัวข้อ", "<p>เนื้อหา</p>");
  assert.ok(out.startsWith('<details class="fold"><summary>หัวข้อ</summary>'));
  assert.ok(!out.includes(" open"));
});

test("parlaySummary() multiplies the odds and computes payout and profit", () => {
  const s = page.parlaySummary(100, [1.5, 2]);
  assert.ok(Math.abs(s.total - 3) < 1e-9);
  assert.ok(Math.abs(s.payout - 300) < 1e-9);
  assert.ok(Math.abs(s.profit - 200) < 1e-9);
});

test("parlaySummary() with no legs returns stake as payout", () => {
  const s = page.parlaySummary(50, []);
  assert.equal(s.total, 1);
  assert.equal(s.payout, 50);
  assert.equal(s.profit, 0);
});
