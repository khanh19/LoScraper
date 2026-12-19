const { test } = require("node:test");
const assert = require("node:assert/strict");
const { build } = require("./public-release.cjs");
const now = Date.parse("2026-12-10T08:00:00Z");
const event = {
  city: "hanoi", fingerprint: "fixture", category: "workshop", title: "Fixture",
  description: "Test only", venue: "Fixture", address: "Fixture", source: "fixture",
  source_url: "https://example.invalid/event", status: "active",
  verified_at: "2026-12-09T10:00:00Z", starts_at: "2026-12-11T10:00:00Z",
  ends_at: "2026-12-11T11:00:00Z",
};
const input = { events: [event], venues: [] };

test("same evidence gives an identical package with three approved routes and twelve photos", () => {
  const data = build(input, now);
  assert.deepEqual(data, build(input, now));
  assert.equal(data.routes.plans.length, 3);
  assert.equal(Object.keys(data.photos).length, 12);
});

test("do not carry QA links, user records or expired evidence into production", () => {
  for (const patch of [
    { status: "cancelled" }, { verified_at: "2026-11-30T00:00:00Z" },
    { ends_at: "2026-12-01T00:00:00Z" }, { user_id: "private" },
    { source_url: "https://example.invalid/photo?token=private" },
    { source_url: "https://staging-qa.encr.app/link" },
  ]) {
    assert.throws(() => build({ events: [{ ...event, ...patch }], venues: [] }, now));
  }
  assert.throws(() => build({ ...input, plans: [] }, now));
  assert.throws(() => build({ ...input, events: [event,event] }, now));
  assert.throws(() => build(input, now + 31 * 86400000));
});

test("hold an image assigned to another branch", () => {
  const venue = {
    city: "danang", google_place_id: "A", photo_place_id: "B", category: "cafe",
    name: "Fixture", address: "Fixture", source_url: "https://example.invalid/cafe",
    image_url: "https://upload.wikimedia.org/fixture.jpg", checked_at: event.verified_at,
    photo_source_url: "https://example.invalid/author", license_url: "https://example.invalid/license",
    credit: "Fixture",
  };
  assert.throws(() => build({ venues: [venue], events: [] }, now), /another branch/);
  assert.equal(build({ venues: [{ ...venue, photo_place_id: "A" }], events: [] }, now).venues.length, 1);
});

test("reject indirect QA host spelling, IP literals and local links", () => {
  for (const host of ["staging.encr.app.", "qa.supabase.co.", "127.1", "[::1]", "db", "db.internal"]) {
    const source_url = `https://${host}/show`;
    assert.throws(() => build({ ...input, events: [{ ...event, source_url }] }, now), /public permanent/);
  }
});
