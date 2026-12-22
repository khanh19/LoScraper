# Image provenance and fallback policy

The collector no longer treats a source-wide boolean as reuse permission.
`trending/image_permissions.json` lists reviewed grants and explicit withdrawals.
An empty file containing `[]` grants no new image rights. It leaves existing
database grants intact, including grants reviewed separately for QA.

A permission record requires a stable `id`, `source_slug`, `scope` (`asset` or
`publisher`), `creator`, `license_name`, HTTPS `license_url`, HTTPS `evidence_url`,
`reviewed_at`, and either exact `image_url` or publisher-controlled `asset_host`.
Record attribution requirements alongside the evidence. Use `revoked: true` to
withdraw a grant. Do not grant an entire shared CDN merely because it hosts a
publisher's files; prefer exact-asset grants. An accessible URL is not permission.

The adapter must independently establish the image belongs to this observation.
Roundup entries never inherit the article-wide Open Graph image. Omitting a record does
not withdraw it. To withdraw an image, retain the complete reviewed record
with `revoked: true` and sync it. The API then hides the linked image.
A retired ID cannot be reused. A new approval needs a fresh ID and review.
A refreshed observation still needs its own verified image association and
applicable permission. When the local manifest omits a grant, the writer checks
the database policy already linked to that observation. The event identity, source
URL, entry key, exact image URL and verified association must still match. A changed
asset or moved page requires a fresh match. An optional `expires_at` must be a valid
future timestamp for the writer to authorize the image. Withdraw the grant explicitly
to remove images from stored cards immediately. The API joins the selected website observation's
permission, not a supporting social post. Optional `image_credit` fields are
additive; older clients keep their existing fields.

LoApp bundles six optimized standard Unsplash JPEGs, each below 200 KB, reused
across the eight existing categories. The asset-specific source page, creator,
license, review date, bytes and hash are recorded in
`LoApp/assets/images/trending/credits.json`. These are free Unsplash assets, not
Unsplash+; see the [license](https://unsplash.com/license). No runtime image search,
paid image API, publisher image download/rehosting or video download is involved.

Display order: permitted publisher image → bundled category photo → neutral
placeholder after image failure. Category photos show **Ảnh minh họa**, category
accessibility text and a separate photographer/Unsplash credit. They do not claim
to depict the destination. Event-source links remain separate from image credits.

Tests cover scope, association, revocation, future review dates, exact host matching,
API revocation and actual mobile/desktop fallback rendering. Both publisher-image → category-photo and category-photo → neutral-placeholder
failures are explicitly injected in a separate browser pass; it is not live publisher evidence.
