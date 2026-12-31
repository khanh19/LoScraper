"""Collect bounded public Instagram hashtag leads through the rollout ledger."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, TextIO
from urllib.parse import urlsplit

from trending.engine import local_store
from trending.engine_providers import apify_cost_micros, provider_request
from trending.engine_store import (
    INSTAGRAM_WEEKLY_OPERATION,
    INSTAGRAM_WEEKLY_RESERVE,
    EngineStore,
)
from trending.live_discovery_sample import Lead, Search, record
from trending.model import parse_time
from trending.providers import ProviderDisabled, post_platform

if TYPE_CHECKING:
    from trending.live_discovery_sheets_review import BranchDecision

API = "https://api.apify.com/v2"
ACTOR = "apify~instagram-hashtag-scraper"
PER_TAG_LIMIT = 2
MAX_TAGS = 6
MAX_POST_AGE = timedelta(days=90)


def envelope(method: str, endpoint: str, **kwargs: object) -> dict[str, object]:
    response = provider_request(method, f"{API}/{endpoint}", **kwargs)
    if not isinstance(response, dict) or not isinstance(
        data := response.get("data"), dict
    ):
        raise ProviderDisabled("invalid_instagram_actor_response")
    return data


def remaining_free_micros(headers: dict[str, str], *, now: datetime) -> int:
    """Check the account's hard ceiling and unexpired free credit before reserving."""
    account = envelope("GET", "users/me", headers=headers)
    limits = envelope("GET", "users/me/limits", headers=headers)
    plan = account.get("plan")
    ceiling, current, cycle = (
        limits.get(key) for key in ("limits", "current", "monthlyUsageCycle")
    )
    if not all(isinstance(value, dict) for value in (plan, ceiling, current, cycle)):
        raise ProviderDisabled("instagram_free_allowance_unverified")
    assert isinstance(plan, dict) and isinstance(ceiling, dict)
    assert isinstance(current, dict) and isinstance(cycle, dict)
    maximum, used, included = (
        ceiling.get("maxMonthlyUsageUsd"),
        current.get("monthlyUsageUsd"),
        plan.get("monthlyUsageCreditsUsd"),
    )
    if not all(
        type(value) in {int, float} and math.isfinite(value)
        for value in (maximum, used, included)
    ):
        raise ProviderDisabled("instagram_free_allowance_unverified")
    assert isinstance(maximum, (int, float)) and isinstance(used, (int, float))
    assert isinstance(included, (int, float))
    start, end = parse_time(cycle.get("startAt")), parse_time(cycle.get("endAt"))
    if (
        plan.get("id") != "FREE"
        or plan.get("isEnabled") is not True
        or plan.get("monthlyBasePriceUsd") != 0
        or not 0 <= used <= maximum <= included
        or not start
        or not end
        or not start <= now <= end
    ):
        raise ProviderDisabled("instagram_free_allowance_unverified")
    return math.floor((maximum - used) * 1_000_000)


def provider_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]+", value):
        raise ProviderDisabled("invalid_instagram_actor_id")
    return value


def submit(
    ledger: EngineStore,
    *,
    identity: dict[str, object],
    inputs: dict[str, object],
    headers: dict[str, str],
    key: str,
    limit: int,
    now: datetime,
) -> None:
    _, created = ledger.reserve(
        "apify",
        INSTAGRAM_WEEKLY_OPERATION,
        identity,
        INSTAGRAM_WEEKLY_RESERVE,
        units=limit,
        remaining_micros=remaining_free_micros(headers, now=now),
        verified_at=now,
    )
    if not created:
        raise ProviderDisabled("instagram_submission_already_reserved")
    ledger.update(key, "unknown")
    run = envelope(
        "POST",
        f"acts/{ACTOR}/runs",
        headers=headers,
        json=inputs,
        params={"maxTotalChargeUsd": 0.90, "timeout": 120, "restartOnError": "false"},
    )
    ledger.update(key, "submitted", provider_id=provider_id(run.get("id")))


def read_run(
    ledger: EngineStore, *, key: str, run_id: str, headers: dict[str, str], limit: int
) -> list[dict]:
    run = envelope("GET", f"actor-runs/{run_id}", headers=headers)
    status = run.get("status")
    if status not in {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}:
        raise ProviderDisabled("instagram_job_pending")
    actual = apify_cost_micros(run.get("usageTotalUsd"))
    if actual is None or actual > INSTAGRAM_WEEKLY_RESERVE or status != "SUCCEEDED":
        ledger.update(key, "failed", actual=actual)
        raise ProviderDisabled("instagram_actor_run_failed_or_unreconciled")
    dataset = provider_id(run.get("defaultDatasetId"))
    response = provider_request(
        "GET",
        f"{API}/datasets/{dataset}/items",
        headers=headers,
        params={"limit": limit, "clean": "true"},
    )
    if not isinstance(response, list):
        raise ProviderDisabled("invalid_instagram_actor_dataset")
    fields = ("url", "inputUrl", "timestamp", "caption", "error")
    rows = [
        {key: row.get(key) for key in fields}
        for row in response[:limit]
        if isinstance(row, dict)
    ]
    ledger.update(key, "complete", result=rows, actual=actual)
    return rows


def hashtag_posts(tags: list[str], *, as_of: date) -> list[dict]:
    """Reuse a weekly ledger entry on rerun, including an already submitted actor."""
    token = os.environ.get("APIFY_API_KEY")
    if not token:
        raise ProviderDisabled("apify_not_configured")
    headers = {"Authorization": f"Bearer {token}"}
    inputs = {"hashtags": tags, "resultsType": "posts", "resultsLimit": PER_TAG_LIMIT}
    year, week, _ = as_of.isocalendar()
    identity = {"actor": ACTOR, "week": f"{year}-W{week:02}", **inputs}
    limit = len(tags) * PER_TAG_LIMIT
    store = local_store(os.environ.get("OPENAI_DATABASE_URL"))
    try:
        ledger = EngineStore(store, live_discovery=True)
        key = ledger.key("apify", INSTAGRAM_WEEKLY_OPERATION, identity)
        job = ledger.get(key)
        if job is None:
            submit(
                ledger,
                identity=identity,
                inputs=inputs,
                headers=headers,
                key=key,
                limit=limit,
                now=datetime.now(UTC),
            )
            job = ledger.get(key)
        if job and job["status"] == "complete" and isinstance(job["result"], list):
            return job["result"]
        if not job or job["status"] != "submitted":
            raise ProviderDisabled("instagram_actor_needs_reconciliation")
        return read_run(
            ledger,
            key=key,
            run_id=provider_id(job["provider_job_id"]),
            headers=headers,
            limit=limit,
        )
    finally:
        store.close()


def post_leads(rows: list[dict], *, tag: str, as_of: date) -> tuple[Lead, ...]:
    """Keep recent original posts and preserve their status as research leads."""
    result: dict[str, Lead] = {}
    for row in rows:
        source, url, timestamp = (
            row.get("inputUrl"),
            row.get("url"),
            row.get("timestamp"),
        )
        if not all(
            isinstance(item, str) for item in (source, url, timestamp)
        ) or row.get("error"):
            continue
        try:
            parsed = urlsplit(source)
            post_path = urlsplit(url).path
        except ValueError:
            continue
        if (
            parsed.scheme != "https"
            or parsed.hostname != "www.instagram.com"
            or parsed.path.rstrip("/") != f"/explore/tags/{tag}"
        ):
            continue
        if post_platform(url) != "instagram" or not re.fullmatch(
            r"/(?:p|reel)/[\w-]+/?", post_path
        ):
            continue
        posted = parse_time(timestamp)
        if not posted or not as_of - MAX_POST_AGE <= posted.date() <= as_of:
            continue
        caption = row.get("caption")
        result.setdefault(
            url,
            Lead(
                url,
                f"Instagram #{tag}",
                caption[:600] if isinstance(caption, str) else "",
                "instagram",
            ),
        )
    return tuple(result.values())[:PER_TAG_LIMIT]


def branch_checks(
    leads: tuple[Lead, ...],
    search: Search,
    *,
    as_of: date,
    decisions: Sequence[BranchDecision],
) -> list[dict[str, str]]:
    """Match independently reviewed branches by original post, city, and exact theme."""
    current: dict[str, list[BranchDecision]] = {}
    for item in decisions:
        if (
            item.city_id == search.city
            and item.theme_id == search.theme
            and item.status == "verified_branch_theme_fit"
            and item.review_is_current(as_of=as_of)
            and post_platform(item.source_url) == "instagram"
        ):
            post_path = urlsplit(item.source_url).path.rstrip("/")
            current.setdefault(post_path, []).append(item)
    checks = []
    for lead in leads:
        matches = current.get(urlsplit(lead.url).path.rstrip("/"), [])
        if not matches:
            checks.append(
                {"url": lead.url, "status": "held_needs_exact_branch_and_theme"}
            )
        for decision in matches:
            checks.append(
                {
                    "url": lead.url,
                    "status": "reviewed_branch_and_theme",
                    "venue_id": decision.venue_id,
                    "branch_address": decision.branch_address,
                }
            )
    return checks


def collect_hashtags(
    output: TextIO,
    targets: dict[str, list[Search]],
    *,
    as_of: date,
    decisions: Sequence[BranchDecision] = (),
) -> None:
    """Record each tag's result for each city/theme the collector requested."""
    if not targets:
        return
    try:
        rows = hashtag_posts(list(targets), as_of=as_of)
    except ProviderDisabled as error:
        pending = str(error) == "instagram_job_pending"
        for searches in targets.values():
            for search in searches:
                record(
                    output,
                    status="submitted" if pending else "provider_unavailable",
                    search=search,
                    provider="apify_instagram_hashtag",
                )
        if not pending:
            raise
        return
    for tag, searches in targets.items():
        leads = post_leads(rows, tag=tag, as_of=as_of)
        for search in searches:
            record(
                output,
                status="complete",
                search=search,
                leads=leads,
                provider="apify_instagram_hashtag",
                branch_checks=branch_checks(
                    leads, search, as_of=as_of, decisions=decisions
                ),
            )
