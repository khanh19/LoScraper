"""Render a shareable, read-only discovery review from run reports and stored evidence."""
import argparse
from collections import Counter
from html import escape
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from .model import CITIES


TOOLS = ("brightdata", "serpapi", "apify", "openai", "youtube", "instagram", "tiktok", "facebook")
HELD_REASONS = {"confirmed_schedule_conflict", "schedule_conflict", "conflicting_schedule",
                "event_schedule_conflict", "candidate_write_failed", "stale_observation"}
COLUMNS = ("Status", "City", "Source", "Title", "Original URL", "Reason", "Checked at", "Context")


def original_url(value):
    """Keep an original web link, excluding credentials and non-web schemes."""
    try:
        url = urlsplit(value or "")
        if url.scheme in {"https", "http"} and url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        pass
    return ""


def snapshot():
    import psycopg
    from psycopg.rows import dict_row
    from .store import database_target

    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10, row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        database_target(db, os.environ.get("LO_DISCOVERY_DATABASE_TARGET"))
        observations = db.execute("""
            WITH evaluated AS MATERIALIZED (
                SELECT e.* FROM unnest(%s::text[]) AS cities(city)
                CROSS JOIN LATERAL public.discovery_evaluate_all(now(), cities.city) e
            )
            SELECT i.id, i.city_slug, i.title_vi, o.source_slug, o.source_url,
                   o.verified_at, o.status AS evidence_status, s.enabled,
                   e.reason, e.payload->>'section' AS section,
                   EXISTS (
                       SELECT 1 FROM jsonb_array_elements(e.payload->'sources') AS source
                       WHERE source->>'url' = o.source_url
                   ) AS attributed
            FROM public.discovery_items i
            JOIN public.discovery_observations o ON o.item_id = i.id
            JOIN public.discovery_sources s ON s.slug = o.source_slug
            LEFT JOIN evaluated e ON e.item_id = i.id
            ORDER BY i.city_slug, i.title_vi, o.source_slug, o.source_url
        """, (list(CITIES),)).fetchall()
        extra = []
        for table, query, context in (
            ("discovery_leads", """
                SELECT platform, city_slug AS city, url, discovered_at AS checked,
                       status, reasons FROM public.discovery_leads
            """, "Discovered lead"),
            ("discovery_engine_evidence", """
                SELECT platform, city_hint AS city, source_url AS url, fetched_at AS checked,
                       judgment->>'verdict' AS status, reasons
                FROM public.discovery_engine_evidence WHERE retain_until > now()
            """, "Multimodal review"),
        ):
            readable = db.execute(
                "SELECT has_table_privilege(to_regclass(%s), 'SELECT') AS allowed",
                ("public." + table,),
            ).fetchone()["allowed"]
            if not readable:
                print(f"Optional review data unavailable: {table}.")
                continue
            for row in db.execute(query).fetchall():
                state = "Rejected" if row["status"] in {"reject", "rejected"} else "Held"
                reasons = row["reasons"] or [row["status"] or "awaiting verification"]
                extra.append((state, row["city"], row["platform"], "", row["url"],
                              ", ".join(reasons), row["checked"], context))
        return observations, extra



def review_rows(reports, stored):
    rows = []
    stored_ids = {str(row["id"]) for row in stored}
    for row in stored:
        state, reason = "Held", row["reason"] or "outside evaluator"
        if row["evidence_status"] != "active":
            reason = row["evidence_status"]
        elif not row["enabled"]:
            reason = "source disabled"
        elif reason == "eligible":
            if row["attributed"]:
                state, reason = "Published", f"Eligible and attributed in {row['section'] or 'feed'}"
            else:
                reason = "Eligible item, but this source is absent from its feed attribution"
        rows.append((state, row["city_slug"], row["source_slug"], row["title_vi"],
                     row["source_url"], reason, row["verified_at"], "Stored evidence"))
    for report in reports:
        context = report.get("mode", "collection")
        for row in report.get("rejected", []):
            sample = row.get("sample") or {}
            reasons = row.get("reasons") or ["validation rejected"]
            state = "Held" if row.get("failed") or HELD_REASONS.intersection(reasons) else "Rejected"
            rows.append((state, sample.get("city_slug"), row.get("source"),
                         sample.get("title"), sample.get("source_url"), ", ".join(reasons),
                         sample.get("verified_at"), context))
        for row in report.get("accepted", []):
            if row.get("item_id") in stored_ids:
                continue
            reason = ("Pilot validation passed; publication was not attempted" if report.get("pilot")
                      else "Validation passed; publication was not verified in this report")
            rows.append(("Held", row.get("city_slug"), row.get("source_slug"), row.get("title"),
                         row.get("source_url"), reason, row.get("verified_at"), context))
    return rows


def run_summary(reports):
    lines = ["## Discovery review", "", "Candidate decisions are counted per pass. "
             "Accepted counts measure validation, and can differ from feed publication.", "",
             "| Pass | Source | Accepted | Rejected | Failed | Status |",
             "| --- | --- | ---: | ---: | ---: | --- |"]
    for report in reports:
        for source, stats in sorted(report.get("sources", {}).items()):
            fields = [report.get("mode", "collection"), source, stats.get("accepted", 0),
                      stats.get("rejected", 0), stats.get("failed", 0), stats.get("status", "unknown")]
            lines.append("| " + " | ".join(re.sub(r"[^a-zA-Z0-9_ -]", "", str(field)) for field in fields) + " |")
    if not reports:
        lines.extend(["", "No candidate decisions were recorded for this run."])
    lines.extend(["", "Website runs do not request metered providers. Previously stored provider evidence "
                  "is included when the private database snapshot is available."])
    return "\n".join(lines)


def render(rows, reports):
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>Lô Discovery Review</title><body>',
             '<style>body{font:16px system-ui;color:#181b49;background:#f7f7ff;margin:2rem}'
             'table{border-collapse:collapse;width:100%;background:white}'
             'th,td{text-align:left;padding:.65rem;border-bottom:1px solid #dedff2;vertical-align:top}'
             'th{background:#2424a0;color:white}a{color:#2424a0}label{display:block;margin:1rem 0}'
             'input{font:inherit;padding:.4rem}</style><h1>Lô Discovery Review</h1>']
    counts = Counter(row[0] for row in rows)
    parts.append("<p>" + " · ".join(f"{count} {escape(state.lower())}" for state, count in counts.items()) + "</p>")
    parts.append("<p>Published means the stored evidence appears in an eligible weekly or planning item's source list. "
                 "Held includes unresolved evidence or candidates without confirmed publication. "
                 "Rejected means collection validation recorded a failure.</p>")
    sources = sorted({source for report in reports for source in report.get("sources", {})}
                     | {row[2] for row in rows if row[2]})
    parts.append("<p>Sources represented: " + escape(", ".join(sources) or "none") + ".</p>")
    if reports:
        parts.append("<h2>Collection passes</h2><ul>")
        for report in reports:
            parts.append("<li>" + escape(f"{report.get('generated_at', 'Unknown time')} · "
                         f"{report.get('mode', 'collection')} · {report.get('status', 'unknown')}") + "</li>")
        parts.append("</ul>")
    parts.append("<p>Providers without reportable evidence in this report: "
                 + escape(", ".join(tool for tool in TOOLS if tool not in sources) or "none") + ".</p>")
    parts.append('<label>Filter by city, source, status, or text <input id="filter" type="search"></label>'
                 '<table><thead><tr>')
    parts.extend(f"<th scope=\"col\">{label}</th>" for label in COLUMNS)
    parts.append("</tr></thead><tbody>")
    for row in rows:
        cells = [escape(str(value or "")) for value in row]
        cells[4] = ""
        if link := original_url(row[4]):
            cells[4] = f'<a href="{escape(link, quote=True)}" rel="noreferrer">Original source</a>'
        parts.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    parts.append("</tbody></table><script>"
                 "document.querySelector('#filter').addEventListener('input',function(){"
                 "const text=this.value.trim().toLowerCase();"
                 "document.querySelectorAll('tbody tr').forEach(row=>{"
                 "row.hidden=!row.textContent.toLowerCase().includes(text);});});"
                 "</script></body></html>")
    return "\n".join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="*", type=Path)
    parser.add_argument("--html", type=Path)
    parser.add_argument("--database", action="store_true")
    args = parser.parse_args()
    if args.database and not args.html:
        parser.error("--database requires --html")
    reports = [json.loads(path.read_text()) for path in args.reports if path.is_file()]
    print(run_summary(reports))
    if args.html:
        stored, extra = [], []
        snapshot_failed = False
        if args.database:
            try:
                stored, extra = snapshot()
            except Exception as exc:
                print(f"Database snapshot unavailable ({type(exc).__name__}). "
                      "This report only contains candidate decisions.")
                snapshot_failed = True
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(render(review_rows(reports, stored) + extra, reports), encoding="utf-8")
        if snapshot_failed:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
