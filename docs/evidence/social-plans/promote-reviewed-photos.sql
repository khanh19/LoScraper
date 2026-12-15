-- Only include from insert-reviewed-plans.sql, with explicit editorial approval.
-- Pin the complete register entry, including license and branch evidence. For review,
-- compute encode(sha256(convert_to(value::text, 'UTF8')), 'hex') on each jsonb_each value.
WITH approved (google_id, city, name, address, venue_source, register_sha256) AS (
    VALUES
    ('ChIJr1GXTvWrNTERIJPx-PLlIJc', 'hanoi', 'Xôi Yến', '35B Nguyễn Hữu Huân',
     'https://xoiyen.vn/lien-he/',
     '12534581586d327b92b8a3a812c971c5f2370c52231ec0ec7992ab6b718e2eb0'),
    ('ChIJO7qN1b2rNTERi1n8m8ji4QU', 'hanoi', 'Phở Gia Truyền', '49 Bát Đàn',
     'https://guide.michelin.com/vn/en/article/dining-out/13-bib-gourmand-hanoi',
     'fc66ca7cdfae6269ff350d5e62dd7b13a5e7fab438a1ecd924ef4d719fa4f534'),
    ('ChIJ9bBIK5ovdTERXOUNNEW8YGo', 'hcmc', 'Bánh Mì Huỳnh Hoa', '26 Lê Thị Riêng',
     'https://banhmihuynhhoa.vn/lien-he/',
     '8f3ee315d88c605a67507e7de181e1d45754bc4ca85a2f0e2991e57697facab5'),
    ('ChIJXTOF7sCrNTERY3MOxYpAo_w', 'hanoi', 'Café Giảng', '39 Nguyễn Hữu Huân',
     'https://cafegiang.vn/',
     '59841f646b0cfb35d2538f196d978721c89efb7a6a27fce63f0bfbcee5fded5f')
)
UPDATE public.top_area_venue_evidence AS e
SET photo_provider = 'licensed',
    photo_url = r.image_url,
    photo_credit = r.credit,
    photo_source_url = r.source_url
FROM approved a
JOIN stops s USING (google_id)
JOIN reviewed_photos r USING (google_id)
JOIN public.cities c ON c.slug = a.city AND c.id = s.city_id
JOIN public.places p ON p.google_place_id = a.google_id AND p.city_id = c.id
WHERE e.place_id = p.id AND e.source_url = a.venue_source
  AND s.name = a.name AND s.address = a.address AND p.name = a.name
  AND (p.address = a.address OR (a.name = 'Café Giảng' AND p.address = '39 Nguyễn Hữu Huân, Hà Nội'))
  AND encode(sha256(convert_to((:'licenses'::jsonb -> a.google_id)::text, 'UTF8')), 'hex') = a.register_sha256
  AND e.photo_provider = 'google_maps' AND NOT e.revoked
  AND e.photo_url IS NULL AND e.photo_credit IS NULL AND e.photo_source_url IS NULL
  AND e.checked_at BETWEEN now() - interval '30 days' AND now()
RETURNING p.google_place_id, p.name, e.photo_credit, e.photo_source_url;
