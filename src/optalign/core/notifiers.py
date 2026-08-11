"""Optional notifiers for the Phase 8 rotation-drift check mode.

``StateMachine.run_orientation_check``'s ``on_check`` parameter is the
integration point CLAUDE.md's Phase 8 spec leaves open for a "future Home
Assistant hook" — this module is the concrete (but still optional, still
not auto-wired) implementation of that hook. The façade (GUI) constructs a
notifier here and passes it in only when a webhook URL is configured;
nothing in ``core/`` calls this automatically.

Uses only the standard library (``urllib``) — a webhook POST doesn't
justify a new dependency, unlike ``reproject``.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict

from optalign.core.orientation_check import CheckResult

logger = logging.getLogger(__name__)


def home_assistant_webhook_notifier(
    webhook_url: str, *, timeout_s: float = 5.0
) -> Callable[[CheckResult], None]:
    """Build an ``on_check`` callback that POSTs the result as JSON.

    Matches Home Assistant's webhook trigger format (a plain POST with a
    JSON body — see ``webhook_id`` automations) closely enough to be usable
    directly against a Home Assistant ``/api/webhook/<id>`` URL, but the
    POST itself has no Home-Assistant-specific payload shape, so it also
    works against any other endpoint that accepts a JSON POST.

    Notification failures are logged, never raised: by the time this runs,
    ``run_orientation_check`` has already computed and (optionally) logged
    the result, so a network hiccup here must not take that down with it.
    """

    def _notify(result: CheckResult) -> None:
        payload = json.dumps(asdict(result)).encode("utf-8")
        request = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_s):
                pass
        except (urllib.error.URLError, OSError) as exc:
            logger.warning("Home Assistant webhook notification failed: %s", exc)

    return _notify
