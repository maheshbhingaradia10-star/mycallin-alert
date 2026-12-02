// Cloudflare Worker: only public SlotWatch records, no portal login.
const LIVE = "https://www.slotwat.ch/live?city=all&hours=24&kind=all&page=1&q=&sort=recent&visa=h1b&from=&to=";
const BOOK = "https://www.usvisascheduling.com/";
const END = Date.parse("2027-01-01T05:59:59Z");
const WINDOW = 20 * 60 * 1000;
const MONTH = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ");
const clean = (s) => s.replace(/\s+/g, " ").trim();
const month = (s) => MONTH.indexOf(s.slice(0, 3).toLowerCase());
function parseRow(row, now) {
  if (row[0] !== "Hyderabad" || row[2] !== "H1B") return null;
  const stage = { "OFC Biometrics": "VAC biometrics", "Interview": "consular interview" }[row[1]];
  if (!stage) return null;
  const seen = row[4]?.match(/^(\d{1,2}) ([A-Za-z]{3,4}), (\d{1,2}):(\d{2}) (am|pm) IST(?:\s|$)/i);
  const apt = row[3]?.match(/^(\d{1,2}) ([A-Za-z]{3,4}) (\d{4})(?:\s+(\d+)\s+(?:new\s+)?dates?)?$/i);
  if (!seen || !apt) return null;
  const sm = month(seen[2]), am = month(apt[2]), hour = Number(seen[3]), minute = Number(seen[4]);
  const count = Number(apt[4] || "1");
  if (sm < 0 || am < 0 || hour < 1 || hour > 12 || minute > 59 || !Number.isSafeInteger(count) || count < 1) return null;
  const localNow = new Date(now + 19800000);
  const aptDate = new Date(Date.UTC(Number(apt[3]), am, Number(apt[1])));
  if (aptDate.getUTCDate() !== Number(apt[1]) || aptDate.getUTCMonth() !== am) return null;
  const aptISO = aptDate.toISOString().slice(0, 10);
  if (aptISO <= localNow.toISOString().slice(0, 10)) return null;
  const localYear = localNow.getUTCFullYear();
  const stamp = [localYear - 1, localYear, localYear + 1].map(y => Date.UTC(y, sm, Number(seen[1]), hour % 12 + (seen[5].toLowerCase() === "pm" ? 12 : 0), minute))
    .find(ms => new Date(ms).getUTCDate() === Number(seen[1]) && new Date(ms).getUTCMonth() === sm && now - (ms - 19800000) >= 0 && now - (ms - 19800000) <= WINDOW);
  if (stamp === undefined) return null;
  return {stage, day:aptISO, count, observed:new Date(stamp - 19800000).toISOString()};
}
async function check(now) {
  const response = await fetch(LIVE, {signal:AbortSignal.timeout(8000)});
  if (!response.ok) throw new Error("SlotWatch HTTP " + response.status);
  const rows = [];
  let row = null, cell = null;
  const transformer = new HTMLRewriter()
    .on("table tr", {element(el) {row = []; el.onEndTag(() => {rows.push(row); row = null;});}})
    .on("table tr th, table tr td", {
      element(el) {cell = ""; el.onEndTag(() => {if (row && cell !== null) row.push(clean(cell)); cell = null;});},
      text(t) {if (cell !== null) cell += t.text;}
    });
  await transformer.transform(response).arrayBuffer();
  if (!rows.some(r => r?.[0] === "Post / Consulate" && r?.[1] === "Type" && r?.[2] === "Visa Category" && r?.[3] === "Earliest Available Date" && r?.[4] === "Seen At (your time)")) {
    // Fail closed on a client-only or changed page, not a claim of zero slots.
    throw new Error("SlotWatch public table not recognized");
  }
  return rows.map(r => r && parseRow(r, now)).filter(Boolean);
}
const domain = (s) => (typeof s === "string" && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(s));
async function run(env) {
  const now = Date.now();
  if (now > END) return;
  const reports = await check(now);
  console.log(JSON.stringify({source:"SlotWatch", recognized:true, freshReports:reports.length, live:env.VISA_LIVE === "1"}));
  if (env.VISA_LIVE !== "1") return;
  if (!env.VISA_DB || !env.VISA_EMAIL || !domain(env.VISA_FROM) || !domain(env.VISA_TO)) throw new Error("Required private mail and database bindings are missing");
  await env.VISA_DB.prepare("CREATE TABLE IF NOT EXISTS visa_alerts (key TEXT PRIMARY KEY, observed TEXT NOT NULL, stage TEXT NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL, status TEXT NOT NULL)").run();
  for (const report of reports) {
    if (Date.now() - Date.parse(report.observed) > WINDOW) continue;
    const {stage, day, count, observed} = report;
    const key = [stage, day, count, observed].join("|");
    const earliest = new Date(Date.parse(observed) - WINDOW).toISOString();
    const reserved = await env.VISA_DB.prepare("INSERT OR IGNORE INTO visa_alerts (key, observed, stage, day, count, status) SELECT ?, ?, ?, ?, ?, 'pending' WHERE NOT EXISTS (SELECT 1 FROM visa_alerts WHERE stage = ? AND day = ? AND count = ? AND observed >= ? AND observed <= ?)")
      .bind(key, observed, stage, day, count, stage, day, count, earliest, observed).run();
    if (reserved.meta?.changes !== 1) continue;
    const body = JSON.stringify({schema:"hyderabad-h1b-slotwatch-v1", stage, day, count, observed, source:LIVE, booking:BOOK, status:"public report; not confirmed bookable"});
    try {
      await env.VISA_EMAIL.send({from:env.VISA_FROM, to:env.VISA_TO, subject:"Hyderabad H-1B SlotWatch relay", text:body});
      await env.VISA_DB.prepare("UPDATE visa_alerts SET status = 'accepted' WHERE key = ?").bind(key).run();
    } catch {
      // Do not duplicate an email that may have been accepted.
      console.error("Mail delivery could not be confirmed; existing watch remains the fallback");
    }
  }
}
export {parseRow};
export default {
  fetch() {return new Response("Not found", {status:404});},
  async scheduled(_event, env) {await run(env);}
};
