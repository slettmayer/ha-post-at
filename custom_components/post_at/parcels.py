"""Merge the account list summary with the public detail."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .const import LANGUAGE_DE, POST_TIMEZONE, TRACKING_URL, ParcelStatus
from .models import Parcel
from .status import map_status, normalize_state_key


def normalize_parcel(
    summary: dict[str, Any],
    detail: dict[str, Any] | None,
    language: str,
    auth_detail: dict[str, Any] | None = None,
) -> Parcel:
    """Build a :class:`Parcel` from one list entry and its public detail.

    ``detail`` is ``None`` for a parcel the account knows about but Post has
    not scanned yet. That is a normal state, not an error: identity is kept and
    the status reports ``unknown`` until the first scan.

    ``language`` is the one the detail was *fetched* in; it only chooses
    between the event's two fixed-language text fields, since everything else
    Post has already localised in the reply.
    """
    tracking_code = str(summary.get("sendungsnummer") or "")
    auth_sender = (auth_detail or {}).get("sender") or None
    auth_alias = (auth_detail or {}).get("shipmentAlias") or None
    label = summary.get("bezeichnung") or auth_alias or None
    auth = auth_detail or {}
    delivery_type = auth.get("deliveryType") or None
    delivery_type_text = auth.get("deliveryTypeText") or None
    damage_reportability = auth.get("damageReportability")
    inquiry_available = auth.get("inquiryAvailable")
    shipment_img_url = auth.get("shipmentImgUrl") or None
    pre_shipper = auth.get("preShipper") or None
    payment_info = auth.get("paymentInformation") or None
    user_info = auth.get("shipmentUserInfo") or None
    info_boxes = (auth.get("redirectionInformation") or {}).get("infoBoxes") or []
    redirection_info = [
        b["shipmentUserInfoDesc"]
        for b in info_boxes
        if isinstance(b, dict) and b.get("shipmentUserInfoDesc")
    ] or None
    customs_raw = auth.get("customsInformation") or {}
    upload = customs_raw.get("documentUpload") or {}
    download = customs_raw.get("documentDownload") or {}
    impediments = customs_raw.get("impediments") or []
    customs_info = (
        customs_raw
        if (upload.get("isAvailable") or download.get("isAvailable") or impediments)
        else None
    )
    url = TRACKING_URL.format(tracking_code=tracking_code)

    if detail is None:
        return Parcel(
            tracking_code=tracking_code,
            label=label,
            status=ParcelStatus.UNKNOWN,
            tracking_state_key=None,
            raw_status=None,
            status_text=None,
            eta_start=None,
            eta_end=None,
            eta_time=None,
            eta_text=None,
            sender=auth_sender,
            weight=None,
            dimensions=None,
            last_event=None,
            url=url,
            delivery_type=delivery_type,
            delivery_type_text=delivery_type_text,
            damage_reportability=damage_reportability,
            inquiry_available=inquiry_available,
            shipment_img_url=shipment_img_url,
            pre_shipper=pre_shipper,
            payment_information=payment_info,
            shipment_user_info=user_info,
            redirection_info=redirection_info,
            customs_information=customs_info,
        )

    event = _newest_event(detail.get("sendungsEvents"))
    state_key = event.get("trackingStateKey") if event else None
    eta = detail.get("estimatedDelivery") or {}
    shipper = detail.get("shipper") or {}

    return Parcel(
        tracking_code=tracking_code,
        label=label,
        status=map_status(state_key),
        tracking_state_key=str(state_key) if state_key else None,
        raw_status=normalize_state_key(state_key),
        status_text=_event_text(event, language),
        eta_start=_parse_dt(eta.get("startDate")),
        eta_end=_parse_dt(eta.get("endDate")),
        eta_time=eta.get("startTime"),
        eta_text=detail.get("estimatedDeliveryDateText"),
        sender=shipper.get("name") or auth_sender,
        weight=_as_float(detail.get("weight")),
        dimensions=_dimensions(detail.get("dimensions")),
        last_event=_event_projection(event, language),
        url=url,
        delivery_type=delivery_type,
        delivery_type_text=delivery_type_text,
        damage_reportability=damage_reportability,
        inquiry_available=inquiry_available,
        shipment_img_url=shipment_img_url,
        pre_shipper=pre_shipper,
        payment_information=payment_info,
        shipment_user_info=user_info,
        redirection_info=redirection_info,
        customs_information=customs_info,
    )


def _newest_event(events: Any) -> dict[str, Any] | None:
    """Return the most recent event, by timestamp.

    Post lists events newest-first, but sorting explicitly costs nothing and
    means a reordered response cannot silently roll a parcel's status back.
    """
    if not isinstance(events, list):
        return None
    dated = [e for e in events if isinstance(e, dict)]
    if not dated:
        return None
    return max(dated, key=_event_time)


def _event_time(event: dict[str, Any]) -> datetime:
    """Sort key for an event: its timestamp as a comparable instant.

    Sorting the strings instead would only be correct while every event shares
    one exact format and one offset. It does not: ``09:00:00.000+02:00`` is
    07:00 UTC and sorts *after* ``08:35:23.000+00:00``, so a shipment whose
    events carry mixed offsets -- a cross-border parcel -- would pick an older
    event and roll the status backwards, the very thing the sort prevents.

    An unparseable timestamp sorts oldest; that only affects ordering, never
    a published value.
    """
    return _parse_dt(event.get("timestamp")) or datetime.min.replace(tzinfo=UTC)


def _event_text(event: dict[str, Any] | None, language: str) -> str | None:
    """Post's own wording for an event, in the requested language.

    These two fields are the exception to Post's ``Accept-Language`` handling:
    ``text`` is always German and ``textEn`` always English, whatever the
    header asked for, so the choice has to be made here. Either may be absent,
    and a wording in the wrong language beats no wording at all.
    """
    if not event:
        return None
    if language == LANGUAGE_DE:
        return event.get("text") or event.get("textEn") or None
    return event.get("textEn") or event.get("text") or None


def _event_projection(
    event: dict[str, Any] | None, language: str
) -> dict[str, Any] | None:
    """Reduce an event to the few fields worth publishing."""
    if not event:
        return None
    return {
        "timestamp": event.get("timestamp"),
        "place": event.get("eventPlaceName"),
        "state_key": normalize_state_key(event.get("trackingStateKey")),
        "text": _event_text(event, language),
    }


def _parse_dt(value: Any) -> datetime | None:
    """Parse one of Post's ISO timestamps as an aware datetime.

    ``estimatedDelivery`` carries full timestamps today, but the sibling
    ``estimatedDeliveryDate`` in the same payload is date-only, so a bare date
    turning up here is plausible -- and ``fromisoformat`` would return it
    naive. Naive is not survivable downstream: mixed with an aware ETA,
    ``min()`` in ``sensor.next_delivery`` raises ``TypeError`` inside a
    property and kills the sensor, and on its own Home Assistant rejects it
    for a ``timestamp`` device class.

    A bare date means that calendar day in Austria, so it is read in Vienna.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=POST_TIMEZONE)


def _as_float(value: Any) -> float | None:
    """Coerce a numeric field, tolerating strings and nulls."""
    if value is None:
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _dimensions(value: Any) -> dict[str, float] | None:
    """Keep only the dimension fields that carry a usable number."""
    if not isinstance(value, dict):
        return None
    out: dict[str, float] = {}
    for key in ("height", "length", "width"):
        number = _as_float(value.get(key))
        if number is not None:
            out[key] = number
    return out or None
