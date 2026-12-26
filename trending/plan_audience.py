"""Keep Plans Near You aligned with its all-ages Gen Z editorial brief."""

from datetime import date, timedelta
from urllib.parse import urlsplit

from trending.live_discovery_review import Edition, PlanAudienceReview, public_https
from trending.model import canonical

ACCESS_REVIEW_DAYS = 30
TREND_MENTION_DAYS = 60


def plan_audience_hold(edition: Edition, *, as_of: date) -> str | None:
    """Return the reason an itinerary should stay outside the weekly candidate."""
    if edition.kind != "plan":
        return None
    review = edition.audience
    if review is None or not review.reviewer.strip() or not review.hook.strip():
        return "gen_z_editorial_review_required"
    venue_ids = {venue.place_id for venue in edition.venues}
    if _access_hold(review, venue_ids, as_of=as_of):
        return "current_all_ages_access_required_at_every_stop"
    if _trend_expiry(review, venue_ids, as_of=as_of) is None:
        return "two_recent_independent_stop_mentions_required"
    return None


def plan_audience_expiry(edition: Edition, *, as_of: date) -> date | None:
    """Return the last date on which at least one valid evidence pair survives."""
    if edition.kind != "plan":
        return None
    hold = plan_audience_hold(edition, as_of=as_of)
    if hold is not None:
        raise ValueError(f"{edition.city}/{edition.key} is held: {hold}")
    review = edition.audience
    assert review is not None
    access_expiry = min(
        date.fromisoformat(check.checked_on) + timedelta(days=ACCESS_REVIEW_DAYS)
        for check in review.access
    )
    trend_expiry = _trend_expiry(review, {venue.place_id for venue in edition.venues}, as_of=as_of)
    assert trend_expiry is not None
    return min(access_expiry, trend_expiry)


def _trend_expiry(review: PlanAudienceReview, venue_ids: set[str], *, as_of: date) -> date | None:
    mentions = [
        mention for mention in review.mentions
        if mention.place_id in venue_ids and _trend_source(mention.source)
        and _fresh(mention.published_on, as_of=as_of, maximum_days=TREND_MENTION_DAYS)
        and isinstance(mention.publisher_id, str) and mention.publisher_id.strip()
    ]
    # Match two independent sources to different stops so a single viral item
    # cannot qualify an otherwise unrelated itinerary.
    dates = (
        min(date.fromisoformat(left.published_on), date.fromisoformat(right.published_on))
        for index, left in enumerate(mentions)
        for right in mentions[index + 1:]
        if left.place_id != right.place_id
        and left.publisher_id.strip().casefold() != right.publisher_id.strip().casefold()
        and canonical(left.source) != canonical(right.source)
    )
    latest_pair = max(dates, default=None)
    return latest_pair + timedelta(days=TREND_MENTION_DAYS) if latest_pair is not None else None


def _access_hold(review: PlanAudienceReview, venue_ids: set[str], *, as_of: date) -> bool:
    if {check.place_id for check in review.access} != venue_ids or len(review.access) != len(venue_ids):
        return True
    return any(
        check.all_ages is not True or not public_https(check.source)
        or not _fresh(check.checked_on, as_of=as_of, maximum_days=ACCESS_REVIEW_DAYS)
        for check in review.access
    )


def _trend_source(value: str) -> bool:
    try:
        return public_https(value) and urlsplit(value).port in (None, 443)
    except ValueError:
        return False


def _fresh(value: str, *, as_of: date, maximum_days: int) -> bool:
    try:
        checked_on = date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return 0 <= (as_of - checked_on).days <= maximum_days
