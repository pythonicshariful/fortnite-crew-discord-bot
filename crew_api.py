"""Microsoft Store Fortnite Crew purchase client.

Proven flow (verified live 2026-12-11 on a Turkish test account):
balance check -> clone a Crew line item from the account's own order
history -> create order -> add item -> CheckingOut -> Purchased.
The purchase extends the subscription expiry directly; cancelling the
subscription first is neither needed nor possible with a WLID token
(the recurrence-change endpoints are trusted-partner only).

Security: the WLID is an account-access token. It is held only in
memory for the duration of a run, never written to disk and never
logged. Error messages are scrubbed of it before leaving this module.
"""

from __future__ import annotations

import copy
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import quote

import requests

logger = logging.getLogger("crew_api")

CREW_PRODUCT_ID = "CFQ7TTC0L23L"

PAYMENT_INSTRUMENTS_URL = (
    "https://paymentinstruments.mp.microsoft.com"
    "/v6.0/users/me/paymentInstrumentsEx"
)
ORDERS_URL = "https://purchase.mp.microsoft.com/v7.0/users/me/orders"
RECURRENCES_URL = "https://purchase.mp.microsoft.com/v8.0/users/me/recurrences"

# Known Turkish catalogue ids (verified live). Argentina availability /
# price are unknown and untested: for AR everything is derived from the
# account's own order history and balance.
TR_SKU_ID = "0005"
TR_AVAILABILITY_ID = "CFQ7TTC0K52Q"
TR_PRICE = 79.0


@dataclass(frozen=True)
class Region:
    code: str  # "TR" / "AR"
    market: str  # Xbox market, e.g. "TR"
    language: str  # e.g. "tr-TR"
    country_param: str  # payment-instruments country param, e.g. "tr"


REGIONS: dict[str, Region] = {
    "TR": Region(code="TR", market="TR", language="tr-TR", country_param="tr"),
    "AR": Region(code="AR", market="AR", language="es-AR", country_param="ar"),
}


class CrewApiError(Exception):
    """User-safe error. Messages never contain the WLID."""


class InvalidWlidError(CrewApiError):
    pass


class InsufficientBalanceError(CrewApiError):
    pass


class RegionMismatchError(CrewApiError):
    pass


class NoTemplateError(CrewApiError):
    pass


def parse_region(value: str) -> Region:
    code = (value or "").strip().upper()
    aliases = {"TURKEY": "TR", "TURKIYE": "TR", "TÜRKIYE": "TR",
               "ARGENTINA": "AR"}
    code = aliases.get(code, code)
    if code not in REGIONS:
        raise CrewApiError("Region must be TR (Turkey) or AR (Argentina).")
    return REGIONS[code]


def parse_times(value: str) -> int:
    text = (value or "").strip()
    if not text:
        return 1
    try:
        times = int(text)
    except ValueError:
        raise CrewApiError("Times to buy must be a whole number between 1 and 10.")
    if not 1 <= times <= 10:
        raise CrewApiError("Times to buy must be between 1 and 10.")
    return times


def mask_wlid(wlid: str) -> str:
    """Safe display form; never reveals more than a fixed prefix shape."""
    wlid = (wlid or "").strip()
    if not wlid:
        return "(empty)"
    return "WLID1.0=…(hidden)" if wlid.startswith("WLID") else "…(hidden)"


@dataclass
class Balance:
    amount: float
    currency: str
    country: Optional[str] = None


@dataclass
class PurchasePlan:
    region: Region
    times: int
    price: float
    currency: str
    balance_before: float
    template_order: dict[str, Any]
    template_line_item: dict[str, Any]


@dataclass
class PurchaseResult:
    index: int
    short_order_id: Optional[str]
    charged: float
    currency: str
    balance_after: Optional[float]
    expiry: Optional[str] = None
    auto_renew: Optional[bool] = None


@dataclass
class RunReport:
    results: list[PurchaseResult] = field(default_factory=list)
    stopped_reason: Optional[str] = None


def _first_number(obj: dict[str, Any], keys: tuple[str, ...]) -> Optional[float]:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _find_country(obj: Any) -> Optional[str]:
    """Best-effort country lookup in a payment-instrument payload."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() in {"country", "countrycode", "accountcountry",
                               "storedvaluecountry"} and isinstance(value, str):
                return value.upper()
        for value in obj.values():
            found = _find_country(value)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_country(value)
            if found:
                return found
    return None


class MicrosoftCrewClient:
    """One client instance per WLID / run. Not thread-safe by design:
    purchases for one account are strictly sequential."""

    def __init__(
        self,
        wlid: str,
        *,
        http: Any = None,
        timeout: float = 30.0,
        allow_constructed_template: bool = False,
        proxy_url: Optional[str] = None,
    ) -> None:
        wlid = (wlid or "").strip()
        if not wlid:
            raise CrewApiError("WLID is empty.")
        self._wlid = wlid
        self._http = http if http is not None else requests.Session()
        # Microsoft's risk check rejects some purchases when the request
        # IP country does not match the account/store region
        # (403 RiskRejected / CrossBorderPolicy, seen live 2026-12-12).
        # Routing through a proxy in the store region (e.g. a Turkish
        # residential proxy for TR accounts) avoids that mismatch.
        if proxy_url:
            self._http.proxies.update(
                {"http": proxy_url, "https": proxy_url}
            )
        self._timeout = timeout
        self._allow_constructed_template = allow_constructed_template

    # -- low level -----------------------------------------------------

    def _scrub(self, text: str) -> str:
        if self._wlid and self._wlid in text:
            text = text.replace(self._wlid, mask_wlid(self._wlid))
        # Belt and braces: scrub anything WLID-shaped.
        return re.sub(r"WLID1\.0=\S+", "WLID1.0=…(hidden)", text)

    def _request(self, method: str, url: str,
                 body: Optional[dict[str, Any]] = None) -> Any:
        headers = {
            "Authorization": self._wlid,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
            "x-ms-correlation-id": str(uuid.uuid4()),
        }
        try:
            resp = self._http.request(
                method, url, json=body, headers=headers, timeout=self._timeout
            )
        except requests.RequestException as exc:
            raise CrewApiError(
                self._scrub(f"Network error talking to Microsoft: {exc}")
            ) from None
        status = resp.status_code
        logger.info("%s %s -> %s", method, url.split("?")[0], status)
        if status == 401:
            raise InvalidWlidError(
                "WLID was rejected (401). It may have expired — "
                "get a fresh WLID and try again."
            )
        if status >= 400:
            detail = ""
            try:
                payload = resp.json()
                inner = payload.get("innererror") or {}
                # Keep the machine-readable codes too (e.g.
                # RiskRejected / CrossBorderPolicy) — the human message
                # alone ("Access to the requested resource is
                # forbidden") does not say which check failed, and the
                # code is what distinguishes an IP/region block from an
                # account risk flag. Scrubbed below like everything.
                parts = [
                    str(payload.get("code") or ""),
                    str(inner.get("code") or ""),
                    str(payload.get("message") or inner.get("message") or ""),
                ]
                detail = " | ".join(p for p in parts if p)
            except Exception:
                detail = (getattr(resp, "text", "") or "")[:300]
            if status == 403:
                # Seen live 2026-12-12: the final Purchased step returns
                # a bare 403 ("Access to the requested resource is
                # forbidden") from datacenter/cloud IPs, with the order
                # left in CheckingOut and nothing charged. The detail
                # does not always mention "risk", so match any 403.
                raise CrewApiError(self._scrub(
                    "Microsoft blocked this step with 403 (cross-border "
                    "risk check). The order was not completed — check "
                    "the balance to confirm nothing was charged. Run "
                    "the app/bot on a residential connection (your own "
                    "PC), or through a proxy/VPN in the store region "
                    "(e.g. Turkey for a TR account), then try again "
                    "with a fresh WLID."
                    + (f" Microsoft said: {detail}" if detail else "")
                ))
            raise CrewApiError(
                self._scrub(f"Microsoft API error {status}: {detail}".strip())
            )
        if status == 204 or not getattr(resp, "content", b""):
            return {}
        return resp.json()

    # -- reads ----------------------------------------------------------

    def get_balance(self, region: Region) -> Balance:
        url = (
            f"{PAYMENT_INSTRUMENTS_URL}?country={region.country_param}"
            f"&language={region.language}&partner=webblends"
        )
        payload = self._request("GET", url)
        instruments = payload if isinstance(payload, list) else payload.get("items", [])
        for instrument in instruments:
            details = instrument.get("details") or {}
            method = instrument.get("paymentMethod") or {}
            is_stored_value = (
                method.get("paymentMethodType") == "stored_value"
                or "balance" in details
            )
            if not is_stored_value:
                continue
            amount = _first_number(details, ("balance", "currentBalance"))
            if amount is None:
                lots = details.get("lots") or []
                amount = sum(
                    float(lot.get("currentBalance") or 0) for lot in lots
                )
            return Balance(
                amount=float(amount),
                currency=str(details.get("currency") or ""),
                country=_find_country(instrument),
            )
        raise CrewApiError(
            "No Microsoft account balance found for this WLID/region."
        )

    def list_orders(self) -> list[dict[str, Any]]:
        # NOTE: no market/language params here — they cause
        # InvalidParameter errors on this endpoint.
        payload = self._request("GET", ORDERS_URL)
        if isinstance(payload, dict):
            return payload.get("items") or []
        return payload or []

    def get_order(self, order_id: str) -> dict[str, Any]:
        return self._request("GET", f"{ORDERS_URL}/{quote(order_id, safe='')}")

    def get_recurrence(self, recurrence_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"{RECURRENCES_URL}/{quote(recurrence_id, safe='')}"
        )

    # -- planning --------------------------------------------------------

    def _find_template(
        self, orders: list[dict[str, Any]], region: Region
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        for order in orders:
            if order.get("orderState") != "Purchased":
                continue
            for item in order.get("orderLineItems") or []:
                if item.get("productId") != CREW_PRODUCT_ID:
                    continue
                market = str(order.get("market") or item.get("market") or "")
                if market and market.upper() != region.market:
                    continue
                return order, item
        if self._allow_constructed_template and region.code == "TR":
            # UNTESTED fallback, off by default (see README): a minimal
            # line item built from the known Turkish catalogue ids.
            logger.warning("Using constructed TR template (untested fallback).")
            order = {"market": "TR", "language": "tr-TR",
                     "currencyCode": "TRY", "billingInformation": {}}
            item = {
                "productId": CREW_PRODUCT_ID,
                "skuId": TR_SKU_ID,
                "availabilityId": TR_AVAILABILITY_ID,
                "title": "Fortnite Crew - 1 Ay",
                "currencyCode": "TRY",
                "totalAmount": TR_PRICE,
            }
            return order, item
        raise NoTemplateError(
            "No previous Fortnite Crew purchase found on this account "
            f"for region {region.code}. The first purchase must already "
            "exist on the account before the bot can extend it."
        )

    @staticmethod
    def _template_price(order: dict[str, Any], item: dict[str, Any]) -> float:
        price = _first_number(
            item, ("totalAmount", "price", "amount", "chargedAmount")
        )
        if price is None:
            payments = item.get("payments") or []
            if payments:
                price = sum(
                    float(p.get("chargedAmount") or 0) for p in payments
                )
        if price is None or price <= 0:
            price = _first_number(order, ("totalAmount",))
        if price is None or price <= 0:
            raise CrewApiError(
                "Could not determine the Fortnite Crew price from the "
                "account's order history."
            )
        return float(price)

    def prepare(self, region: Region, times: int) -> PurchasePlan:
        """Validate WLID, region and balance before any charge."""
        balance = self.get_balance(region)  # also validates the WLID
        if balance.country and balance.country != region.market:
            raise RegionMismatchError(
                f"Balance country is {balance.country} but region "
                f"{region.code} was selected. Pick the matching region."
            )
        orders = self.list_orders()
        template_order, template_item = self._find_template(orders, region)
        price = self._template_price(template_order, template_item)
        currency = balance.currency or str(
            template_item.get("currencyCode")
            or template_order.get("currencyCode")
            or ""
        )
        needed = price * times
        if balance.amount < needed:
            raise InsufficientBalanceError(
                f"Insufficient balance: {balance.amount:.2f} {currency} "
                f"available, {needed:.2f} {currency} needed for "
                f"{times} purchase(s) at {price:.2f} {currency} each."
            )
        return PurchasePlan(
            region=region,
            times=times,
            price=price,
            currency=currency,
            balance_before=balance.amount,
            template_order=template_order,
            template_line_item=template_item,
        )

    # -- buying ----------------------------------------------------------

    @staticmethod
    def _clone_line_item(template_item: dict[str, Any]) -> dict[str, Any]:
        item = copy.deepcopy(template_item)
        item["lineItemId"] = str(uuid.uuid4())
        for key in ("recurrenceId", "payments", "billingState",
                    "fulfillmentState", "fulfillmentDate"):
            item.pop(key, None)

        def refresh_ids(obj: Any) -> None:
            if isinstance(obj, dict):
                for key, value in obj.items():
                    lowered = key.lower()
                    if lowered in {"fulfillmentquantityid", "quantityid"}:
                        obj[key] = str(uuid.uuid4())
                    else:
                        refresh_ids(value)
            elif isinstance(obj, list):
                for value in obj:
                    refresh_ids(value)

        refresh_ids(item)
        return item

    def buy_once(self, plan: PurchasePlan, index: int = 1) -> PurchaseResult:
        region = plan.region
        # Re-check balance right before charging (it may have changed).
        balance = self.get_balance(region)
        if balance.amount < plan.price:
            raise InsufficientBalanceError(
                f"Insufficient balance: {balance.amount:.2f} "
                f"{plan.currency} left, {plan.price:.2f} "
                f"{plan.currency} needed."
            )

        order_id = str(uuid.uuid4())
        create_body: dict[str, Any] = {
            "clientContext": {"client": "XboxCom", "deviceFamily": "Web",
                              "deviceType": "Unknown"},
            "orderContext": {"orderType": "Consumer"},
            "orderAdditionalMetadata": (
                '{"callerApplicationId":"_CONVERGED_XboxCom",'
                '"purchaseKind":"GeneralPurchase"}'
            ),
            "orderId": order_id,
            "market": region.market,
            "language": region.language,
            "currencyCode": plan.currency,
        }
        billing = plan.template_order.get("billingInformation")
        if billing:
            create_body["billingInformation"] = copy.deepcopy(billing)

        self._request("POST", ORDERS_URL, create_body)
        line_item = self._clone_line_item(plan.template_line_item)
        self._request(
            "POST",
            f"{ORDERS_URL}/{quote(order_id, safe='')}/items",
            {"items": [line_item]},
        )

        for state in ("CheckingOut", "Purchased"):
            order = self.get_order(order_id)
            order["orderState"] = state
            self._request(
                "PUT", f"{ORDERS_URL}/{quote(order_id, safe='')}", order
            )

        final = self.get_order(order_id)
        if final.get("orderState") != "Purchased":
            raise CrewApiError(
                "Purchase did not complete (order state: "
                f"{final.get('orderState')}). No confirmation received; "
                "check the account before retrying."
            )
        items = final.get("orderLineItems") or []
        crew_item = next(
            (i for i in items if i.get("productId") == CREW_PRODUCT_ID),
            items[0] if items else {},
        )
        charged = _first_number(final, ("totalAmount",)) or plan.price

        expiry: Optional[str] = None
        auto_renew: Optional[bool] = None
        recurrence_id = crew_item.get("recurrenceId")
        if recurrence_id:
            try:
                recurrence = self.get_recurrence(str(recurrence_id))
                expiry = recurrence.get("expirationTime") or recurrence.get(
                    "billingDate"
                )
                auto_renew = recurrence.get("autoRenew")
            except CrewApiError:
                logger.warning("Recurrence read-back failed after purchase.")

        try:
            balance_after: Optional[float] = self.get_balance(region).amount
        except CrewApiError:
            balance_after = None

        return PurchaseResult(
            index=index,
            short_order_id=final.get("shortOrderId"),
            charged=float(charged),
            currency=plan.currency,
            balance_after=balance_after,
            expiry=expiry,
            auto_renew=auto_renew,
        )

    def buy_multiple(
        self,
        region: Region,
        times: int,
        on_result: Optional[Callable[[PurchaseResult], None]] = None,
    ) -> RunReport:
        """Prepare once, then buy sequentially. Stops early (without
        raising) if the balance runs out mid-run; other errors raise
        after any completed purchases have been reported."""
        plan = self.prepare(region, times)
        report = RunReport()
        for index in range(1, times + 1):
            try:
                result = self.buy_once(plan, index=index)
            except InsufficientBalanceError as exc:
                report.stopped_reason = str(exc)
                break
            report.results.append(result)
            if on_result is not None:
                on_result(result)
        return report
