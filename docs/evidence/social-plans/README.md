# Plans Near You · source review

The December 6 file holds editorial route proposals. Each stop points to a creator caption, description item or video timestamp. Numbers in a caption reference refer to the order the creator named the venues. These are Lô selections from longer posts. Times in the reference field are video positions.

The team workbook supplied the first Instagram and TikTok sources. LO-SOC-045 and LO-SOC-047 resolve to the same Reel and count once. The workbook has no rows tagged Đà Nẵng, so the two Đà Nẵng creator videos supplement it. Two nonoverlapping selections from one video remain one source.

Before publication, resolve every stop to a current city and branch, verify hours and travel order, and open the credited branch photo on the phone. Older source addresses retain the creator’s wording. Check current wards separately. The Vietnamese titles are editorial suggestions. No private Drive media or creator photos are included. These candidates do not write to the feed or imply a photo license.

### Photo check on December 6

Compared all 37 named stops with 408 active public place records from the three cities in Lo_DB_DEV. Exact or partial normalized names surfaced four leads. Each of those four hosted photo endpoints returned a decodable JPEG. Bánh Mì Hòa Mã showed the corresponding name and street number. Other photo notes are recorded on the individual stops. The remaining stops need further alias, address or new-place verification. Photo binaries stay with the provider.

### Three four-stop routes prepared for review

`reviewed-2026-12-06.json` links each stop to its creator evidence and the exact Maps listing. Suggested visit times are local to Vietnam. The addresses preserve the branch identified by the creator. These are Lô editorial routes, and the suggested order can differ from the video.

| City | Route | When to use it |
| --- | --- | --- |
| Hà Nội | Xôi Yến → Hồng trà Thanh Hoa → Phở xào Bà Thanh Béo → Bánh cuốn 27 Hàng Điếu | An evening walk starting at 17:00. The hot phở stop comes after its 17:30 opening. |
| TP.HCM | Bánh Mì Bà Cụ → Bánh Mì Hòa Mã → Phúc Hải → Bánh Mì Huỳnh Hoa | Start at 07:00, Monday–Saturday. Bà Cụ closes on Sundays. Allow about 38 minutes for the first walk. |
| Đà Nẵng | Bún Chả Cá Bà Lữ → Cà Phê Long → Kem Bơ Cô Vân → Bánh Tráng Kẹp A Ri | Start at 10:30. Allow time to ride across the river. The last stop opens at 14:00. |

On December 6 each listing was operational, had a photo, and its regular hours covered a 25-minute visit on every recommended day. Sampled photos came from the exact branch listing. The Hanoi shortlist dropped a fruit-drink venue whose first photo showed a ceramics shop. Xôi Yến also confirms the branch on its [contact page](https://xoiyen.vn/lien-he/). Recheck opening hours for holidays.

The leg estimates use OpenStreetMap routes through OSRM. Hà Nội and TP.HCM use pedestrian routes. Đà Nẵng uses driving routes. These estimates exclude traffic, parking and queues. The suggested stop times leave additional time between visits. Source timestamps and caption positions identify the evidence rather than the time of day to visit.

#### Replay against a disposable database

The rehearsal assumes the Encore schema includes editorial lists and venue evidence. Run from this directory with a local TCP connection to a disposable database named with the `lo_setup_check_` prefix.

```sh
psql -X "$LOCAL_DATABASE_URL" \
  -v manifest="$(jq -c . reviewed-2026-12-06.json)" \
  -f rehearse-plans.sql
```

The transaction reuses known place IDs and checks all 12 positions against Encore's editorial view. A second run fails before writing because those plan slugs already exist. For a clean rerun, use a fresh disposable database. Publication on the shared database is a separate reviewed operation.

#### Hosted TestFlight QA

The rollout target is Encore **inbox-qa** and its isolated Supabase project **lo-inbox-staging**. The December 6 read-only preflight found all three city rows and all three route slugs available. The QA database still needed the Top 10 ranking and evidence relations, editorial approval table and view, and the group-size column. It had no Supabase CLI migration ledger. Compare the installed objects with the reviewed migrations on backend #103 before applying individual missing migrations. A bulk migration push would replay unrelated history. Confirm the actual Encore reader can query the new views.

Hosted QA uses licensed branch photos exclusively. Keep Google requests disabled. The reviewed register is [licensed-photos-2026-12-06.json](licensed-photos-2026-12-06.json). Each entry supplies the exact branch, photographer credit, original publication, reuse license and direct image. Retain the link to the original with the displayed credit.

| City | Licensed photos ready | Branch photos still needed |
| --- | --- | --- |
| Hà Nội | Xôi Yến | Hồng trà Thanh Hoa, Phở xào Bà Thanh Béo, Bánh cuốn 27 Hàng Điếu |
| TP.HCM | Bánh Mì Huỳnh Hoa | Bánh Mì Bà Cụ, Bánh Mì Hòa Mã, Phúc Hải Quán |
| Đà Nẵng | — | Bún Chả Cá Bà Lữ, Cà Phê Long, Kem Bơ Cô Vân, Bánh Tráng Kẹp A Ri |

For the ten outstanding stops, accept team-owned originals with documented reuse permission or openly licensed branch photos. Confirm the branch from the original caption, signage or coordinates. A street, market or generic food photo alone is insufficient. The publisher requires all 12 credited photos before any shared write. Rehearse the same check locally by setting `-v require_licensed=true` with the same photo register.

After Khanh approves the backend and rollout, deploy the reviewed SHA to **inbox-qa**. From this directory, connect using the QA publisher's private libpq service with verified TLS. Rehearse the complete transaction once before committing it.

```sh
psql -X 'service=lo_inbox_qa_publisher sslmode=verify-full' \
  -v licenses="$(jq -c . licensed-photos-2026-12-06.json)" \
  -v manifest="$(jq -c . reviewed-2026-12-06.json)" -f publish-inbox-qa.sql

psql -X 'service=lo_inbox_qa_publisher sslmode=verify-full' \
  -v licenses="$(jq -c . licensed-photos-2026-12-06.json)" \
  -v manifest="$(jq -c . reviewed-2026-12-06.json)" -v publish=true -f publish-inbox-qa.sql
```

The publisher checks the connected host and project identity before inserting any rows. The first command rolls back. A duplicate slug or an ineligible stop aborts the whole edition. If an import response is lost, read back the three slugs and all 12 stop IDs before deciding whether to retry. To withdraw an affected itinerary from Discover, remove the approval on its specific list ID; to withdraw it from ordinary public Plans too, mark that same list inactive. Preserve the branches and existing users' records.

On the signed iPhone connected to **inbox-qa**, select each city in Discover, open its reviewed Plan, and scroll through all four stops. Record the build number, plan slug and screenshot. Check the cover, stop order, branch-specific photos and return to the same city.
