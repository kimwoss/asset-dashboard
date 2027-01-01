// Use the same merge as the published page. Never write private inputs to logs.
const fs = require("node:fs"), vm = require("node:vm");
const {snap, live} = JSON.parse(fs.readFileSync(0, "utf8"));
const runtime = fs.readFileSync("src/js/90-runtime.js", "utf8");
const ctx = vm.createContext({});
vm.runInContext(fs.readFileSync("src/js/05-data-health.js", "utf8") +
  runtime.slice(runtime.indexOf("function applyLive("), runtime.indexOf("async function loadData(")), ctx);
ctx.applyLive(snap, live);
function check(ok, area) {
  if (!ok) { console.log("::warning title=Ledger verification::Mismatch in " + area); process.exitCode = 1; }
}
const {monthly, balance, financial, spending, review, annual_flow: annual} = live;
const month = live.updated_at.slice(0, 7), year = Number(month.slice(0,4));
const key = s => s.replaceAll(" ", "");
const entries = Object.entries(live.accounts);
check(monthly.periods.at(-1).key === month && entries.length === monthly.accounts.length &&
  entries.every(([id, value]) => monthly.accounts.some(a =>
    key(a.owner + "|" + a.name) === key(id) && a.values.at(-1) === value)), "individual accounts");
check(snap.net_krw === balance.monthly_net && snap.gross_krw === snap.net_krw + snap.debt_krw &&
  live.financial_total === balance.monthly_accounts, "net assets");
check(live.fire.net_worth === snap.net_krw && live.simulation.series[0].net === snap.net_krw &&
  live.fire.current_year === year && live.simulation.series[0].year.includes(String(year)), "retirement");
check(spending.year === year && spending.months.every(m => m.startsWith(year + "-")) &&
  financial.year === year, "calendar");
const prev = monthly.closes[(year-1) + "-12-31"];
check(prev && snap.prev_year.net_krw === prev &&
  (!month.endsWith("-01") || snap.prev_month.net_krw === prev), "closing balances");
const archives = spending.archives || [spending.archive || []];
check(archives[0]?.[0]?.year === year-1 && archives.every(rows => {
  const flow = annual.find(row => row.year === rows[0]?.year);
  return rows.length === 12 && rows.every((r,i) => r.month === i+1 && r.year === rows[0].year) &&
    ((!flow && rows.every(r => r.income === 0 && r.expense === 0)) ||
     (flow && ["income","expense"].every(k =>
       Math.abs(rows.reduce((v,r) => v + r[k], 0) - flow[k]) <= 1)));
}), "archive");
const dividends = [financial.dividend_archive, ...(spending.dividend_archives || [])];
check(review.header_years?.includes(year) && review.header_years.includes(year-1) &&
  review.years.every(y => y <= year) && dividends.some(a => a?.year === year-1), "year-end records");
if (!process.exitCode) console.log("::notice title=Ledger verification::Matched accounts, assets, retirement, year-end balances, spending, review and dividend archive");
