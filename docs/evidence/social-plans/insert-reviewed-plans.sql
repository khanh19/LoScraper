-- Shared transaction body for the local rehearsal and the hosted QA publisher.
CREATE TEMP TABLE routes ON COMMIT DROP AS
SELECT city.id AS city_id, item->>'slug' AS slug, item->>'title_vi' AS title,
       item->>'subtitle_vi' AS subtitle, item->>'area' AS area,
       item->'stops' AS stops, (doc->>'checked_at')::timestamptz AS checked_at
FROM (SELECT :'manifest'::jsonb AS doc) edition
CROSS JOIN LATERAL jsonb_array_elements(doc->'plans') item
JOIN public.cities city ON city.slug = item->>'city' AND city.is_active;

CREATE TEMP TABLE stops ON COMMIT DROP AS
SELECT route.city_id, route.slug, route.checked_at, position,
       item->>'name' AS name, item->>'address' AS address, item->>'google_place_id' AS google_id,
       item->>'maps_url' AS maps_url, item->>'time' AS time_label,
       item->>'note_vi' AS note, item->>'activity_type' AS activity_type,
       coalesce(item->>'venue_category', item->>'activity_type') AS venue_category
FROM routes route CROSS JOIN LATERAL jsonb_array_elements(route.stops) WITH ORDINALITY AS stop(item, position);

\if :{?licenses}
\else
  \set licenses '{}'
\endif
CREATE TEMP TABLE reviewed_photos ON COMMIT DROP AS
SELECT key AS google_id, value->>'image_url' AS image_url,
       value->>'credit' AS credit, value->>'source_url' AS source_url,
       value->>'license_url' AS license_url, value->>'branch_evidence' AS branch_evidence
FROM jsonb_each(:'licenses'::jsonb);

-- Only exact, attributable photos from the reviewed edition can reach hosted QA.
ALTER TABLE reviewed_photos ADD CHECK (
    image_url IS NOT NULL AND image_url ~ '^https://[^/[:space:]]+/'
    AND lower(split_part(image_url, '/', 3)) !~ '(^|[.])(googleapis[.]com|googleusercontent[.]com|ggpht[.]com|google[.]com)(:|$)'
    AND source_url IS NOT NULL AND source_url ~ '^https://[^/[:space:]]+/'
    AND license_url IS NOT NULL AND license_url ~ '^https://[^/[:space:]]+/'
    AND nullif(btrim(credit), '') IS NOT NULL
    AND nullif(btrim(branch_evidence), '') IS NOT NULL
);
\if :require_licensed
DO $photo_check$
DECLARE
    missing text;
BEGIN
    SELECT string_agg(s.name, ', ' ORDER BY s.slug, s.position) INTO missing
    FROM stops s LEFT JOIN reviewed_photos r USING (google_id)
    WHERE r.google_id IS NULL;
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Missing reviewed branch photos: %', missing;
    END IF;
END $photo_check$;
\endif

DO $$
BEGIN
    IF (SELECT count(DISTINCT city_id) FROM routes) <> 3 OR (SELECT count(*) FROM routes) <> 3
       OR (SELECT count(DISTINCT google_id) FROM stops) <> 12
       OR EXISTS (SELECT 1 FROM routes WHERE jsonb_array_length(stops) <> 4) THEN
        RAISE EXCEPTION 'Expected three four-stop routes in distinct cities';
    END IF;
    IF EXISTS (
        SELECT city.slug, routes.slug FROM routes JOIN public.cities city ON city.id = routes.city_id
        EXCEPT VALUES ('hanoi', 'lo-an-toi-pho-co'), ('hcmc', 'lo-banh-mi-sai-gon'),
                      ('danang', 'lo-bun-ca-ca-phe-kem-bo')
    ) THEN
        RAISE EXCEPTION 'A route does not match the reviewed city and slug';
    END IF;
    IF EXISTS (SELECT 1 FROM public.place_lists existing JOIN routes USING (slug)) THEN
        RAISE EXCEPTION 'A route slug already exists. Verify its stop IDs before retrying.';
    END IF;
END $$;

-- Approval is specific to four shared branches in the December QA edition.
-- Apply inside this transaction so any remaining conflict undoes the correction.
\if :{?promote_reviewed_photos}
  \if :promote_reviewed_photos
    \if :require_licensed
      \ir promote-reviewed-photos.sql
    \else
      DO $$ BEGIN RAISE EXCEPTION 'Photo correction requires a complete license register'; END $$;
    \endif
  \endif
\endif

-- Collect all remaining conflicts before creating Plans. The final view check
-- protects against eligibility changes or another writer during import.
DO $existing_evidence$
DECLARE
    conflicts text;
BEGIN
    SELECT string_agg(format('%s #%s (%s)', s.slug, s.position, s.name), ', '
                      ORDER BY s.slug, s.position)
    INTO conflicts
    FROM stops s
    JOIN public.places p ON p.google_place_id = s.google_id
    LEFT JOIN public.top_area_venue_evidence e ON e.place_id = p.id
    LEFT JOIN reviewed_photos r USING (google_id)
    WHERE p.city_id IS DISTINCT FROM s.city_id
       OR e.revoked
       OR (e.place_id IS NOT NULL AND CASE
           WHEN r.google_id IS NULL THEN e.photo_provider IS DISTINCT FROM 'google_maps'
           ELSE e.photo_provider IS DISTINCT FROM 'licensed'
             OR e.photo_url IS DISTINCT FROM r.image_url
             OR e.photo_credit IS DISTINCT FROM r.credit
             OR e.photo_source_url IS DISTINCT FROM r.source_url
       END);

    IF conflicts IS NOT NULL THEN
        RAISE EXCEPTION 'Review existing venue or photo evidence before importing: %', conflicts;
    END IF;
END $existing_evidence$;

INSERT INTO public.places (city_id, google_place_id, source, name, address, venue_category)
SELECT city_id, google_id, 'curated', name, address, venue_category FROM stops
ON CONFLICT (google_place_id) DO NOTHING;

INSERT INTO public.top_area_venue_evidence (
    place_id, source_url, source_label, photo_provider, photo_url, photo_credit, photo_source_url, checked_at
)
SELECT p.id, s.maps_url, 'Google Maps',
       CASE WHEN r.google_id IS NULL THEN 'google_maps' ELSE 'licensed' END,
       r.image_url, r.credit, r.source_url, s.checked_at
FROM stops s JOIN public.places p ON p.google_place_id = s.google_id AND p.city_id = s.city_id
LEFT JOIN reviewed_photos r ON r.google_id = s.google_id
ON CONFLICT (place_id) DO NOTHING;

INSERT INTO public.place_lists (city_id, slug, title, subtitle, area, list_type, visibility, category, posted_at)
SELECT city_id, slug, title, subtitle, area, 'user_plan', 'public', 'Ăn uống', now() FROM routes;

INSERT INTO public.place_list_entries (list_id, place_id, stop_order, seed_name, time_label, activity_type, note)
SELECT l.id, p.id, s.position, s.name, s.time_label, s.activity_type, s.note
FROM stops s JOIN public.place_lists l USING (slug)
JOIN public.places p ON p.google_place_id = s.google_id AND p.city_id = s.city_id;

-- Individual creators and source positions remain in the manifest. Lô owns the suggested sequence.
INSERT INTO public.discovery_editorial_lists (list_id, reviewed_at)
SELECT l.id, now() FROM public.place_lists l JOIN routes USING (slug);

DO $$
BEGIN
    IF EXISTS (
        SELECT slug, position, google_id FROM stops
        EXCEPT
        SELECT v.slug, v.stop_order, v.google_place_id
        FROM public.discovery_editorial_venues v JOIN routes USING (slug)
        LEFT JOIN reviewed_photos r ON r.google_id = v.google_place_id
        WHERE (r.google_id IS NULL AND v.photo_provider = 'google_maps')
           OR (v.photo_provider = 'licensed' AND v.photo_url = r.image_url
               AND v.photo_credit = r.credit AND v.photo_source_url = r.source_url)
    ) THEN
        RAISE EXCEPTION 'At least one stop failed the public editorial view';
    END IF;
END $$;
