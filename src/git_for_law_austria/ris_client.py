"""HTTP access to RIS within its terms of use.

https://www.ris.bka.gv.at/UI/Ogd.aspx, 'Technische Rahmenbedingungen': at most 0.5 requests
per second, no parallel connections, requests only at night, on weekends or on public
holidays, and an announcement by e-mail before anything beyond single retrievals.
"""

import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

import requests

MIN_INTERVAL = 2.0
# Lower bound even for a rate agreed with the RIS operators.
AGREED_MIN_INTERVAL = 0.5
MAX_ATTEMPTS = 4
TIMEOUT = (15, 60)
VIENNA = ZoneInfo("Europe/Vienna")

FIXED_HOLIDAYS = {
    (1, 1), (1, 6), (5, 1), (8, 15), (10, 26), (11, 1), (12, 8), (12, 25), (12, 26),
}

_REQUEST_LOCK = threading.Lock()
# End of the last request per clock: every client on the real clock shares one entry, so the
# pause also holds between two clients in one process.
_LAST_END: dict[Callable[[], float], float] = {}


def allowed_now(now: datetime) -> bool:
    """Whether RIS permits automated requests at this moment.

    Permitted are 20:00 to 05:00 Vienna time, Saturdays, Sundays and Austrian public
    holidays. Only holidays with a fixed date are known here. Movable feasts (Easter Monday,
    Ascension Day, Whit Monday, Corpus Christi) are not modelled and count as working days.
    A datetime without time zone is taken as Vienna time.
    """
    local = now.replace(tzinfo=VIENNA) if now.tzinfo is None else now.astimezone(VIENNA)
    if local.weekday() >= 5 or (local.month, local.day) in FIXED_HOLIDAYS:
        return True
    return local.hour >= 20 or local.hour < 5


class NotPermittedNow(RuntimeError):
    """RIS does not permit automated requests at this time of day."""


def require_permitted_hours() -> None:
    """Guard for `RisClient`: stop before a request outside the hours RIS permits."""
    if not allowed_now(datetime.now(VIENNA)):
        raise NotPermittedNow(
            "RIS permits automated requests only between 20:00 and 05:00 Vienna time, on weekends "
            "and on public holidays (https://www.ris.bka.gv.at/UI/Ogd.aspx)."
        )


class RisClient:
    """One session, one request at a time, a pause after each request.

    `guard` is called before every attempt; an exception it raises stops the request.
    """

    def __init__(
        self,
        user_agent: str,
        min_interval: float = MIN_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        session: Optional[requests.Session] = None,
        *,
        guard: Optional[Callable[[], None]] = None,
        rate_agreed: bool = False,
    ):
        floor = AGREED_MIN_INTERVAL if rate_agreed else MIN_INTERVAL
        if min_interval < floor:
            raise ValueError(f"at least {floor} seconds between requests; below {MIN_INTERVAL} "
                             "only with the agreement of the RIS operators")
        self.min_interval = min_interval
        self.requests_made = 0
        self._clock = clock
        self._sleep = sleep
        self._guard = guard
        self._session = session if session is not None else requests.Session()
        self._session.headers["User-Agent"] = user_agent

    def get(self, url: str) -> requests.Response:
        return self._request("GET", url)

    def post_form(self, url: str, fields: dict) -> requests.Response:
        return self._request("POST", url, data=fields)

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            try:
                resp = self._send(method, url, **kwargs)
            except (
                requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError
            ):
                if last:
                    raise
            else:
                if last or not (resp.status_code == 429 or resp.status_code >= 500):
                    resp.raise_for_status()
                    return resp
            # Back off from the published interval, however fast the agreed rate is.
            self._sleep(max(self.min_interval, MIN_INTERVAL) * 2 ** attempt)
        raise AssertionError("unreachable")

    def _send(self, method: str, url: str, **kwargs) -> requests.Response:
        with _REQUEST_LOCK:
            if self._clock in _LAST_END:
                wait = _LAST_END[self._clock] + self.min_interval - self._clock()
                if wait > 0:
                    self._sleep(wait)
            if self._guard is not None:
                self._guard()
            self.requests_made += 1
            try:
                return self._session.request(method, url, timeout=TIMEOUT, **kwargs)
            finally:
                _LAST_END[self._clock] = self._clock()
