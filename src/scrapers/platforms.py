"""Platforms to scrape: config, not code. Adding a station is a new entry here.

Every 1001tracklists "source" page has the same listing endpoint and set-page markup, so a
station only needs its source id (the ``/source/<id>/`` part of its index URL). Each platform
lands in its own bronze partition (``platform=<name>``). Names match the other sites'
adapters (e.g. ryser.id's ``HOR``, ``Mixmag``, ``ADE``) so stage 6 can match sets across sites
on ``(DJ, set_date, platform)``. ``Mixmag`` is the "Mixmag Lab" source on 1001tracklists.
"""

from src.scrapers.models import Platform


def _source(platform: str, source_id: str, slug: str) -> Platform:
    return Platform(
        site="1001tracklists",
        platform=platform,
        source_id=source_id,
        index_url=f"https://www.1001tracklists.com/source/{source_id}/{slug}/index.html",
    )


PLATFORMS = [
    _source("BoilerRoom", "gpcruv", "boiler-room"),
    _source("Mixmag", "tg6k3v", "mixmag-lab"),
    _source("HOR", "kjjlqm", "hor-berlin"),
    _source("ADE", "f4lzj3", "amsterdam-dance-event"),
    _source("TheLotRadio", "5lhngv", "the-lot-radio"),
    _source("KioskRadio", "3vrm13", "kiosk-radio"),
]


def get_platform(name: str) -> Platform:
    for platform in PLATFORMS:
        if platform.platform.lower() == name.lower():
            return platform
    known = ", ".join(p.platform for p in PLATFORMS)
    raise ValueError(f"Unknown platform {name!r}; known: {known}")


def get_platforms(names: list[str]) -> list[Platform]:
    """``["all"]`` -> every platform; otherwise each name in order."""
    if any(n.lower() == "all" for n in names):
        return list(PLATFORMS)
    return [get_platform(n) for n in names]
