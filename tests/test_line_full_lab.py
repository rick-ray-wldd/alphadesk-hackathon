from copy import deepcopy
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, configured_full_lab, create_app, fixture_packet
from line_advisor.demo import post_event
from line_advisor.domain_alpha import load_snapshot
from line_advisor.full_lab import COOKIE, DENIED, HEADING, SEE_LAB, UNAVAILABLE, FullLab, lab_document
from line_advisor.transport import RecordedGateway
from line_advisor.workflow import AdvisorLedger

QUERY = "全接：AVGO 最近一季營收？"


def lab_reply():
    data = load_snapshot("AVGO").model_dump(mode="json")
    fact = data["facts"][0]
    return {"status": "supported", "policy_hit": None, "market_events": [{**data, "status": "ok", "origin": "snapshot"}],
            "summary": {"topic": "AVGO 研究", "facts": [{"ref": "R01", "ticker": "AVGO", "fact": fact,
                                                       "snapshot_at": data["fetched_at"]}], "background": []}}


class FullLabWebhookTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "main.sqlite3"
        self.gateway = RecordedGateway()
        self.store = SQLiteDemoStore(self.database, AdvisorLedger)

    def client(self, *, enabled=True):
        return self.enterContext(TestClient(create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER,
                                                      ray_user_id=OFFLINE_ACTOR, offline=True,
                                                      full_lab=FullLab() if enabled else None)))

    def test_only_ray_in_private_can_route_to_lab(self):
        client = self.client()
        with patch("line_advisor.full_lab.lab_document", return_value=lab_reply()) as send:
            for origin in ({"user_id": "another-friend"}, {"source_type": "group"},
                           {"source_type": "room", "user_id": "another-member"}):
                post_event(client, "question", QUERY, **origin).raise_for_status()
                self.assertEqual(self.gateway.replies[-1]["text"], DENIED)
            query = f"@官方 {QUERY}"
            post_event(client, "question", query, source_type="group", user_id="another-member",
                       mentionees=[{"index": 0, "length": 3, "isSelf": True}]).raise_for_status()
            self.assertEqual(self.gateway.replies[-1]["text"], DENIED)
            send.assert_not_called()

            post_event(client, "question", QUERY).raise_for_status()
            send.assert_called_once_with(QUERY.removeprefix("全接："))
        card = self.gateway.replies[-1]["text"]
        self.assertTrue(card.startswith(HEADING))
        self.assertIn("295.91 億 USD（29,591,000,000） · SEC EDGAR", card)
        self.assertEqual(self.store.read()[1], [])
        self.assertEqual(self.gateway.pushes, [])

    def test_off_is_silent_and_ordinary_showcase_still_replies(self):
        with patch.dict(environ, clear=True):
            self.assertFalse(configured_full_lab())
        with patch.dict(environ, LINE_FULL_LAB="on"):
            self.assertTrue(configured_full_lab())
        with patch.dict(environ, LINE_FULL_LAB="invalid"), self.assertRaisesRegex(ValueError, "LINE_FULL_LAB"):
            configured_full_lab()
        client = self.client(enabled=False)
        with patch("line_advisor.full_lab.lab_document") as send:
            for origin in ({}, {"user_id": "another"}, {"source_type": "group"}):
                post_event(client, "question", QUERY, **origin).raise_for_status()
            self.assertEqual(self.gateway.replies, [])
            send.assert_not_called()
            post_event(client, "question").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["altText"], "研究摘要待確認")

    def test_connection_refusal_and_timeout_return_fixed_message_without_affecting_showcase(self):
        client = self.client()
        with patch("line_advisor.full_lab.HTTPConnection") as connection:
            for failure in (ConnectionRefusedError, TimeoutError):
                connection.return_value.request.side_effect = failure
                post_event(client, "question", QUERY).raise_for_status()
                self.assertEqual(self.gateway.replies[-1]["text"], UNAVAILABLE)
            self.assertEqual(connection.return_value.close.call_count, 2)
        post_event(client, "question").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["altText"], "研究摘要待確認")

    def test_valuation_request_and_returned_scenario_only_show_lab_hint(self):
        client = self.client()
        with patch("line_advisor.full_lab.lab_document") as send:
            post_event(client, "question", "全接：AVGO 的目·標·價是多少？").raise_for_status()
            self.assertEqual(self.gateway.replies[-1]["text"], SEE_LAB)
            send.assert_not_called()

            for field, section in (("targetPrice", "summary"), ("scenarios", "root")):
                document = lab_reply()
                target = document["summary"] if section == "summary" else document
                target[field] = 987654321
                send.return_value = document
                post_event(client, "question", QUERY).raise_for_status()
                self.assertEqual(self.gateway.replies[-1]["text"], SEE_LAB)
                self.assertNotIn("987654321", self.gateway.replies[-1]["text"])

    def test_lab_narrative_and_unverified_numbers_are_omitted_and_retry_is_deduped(self):
        client = self.client()
        document = lab_reply()
        extra = deepcopy(document["summary"]["facts"][0])
        extra["fact"]["value"] = "987654321"
        document["summary"]["facts"].append(extra)
        document["summary"]["narrative"] = "不可信的數字 192837465"
        document["usage"] = "另一欄位的私有回應 18273645"
        with patch("line_advisor.full_lab.lab_document", return_value=document) as send:
            for _ in range(2):
                post_event(client, "question", QUERY, event_id="duplicate").raise_for_status()
            send.assert_called_once()
        first, second = (message["text"] for message in self.gateway.replies)
        self.assertEqual(first, second)
        for private in ("987654321", "192837465", "18273645"):
            self.assertNotIn(private, first)

    def test_unsigned_or_tampered_ray_command_cannot_reach_lab(self):
        client = self.client()
        body, signature = fixture_packet("question", QUERY)
        with patch("line_advisor.full_lab.lab_document") as send:
            self.assertEqual(client.post("/line/webhook", content=body).status_code, 401)
            self.assertEqual(client.post("/line/webhook", content=body + b" ", headers={"X-Line-Signature": signature}).status_code, 401)
            send.assert_not_called()


class FullLabHttpTest(unittest.TestCase):
    def test_cookie_bootstrap_and_post_use_only_known_loopback_paths(self):
        token = "f" * 32
        page, research = Mock(), Mock()
        page.getresponse.return_value.status = 200
        page.getresponse.return_value.getheader.return_value = f"{COOKIE}={token}; HttpOnly; Path=/lab"
        research.getresponse.return_value.status = 200
        research.getresponse.return_value.read.return_value = b'{"status":"unavailable"}'
        with patch("line_advisor.full_lab.HTTPConnection", side_effect=[page, research]) as connect:
            self.assertEqual(lab_document("AVGO"), {"status": "unavailable"})
        self.assertEqual([call.args for call in connect.call_args_list], [("127.0.0.1", 8791)] * 2)
        self.assertEqual([call.kwargs["timeout"] for call in connect.call_args_list], [2, 40])
        page.request.assert_called_once_with("GET", "/lab/")
        args, kwargs = research.request.call_args
        self.assertEqual(args, ("POST", "/lab/api/research"))
        self.assertEqual(json.loads(kwargs["body"]), {"question": "AVGO"})
        self.assertEqual(kwargs["headers"], {"Content-Type": "application/json", "Accept": "application/json", "Cookie": f"{COOKIE}={token}"})
        page.close.assert_called_once()
        research.close.assert_called_once()

    def test_upstream_non_200_and_malformed_success_are_unavailable(self):
        for response_status, body in ((302, b""), (502, b""), (200, b"garbled")):
            with self.subTest(status=response_status):
                page, research = Mock(), Mock()
                page.getresponse.return_value.status = 200
                page.getresponse.return_value.getheader.return_value = f"{COOKIE}={'f' * 32}; Path=/lab"
                research.getresponse.return_value.status = response_status
                research.getresponse.return_value.read.return_value = body
                with patch("line_advisor.full_lab.HTTPConnection", side_effect=[page, research]):
                    self.assertEqual(FullLab().answer("AVGO", "temporary"), UNAVAILABLE)
