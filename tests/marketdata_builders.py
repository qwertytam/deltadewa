"""Synthetic MarketData.app chain responses, from the engine-priced chains.

Never a real response: the contracts are the ones ``tests/chain_builders``
prices with this repo's own engine. A dated request carries no vendor IV
(the vendor solves none), so :func:`md_response` blanks the column.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from tests.chain_builders import SESSION, SPOT, close_stamp, standard_chain

__all__ = ["close_stamp", "md_payload", "md_response"]


def md_response(
    *,
    session: date = SESSION,
    spot: float = SPOT,
) -> dict[str, Any]:
    """Return *session*'s dated response, holding the standard chain."""
    response = standard_chain(spot=spot, session=session)["response"]
    response["iv"] = [None] * len(response["optionSymbol"])
    return response


def md_payload(
    response: dict[str, Any] | None = None,
    *,
    session: date = SESSION,
) -> dict[str, Any]:
    """Return the cache payload the fetch writes: response and session."""
    return {
        "source": "marketdata",
        "session_date": session.isoformat(),
        "response": response
        if response is not None
        else md_response(session=session),
    }
