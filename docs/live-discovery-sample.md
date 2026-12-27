# Live discovery provider sample

The theme catalog records the bilingual titles from the linked source document.
Shared themes are candidates for all three supported cities. City-specific
themes stay in their original city. Category assignments for mixed city themes
are a starting point for editorial review. The document does not provide
standalone themed sections for bakeries, parks, museums, or shopping.

Run the bounded sample from a clean checkout using a verified free SerpApi key.

```sh
python -m trending.live_discovery_sample --output /private/path/serp-sample.jsonl
```

The collector checks the account before making up to 12 included searches.
It leaves 15 searches for targeted gaps by default (`--reserve` overrides this).
It records each submission, deferral, or provider failure in a new output file.
The allowance is an account snapshot. Coordinate runs that share the same key.
On interruption, review submitted receipts before running additional searches.
Treat search results as leads until source, branch, freshness, and photo rights
have been verified. This command does not write to Supabase or use OpenAI.

The weekly collector supports a free publisher fallback when SerpApi has no
included quota, has no result, or is unavailable. The GitHub workflow uses
it when source collection is enabled. To exercise it for a single theme:

```sh
python -m trending.live_discovery_collect --city hanoi --theme restaurants-6 \
  --execute --news-fallback --output /private/path/discover-leads.jsonl
```

Bing News RSS needs no API key. Each run takes at most one deferred theme
query and one web itinerary query per city. The receipt records the provider
and original publisher URLs from the past 90 days. It leaves TikTok and
Instagram searches in their own queues. If the feed rate-limits a run, the
remaining searches stay deferred. Treat every link as an unverified lead.
Automatic source capture still requires the configured publisher allowlist.

For deferred queries, start with existing search receipts, then check venue and
organizer sites, local publishers, and public social links. The multimodal
engine can also search YouTube or use Apify for targeted TikTok discovery.
Bright Data can fetch known social post URLs when its free allowance is
verified. OpenAI extraction is separately metered and use is optional.
See [provider fallbacks](provider-fallbacks.md) for the engine's limits and
failure behavior. The sample itself only calls SerpApi.

For a specific gap, the following command uses OpenAI web search through the
same rollout ledger as extraction. Configure `OPENAI_DATABASE_URL` for the
existing writable local ledger and load `OPENAI_API_KEY` in the shell.

```sh
python -m trending.live_discovery_search hanoi plans \
  "Find current student admission for the Vietnamese Women's Museum" \
  --output /private/path/museum-search.json --execute
```

Omit `--execute` to validate the inputs without a request. The receipt includes
cited URLs, model notes, usage, and the reserved and estimated actual cost.
Reopen the cited pages and verify accepted evidence before using it in an edition.

For an exact branch, pass `--tiktok-results 6` to use Apify through the same
ledger. Set `APIFY_API_KEY` and put the venue name and street address in the
query. The command keeps the full $1 accounting reservation and checks the
provider's free allowance. The receipt contains original post links and
captions for verification. If a run is pending, repeat the same query and
result count with a new output path to retrieve that run.

The first run completed four searches per city with 103 distinct links across
websites, TikTok, Instagram, and Facebook. No paid usage was authorized by this
command. The sample does not establish venue or itinerary readiness.

The current source queue follows the [editorial theme scope](#editorial-theme-scope).
A theme needs ten verified local branches and cleared photographs to publish.

## Weekly edition preflight

Use `python -m trending.live_discovery_review /private/path/batch.json` on
a candidate file before sending it for approval. The input is an array of
ordered edition records with `kind` (theme or plan), `key`, `city`, and
`venues`. A Plan also includes its `route_source`. Each venue identifies
its `place_id` and `city`, and supplies `branch_source`, `operating_source`,
`photo_source`, `photo_license`, `photo_url`, and `photo_sha256` from
the image verification receipt.

The command reports structural failures, missing categories and Plan counts,
and the SHA-256 of the exact candidate file. For the approval packet, add
`--photo-dir /private/path/reviewed-photos`. Store each downloaded JPEG, PNG,
or WebP as its lowercase SHA-256 filename without an extension. The check
rejects missing files, different bytes, and files that fail to decode. Keep
these files in the private evidence cache outside Git.

A successful preflight still requires a human check of the exact branch and
photo rights and a separate decision to publish that exact file. The command
does not contact providers or databases.

## Evidence extraction and rollout accounting

Run `python -m trending.live_discovery_extract source.json output.json` to
validate a source document without a provider call. The input contains the
original HTTPS URL, city hint, verified fetch date and provider-fetched text.

Live extraction requires `--execute`, the existing OpenAI integration and
`OPENAI_DATABASE_URL` pointed at the single canonical local accounting
database with the engine schema. Use the same durable database for every
rollout worker. Do not create a new database to reset this campaign's usage.
The rollout uses a $200 joint reservation ceiling and a $100 OpenAI subcap.
The existing account lifetime and request allowances still apply. Unresolved
requests retain their reservations.


Generate a read-only budget receipt for the weekly approval packet from the
same ledger. Amounts are integer USD microdollars. Committed amounts include
unresolved reservations and the larger of actual and reserved amounts per
request. Estimated charges come from the provider receipts. A terminal Apify run records
any reported charge before checking its result dataset. Missing charges
leave the original reservation in place.
The receipt also shows the OpenAI web search request limit, slots already
reserved, and slots remaining. A request with an unresolved outcome still
occupies a slot. Check the remaining slots before running metered fallback.

```sh
python -m trending.live_discovery_budget --output /private/path/discover-budget.json
```

The extractor does not use model search. It keeps only leads whose quoted
text is present in the supplied source. Its output is still candidate evidence
and must be checked for exact branch, city, freshness and photo rights.
Included SerpApi searches continue to use the free allowance guard. Paid
SerpApi and Bright Data calls are not enabled by this command.

## Deterministic ranking

For themes with a price ceiling, attach `menu_price` to each candidate. Record
the exact branch's `dish`, integer `amount_vnd`, public HTTPS `source`, and
Vietnam calendar date `checked_on`. The price must be below the theme's ceiling
and verified within 30 days. A venue's price band or an undated price lead does
not count as a named, verified dish.
The compiler includes these prices under `menu_prices`, keyed by exact venue
ID, in the reviewed batch bytes. Preview publication revalidates price age
and the ceiling on the current Vietnam calendar date.

Run `python -m trending.live_discovery_rank candidates.json --city hanoi
--theme restaurants-1 --as-of YYYY-MM-DD` for a reviewed city and theme.
The review report lists every eligible branch ID in rank order, including
when the theme still needs more venues. Compare these IDs when sourcing the
next branches or reviewing changes across weekly reports.
Each input row supplies the same venue evidence as batch preflight, a review
date, a theme evidence link, an independence classification, and mentions
with source URL, reviewed independent publisher ID, and original publication
date. Keep venue-owned posts as operating evidence rather than independent
mentions. Confirm identities that cross-post across platforms before assigning
publisher IDs.

The initial policy uses a 30-day venue review window and 90-day mention window.
Within independent venues and chains, it ranks by the number of distinct
publishers in the last 30 days, all qualifying independent publishers, latest
mention, and stable place ID. Exact duplicate tracking links and multiple
mentions by one publisher cannot increase corroboration. A theme with fewer
than ten eligible venues has no candidate edition to publish. This step uses
reviewed input and does not grant publication approval.

Use `python -m trending.live_discovery_rehearse batch.json --sha256 HASH`
against `LO_REHEARSAL_DATABASE_URL` on a disposable loopback database named
`lo_setup_check_*`. Load the backend migrations and stage verified venue
evidence first. A Plan needs its reviewed title and route source. The
rehearsal confirms that the backend editorial views return the exact branch
order, then always rolls back. It cannot write to hosted staging or production.

Plans also supply one ordered `timings` record per stop. Each record has a
local `arrival` (HH:MM), `visit_minutes`, and `travel_minutes` from the
previous stop. A sourced travel estimate is required after the first stop.
Use `day_offset: 1` for post-midnight stops. Preflight rejects timetables
that overlap a previous visit or its travel time. The database rehearsal
rejects missing or placeholder coordinates and checks that the branch order
is visible. Source reviewers still confirm operating hours, access and the
chosen transportation mode before approval.

A Plan edition can carry its reviewed `subtitle` and `area`. Each timetable
entry can carry the stop's `activity_type` and `note`. The rehearsal writes
these fields and checks the stop metadata in order before rolling back, so
the preview does not lose the text and categories shown in the app.

## Editorial theme scope

The [editorial catalog](https://docs.google.com/document/d/1sBMnfUK4o7of-hukhqS-HJ0ysMJSkio4/edit)
contains 50 shared themes under Restaurants, Cafés and Bar / Club. Hà Nội and
TP.HCM each add their 15 city-specific themes. Đà Nẵng uses the shared themes
with venues from urban Đà Nẵng. The Hà Nội Hồ Tây sunset theme is grouped under
Cafés. A theme in the catalog still needs ten distinct verified branches and
cleared photos before it can enter the weekly packet.

The Discover rollout permits up to 36 metered fallback web searches from the
same ledger. The six extra slots are for exact-branch source and photo gaps
after included searches. The existing $100 OpenAI and $200 combined limits
still include outstanding reservations. The older campaign still caps web
searches at 30.

## Assemble the weekly review packet

The weekly review report lists included Plans by the last date their audience evidence
qualifies, earliest first, so reviewers can prioritize the next evidence refresh.

Run this after candidate evidence has been reviewed and photos are in the local cache.

```sh
python -m trending.live_discovery_weekly \
  --as-of 2026-12-26 \
  --theme hanoi restaurants-1 /private/path/hanoi-restaurant-evidence.json \
  --plans /private/path/plan-drafts.json \
  --photo-dir /private/path/reviewed-photos \
  --output-dir /private/path/2026-W52-review
```

Repeat `--theme CITY THEME FILE` for each city and theme, using the ranking
input format. The command writes an input digest and a ranking result for
each submitted theme. The result names branches held for missing current
source or menu-price evidence. The catalog progress table includes every
city-theme pair, how many verified places it still needs, and which themes
have no submitted evidence. The report pins the exact catalog bytes.

Only ranked lists with ten valid venues enter `candidate.json`. Optional
Plan drafts enter the same file and still require branch, timetable, and
access review. The output folder must be new.

Use the candidate digest from `review.json` for rehearsal. The report only
labels a file ready for human review when photos decode and the candidate
covers the three catalog categories and at least six Plans in each city. This step
never grants approval or writes to Supabase.

## Hosted staging preview

After the operator approves the exact candidate digest for staging, use the
dedicated `lo_discovery_preview_writer` login in Lo_DB_DEV. Configure its
verified TLS connection as `LO_DISCOVERY_PREVIEW_DATABASE_URL` and the
independently checked connection fingerprint as
`LO_DISCOVERY_PREVIEW_TARGET_SHA256`. Keep both outside Git. The editor needs
read access to the city, venue, photo evidence, and editorial views, plus
scoped inserts for the preview list, entries and editorial row, and permission
to deactivate its own list. Give the login direct grants without membership
in other roles. It needs no access to notification tables,
production, or provider credentials. The venue evidence and theme catalog must
already exist in staging with the reviewed values.

Before publishing, run the same batch through the read-only inspection.
It checks the target identity, city and theme catalog entries, exact venue
photos, Plan coordinates, and conflicting active previews. It also reports
missing column grants for publishing or withdrawal, inactive row-level
security, and effective write grants outside the preview's scope.
It exits with status 2 when holds remain. Publishing rejects the same
unsafe permissions. A transaction is still
required to verify row-level policies, constraints, publication, and withdrawal.

```sh
python -m trending.live_discovery_preview inspect candidate.json \
  --reviewed-sha256 "$REVIEWED_BATCH_SHA256" --photo-dir /private/path/reviewed-photos \
  --photo-holds /private/path/photo-holds.json
```

```sh
python -m trending.live_discovery_preview publish candidate.json \
  --reviewed-sha256 "$REVIEWED_BATCH_SHA256" --photo-dir /private/path/reviewed-photos \
  --photo-holds /private/path/photo-holds.json \
  --live-photo-report /private/path/live-photos.json
```

Generate the live photo report with the audit command below. Publishing requires
a successful audit for the exact batch from the previous 24 hours. Verify the
exact lists and their stops in staging and iOS. Use the same file
and digest to withdraw the preview when testing is done.

```sh
python -m trending.live_discovery_preview withdraw candidate.json \
  --reviewed-sha256 "$REVIEWED_BATCH_SHA256"
```

Withdrawal hides only this preview and preserves its rows, shared venue
evidence, and any QA saves. The preview command accepts only Lo_DB_DEV.
It cannot approve or publish a production batch.

### Preview verification

1. Compare the batch report with the reviewed launch targets before requesting
   approval. A valid digest and decodable images can still describe an
   incomplete batch.
2. Check the live photo URLs against the reviewed bytes. An exact cached
   photo can outlive a publisher link. This check records held photos and exits
   with status 2 if a link fails, changes bytes, or returns an undecodable image.

   ```sh
   python -m trending.live_discovery_photo_audit candidate.json \
     --reviewed-sha256 "$REVIEWED_BATCH_SHA256" --output /private/path/live-photos.json
   ```

   For a venue with a missing photo, collect Flickr's original-page leads from
   one public search. The result needs exact branch review, a current grant
   on the original page, and a live byte check before it can be used.

   ```sh
   python -m trending.live_discovery_flickr_search "Hàng Gai Hà Nội" \
     --output /private/path/flickr-photo-leads.json
   ```

   Reviewed Commons, Flickr, YouTube still, Panoramax and licensed
   photographer asset hosts are available by default. Add a reviewed
   HTTPS image CDN with `--allow-host`. The audit pauses requests to a host
   that returns HTTP 429 and leaves its remaining photos on hold for a later run.
   Add `--restore-photo-cache /private/path/reviewed-photos` to restore
   decodable files that still match the reviewed digest after a cache loss.
3. Verify the exact batch against the same city feeds and detail API the app
   uses. Use `withdrawn` after the withdrawal command and a separate receipt
   path. The read-only command exits with status 2 if any edition disagrees
   with the requested state. For a disposable rehearsal, pass
   `--api http://127.0.0.1:PORT`.

   ```sh
   python -m trending.live_discovery_verify active candidate.json \
     --reviewed-sha256 "$REVIEWED_BATCH_SHA256" --output /private/path/api-active.json
   ```

   The receipt covers rank and branch order, exact image and credit source
   URLs, credit presence, and Plan stop times and descriptions. Open the
   same editions from Discover on iOS as a separate rendering check.
4. Check the Plan source link separately from the stop photos. Set
   `route_link` in the reviewed Plan to a browsable source or route page.
   Keep the routing API evidence in `route_source` and in the travel legs.
   An older Plan without `route_link` still uses `route_source`.
5. Withdraw the exact preview digest. Verify the preview disappears from
   Discover and its detail URL returns 404. Keep the report and screenshots
   outside the repository with the reviewed data.

On December 26, a disposable PostgreSQL and loopback Encore rehearsal served
five Plans across Hà Nội, TP.HCM, and Đà Nẵng. All 20 credited stop photos
rendered in local iPhone simulator runs. Each Plan disappeared from Discover
and returned 404 after withdrawal. The batch still lacked the full theme and
Plan coverage required for release.

## Plans Near You editorial brief

Plan discovery is a Gen Z city guide for ages 15–30. Prefer outings people
can realistically do with friends, such as photo booths, creative workshops,
indie cafés, streetwear and vintage, casual food, and actively used hangout
spots. Traditional sightseeing and adult nightlife are outside the default
editorial selection. Existing route and imagery receipts can still be reused
when the actual activity fits.

A newly reviewed Plan includes an `audience` object with the reviewer and
the specific outing hook. The `access` array records exact `place_id`,
`source`, `checked_on`, and `all_ages` for each planned activity. Check
whether teens can take part during that particular visit, including
event-specific age restrictions. The `mentions` array records `place_id`,
`source`, independent `publisher_id`, and `published_on`. Supply two recent
independent recommendations tied to different stops. The initial windows are
30 days for access checks and 60 days for recommendations. A human still
checks the sources and whether the route fits the audience.

The weekly compiler lists older, age-restricted, or under-sourced Plans in
`plan_holds` and excludes them from the candidate. The staging publisher
rechecks the same rule as of the Vietnam calendar day. Withdrawal keeps
working for older batches regardless of this review.

The staging publisher stores the earlier of the all-ages and trend evidence
expiry dates with the exact batch digest. Deploy the matching backend review
migration before using this path. Once the evidence expires or the batch
digest changes, the Plan drops out of Discover while its normal detail and
Saved access follow the existing rules.

## Weekly source collection

`python -m trending.live_discovery_collect --output discover-source-leads.jsonl`
plans 15 searches using the current Vietnam date. Add `--as-of YYYY-MM-DD`
to reproduce a previous queue. Each city gets one rotating catalog theme
per category and separate social and web searches for Gen Z Plans. Catalog
entries contain theme labels. Provider results supply the venue and Plan
leads.

Every fifth week the first slot rotates through the six city and Plan source
pairs. In the other weeks the first slot rotates through all 180 city and
theme pairs, interleaving cities and categories. With one search above the
reserve every week, all 180 themes receive a turn within 225 weeks. With more
quota, the other 14 slots still cover the rest of the weekly lanes. The
metered fallback uses the deferred queue in the same order.

The **Discover source collection** workflow runs on Monday at 07:00 Vietnam
time and accepts a manual dispatch. It starts in plan-only mode. To fetch
sources, configure the repository secret `SERPAPI_API_KEY` and set the
repository variable `DISCOVER_SOURCE_COLLECTION_ENABLED` to `true`.
Use a free-plan key dedicated to this workflow to keep other jobs from
consuming the same quota concurrently. A run makes at most 15 searches
and leaves the last 15 included searches available. Review the JSONL
artifact before rerunning a live dispatch. The run stops on a provider
failure and retains its receipt.

For a local catch-up run, pin the reviewed candidate and its photo cache.
The queue keeps all 15 searches and moves uncovered city-theme combinations
and cities with fewer than six Plans to the front. The rotation still orders
each group. A mismatched digest or invalid reviewed evidence stops the run
before provider calls. The same free-search reserve applies with `--execute`.

```sh
python -m trending.live_discovery_collect \
  --coverage-batch /private/path/candidate.json --coverage-sha256 "$REVIEWED_BATCH_SHA256" \
  --coverage-photo-dir /private/path/reviewed-photos --output catch-up-leads.jsonl
```

To investigate a specific coverage gap, set both `city` and `theme` on a manual
dispatch, or run the same queue locally:

```sh
python -m trending.live_discovery_collect --city danang --theme cafes-8 \
  --output danang-matcha-leads.jsonl
```

A Top 10 target queues three searches covering the web, TikTok, and Instagram.
For Plans, choose `plans-web` or `plans-social` to run that lane once. Targeted
live runs use the same free-plan checks and quota reserve as the weekly queue.

The artifact is a list of unverified source leads. Next, open the original
sources, verify venue identity and dates, review exact photo rights and
bytes, and pass eligible evidence to the ranking and weekly review
commands. OpenAI fallback remains an explicit action on the canonical
accounting host. This workflow uses no database credentials. The weekly
candidate still requires Stephen’s approval before production publication.

When the weekly receipt records a quota deferral or a SerpApi outage, plan
a bounded fallback on the canonical accounting host:

```sh
python -m trending.live_discovery_fallback discover-source-leads.jsonl \
  --output-dir /private/path/discover-fallback
```

Run with a new output directory and `--execute` to call the existing metered
OpenAI search. It uses at most one query per city, honors the shared rollout
budget, and keeps its plan even if a request fails. Use `--limit 1` for a
small rehearsal. If SerpApi fails, the collector stops provider requests,
reports the failure, and saves the unprocessed queue for that fallback.
Plan-only and completed SerpApi queries are ineligible.

## Original publisher evidence

Set `DISCOVER_SOURCE_ALLOWED_HOSTS` to reviewed hostnames, one per line, to
attach fetched publisher text and its SHA-256 receipt to the weekly
collection artifact. Only explicit hosts can be fetched or followed on a
redirect. Use hosts already cleared for public collection. The fetch step
receives neither the SerpApi key nor database credentials.

To rehearse an existing SerpApi or OpenAI lead receipt locally:

```sh
python -m trending.live_discovery_fetch leads.jsonl \
  --output-dir /private/path/source-evidence
python -m trending.live_discovery_fetch leads.jsonl \
  --output-dir /private/path/source-evidence \
  --allow-host publisher.example.com --execute
```

The first command previews candidate hostnames. The second saves original
article text alongside link-level outcomes, including denied access and
pages with no article body. Each successful capture has a separate input
file suitable for `trending.live_discovery_extract`. A publisher date is
saved when the page exposes one. A transport error or missing publication
date supplies no evidence of a current venue, Plan, or image license.

### Evidence attached to ranked editions

The weekly candidate stores the ranking date and the reviewed branch
evidence for every selected venue. Preflight recomputes the order as of
that ranking date and verifies that each branch still qualifies on the
preview date. It rejects an expired review, an altered order, missing
branch evidence, and photo bytes reused for different venues. Rebuild
older ranked drafts through the weekly assembler before a new preview.

Weekly assembly checks the cached image bytes before ranking venues. A missing,
altered, or undecodable image yields a venue-specific hold in the review report.
The next eligible venue can fill the list when its evidence and photo pass.
Photo holds cover missing or corrupt cached files, unsupported reuse licenses,
and a displayed image linked to a different original. A Plan with a held stop
photo stays out of the batch while other Plans continue through review.
Preflight still rechecks every photo in the final candidate.
Withdrawal still uses the original batch digest.

For a venue already in a reviewed packet, set `reuse_reviewed_photo: true`
inside the new theme candidate's `venue` object and omit its `photo_source`,
`photo_license`, `photo_url`, and `photo_sha256` fields. Pass the prior packet
with `--reuse-photos-from /private/path/reviewed-candidate.json` to
`trending.live_discovery_weekly`. The city and exact place ID must match,
and conflicting photos in the prior packet stop assembly. The review report
records that packet's SHA-256. Supply current operating facts, independent
theme evidence, and any required price for the new list. The same photo cache,
holds, and live license checks apply before publication.

### Serve a reviewed photo from Lô Storage

If a licensed provider stops serving an image, use the exact bytes already in
the reviewed cache. Keep the creator credit, original page, and license. Put
the original image URL in `photo_original_url` and set `photo_url` to the
public object in the authorized project's `discover-licensed` bucket. Use the
reviewed SHA-256 as the filename with the actual image extension. Grant public
read access only to this bucket and reserve uploads for the approved operator.
The live photo audit requires the storage host in `--allow-host`, rechecks
the provider's grant, then downloads and verifies the mirror's exact bytes.

For a display crop taken from a creator's licensed YouTube video, keep the
original watch page and attribution, specify the source thumbnail or exact
public preview sheet, and use a digest-named Storage object for the cropped
file. Keep the original bytes and SHA-256, frame time, crop bounds, changes,
and resulting file SHA-256 in the review evidence. The display must be the
reviewed frame from the exact venue. The original preview sheet may contain
other scenes and cannot be used as the display URL.

If a review hold covers an unavailable display URL, set its `delivery_url`
to that URL and keep its photo digest. This holds the failed URL while letting
the same bytes pass from a verified mirror. Leave `delivery_url` unset for
wrong images, withdrawn grants, or other holds that also apply to copies.
Changing the display URL requires a new review packet and live receipt.

Use `--previous-approved` with `--previous-approved-sha256` to review an
earlier approved list that has no current complete replacement. Supply a
fresh `--previous-approved-live-photos` receipt for that exact older digest.
The report distinguishes an eligible prior list, a needed live recheck, and
a needed withdrawal review. It serves as a release decision record and
leaves production data untouched.

### Check a proposed Plan stop against publisher hours

When an original publisher page includes structured opening hours, use the
exact name and complete street address shown on that page to verify a
proposed start and duration. The command returns a read-only receipt.

```sh
python -m trending.live_discovery_hours 'https://publisher.example.com/exact-branch' \
  --allow-host publisher.example.com --name 'Exact publisher branch name' \
  --address 'Complete publisher branch address' --weekday Saturday \
  --arrival 11:15 --minutes 20 --output /private/path/stop-hours.json
```

The check requires a single matching branch record and one continuous
window for the whole visit. Date-limited hours do not count as a regular
schedule. Operators should verify holiday exceptions, access and photo
rights before approving the Plan.

### Carry forward branch and photo holds

Pass the current private rejection register to weekly assembly and preview
publication with `--photo-holds /private/path/photo-holds.json`. Each array
entry contains `place_id`, `photo_sha256`, `reason`, and the original HTTPS
`source` used for the decision. Use an explicit empty array when the
review has no holds. A digest holds the file for that branch. Use
`photo_sha256: null` to hold the branch itself, for example after verifying
that it closed. Keep a branch hold in the register until the reason is
resolved with current evidence. After a file-specific hold, a replacement
image can qualify once rights and identity are verified.

Weekly assembly records its input digest and excludes affected venues or
Plans. Preview publication checks the latest register again before
connecting to staging. Withdrawal continues to use the original batch.

### Save Commons photo evidence for visual review

For an already identified original Commons file, the photo command
captures the file description, creator, and explicit commercial reuse
license. It validates decoded bytes and writes them to a digest-keyed photo cache. The command creates the cache if
needed and makes complete files visible to parallel workers.

```sh
python -m trending.live_discovery_commons 'https://commons.wikimedia.org/wiki/File:Example.jpg' \
  --cache /private/path/reviewed-photo-cache --receipt /private/path/commons-receipt.json
```

The receipt stays pending until a reviewer confirms the photo depicts the
exact branch or stop. Preserve the author and license when adding that
evidence to a candidate. The weekly preflight accepts supported Creative Commons commercial reuse
licenses. A public-domain mark or self-release must point to the original
Commons file with its rights statement. The reviewer still verifies rights,
credit and the exact branch. Noncommercial, no-derivatives and unverified
licenses require a different cleared photo.

Use the public Commons file index when the exact image URL is still a
lead to find:

```sh
python -m trending.live_discovery_commons_search 'Bảo tàng Mỹ thuật Đà Nẵng' \
  --output /private/path/commons-file-leads.json
```

Use the exact-name search by default. A broader keyword search can find
photos whose captions use a different venue spelling. Choose the
[MediaWiki REST search endpoint](https://www.mediawiki.org/wiki/API:REST_API/Reference/Sample_code:Search_pages)
with the optional flag below.

```sh
python -m trending.live_discovery_commons_search 'Đà Nẵng chợ' \
  --engine rest --output /private/path/commons-keyword-leads.json
```

A city or venue category can reveal original file pages whose captions do not
match a keyword query. Category search reads up to 75 direct file members in a
single request and leaves subcategories for a separate review.

```sh
python -m trending.live_discovery_commons_search 'Restaurants in Da Nang' \
  --engine category --output /private/path/commons-category-leads.json
```

Use a verified branch pin to find geotagged captions that omit the venue name.
[Commons Geosearch](https://www.mediawiki.org/wiki/API:Geosearch) returns at
most 15 files within 90 metres per request. A geotag can describe the camera
position, so compare the image with the branch address and signage.

```sh
python -m trending.live_discovery_commons_search '10.7859446,106.6940651' \
  --engine nearby --output /private/path/commons-nearby-leads.json
```

Every mode returns unverified original file pages. Pass relevant links to the
Commons evidence command and visually match them against original venue
references. A busy response records a hold and stops the request. Each mode
uses only its configured endpoint.

Batch preflight checks that a Commons upload or thumbnail names the same file
as its original Commons page. The live audit compares the original upload
path and requires its credited creator and reviewed commercial reuse grant.
Commons files reviewed under a public-domain mark must still carry the
publisher's public-domain release record. Commons imports using a Flickr
display file must still link to that exact Flickr photo.

For direct Flickr images, the live audit checks the current image record
for the reviewed display file, credited creator, and exact commercial reuse
grant. For a YouTube still, the image URL and the original watch, Shorts, or share URL
must identify the same video. The live audit reads the watch page's
publisher and Creative Commons Attribution notice before fetching the still.
The reviewer confirms the exact branch shown and the uploader's authority to
license the footage on the original video page.

For Panoramax, record the public item URL and its standard or thumbnail
JPEG, along with the credited photographer and CC BY-SA 4.0 license. The
live audit confirms the item's identity, public visibility, current license,
and exact JPEG URL before checking its bytes. Use the venue's linked map
record and visual details to confirm which branch appears in the photo.

For images from `foto.wuestenigel.com`, record the original credited photo
page and the WebP preview it lists. The live audit checks the source page's
image record for that preview, the credit and the CC BY 2.0 grant. Confirm
the depicted venue before ranking it.
