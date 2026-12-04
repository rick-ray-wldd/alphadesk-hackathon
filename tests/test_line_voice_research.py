from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch
from fastapi.testclient import TestClient

from demo_core.models import WorkflowError
from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app, fixture_packet
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import post_event
from line_advisor.local_whisper import LocalWhisper, Transcription
from line_advisor.open_research import OpenResearch
from line_advisor.research_model import RecordedResearchModel
from line_advisor.segment_focus import demo_focus
from line_advisor.transport import LineGateway, RecordedGateway, signature
from line_advisor.voice_research import DEMO_AUDIO, DEMO_AUDIO_ID, VoiceResearch, checked_summary, demo_download


def button(card, label):
    return next(part["action"]["data"] for part in card["contents"]["footer"]["contents"]
                if part["action"]["label"] == label)


class VoiceResearchTest(unittest.TestCase):
    def start_app(self, transcribe, download):
        gateway = RecordedGateway(push_enabled=False)
        database = Path(self.enterContext(TemporaryDirectory())) / "voice.sqlite"
        self.store = SQLiteDemoStore(database, ReviewedLedger)
        self.gateway = gateway
        self.client = self.enterContext(TestClient(create_app(
            database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
            offline=True, open_research=OpenResearch(RecordedResearchModel(), None), segment_lookup=demo_focus,
            voice_download=download, voice_transcribe=transcribe,
        )))

    def send(self, event, data="", **source):
        post_event(self.client, event, data, **source).raise_for_status()
        return self.gateway.replies[-1]

    @unittest.skipUnless(LocalWhisper.configured().available(), "requires an installed local Whisper large-v3-turbo model")
    def test_real_local_fixture_file_is_summarized_and_one_tap_preloads_a_news_question(self):
        whisper = LocalWhisper.configured()
        work = []
        transcripts = []

        def local_file(message_id, target):
            work.append(target.parent)
            demo_download(message_id, target)
            self.assertEqual(target.read_bytes(), DEMO_AUDIO.read_bytes())

        def transcribe(source):
            result = whisper.transcribe(source)
            transcripts.append(result)
            return result

        self.start_app(transcribe, local_file)
        with patch("line_advisor.transport.build_opener", side_effect=AssertionError("network transport")), \
             patch("line_advisor.research_model.request_json", side_effect=AssertionError("paid model")):
            queued = self.send("file", DEMO_AUDIO_ID)
            status = button(queued, "查看錄音摘要")
            self.send("audio", DEMO_AUDIO_ID)
            until = monotonic() + 45
            while monotonic() < until:
                ledger, _ = self.store.read()
                job = next(iter(ledger.voice_jobs.values()))
                if job.state in {"ready", "failed"}:
                    break
                sleep(0.1)
            self.assertEqual(job.state, "ready", job.error)
            card = self.send("postback", status)
            self.assertIn("錄音研究摘要", str(card))
            self.assertIn("輝達（NVDA）", str(card))
            self.assertIn("可當核心問題的預期差", str(card))
            focus = self.send("postback", button(card, "帶入預期差 NVDA"))
            self.assertIn("已帶入錄音預期差", str(focus))
            core = self.send("postback", button(focus, "下一步"))
            manual = self.send("postback", button(core, "用我的情報"))
            factor = self.send("postback", button(manual, "採用已帶入的情報"))
            self.assertIn("③ 設定區間", str(factor))
        self.assertEqual(len(work), 1)
        self.assertFalse(work[0].exists())
        self.assertEqual(len(transcripts), 1)
        self.assertIn("營收", transcripts[0].text)
        self.assertIn("large-v3-turbo", transcripts[0].model)
        digest = sha256(transcripts[0].text.encode()).hexdigest()
        ledger, receipts = self.store.read()
        case = next(iter(ledger.cases.values()))
        self.assertEqual(case.audio_transcript_sha256, digest)
        self.assertTrue(any(event.kind == "voice_summary_linked" and digest in event.detail for event in receipts))
        self.assertIsNone(next(iter(ledger.voice_jobs.values())).message_id)
        self.assertNotIn(transcripts[0].text, ledger.model_dump_json())
        self.assertFalse(self.gateway.pushes)

    def test_rejects_external_and_group_audio_before_creating_a_job(self):
        local = Mock(return_value=Transcription("輝達資料中心", "test-local"))
        downloaded = Mock()
        self.start_app(local, downloaded)
        post_event(self.client, "audio", DEMO_AUDIO_ID, user_id="not-ray").raise_for_status()
        post_event(self.client, "audio", DEMO_AUDIO_ID, source_type="group").raise_for_status()
        payload, _ = fixture_packet("audio", DEMO_AUDIO_ID)
        event = json.loads(payload)
        event["events"][0]["message"]["contentProvider"] = {"type": "external", "originalContentUrl": "https://example.org/audio"}
        signed = json.dumps(event).encode()
        self.client.post("/line/webhook", content=signed, headers={"X-Line-Signature": signature(signed, OFFLINE_SIGNER)}).raise_for_status()
        self.assertIn("請直接上傳 LINE", self.gateway.replies[-1]["text"])
        ledger, _ = self.store.read()
        self.assertEqual(ledger.voice_jobs, {})
        local.assert_not_called()
        downloaded.assert_not_called()

    def test_live_voice_and_uploaded_files_never_call_model_or_open_network(self):
        gateway = RecordedGateway(push_enabled=False)
        database = Path(self.enterContext(TemporaryDirectory())) / "live-voice.sqlite"
        model = Mock(spec=RecordedResearchModel)
        transcribe = Mock()
        client = self.enterContext(TestClient(create_app(
            database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
            offline=False, open_research=OpenResearch(model, None), segment_lookup=demo_focus,
            voice_download=demo_download, voice_transcribe=transcribe, demo_2330=True,
        ), base_url="http://127.0.0.1:8790"))

        transcripts = ("聯發科預計下季更新產業展望。", "這是台積電的訂單。", "這是２３３０的訂單。",
                       "客戶提到輝達。", "客戶提到一筆大單。")
        cases = zip(("file", "audio", "file", "audio", "file"), transcripts, strict=True)
        with patch("line_advisor.transport.build_opener", side_effect=AssertionError("network transport")) as line_http, \
             patch("line_advisor.research_model.request_json", side_effect=AssertionError("paid model")) as model_http, \
             patch("socket.create_connection", side_effect=AssertionError("outbound socket")) as network:
            for index, (event, transcript) in enumerate(cases):
                with self.subTest(event=event, transcript=transcript), \
                     patch("line_advisor.voice_research.DEMO_AUDIO_ID", str(index + 1)):
                    start = len(gateway.replies)
                    transcribe.return_value = Transcription(transcript, "test-local")
                    user_id = OFFLINE_ACTOR if index < 2 else "U" + "1" * 32
                    post_event(client, event, str(index + 1), user_id=user_id).raise_for_status()
                    replies = gateway.replies[start:]
                    self.assertIn(transcript, str(replies[0]))
                    self.assertIn("未送外部模型", str(replies[0]))
                    if index == 0:
                        self.assertEqual(len(replies), 1)
                        self.assertIn("目前示範版僅支援 2330", str(replies[0]))
                    else:
                        self.assertEqual(len(replies), 2)
                        self.assertIn("你要決定的三件事", str(replies[1]))
            line_http.assert_not_called()
            model_http.assert_not_called()
            network.assert_not_called()
        model.complete.assert_not_called()
        self.assertEqual(transcribe.call_count, len(transcripts))
        self.assertFalse(gateway.pushes)

    def test_live_voice_status_belongs_to_the_original_friend(self):
        gateway = RecordedGateway(push_enabled=False)
        database = Path(self.enterContext(TemporaryDirectory())) / "live-voice-owner.sqlite"
        model = Mock(spec=RecordedResearchModel)
        allow = Event()
        owner, stranger = "U" + "1" * 32, "U" + "2" * 32

        def transcribe(_source):
            allow.wait(3)
            return Transcription("客戶提到台積電的新單。", "test-local")

        client = self.enterContext(TestClient(create_app(
            database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
            offline=False, open_research=OpenResearch(model, None), voice_download=demo_download,
            voice_transcribe=transcribe, demo_2330=True,
        ), base_url="http://127.0.0.1:8790"))
        try:
            with patch.object(VoiceResearch, "await_local", lambda voice, key, _timeout: voice.get(key)):
                post_event(client, "audio", DEMO_AUDIO_ID, user_id=owner).raise_for_status()
            status = button(gateway.replies[-1], "查看錄音摘要")
            for actor in (stranger, OFFLINE_ACTOR):
                post_event(client, "postback", status, user_id=actor).raise_for_status()
                self.assertIn("找不到這筆錄音研究", gateway.replies[-1]["text"])
            allow.set()
            for _ in range(30):
                post_event(client, "postback", status, user_id=owner).raise_for_status()
                if "三件事" in str(gateway.replies[-1]):
                    break
                sleep(0.03)
            self.assertIn("三件事", str(gateway.replies[-1]))
            self.assertIn("客戶提到台積電的新單", str(gateway.replies[-2]))
        finally:
            allow.set()
        model.complete.assert_not_called()

    def test_audio_summary_review_checks_unfounded_numbers_and_company_identity(self):
        record = {"highlights": ["輝達新增 2 億元訂單"], "companies": [{"name": "輝達", "ticker": "NVDA"}],
                  "question": "明年對營收有什麼影響？"}
        with self.assertRaisesRegex(WorkflowError, "無法核對的數字"):
            checked_summary(record, "輝達的資料中心接到新單")
        passed = checked_summary(record, "輝達的資料中心接到 2 億元新單")
        self.assertEqual(passed.companies[0].ticker, "NVDA")
        wrong = {**record, "companies": [{"name": "聯發科", "ticker": "2454"}]}
        self.assertFalse(checked_summary(wrong, "輝達的資料中心接到 2 億元新單").companies)

    def test_line_download_is_get_to_fixed_content_host_without_a_request_body(self):
        with TemporaryDirectory() as location:
            gateway = LineGateway(b"recorded-token", "ray", push_enabled=False)
            reply = unittest.mock.MagicMock()
            reply.__enter__.return_value = reply
            reply.status = 200
            reply.headers = {"Content-Length": "5"}
            reply.read.side_effect = [b"sound", b""]
            with patch("line_advisor.transport.build_opener") as builder:
                opened = builder.return_value.open
                opened.return_value = reply
                result = Path(location) / "audio"
                gateway.download_audio(DEMO_AUDIO_ID, result)
                request = opened.call_args.args[0]
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(request.full_url, f"https://api-data.line.me/v2/bot/message/{DEMO_AUDIO_ID}/content")
                self.assertIsNone(request.data)
                self.assertEqual(result.read_bytes(), b"sound")
