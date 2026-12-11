"""Rights gate. Every stage calls `require_rights` before doing any work on a source."""

from __future__ import annotations

import logging

from .errors import RightsGateError
from .models import Rights, RightsBasis, SourceRecord

log = logging.getLogger(__name__)

VALID_BASES = ", ".join(b.value for b in RightsBasis)


def parse_rights(basis: str | None, proof_url: str | None = None, note: str | None = None) -> Rights:
    """Build a Rights record from user input, refusing anything missing or unknown."""
    if not basis or not basis.strip():
        raise RightsGateError(
            f"rights_basis is required. Choose one of: {VALID_BASES}. "
            "ClipForge only processes video you own, license, or have permission to clip."
        )
    try:
        b = RightsBasis(basis.strip().lower())
    except ValueError as e:
        raise RightsGateError(f"Unknown rights_basis {basis!r}. Choose one of: {VALID_BASES}.") from e
    if b in (RightsBasis.CREATOR_CAMPAIGN, RightsBasis.PERMISSION_GRANTED, RightsBasis.LICENSED) and not (
        proof_url or note
    ):
        log.warning(
            "rights_basis=%s recorded without a proof link or note; add one for your records.", b.value
        )
    return Rights(basis=b, proof_url=proof_url, note=note)


def require_rights(source: SourceRecord | dict | None) -> Rights:
    """Raise RightsGateError unless the source carries a valid rights record."""
    if source is None:
        raise RightsGateError("Unknown source; refusing to process.")
    rights = source.get("rights") if isinstance(source, dict) else source.rights
    if rights is None:
        raise RightsGateError("Source has no rights_basis; refusing to process.")
    if isinstance(rights, dict):
        return parse_rights(rights.get("basis"), rights.get("proof_url"), rights.get("note"))
    if not isinstance(rights, Rights) or not isinstance(rights.basis, RightsBasis):
        raise RightsGateError("Source has an invalid rights record; refusing to process.")
    return rights
