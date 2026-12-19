// Build from reviewed public files only. Never open a staging connection or export user tables.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createHash } = require("node:crypto");
const { isIP } = require("node:net");
const { join } = require("node:path");

const EDITION = join(__dirname, "../docs/evidence/social-plans");
const CITIES = new Set(["hanoi", "hcmc", "danang"]);
const DAY = 86_400_000;
const sha = bytes => createHash("sha256").update(bytes).digest("hex");

function approvedFile(name, expected) {
  const data = readFileSync(join(EDITION, name));
  assert.equal(sha(data), expected, "Editorial evidence changed. Review the edition again.");
  return JSON.parse(data);
}

function exactFields(record, fields) {
  assert.deepEqual(Object.keys(record).sort(), fields.split(" ").sort(), "Unexpected public fields");
  for (const value of Object.values(record)) {
    assert.equal(typeof value, "string");
    assert.ok(value.trim() && value.length <= 2000 && !/[\x00-\x1f]/.test(value));
  }
}

function publicLink(value) {
  const url = new URL(value);
  const host = url.hostname;
  const privateHost = /(^|\.)(supabase\.co|encr\.app|localhost|local|internal|home\.arpa)$/;
  assert.ok(host.includes(".") && !host.endsWith(".") && !isIP(host) && !host.startsWith("[") &&
    url.protocol === "https:" && !url.username && !url.password && !url.hash &&
    !url.port && !url.search && !privateHost.test(host),
    "Use a public permanent URL without credentials, query parameters or QA hosts");
}

function recent(value, now, days) {
  const age = now - Date.parse(value);
  assert.ok(/(Z|[+-]\d\d:\d\d)$/.test(value) && age >= 0 && age < days * DAY, "Stale evidence");
}

function checkEvent(event, now) {
  exactFields(event, "fingerprint city category title description venue address source source_url verified_at starts_at ends_at status");
  assert.ok(CITIES.has(event.city) && event.status === "active");
  assert.match(event.source, /^[a-z0-9-]+$/);
  publicLink(event.source_url);
  recent(event.verified_at, now, 7);
  const start = Date.parse(event.starts_at);
  const end = Date.parse(event.ends_at);
  assert.ok([event.starts_at, event.ends_at].every(t => /(Z|[+-]\d\d:\d\d)$/.test(t)));
  assert.ok(start < end && end > now && start < now + 30 * DAY, "No upcoming session");
}

function checkBranch(branch, now) {
  exactFields(branch, "city google_place_id name address category source_url image_url photo_place_id photo_source_url license_url credit checked_at");
  assert.ok(CITIES.has(branch.city));
  assert.ok(["cafe","restaurant","bar","club","bakery","park","museum","shopping"].includes(branch.category));
  assert.equal(branch.google_place_id, branch.photo_place_id, "Photo belongs to another branch");
  recent(branch.checked_at, now, 30);
  for (const key of ["source_url", "image_url", "license_url", "photo_source_url"]) {
    publicLink(branch[key]);
  }
  assert.ok(["live.staticflickr.com","upload.wikimedia.org","thumb.wikimedia.org"]
    .includes(new URL(branch.image_url).hostname), "Review the image provider before adding it");
}

function build(input, now = Date.now()) {
  assert.deepEqual(Object.keys(input).sort(), ["events", "venues"]);
  assert.ok(Array.isArray(input.events) && Array.isArray(input.venues));
  const routes = approvedFile("editorial-qa-routes.json",
    "607022513257d0716eba773c98430671919fd30ca5a33535f3a5a595886289a0");
  const photos = approvedFile("editorial-qa-photos.json",
    "a8850611ba6ee18be1921f7ff6dacde964c50f1ef5e0a451199111b0bdb0c21d");
  recent(routes.checked_at, now, 30);
  const stops = routes.plans.flatMap(plan => plan.stops.map(stop => stop.google_place_id));
  assert.deepEqual(stops.sort(), Object.keys(photos).sort());
  const ids = new Set(stops);
  for (const branch of input.venues) {
    checkBranch(branch, now);
    assert.ok(!ids.has(branch.google_place_id), "Duplicate or conflicting venue");
    ids.add(branch.google_place_id);
  }
  const events = new Set();
  for (const event of input.events) {
    checkEvent(event, now);
    assert.ok(!events.has(event.fingerprint), "Duplicate event");
    events.add(event.fingerprint);
  }
  return { version: 1, routes, photos, venues: input.venues, events: input.events };
}

if (require.main === module) {
  try {
    const input = JSON.parse(readFileSync(process.argv[2], "utf8"));
    const output = JSON.stringify(build(input));
    process.stderr.write("Review package SHA-256 " + sha(output) + "\n");
    process.stdout.write(output);
  } catch {
    console.error("Public package rejected. Check fields, URLs, dates, edition and branch approvals.");
    process.exitCode = 1;
  }
}
module.exports = { build };
