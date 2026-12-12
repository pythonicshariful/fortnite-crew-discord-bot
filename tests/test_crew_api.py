"""Unit tests with fully mocked HTTP. No live Microsoft calls, ever."""

import copy
import json
import logging
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crew_api import (  # noqa: E402
    CREW_PRODUCT_ID,
    CrewApiError,
    InsufficientBalanceError,
    InvalidWlidError,
    MicrosoftCrewClient,
    NoTemplateError,
    RegionMismatchError,
    mask_wlid,
    parse_region,
    parse_times,
)

FAKE_WLID = "WLID1.0=t=FAKE-TOKEN-FOR-TESTS-ONLY"


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = json.dumps(self._payload).encode()
        self.text = self.content.decode()

    def json(self):
        return copy.deepcopy(self._payload)


class FakeMicrosoft:
    """Stateful mock of the Microsoft endpoints used by the client."""

    def __init__(self, balance=238.0, currency="TRY", country="TR",
                 price=79.0, market="TR", language="tr-TR",
                 with_template=True, wlid_valid=True):
        self.balance = balance
        self.currency = currency
        self.country = country
        self.price = price
        self.market = market
        self.language = language
        self.wlid_valid = wlid_valid
        self.calls = []  # (method, url, body)
        self.orders = {}
        if with_template:
            template = {
                "orderId": "template-order-id",
                "shortOrderId": "1111111111",
                "orderState": "Purchased",
                "totalAmount": price,
                "market": market,
                "language": language,
                "currencyCode": currency,
                "billingInformation": {
                    "paymentInstrumentId": "pi-1",
                    "sessionId": "session-1",
                    "soldToAddressId": "addr-1",
                },
                "orderLineItems": [{
                    "lineItemId": "template-line-id",
                    "productId": CREW_PRODUCT_ID,
                    "skuId": "0005",
                    "availabilityId": "CFQ7TTC0K52Q",
                    "title": "Fortnite Crew - 1 Ay",
                    "currencyCode": currency,
                    "totalAmount": price,
                    "recurrenceId": "old-recurrence-id",
                    "billingState": "Charged",
                    "fulfillmentState": "Fulfilled",
                    "payments": [{"chargedAmount": price}],
                    "fulfillmentQuantityId": "old-quantity-id",
                }],
            }
            self.orders[template["orderId"]] = template

    # -- routing ------------------------------------------------------
    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls.append((method, url, copy.deepcopy(json), headers))
        if not self.wlid_valid:
            return FakeResponse(401, {"message": "unauthorized"})
        if "paymentInstrumentsEx" in url:
            return FakeResponse(200, [{
                "paymentMethod": {"paymentMethodType": "stored_value"},
                "details": {
                    "balance": self.balance,
                    "currency": self.currency,
                    "country": self.country,
                    "lots": [{"currentBalance": self.balance,
                              "originalBalance": 300.0}],
                },
            }])
        if "/recurrences/" in url:
            return FakeResponse(200, {
                "recurrenceState": "Active",
                "autoRenew": True,
                "expirationTime": "2027-02-10T00:00:00+00:00",
            })
        if url.endswith("/orders") and method == "GET":
            assert "market=" not in url and "language=" not in url
            return FakeResponse(200, {"items": list(self.orders.values())})
        if url.endswith("/orders") and method == "POST":
            order = dict(json)
            order["orderState"] = "Editing"
            order["totalAmount"] = 0
            order["orderLineItems"] = []  # line items stripped at creation
            order["shortOrderId"] = "2222222222"
            self.orders[order["orderId"]] = order
            return FakeResponse(201, order)
        if "/items" in url and method == "POST":
            order_id = url.split("/orders/")[1].split("/")[0]
            order = self.orders[order_id]
            order["orderLineItems"] = copy.deepcopy(json["items"])
            order["totalAmount"] = self.price
            return FakeResponse(201, order)
        if "/orders/" in url and method == "GET":
            order_id = url.split("/orders/")[1]
            return FakeResponse(200, self.orders[order_id])
        if "/orders/" in url and method == "PUT":
            order_id = url.split("/orders/")[1]
            order = copy.deepcopy(json)
            if order["orderState"] == "Purchased":
                self.balance -= self.price
                item = order["orderLineItems"][0]
                item["billingState"] = "Charged"
                item["fulfillmentState"] = "Fulfilled"
                item["recurrenceId"] = "new-recurrence-id"
            self.orders[order_id] = order
            return FakeResponse(200, order)
        return FakeResponse(404, {"message": "not found"})


def make_client(fake, **kwargs):
    return MicrosoftCrewClient(FAKE_WLID, http=fake, **kwargs)


class PurchaseSequenceTest(unittest.TestCase):
    def test_full_sequence_create_items_checkingout_purchased(self):
        fake = FakeMicrosoft(balance=238.0)
        report = make_client(fake).buy_multiple(parse_region("TR"), 1)

        self.assertEqual(len(report.results), 1)
        result = report.results[0]
        self.assertEqual(result.charged, 79.0)
        self.assertEqual(result.balance_after, 159.0)
        self.assertEqual(result.expiry, "2027-02-10T00:00:00+00:00")
        self.assertTrue(result.auto_renew)

        sequence = [(m, u.split("/")[-1].split("?")[0])
                    for m, u, _, _ in fake.calls]
        # create -> items -> CheckingOut PUT -> Purchased PUT, in order
        put_states = [body["orderState"] for m, u, body, _ in fake.calls
                      if m == "PUT"]
        self.assertEqual(put_states, ["CheckingOut", "Purchased"])
        methods = [m for m, _, _, _ in fake.calls]
        self.assertLess(methods.index("POST"), methods.index("PUT"))
        items_call = next(c for c in fake.calls if c[1].endswith("/items"))
        cloned = items_call[2]["items"][0]
        self.assertNotEqual(cloned["lineItemId"], "template-line-id")
        self.assertNotIn("recurrenceId", cloned)
        self.assertNotIn("payments", cloned)
        self.assertNotEqual(cloned["fulfillmentQuantityId"],
                            "old-quantity-id")
        # Auth header carries the WLID; nothing else does.
        for _, _, body, headers in fake.calls:
            self.assertEqual(headers["Authorization"], FAKE_WLID)
            self.assertNotIn(FAKE_WLID, json.dumps(body or {}))

    def test_buy_five_times_sequentially(self):
        fake = FakeMicrosoft(balance=500.0)
        seen = []
        report = make_client(fake).buy_multiple(
            parse_region("tr"), 5, on_result=seen.append
        )
        self.assertEqual(len(report.results), 5)
        self.assertEqual([r.index for r in seen], [1, 2, 3, 4, 5])
        self.assertEqual(fake.balance, 500.0 - 5 * 79.0)


class BalanceGuardTest(unittest.TestCase):
    def test_insufficient_balance_blocks_before_any_charge(self):
        fake = FakeMicrosoft(balance=100.0)
        with self.assertRaises(InsufficientBalanceError):
            make_client(fake).buy_multiple(parse_region("TR"), 2)
        self.assertFalse(any(m in {"POST", "PUT"}
                             for m, _, _, _ in fake.calls))

    def test_stops_early_if_balance_drops_mid_run(self):
        fake = FakeMicrosoft(balance=200.0)  # covers 2, prepare wants 2
        client = make_client(fake)
        plan = client.prepare(parse_region("TR"), 2)
        # Simulate balance being spent elsewhere after planning.
        fake.balance = 100.0
        first = client.buy_once(plan, index=1)
        self.assertEqual(first.balance_after, 21.0)
        with self.assertRaises(InsufficientBalanceError):
            client.buy_once(plan, index=2)


class ValidationTest(unittest.TestCase):
    def test_region_parsing(self):
        self.assertEqual(parse_region("tr").market, "TR")
        self.assertEqual(parse_region(" Argentina ").language, "es-AR")
        with self.assertRaises(CrewApiError):
            parse_region("US")

    def test_times_parsing(self):
        self.assertEqual(parse_times(""), 1)
        self.assertEqual(parse_times("5"), 5)
        for bad in ("0", "11", "abc", "1.5"):
            with self.assertRaises(CrewApiError):
                parse_times(bad)

    def test_region_mismatch_blocked(self):
        fake = FakeMicrosoft(country="TR")
        with self.assertRaises(RegionMismatchError):
            make_client(fake).prepare(parse_region("AR"), 1)

    def test_argentina_derives_price_from_history(self):
        fake = FakeMicrosoft(balance=10000.0, currency="ARS",
                             country="AR", price=2500.0,
                             market="AR", language="es-AR")
        report = make_client(fake).buy_multiple(parse_region("AR"), 2)
        self.assertEqual(len(report.results), 2)
        self.assertEqual(report.results[0].charged, 2500.0)
        self.assertEqual(report.results[0].currency, "ARS")

    def test_no_template_clear_error(self):
        fake = FakeMicrosoft(with_template=False)
        with self.assertRaises(NoTemplateError):
            make_client(fake).prepare(parse_region("TR"), 1)

    def test_constructed_template_flag_off_by_default(self):
        fake = FakeMicrosoft(with_template=False)
        client = make_client(fake, allow_constructed_template=True)
        plan = client.prepare(parse_region("TR"), 1)
        self.assertEqual(plan.price, 79.0)


class WlidSafetyTest(unittest.TestCase):
    def test_masking(self):
        self.assertNotIn("FAKE", mask_wlid(FAKE_WLID))
        self.assertEqual(mask_wlid(""), "(empty)")

    def test_invalid_wlid_error_has_no_token(self):
        fake = FakeMicrosoft(wlid_valid=False)
        with self.assertRaises(InvalidWlidError) as ctx:
            make_client(fake).get_balance(parse_region("TR"))
        self.assertNotIn(FAKE_WLID, str(ctx.exception))

    def test_wlid_never_logged(self):
        fake = FakeMicrosoft(balance=238.0)
        with self.assertLogs("crew_api", level="INFO") as logs:
            make_client(fake).buy_multiple(parse_region("TR"), 1)
        for line in logs.output:
            self.assertNotIn(FAKE_WLID, line)
            self.assertNotIn("FAKE-TOKEN", line)

    def test_api_error_message_scrubbed(self):
        class LeakyHttp:
            def request(self, method, url, json=None, headers=None,
                        timeout=None):
                return FakeResponse(400, {"message": f"bad {FAKE_WLID}"})

        client = MicrosoftCrewClient(FAKE_WLID, http=LeakyHttp())
        with self.assertRaises(CrewApiError) as ctx:
            client.get_balance(parse_region("TR"))
        self.assertNotIn(FAKE_WLID, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
