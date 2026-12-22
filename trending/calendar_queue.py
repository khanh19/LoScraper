"""Share the Life of Da Nang detail budget across calendar months and windows."""

import re
from dataclasses import dataclass, field
from itertools import zip_longest

from trending.model import outside_supported_cities

# Leave room for the weekly guide even if the month has hundreds of dated events.
DATED_PER_GUIDE_LINK = 8
STREET_NUMBER = re.compile(r",\s*\d+[a-zA-Z]?(?:[-/]\d+)?\s+[^\W\d_]")


@dataclass
class CalendarQueue:
    """Keep each month's archive behind dated events from every month."""

    weekly: list[str] = field(default_factory=list)
    planning: list[str] = field(default_factory=list)
    archive: list[str] = field(default_factory=list)
    _numbered: set[str] = field(default_factory=set)

    def add(self, *, days: int, url: str, label: str) -> None:
        """Prioritize useful branch leads. Only the detail page may verify a venue."""
        if days < 0 or outside_supported_cities(label):
            self.archive.append(url)
            return
        if STREET_NUMBER.search(label):
            self._numbered.add(url)
        if days < 7:
            self.weekly.append(url)
        else:
            self.planning.append(url)

    def _prioritize(self, links: list[str]) -> list[str]:
        return sorted(dict.fromkeys(links), key=lambda link: link not in self._numbered)

    def ordered(self, guide: list[str]) -> list[str]:
        """Prefer near-term events while still sampling planning and recurring listings."""
        weekly = iter(self._prioritize(self.weekly))
        planning = self._prioritize(self.planning)
        # Consume two weekly links for each planning link, in line with the 12 and 5 targets.
        dated = [
            link
            for row in zip_longest(weekly, planning, weekly)
            for link in row
            if link
        ]
        fallback = iter(dict.fromkeys(guide + self.archive))
        ordered = []
        for index, link in enumerate(dict.fromkeys(dated), start=1):
            ordered.append(link)
            if index % DATED_PER_GUIDE_LINK == 0:
                extra = next(fallback, None)
                if extra:
                    ordered.append(extra)
        ordered.extend(fallback)
        return list(dict.fromkeys(ordered))
