"""The address this run's Kite requests leave from, and whether orders may go from there (ADR-035).

Zerodha accepts an API order only from an address registered on the developer
account. ``check_egress`` asks the host the orders go to which address it sees
and compares that with ``KITE_REGISTERED_IPS``; ``gate`` turns the verdict
into an abort status for a run that would send orders; ``report`` says what
was found. Nothing here holds state, and nothing here can raise out of a
failed probe: a check that cannot run is the verdict ``unknown``, never an
exception, because it runs ahead of the kill switch too.

The source is the trace page of the Cloudflare edge in front of Kite, not a
Kite API. It is used because it shares the orders' host, name resolution and
choice of address family. Only the address is read from it; the body is never
logged or recorded.
"""

from __future__ import annotations

import ipaddress
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from typing import Any, Literal

logger = logging.getLogger(__name__)

TRACE_URL = "https://api.kite.trade/cdn-cgi/trace"
_FETCH_TIMEOUT = 5.0
_MAX_BYTES = 4096  # the page is a few hundred bytes; anything longer is not the page

ABORT_MISMATCH = "aborted:egress_ip"
ABORT_UNKNOWN = "aborted:egress_unknown"

Address = IPv4Address | IPv6Address
Verdict = Literal["off", "match", "mismatch", "unknown"]


def fetch_trace() -> str:
    """The trace page as text. No credentials and no cookies go with the request."""
    request = urllib.request.Request(TRACE_URL, headers={"Accept": "text/plain"})
    with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT) as response:
        return response.read(_MAX_BYTES).decode("utf-8", "replace")


def seen_address(text: str) -> Address | None:
    """The address on the page's ``ip=`` line; ``None`` when the line is absent or does not hold an address."""
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "ip":
            try:
                return ipaddress.ip_address(value.strip())
            except ValueError:
                return None
    return None


@dataclass(frozen=True)
class EgressCheck:
    """What the check found: ``off`` with nothing registered, else ``match``, ``mismatch`` or ``unknown``."""

    verdict: Verdict
    seen: Address | None = None
    registered: tuple[Address, ...] = ()
    detail: str | None = None  # why the verdict is ``unknown``

    def as_record(self) -> dict[str, Any]:
        """The ``egress`` entry of ``run.json``."""
        return {
            "seen": str(self.seen) if self.seen else None,
            "registered": [str(address) for address in self.registered],
            "verdict": self.verdict,
        }


def why(exc: BaseException) -> str:
    """Why the probe failed, in no word the host may have written (ADR-050).

    The probe asks Kite's host, so the error's text is not logged: an HTTP
    error's reason is the host's own line. What is left says as much as the
    remedy needs: the error's type, the status of an HTTP error, and the
    type of what a URL error wraps, which tells a timeout from a refused
    connection and from a name that did not resolve.
    """
    name = type(exc).__name__
    if isinstance(exc, urllib.error.HTTPError):
        return f"{name} (HTTP {exc.code})" if type(exc.code) is int else name
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        return f"{name} ({type(exc.reason).__name__})"
    return name


def check_egress(registered: Sequence[Address], fetch: Callable[[], str] | None = None) -> EgressCheck:
    """Compare the address Kite's host sees with the registered ones. Makes no request when none is registered."""
    registered = tuple(registered)
    if not registered:
        return EgressCheck("off")
    try:
        seen = seen_address((fetch or fetch_trace)())
    except Exception as exc:  # every failure of the probe is "unknown": a bug here must not hold back a liquidation
        return EgressCheck("unknown", registered=registered, detail=why(exc))
    if seen is None:
        return EgressCheck("unknown", registered=registered, detail="the answer held no address")
    return EgressCheck("match" if seen in registered else "mismatch", seen, registered)


def gate(check: EgressCheck, *, sends_orders: bool, kill: bool) -> str | None:
    """The status to abort with, or ``None`` to go on.

    Only a run that would send orders is ever stopped. A mismatch stops it,
    the kill switch included: every order would be refused. A check that
    could not run stops a live run and never the kill switch.
    """
    if not sends_orders:
        return None
    if check.verdict == "mismatch":
        return ABORT_MISMATCH
    if check.verdict == "unknown" and not kill:
        return ABORT_UNKNOWN
    return None


def report(check: EgressCheck, abort: str | None, *, sends_orders: bool, kill: bool) -> None:
    """Log the finding at the level the run's mode gives it, with the remedy when the run stops."""
    if check.verdict == "off":
        logger.debug("Egress check off: KITE_REGISTERED_IPS is empty")
        return
    registered = ", ".join(str(address) for address in check.registered)
    if check.verdict == "match":
        logger.info("Kite requests leave from %s, a registered address", check.seen)
        return

    if check.verdict == "mismatch":
        finding = f"Kite requests leave from {check.seen}, which is not a registered address ({registered})."
    else:
        finding = f"Could not establish the address Kite requests leave from ({check.detail})."

    if abort is None and not sends_orders:
        logger.warning("%s This run sends no orders; a live run from here would not start.", finding)
        return
    if abort is None:  # the kill switch, and the check could not run
        logger.error("%s The kill switch goes on regardless; the broker's answer decides.", finding)
        return

    logger.error("%s", finding)
    if check.verdict == "mismatch":
        logger.error("Activate the tunnel and run again. Nothing was sent and nothing was written.")
    else:
        logger.error(
            "Check the connection and run again; empty KITE_REGISTERED_IPS turns the check off. "
            "Nothing was sent and nothing was written."
        )
    if kill:
        logger.error("KILL SWITCH not started: nothing was sold.")
        logger.error("If the registration changed and KITE_REGISTERED_IPS is stale, run again with it empty.")
        logger.error("Or sell by hand in Kite, which is not an API order and needs no registered address.")
