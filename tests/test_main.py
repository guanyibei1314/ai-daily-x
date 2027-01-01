from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

import main


def _make_config(state_file: Path, **overrides) -> main.Config:
    base = {
        "sorsa_api_key": "sorsa-test-key",
        "deepseek_api_key": "deepseek-test-key",
        "discord_webhook": "https://discord.com/api/webhooks/123/abc",
        "state_file": state_file,
    }
    base.update(overrides)
    return main.Config(**base)


def _mock_response(status_code: int = 200, json_data=None) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.json.return_value = json_data
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status_code}")
    else:
        resp.raise_for_status.return_value = None
    return resp


class ConfigTests(unittest.TestCase):
    def test_from_env_defaults(self) -> None:
        cfg = main.Config.from_env(
            {
                "SORSA_API_KEY": "k1",
                "DEEPSEEK_API_KEY": "k2",
                "DISCORD_WEBHOOK": "https://discord.example/hook",
            }
        )
        self.assertEqual(cfg.deepseek_model, "deepseek-flash")
        self.assertEqual(cfg.tweet_limit, 8)
        self.assertEqual(cfg.min_faves, 500)
        self.assertEqual(cfg.lookback_days, 1)
        self.assertFalse(cfg.dry_run)

    def test_from_env_missing_required(self) -> None:
        with self.assertRaisesRegex(ValueError, "SORSA_API_KEY"):
            main.Config.from_env({"DEEPSEEK_API_KEY": "k2"})

    def test_from_env_invalid_int(self) -> None:
        with self.assertRaisesRegex(ValueError, "TWEET_LIMIT"):
            main.Config.from_env(
                {
                    "SORSA_API_KEY": "k1",
                    "DEEPSEEK_API_KEY": "k2",
                    "DISCORD_WEBHOOK": "https://discord.example/hook",
                    "TWEET_LIMIT": "0",
                }
            )


class SearchAndDedupeTests(unittest.TestCase):
    def test_search_tweets_includes_since_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json", tweet_limit=2, lookback_days=1)
            session = MagicMock(spec=requests.Session)
            session.post.return_value = _mock_response(
                200,
                {
                    "tweets": [
                        {"id": "100", "full_text": "already sent"},
                        {"id": "101", "full_text": "new one"},
                        {"id": "101", "full_text": "duplicate in same batch"},
                        {"id": "102", "full_text": "second new"},
                        {"id": "103", "full_text": "over limit"},
                    ]
                },
            )

            now = datetime(2026, 12, 21, 0, 17, tzinfo=timezone.utc)
            tweets = main.search_tweets(session, cfg, sent_ids={"100"}, now_utc=now)

            self.assertEqual([t["id"] for t in tweets], ["101", "102"])
            _, kwargs = session.post.call_args
            self.assertIn("since:2026-12-20", kwargs["json"]["query"])
            self.assertEqual(kwargs["timeout"], cfg.request_timeout)

    def test_search_tweets_raises_on_http_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json")
            session = MagicMock(spec=requests.Session)
            session.post.return_value = _mock_response(402, {"error": "quota exceeded"})

            with self.assertRaises(requests.HTTPError):
                main.search_tweets(session, cfg)


class SummarizeAndImageTests(unittest.TestCase):
    def test_summarize_skips_url_only_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json")
            session = MagicMock(spec=requests.Session)

            result = main.summarize(session, cfg, "https://t.co/abc123")
            self.assertIn("纯媒体", result)
            session.post.assert_not_called()

    def test_summarize_wraps_tweet_and_uses_configured_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json")
            session = MagicMock(spec=requests.Session)
            session.post.return_value = _mock_response(
                200,
                {"choices": [{"message": {"content": "某团队发布了新模型。"}}]},
            )

            result = main.summarize(session, cfg, "New AI model released!")
            self.assertEqual(result, "某团队发布了新模型。")
            _, kwargs = session.post.call_args
            self.assertEqual(kwargs["json"]["model"], "deepseek-flash")
            self.assertIn("<tweet>", kwargs["json"]["messages"][1]["content"])

    def test_get_image_validates_http_url(self) -> None:
        self.assertIsNone(main.get_image({"entities": None}))
        self.assertIsNone(
            main.get_image({"entities": [{"type": "photo", "preview": "javascript:alert(1)"}]})
        )
        self.assertEqual(
            main.get_image(
                {"entities": [{"type": "photo", "preview": "https://pbs.twimg.com/media/1.jpg"}]}
            ),
            "https://pbs.twimg.com/media/1.jpg",
        )


class DiscordAndRunTests(unittest.TestCase):
    def test_build_embeds_handles_null_fields_and_summary_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json")
            session = MagicMock(spec=requests.Session)
            session.post.side_effect = requests.Timeout("timed out")

            tweets = [
                {
                    "id": None,
                    "user": None,
                    "full_text": "Fallback original text",
                    "likes_count": None,
                    "retweet_count": 12,
                    "view_count": 1234,
                }
            ]
            embeds = main.build_embeds(session, cfg, tweets)

            self.assertEqual(len(embeds), 1)
            self.assertEqual(embeds[0]["title"], "1. @unknown")
            self.assertNotIn("url", embeds[0])
            self.assertIn("Fallback original text", embeds[0]["description"])
            self.assertIn("❤️ 0 | 🔁 12 | 👀 1,234", embeds[0]["description"])

    def test_chunk_embeds_respects_char_budget(self) -> None:
        embeds = [
            {"title": f"Item {i}", "description": "x" * 2000}
            for i in range(4)
        ]
        chunks = main.chunk_embeds(embeds)
        self.assertEqual([len(c) for c in chunks], [2, 2])

    @patch("main.time.sleep")
    @patch("main.requests.post")
    def test_send_to_discord_retries_429_and_disables_mentions(
        self, mock_post: MagicMock, mock_sleep: MagicMock
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json")
            session = MagicMock(spec=requests.Session)
            session.post.return_value = _mock_response(
                200, {"choices": [{"message": {"content": "中文摘要内容"}}]}
            )
            mock_post.side_effect = [
                _mock_response(429, {"retry_after": 1.5}),
                _mock_response(204, None),
            ]

            tweets = [
                {
                    "id": "999",
                    "user": {"username": "openai"},
                    "full_text": "Hello AI",
                    "likes_count": 1000,
                    "retweet_count": 200,
                    "view_count": 50000,
                }
            ]
            # UTC 2026-12-20 23:30 == Beijing 2026-12-21 07:30
            now = datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc)
            count = main.send_to_discord(session, cfg, tweets, now_utc=now)

            self.assertEqual(count, 1)
            self.assertEqual(mock_post.call_count, 2)
            mock_sleep.assert_called_once_with(1.5)
            payload = mock_post.call_args.kwargs["json"]
            self.assertEqual(payload["allowed_mentions"], {"parse": []})
            self.assertIn("2026-12-21", payload["content"])
            self.assertEqual(payload["embeds"][0]["url"], "https://x.com/openai/status/999")

    @patch("main.time.sleep")
    @patch("main.summarize", return_value="summary")
    @patch("main._post_discord_webhook")
    @patch("main.build_session")
    def test_retry_sends_only_unconfirmed_chunks(
        self, build_session: MagicMock, post: MagicMock, summarize: MagicMock, sleep: MagicMock
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json", tweet_limit=11)
            main.save_sent_ids(cfg.state_file, [], ["previous"])
            tweets = [
                {"id": str(i), "full_text": "test", "user": {"username": "alice"}}
                for i in range(11)
            ]
            session = build_session.return_value.__enter__.return_value
            session.post.return_value = _mock_response(200, {"tweets": tweets})
            post.side_effect = [None, requests.HTTPError("second chunk"), None]

            with self.assertRaises(requests.HTTPError):
                main.run(cfg)
            self.assertEqual(main.load_sent_ids(cfg.state_file), ["previous", *map(str, range(8))])
            self.assertEqual(main.run(cfg), 3)
            retry = post.call_args.args[1]["embeds"]
            self.assertEqual([e["url"].split("/")[-1] for e in retry], ["8", "9", "10"])
            self.assertEqual(main.load_sent_ids(cfg.state_file), ["previous", *map(str, range(11))])

    @patch("main.time.sleep")
    @patch("main.summarize", return_value="x" * 2000)
    @patch("main._post_discord_webhook")
    @patch("main.search_tweets")
    def test_character_limit_and_missing_id_preserve_chunk_boundaries(
        self, search: MagicMock, post: MagicMock, summarize: MagicMock, sleep: MagicMock
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json")
            search.return_value = [{"id": i} for i in (None, 2, 3, 4)]
            post.side_effect = [None, requests.HTTPError("second chunk")]
            with self.assertRaises(requests.HTTPError):
                main.run(cfg)
            self.assertEqual(len(post.call_args_list[0].args[1]["embeds"]), 2)
            self.assertEqual(main.load_sent_ids(cfg.state_file), ["2"])

    @patch("main._post_discord_webhook")
    @patch("main.search_tweets", return_value=[{"id": "abc"}])
    def test_dry_run_never_checkpoints(self, search: MagicMock, post: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp) / "state.json", dry_run=True)
            self.assertEqual(main.run(cfg), 1)
            post.assert_not_called()
            self.assertFalse(cfg.state_file.exists())

    def test_failed_state_write_keeps_previous_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "sent.json"
            main.save_sent_ids(state, [], ["first"])
            with patch.object(Path, "replace", side_effect=OSError("write failed")):
                with self.assertRaises(OSError):
                    main.save_sent_ids(state, ["first"], ["second"])
            self.assertEqual(main.load_sent_ids(state), ["first"])

    def test_state_persistence_and_corruption_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / ".cache" / "sent.json"
            state_file.parent.mkdir(parents=True)
            state_file.write_text("{invalid json", encoding="utf-8")

            self.assertEqual(main.load_sent_ids(state_file), [])

            main.save_sent_ids(state_file, ["1", "2"], ["2", "3"])
            self.assertEqual(main.load_sent_ids(state_file), ["1", "2", "3"])
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertIn("updated_at", saved)

    @patch("main.requests.post")
    @patch("main.build_session")
    def test_run_does_not_save_state_if_discord_fails(
        self, mock_build_session: MagicMock, mock_discord_post: MagicMock
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            cfg = _make_config(state_file)
            session = MagicMock(spec=requests.Session)
            session.__enter__.return_value = session
            session.post.side_effect = [
                _mock_response(200, {"tweets": [{"id": "555", "full_text": "AI news", "user": {"username": "alice"}}]}),
                _mock_response(200, {"choices": [{"message": {"content": "摘要"}}]}),
            ]
            mock_build_session.return_value = session
            mock_discord_post.return_value = _mock_response(400, {"message": "Bad Request"})

            with self.assertRaises(requests.HTTPError):
                main.run(cfg)

            self.assertFalse(state_file.exists())


if __name__ == "__main__":
    unittest.main()
