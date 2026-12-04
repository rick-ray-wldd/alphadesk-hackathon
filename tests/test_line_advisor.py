from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO, StringIO
import json
from os import environ
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from pydantic import ValidationError

from demo_core.models import WorkflowError
from demo_core.storage import SQLiteDemoStore
from line_advisor.api import (
    DEFAULT_PORT, OFFLINE_ACTOR, OFFLINE_SIGNER, STATE_DIR, configured_group_mode, configured_port, create_app, fixture_packet,
)
from line_advisor.cards import FlexMessage, render
from line_advisor.demo import action, post_event, visit
from line_advisor.links import VisitLinks
from line_advisor.research import load_fixture, research_draft, review_fixture, verify_summary
from line_advisor.rich_menu import DEFINITION, main as rich_menu_main
from line_advisor.transport import GatewayError, LineGateway, NoRedirect, RecordedGateway, signature
from line_advisor.webhook import QUESTION
from line_advisor.workflow import AdvisorLedger, AdvisorWorkflow, receipt_fingerprint


class LineAdvisorTest(unittest.TestCase):
    def setUp(self):
        STATE_DIR.mkdir(exist_ok=True)
        directory = self.enterContext(TemporaryDirectory(dir=STATE_DIR))
        self.database = Path(directory) / "advisor.sqlite3"
        self.store = SQLiteDemoStore(self.database, AdvisorLedger)
        self.now = datetime(2026, 12, 4, 2, tzinfo=timezone.utc)
        self.gateway = RecordedGateway()

    def open_client(self, *, offline=True, port=DEFAULT_PORT, group_mode="mention"):
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         clock=lambda: self.now, offline=offline, port=port, group_mode=group_mode)
        return self.enterContext(TestClient(app, base_url=f"http://127.0.0.1:{port}"))

    def scenario(self, client):
        self.assertEqual(post_event(client, "question", event_id="unique-question").status_code, 200)
        return self.gateway.replies[-1]

    def first_case(self):
        return next(iter(self.store.read()[0].cases.values()))

    def test_configured_port_applies_to_offline_visit_links(self):
        with patch.dict(environ, clear=True):
            self.assertEqual(configured_port(), 8790)
        with patch.dict(environ, LINE_ADVISOR_PORT="18790"):
            client = self.open_client(port=configured_port())
            card = self.scenario(client)
            self.assertEqual(urlsplit(action(card, "uri")["uri"]).netloc, "127.0.0.1:18790")
        for invalid in ("abc", "0", "65536"):
            with self.subTest(port=invalid), patch.dict(environ, LINE_ADVISOR_PORT=invalid):
                with self.assertRaisesRegex(ValueError, "LINE_ADVISOR_PORT"):
                    configured_port()

    def test_signature_uses_raw_bytes_and_rejects_missing_wrong_or_modified(self):
        client = self.open_client()
        body, signed = fixture_packet("question")
        self.assertEqual(client.post("/line/webhook", content=body).status_code, 401)
        self.assertEqual(client.post("/line/webhook", content=body, headers={"X-Line-Signature": "invalid"}).status_code, 401)
        self.assertEqual(client.post("/line/webhook", content=body+b" ", headers={"X-Line-Signature": signed}).status_code, 401)
        self.assertEqual(self.store.read()[1], [])
        probe = b'{"events":[]}'
        self.assertEqual(client.post("/line/webhook", content=probe,
                                     headers={"X-Line-Signature": signature(probe, OFFLINE_SIGNER)}).status_code, 200)
        self.scenario(client)
        self.assertEqual(len(self.store.read()[0].cases), 1)

    def test_group_requires_signed_self_mention_and_keeps_only_requester_alias(self):
        client = self.open_client()
        member, group = "offline-member-id", "offline-group-id"
        query = f"@展示名稱 {QUESTION}"
        for mentionees in (None, [{"type": "all"}], [{"type": "user", "isSelf": False}], [{"isSelf": "true"}]):
            post_event(client, "question", query, source_type="group", chat_id=group, user_id=member,
                       mentionees=mentionees).raise_for_status()
        self.assertEqual(self.gateway.replies, [])
        self.assertEqual(self.store.read()[1], [])

        body, signed = fixture_packet("question", query, source_type="group", chat_id=group, user_id=member,
                                      event_id="group-question", mentionees=[{"type": "user", "isSelf": True}])
        self.assertEqual(client.post("/line/webhook", content=body).status_code, 401)
        self.assertEqual(client.post("/line/webhook", content=body+b" ", headers={"X-Line-Signature": signed}).status_code, 401)
        self.assertEqual(self.store.read()[1], [])
        with patch.object(self.gateway, "reply", wraps=self.gateway.reply) as reply:
            client.post("/line/webhook", content=body, headers={"X-Line-Signature": signed}).raise_for_status()
            reply.assert_called_once_with("offline-group-question", self.gateway.replies[-1])

        card = self.gateway.replies[-1]
        self.assertEqual(card["altText"], "研究摘要待確認")
        ledger, receipts = self.store.read()
        case = self.first_case()
        self.assertRegex(case.requester_alias, r"^[a-f0-9]{16}$")
        self.assertIn(case.requester_alias, receipts[0].detail)
        audit = visit(client, action(card, "uri")["uri"]).raise_for_status().text
        self.assertIn(f"發問者代號 <code>{case.requester_alias}</code>", audit)
        stored = ledger.model_dump_json() + "".join(receipt.model_dump_json() for receipt in receipts)
        for original in (member, group, "展示名稱"):
            self.assertNotIn(original, stored)
            self.assertNotIn(original, audit)
        self.assertEqual(self.gateway.pushes, [])

    def test_only_ray_can_approve_in_original_group_and_enable_ray_push(self):
        client = self.open_client()
        post_event(client, "question", source_type="group", user_id="offline-requester",
                   mentionees=[{"isSelf": True}]).raise_for_status()
        card = self.gateway.replies[-1]
        confirm = action(card, "postback")["data"]
        for _ in range(2):
            post_event(client, "postback", confirm, source_type="group", user_id="offline-requester",
                       event_id="denied-group-confirm").raise_for_status()
            self.assertEqual(self.gateway.replies[-1]["text"], "只有理專本人能核准")
        for location in ({"source_type": "group", "chat_id": "different-group"}, {"source_type": "room"}, {}):
            post_event(client, "postback", confirm, **location).raise_for_status()
            self.assertEqual(self.gateway.replies[-1]["text"], "找不到這張確認卡。")
        self.assertEqual(self.gateway.pushes, [])
        self.assertIsNone(self.first_case().published)
        denied = [receipt for receipt in self.store.read()[1] if receipt.kind == "confirmation_denied"]
        self.assertEqual([receipt.case_id for receipt in denied], [self.first_case().id])
        audit = visit(client, action(card, "uri")["uri"]).raise_for_status().text
        self.assertIn("核准遭拒", audit)
        post_event(client, "postback", "op=pending").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["text"], "目前沒有待確認的研究。")
        post_event(client, "postback", "op=audit", source_type="group", chat_id="different-group").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["text"], "目前沒有研究收據。")

        with patch.object(self.gateway, "reply", wraps=self.gateway.reply) as reply:
            post_event(client, "postback", confirm, source_type="group", event_id="ray-confirms-group").raise_for_status()
            reply.assert_called_once_with("offline-ray-confirms-group", self.gateway.replies[-1])
        self.assertIsNotNone(self.first_case().published)
        self.assertEqual(self.gateway.replies[-1]["altText"], "理專研究摘要已確認")
        self.assertEqual(len(self.gateway.pushes), 1)

    def test_room_has_same_gate_and_missing_sender_gets_case_alias_but_cannot_approve(self):
        self.gateway.push_enabled = False
        client = self.open_client()
        post_event(client, "question", source_type="room", user_id=None).raise_for_status()
        self.assertEqual(self.gateway.replies, [])
        post_event(client, "question", source_type="room", user_id=None, mentionees=[{"isSelf": True}]).raise_for_status()
        card = self.gateway.replies[-1]
        self.assertRegex(self.first_case().requester_alias, r"^[a-f0-9]{16}$")
        confirm = action(card, "postback")["data"]
        for sender in (None, "offline-room-member"):
            post_event(client, "postback", confirm, source_type="room", user_id=sender).raise_for_status()
            self.assertEqual(self.gateway.replies[-1]["text"], "只有理專本人能核准")
        self.assertIsNone(self.first_case().published)
        post_event(client, "postback", confirm, source_type="room").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["altText"], "理專研究摘要已確認")
        self.assertEqual(self.first_case().delivery, "disabled")
        self.assertEqual(self.gateway.pushes, [])

    def test_all_mode_accepts_untagged_group_and_room_messages(self):
        with patch.dict(environ, clear=True):
            self.assertEqual(configured_group_mode(), "mention")
        with patch.dict(environ, LINE_GROUP_MODE="invalid"), self.assertRaisesRegex(ValueError, "LINE_GROUP_MODE"):
            configured_group_mode()
        with patch.dict(environ, LINE_GROUP_MODE="all"):
            client = self.open_client(group_mode=configured_group_mode())
        for source in ("group", "room"):
            post_event(client, "question", source_type=source, user_id="offline-other-member").raise_for_status()
            self.assertEqual(self.gateway.replies[-1]["altText"], "研究摘要待確認")
        self.assertEqual(len(self.gateway.replies), 2)
        self.assertEqual(len(self.store.read()[0].cases), 2)
        self.assertEqual(self.gateway.pushes, [])

    def test_join_and_leave_only_record_once_without_reply(self):
        client = self.open_client()
        for source in ("group", "room"):
            for kind in ("join", "leave"):
                for _ in range(2):
                    post_event(client, kind, source_type=source, user_id=None, event_id=f"{source}-{kind}").raise_for_status()
        ledger, receipts = self.store.read()
        self.assertEqual([receipt.kind for receipt in receipts], ["chat_join", "chat_leave"] * 2)
        for receipt in receipts:
            self.assertNotIn("offline-chat", receipt.detail)
            self.assertEqual(receipt.fingerprint, receipt_fingerprint(receipt))
        self.assertEqual(ledger.cases, {})
        self.assertEqual(self.gateway.replies, [])
        self.assertEqual(self.gateway.pushes, [])

    def test_review_rejects_recommendation_and_unsourced_numbers(self):
        fixture = load_fixture()
        first = research_draft(fixture, revised=False)
        revised = research_draft(fixture, revised=True)
        self.assertEqual(verify_summary(first, fixture).status, "rejected")
        unsourced = revised.model_copy(update={"narrative": "EPS 為 99 元。"})
        self.assertEqual(verify_summary(unsourced, fixture).status, "needs_review")
        self.assertEqual(review_fixture(revised, fixture).status, "passed")

    def test_confirmation_approval_and_duplicate_publish_only_once(self):
        client = self.open_client()
        first = self.scenario(client)
        post_event(client, "question", event_id="unique-question").raise_for_status()
        case = self.first_case()
        self.assertEqual(len(self.store.read()[0].cases), 1)
        self.assertIsNone(case.published)
        self.assertEqual(self.gateway.pushes, [])
        unpublished = VisitLinks(f"http://127.0.0.1:{DEFAULT_PORT}", OFFLINE_SIGNER).issue("report", case.id)
        self.assertEqual(visit(client, unpublished).status_code, 404)
        confirm = action(first, "postback")["data"]
        post_event(client, "postback", confirm, event_id="confirm").raise_for_status()
        post_event(client, "postback", confirm, event_id="confirm").raise_for_status()
        self.assertEqual(len(self.gateway.pushes), 1)
        receipt_kinds = [receipt.kind for receipt in self.store.read()[1]]
        for name in ("confirmation_approved", "report_published", "push_accepted"):
            self.assertEqual(receipt_kinds.count(name), 1)
        pushed = self.gateway.pushes[0]
        self.assertEqual(len(pushed["contents"]["footer"]["contents"]), 1)
        result = self.gateway.replies[-1]
        card_text = "\n".join(part["text"] for part in result["contents"]["body"]["contents"])
        report = visit(client, action(result, "uri")["uri"]).raise_for_status().text
        for value, source in (("NT$12.10", "〔A〕"), ("NT$11.80", "〔B〕"), ("NT$0.30", "〔A、B〕")):
            self.assertIn(f"{value}{source}", card_text)
            self.assertIn(f"<strong>{value}</strong>{source}", report)

    def test_private_confirmation_created_before_group_support_still_works(self):
        client = self.open_client()
        card = self.scenario(client)
        with closing(self.store.connect()) as connection, connection:
            (data,) = connection.execute("SELECT data FROM ledger WHERE id = 1").fetchone()
            legacy = json.loads(data)
            del legacy["recorded_chat_events"]
            del legacy["chat_fingerprint"]
            for case in legacy["cases"].values():
                del case["conversation"]
                del case["requester_alias"]
            self.store.save_ledger(connection, json.dumps(legacy))
        post_event(client, "postback", action(card, "postback")["data"]).raise_for_status()
        self.assertIsNotNone(self.first_case().published)
        self.assertEqual(len(self.gateway.pushes), 1)

    def test_confirmation_rejects_wrong_role_and_expired_card(self):
        client = self.open_client()
        first = self.scenario(client)
        confirm = action(first, "postback")["data"]
        case = self.first_case()
        workflow = AdvisorWorkflow(self.store, load_fixture(), review_fixture, lambda: self.now)
        with self.assertRaises(WorkflowError) as rejected:
            workflow.confirm(case.id, case.confirmation.id, "staff", push_enabled=True)
        self.assertEqual(rejected.exception.status, 403)
        before = len(self.gateway.replies)
        post_event(client, "postback", confirm, user_id="another-demo-actor").raise_for_status()
        self.assertEqual(len(self.gateway.replies), before)
        self.now += timedelta(minutes=5)
        post_event(client, "postback", "op=pending").raise_for_status()
        self.assertIn("沒有待確認", self.gateway.replies[-1]["text"])
        post_event(client, "postback", confirm).raise_for_status()
        self.assertIn("已逾時", self.gateway.replies[-1]["text"])
        self.assertEqual(self.gateway.pushes, [])
        self.assertIsNone(self.first_case().published)
        expires = [r for r in self.store.read()[1] if r.kind == "confirmation_expired"]
        self.assertEqual(len(expires), 1)

    def test_push_gate_disables_delivery_even_after_approval(self):
        self.gateway.push_enabled = False
        client = self.open_client(offline=False)
        self.assertEqual(client.get("/").status_code, 404)
        self.assertEqual(client.get("/offline/messages").status_code, 404)
        confirm = action(self.scenario(client), "postback")["data"]
        post_event(client, "postback", confirm).raise_for_status()
        self.assertIsNotNone(self.first_case().published)
        self.assertEqual(self.first_case().delivery, "disabled")
        self.assertEqual(self.gateway.pushes, [])

    def test_transport_retry_uses_persisted_key_and_one_receipt(self):
        attempts = []

        class FlakyGateway(RecordedGateway):
            def push_to_ray(self, message, retry_key):
                attempts.append(retry_key)
                if len(attempts) == 1:
                    raise GatewayError("simulated timeout")
                super().push_to_ray(message, retry_key)

        self.gateway = FlakyGateway()
        client = self.open_client()
        confirm = action(self.scenario(client), "postback")["data"]
        self.assertEqual(post_event(client, "postback", confirm).status_code, 503)
        self.assertEqual(self.first_case().delivery, "pending")
        self.assertEqual(post_event(client, "postback", confirm).status_code, 200)
        self.assertEqual(len(set(attempts)), 1)
        self.assertEqual(len(self.gateway.pushes), 1)
        self.assertEqual([r.kind for r in self.store.read()[1]].count("report_published"), 1)

    def test_audit_is_scoped_complete_and_receipts_are_append_only(self):
        client = self.open_client()
        confirm = action(self.scenario(client), "postback")["data"]
        post_event(client, "postback", confirm).raise_for_status()
        post_event(client, "postback", "op=audit").raise_for_status()
        audit = action(self.gateway.replies[-1], "uri")["uri"]
        self.assertEqual(client.get(urlsplit(audit).path).status_code, 403)
        self.assertEqual(visit(client, audit.replace("/audit/", "/report/")).status_code, 403)
        page = visit(client, audit).raise_for_status()
        self.assertEqual(page.headers["cache-control"], "no-store")
        for label in ("派工", "來源登錄", "覆核退回", "再次覆核", "理專按下確認", "收據指紋"):
            self.assertIn(label, page.text)
        self.assertNotIn(OFFLINE_ACTOR, page.text)
        previous = None
        for receipt in self.store.read()[1]:
            self.assertEqual(receipt.previous_fingerprint, previous)
            self.assertEqual(receipt.fingerprint, receipt_fingerprint(receipt))
            self.assertIn(receipt.fingerprint, page.text)
            previous = receipt.fingerprint
        with closing(sqlite3.connect(self.database)) as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("UPDATE receipts SET event = '{}' WHERE id = 1")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("DELETE FROM receipts WHERE id = 1")


class LineCardTest(unittest.TestCase):
    def test_flex_templates_fit_schema_and_reject_invalid_action(self):
        fields = dict(topic="合成研究", details="待確認", fingerprint="示範指紋", summary="合成摘要", facts="數值〔A〕",
                      expires="台北時間", postback="op=confirm&case=demo&card=demo", audit_url="https://example.test/audit/demo",
                      report_url="https://example.test/report/demo", heading="研究結果")
        for name in ("confirmation", "result", "audit"):
            with self.subTest(name=name):
                message = render(name, **fields)
                self.assertEqual(FlexMessage.model_validate(message).contents.type, "bubble")
                self.assertNotIn("${", json.dumps(message))
        fields["audit_url"] = "javascript:example"
        with self.assertRaises(ValidationError):
            render("audit", **fields)

    def test_rich_menu_tiles_cover_canvas_without_overlap(self):
        menu = json.loads(DEFINITION.read_text())
        self.assertFalse(menu["selected"])
        self.assertEqual([a["action"]["data"] for a in menu["areas"]], ["op=research", "op=pending", "op=audit"])
        edge = 0
        for area in menu["areas"]:
            bounds = area["bounds"]
            self.assertEqual((bounds["x"], bounds["y"], bounds["height"]), (edge, 0, menu["size"]["height"]))
            edge += bounds["width"]
        self.assertEqual(edge, menu["size"]["width"])

    def test_rich_menu_dry_run_only_prints_create_and_upload(self):
        output = StringIO()
        with (
            patch("sys.argv", ["rich_menu", "--dry-run", "--image", "preview.png"]),
            patch("line_advisor.rich_menu.prepare") as prepare,
            patch("line_advisor.rich_menu.read_keychain") as read_keychain,
            patch("line_advisor.rich_menu.send_line_request") as send,
            redirect_stdout(output),
        ):
            rich_menu_main()

        prepare.assert_not_called()
        read_keychain.assert_not_called()
        send.assert_not_called()
        requests = [line.split()[:2] for line in output.getvalue().splitlines() if line.startswith("POST ")]
        self.assertEqual(requests, [
            ["POST", "https://api.line.me/v2/bot/richmenu"],
            ["POST", "https://api-data.line.me/v2/bot/richmenu/{richMenuId}/content"],
        ])
        self.assertIn("[image/png] preview.png", output.getvalue())

    def test_live_gateway_limits_push_to_configured_ray_and_honors_retry_acceptance(self):
        url = "https://api.line.me/v2/bot/message/push"
        gateway = LineGateway(bytes([65]), "offline-ray-recipient", push_enabled=True)
        with patch("line_advisor.transport.build_opener") as build:
            send = build.return_value.open
            headers = Message()
            headers["X-Line-Accepted-Request-Id"] = "offline-receipt"
            send.side_effect = HTTPError(url, 409, "Conflict", headers, BytesIO())
            gateway.push_to_ray({"type": "text", "text": "合成"}, "demo-retry")
            request = send.call_args.args[0]
            proxy, redirect = build.call_args.args
            self.assertIsInstance(proxy, ProxyHandler)
            self.assertEqual(proxy.proxies, {})
            self.assertIsInstance(redirect, NoRedirect)
            self.assertIsNone(redirect.redirect_request(request, None, 302, "", {}, "https://other.test"))
            self.assertEqual(send.call_args.kwargs["timeout"], 5)
            self.assertEqual(request.full_url, url)
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(json.loads(request.data)["to"], "offline-ray-recipient")
            self.assertEqual(request.get_header("X-line-retry-key"), "demo-retry")
            self.assertEqual(request.get_header("Authorization"), "Bearer A")

            send.side_effect = HTTPError(url, 409, "Conflict", Message(), BytesIO())
            with self.assertRaises(GatewayError):
                gateway.push_to_ray({"type": "text", "text": "合成"}, "demo-retry")
            gateway.push_enabled = False
            with self.assertRaises(GatewayError):
                gateway.push_to_ray({"type": "text", "text": "合成"}, "demo-retry")
            self.assertEqual(send.call_count, 2)
