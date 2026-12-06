-- Run only against a disposable local Encore database. See README for the command.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF current_database() NOT LIKE 'lo\_setup\_check\_%'
       OR inet_server_addr() IS NULL OR NOT (inet_server_addr() <<= '127.0.0.0/8'::inet
                                          OR inet_server_addr() = '::1'::inet) THEN
        RAISE EXCEPTION 'This rehearsal requires a local disposable database';
    END IF;
END $$;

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
       item->>'note_vi' AS note, item->>'activity_type' AS activity_type
FROM routes route CROSS JOIN LATERAL jsonb_array_elements(route.stops) WITH ORDINALITY AS stop(item, position);

DO $$
BEGIN
    IF (SELECT count(DISTINCT city_id) FROM routes) <> 3 OR (SELECT count(*) FROM routes) <> 3
       OR (SELECT count(DISTINCT google_id) FROM stops) <> 12
       OR EXISTS (SELECT 1 FROM routes WHERE jsonb_array_length(stops) <> 4) THEN
        RAISE EXCEPTION 'Expected three four-stop routes in distinct cities';
    END IF;
    IF EXISTS (SELECT 1 FROM public.place_lists existing JOIN routes USING (slug)) THEN
        RAISE EXCEPTION 'A route slug already exists. Use a fresh rehearsal database.';
    END IF;
END $$;

INSERT INTO public.places (city_id, google_place_id, source, name, address, venue_category)
SELECT city_id, google_id, 'curated', name, address, activity_type FROM stops
ON CONFLICT (google_place_id) DO NOTHING;

INSERT INTO public.top_area_venue_evidence (place_id, source_url, source_label, photo_provider, checked_at)
SELECT p.id, s.maps_url, 'Google Maps', 'google_maps', s.checked_at
FROM stops s JOIN public.places p ON p.google_place_id = s.google_id AND p.city_id = s.city_id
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
        WHERE v.photo_provider = 'google_maps'
    ) THEN
        RAISE EXCEPTION 'At least one stop failed the public editorial view';
    END IF;
END $$;
COMMIT;
