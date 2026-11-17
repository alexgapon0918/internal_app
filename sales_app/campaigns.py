"""Campaign identifiers stored on FinancialStatus.campaign (EXSTNGIMPL-262)."""

from __future__ import annotations

from typing import Optional

CHECKSNAP_JUN2026 = "CheckSnap_Jun2026"


def is_checksnap_campaign(campaign: Optional[str]) -> bool:
    return campaign == CHECKSNAP_JUN2026
