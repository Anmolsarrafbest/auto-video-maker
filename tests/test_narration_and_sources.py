import os
from pathlib import Path
import struct
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from src.analytics import analytics_store
from src.core import rate_limiter
from src.media import audio_master, local_voices, render, visuals
from src.pipeline import research, shorts
from src.pipeline.discovery_numbers import article_numbers
from src.pipeline.discovery_prompts import script_violations


class SourcingTests(unittest.TestCase):
    def test_source_requires_an_http_200_page_and_usable_relevant_text(self):
        page = {"title": "Lunar phases", "pageid": 1, "fullurl": "https://en.wikipedia.org/wiki/Lunar_phase"}
        page_response = Mock(status_code=503)
        page_response.__enter__ = Mock(return_value=page_response)
        page_response.__exit__ = Mock(return_value=False)
        with patch.object(research, "_wiki_query", return_value=[page]) as query, \
                patch.object(research.requests, "get", return_value=page_response) as get:
            with self.assertRaisesRegex(ValueError, "No reachable source"):
                research.find_source("lunar phases", accept_title=bool)
        self.assertEqual(query.call_count, 1)
        self.assertTrue(get.call_args.kwargs["headers"]["User-Agent"])
        page_response.status_code = 200
        for extract in ("Astronomers observed lunar phases.", "Astronomers observed lunar phases. " * 35):
            with patch.object(research, "_wiki_query", side_effect=[[page], [{"extract": extract}]]), \
                    patch.object(research.requests, "get", return_value=page_response):
                with self.assertRaisesRegex(ValueError, "No reachable source"):
                    research.find_source("lunar phases", accept_title=bool, angle="Describe the event of 1973.")

    def test_narration_checks_word_boundaries_and_sourced_numbers(self):
        source = 'They watched the dance in 1973. A merely curious bee goes first.'
        draft = {"hook": "A merely curious bee goes first.",
                 "explanation": "They watched the dance in nineteen seventy-three.",
                 "core_claim": "A merely curious bee goes first.", "evidence_excerpt": "A merely curious bee goes first."}
        self.assertEqual(script_violations(draft, source, 1, 30, shorts.BANNED_OPENERS), [])
        self.assertTrue(script_violations(draft, source, 100, 125, shorts.BANNED_OPENERS))
        self.assertEqual(script_violations(draft, source, 100, 125, shorts.BANNED_OPENERS, enforce_length=False), [])
        checked = script_violations({**draft, "explanation": "One brilliant bee moved three meters in 1974."},
                                    source, 100, 125, shorts.BANNED_OPENERS, enforce_length=False)
        self.assertTrue(any("banned wording" in issue for issue in checked))
        self.assertTrue(any("3, 1974" in issue for issue in checked))
    def test_source_gate_retries_the_picker_without_reusing_the_weak_topic(self):
        pitches = [{"topic": title, "angle": "Study a natural process.", "category": "Nature", "source_search_query": query}
                   for title, query in [("Ocean vents", "deep ocean vents"), ("Coral reefs", "coral reef growth")]]
        sources = [{"text": "Brief text."}, {"text": "A coral reef can grow slowly over a very long period. " * 12,
                                             "title": "Coral reef", "kind": "primary"}]
        with patch.object(shorts, "request_discovery_json", side_effect=[{"response": p} for p in pitches]) as ask, \
                patch.object(research, "find_source", side_effect=sources):
            pitch, source, _, first = shorts.pick_discovery_topic("key", 52, {}, [], None, None, [])
        self.assertEqual(pitch["topic"], "Coral reefs")
        self.assertEqual(source, sources[1])
        self.assertEqual(first["response"], pitches[0])
        self.assertIn('"avoid_list": ["Ocean vents"]', ask.call_args.args[2])

    def test_spoken_numbers_match_article_years_decimals_and_scales(self):
        spoken = "Nineteen oh three. Nineteen seventy-three. Two point five million. One thousand and eight."
        self.assertEqual(article_numbers(spoken), article_numbers("1903. 1973. 2,500,000. 1008."))
        self.assertTrue(article_numbers("three million") - article_numbers("2,500,000"))

    def test_discovery_uses_relevant_primary_text_when_available(self):
        summary = "Water bubbles rise over the volcano. " * 12
        source_text = "Researchers followed the underwater volcano's bubbles as the water rose. " * 14
        page = {"title": "Underwater volcano", "pageid": 1, "extract": summary,
                "fullurl": "https://en.wikipedia.org/wiki/Underwater_volcano"}
        primary_url = "https://www.usgs.gov/volcanoes/underwater"
        links = [{"extlinks": [{"url": "https://example.org/volcano"}, {"url": primary_url}]}]
        with patch.object(research, "_verified_wiki_page", return_value=True), \
                patch.object(research, "_wiki_query", side_effect=[[page], links]), \
                patch.object(visuals, "fetch_evidence_text", return_value=source_text) as fetch:
            result = research.find_source("underwater volcano", accept_title=lambda title: True)
        fetch.assert_called_once_with(primary_url)
        self.assertEqual(result["url"], primary_url)
        self.assertEqual(result["text"], source_text.strip())
        self.assertEqual(result["kind"], "primary")

    def test_hosted_quota_survives_reopening_sqlite(self):
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            path = Path(folder) / "performance.db"
            with (patch.dict(os.environ, {"SHORTS_HOSTED_QUOTA": "sqlite"}),
                  patch.object(analytics_store, "store_path", return_value=path),
                  patch.object(rate_limiter, "QUOTA_LOCK", Path(folder) / "quota.lock"),
                  patch.object(rate_limiter.time, "sleep")):
                rate_limiter.reserve_slot("coverr")
                with analytics_store.open_store(path) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM quota_state").fetchone()[0], 1)
                self.assertEqual(rate_limiter.quota_status()["counts"]["coverr"], 1)
                self.assertEqual(len(rate_limiter.quota_status()["coverr_hour"]), 1)

    def test_generated_sound_effect_pack_matches_checksums(self):
        from hashlib import sha256

        self.assertEqual(set(audio_master.EFFECTS), set(audio_master.EFFECT_HASHES))
        for sound, digest in audio_master.EFFECT_HASHES.items():
            self.assertEqual(sha256(audio_master.effect_wav(sound)).hexdigest(), digest)
    def test_loc_requires_item_rights_and_rejects_conflicting_terms(self):
        self.assertIsNone(visuals.loc_rights_status({}))
        self.assertIsNone(visuals.loc_rights_status(
            {"rights_advisory": ["Public domain"], "access_advisory": ["Reproduction restricted"]}))
        self.assertEqual(visuals.loc_rights_status({"rights_advisory": ["No known restrictions on publication."]}),
                         "No known restrictions")
        search = {"results": [{"id": "https://www.loc.gov/item/123/",
                               "image_url": ["https://tile.loc.gov/image.jpg"]}]}
        with patch.object(visuals, "stock_get", side_effect=[search, {"item": {}}]):
            self.assertEqual(list(visuals.loc_candidates("historic event", "image")), [])

    def test_evidence_requires_a_quote_on_the_page_and_includes_the_claim(self):
        excerpt = "The capsule splashed down on the twenty fourth of July."
        response = Mock(status_code=200, headers={"Content-Type": "text/html"})
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [f"<p>{excerpt}</p>".encode()]
        with patch.object(visuals.requests, "get", return_value=response) as get:
            self.assertTrue(visuals.verify_claim_evidence("https://www.nasa.gov/history", excerpt, excerpt))
            self.assertFalse(visuals.verify_claim_evidence("https://www.nasa.gov/history",
                                                          "The capsule did not splash down.", excerpt))
            self.assertFalse(visuals.verify_claim_evidence("https://example.org/history", excerpt, excerpt))
            self.assertEqual(get.call_count, 2)

    def test_discovery_can_verify_claims_in_the_same_encyclopedia_extract(self):
        excerpt = "The capsule splashed down on the twenty fourth of July."
        with patch.object(research, "_wiki_query", return_value=[{"extract": excerpt}]) as query:
            self.assertTrue(visuals.verify_claim_evidence("https://en.wikipedia.org/wiki/Apollo_11", excerpt, excerpt))
            self.assertFalse(visuals.verify_claim_evidence("https://en.wikipedia.org/wiki/Apollo_11",
                                                          "The capsule did not splash down.", excerpt))
            self.assertFalse(visuals.verify_claim_evidence("https://en.wikipedia.org/wiki/Special:Random",
                                                          excerpt, excerpt))
        self.assertEqual(query.call_count, 2)
        self.assertEqual(query.call_args.kwargs["titles"], "Apollo_11")

    def test_piper_synthesizes_once_and_keeps_natural_runtime(self):
        topic = {"format": "story"}
        voice = Mock()
        voice.config.sample_rate = 1000
        pcm = struct.pack("<h", 2000) * 1800
        voice.synthesize.return_value = [SimpleNamespace(audio_int16_bytes=pcm)]
        piper = SimpleNamespace(PiperVoice=Mock(), SynthesisConfig=SimpleNamespace)
        piper.PiperVoice.load.return_value = voice
        direction = {"voice": "Piper fixture", "delivery": "precise"}
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            model = Path(directory) / "voice.onnx"
            model.touch()
            wav = model.with_suffix(".wav")
            with patch.dict("sys.modules", {"piper": piper}), patch.object(render, "secret", return_value=""), \
                    patch.object(render, "treatment", return_value=direction), patch.object(render.subprocess, "run") as ffmpeg:
                timings = render.narration(["Watch the clouds closely.", "This part explains the hook. This part explains the rest."],
                                           2, model, wav, topic=topic)
            self.assertEqual(voice.synthesize.call_count, 3)
            self.assertTrue(all(call.kwargs["syn_config"].length_scale == 1.03
                                for call in voice.synthesize.call_args_list))
            self.assertAlmostEqual(timings[-1][0] - timings[-2][1], .20)
            self.assertGreater(timings[-1][1], 2)
            with wave.open(str(wav), "rb") as audio:
                self.assertGreaterEqual(audio.getnframes() / audio.getframerate(), timings[-1][1] + 2)
            ffmpeg.assert_not_called()

    def test_kokoro_defaults_to_one_and_accepts_tuning(self):
        direction = {"voice": "Kokoro fixture", "kokoro_voice": "fixture", "delivery": "curious"}
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            path = Path(directory) / "voice.wav"
            for raw, expected in (("", 1.0), ("0.98", .98)):
                with patch.object(render, "secret", return_value=raw), patch.object(render, "treatment", return_value=direction), \
                        patch.object(local_voices, "load_kokoro"), \
                        patch.object(local_voices, "kokoro_pcm", return_value=(1000, b"\x00\x04" * 400)) as pcm:
                    render.narration(["Watch this.", "There are two phases."], 10, path, path, topic={"format": "story"})
                self.assertTrue(all(call.args[3] == expected for call in pcm.call_args_list))

    def test_coverr_and_archive_parse_with_twenty_four_hour_cache(self):
        coverr = {"hits": [
            {"id": "free", "title": "Ocean waves", "urls": {"mp4": "https://storage.coverr.co/videos/free"}},
            {"id": "premium", "title": "Ocean waves", "is_premium": True,
             "urls": {"mp4": "https://storage.coverr.co/videos/premium"}},
        ]}
        archive_search = {"response": {"docs": [{"identifier": "ocean-item", "title": "Ocean waves"}]}}
        archive_item = {"metadata": {"licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
                        "files": [{"name": "Ocean waves.mp4", "size": "1260"}, {"name": "still.jpg", "size": "800"}]}
        results = {"https://api.coverr.co/videos": coverr, "https://archive.org/advancedsearch.php": archive_search,
                   "https://archive.org/metadata/ocean-item": archive_item}

        def request(_, url, **kwargs):
            return Mock(json=Mock(return_value=results[url])), kwargs["provider_id"]

        with TemporaryDirectory(dir=shorts.ROOT) as directory, patch.object(visuals, "CACHE", Path(directory)), \
                patch.object(visuals, "secret", return_value="test-key"), \
                patch.object(rate_limiter, "request_with_backoff", side_effect=request) as http:
            for _ in range(2):
                self.assertEqual([item["id"] for item in visuals.coverr_candidates("ocean waves")], ["free"])
                clips = list(visuals.internet_archive_candidates("ocean waves"))
                self.assertEqual(clips[0]["url"], "https://archive.org/download/ocean-item/Ocean%20waves.mp4")
            self.assertEqual(http.call_count, 3)
            self.assertEqual(http.call_args_list[0].kwargs["headers"], {"x-api-key": "test-key"})
            old = time.time() - 86401
            for cache in Path(directory).rglob("*.json"):
                os.utime(cache, (old, old))
            list(visuals.coverr_candidates("ocean waves"))
            list(visuals.internet_archive_candidates("ocean waves"))
            self.assertEqual(http.call_count, 6)
        archive_item["metadata"]["licenseurl"] = "https://example.com/publicdomain/mark/1.0/"
        with patch.object(visuals, "stock_get", side_effect=[archive_search, archive_item]):
            self.assertEqual(list(visuals.internet_archive_candidates("ocean waves")), [])

    def test_pexels_user_agent_applies_to_search_and_download(self):
        pexels = {"videos": [{"id": 1, "url": "https://www.pexels.com/video/ocean-waves/",
                              "user": {"name": "Camera operator"}, "video_files": [
                                  {"width": 1920, "height": 1080, "file_type": "video/mp4",
                                   "link": "https://videos.pexels.com/ocean.mp4"}]}]}
        with patch.object(visuals, "pexels_enabled", return_value=True), patch.object(visuals, "secret", return_value="key"), \
                patch.object(visuals, "stock_get", return_value=pexels) as search:
            record, = visuals.candidates("ocean waves", "pexels", media_type="video")
        self.assertEqual(search.call_args.kwargs["headers"]["User-Agent"], visuals.PEXELS_HEADERS["User-Agent"])
        response = Mock(iter_content=Mock(return_value=[b"fixture clip"]))
        with TemporaryDirectory(dir=shorts.ROOT) as directory, patch.object(visuals, "CACHE", Path(directory)), \
                patch.object(visuals.requests, "get") as download:
            download.return_value.__enter__.return_value = response
            visuals.cache("fixture", record)
        self.assertEqual(download.call_args.kwargs["headers"], visuals.PEXELS_HEADERS)

    def test_video_ranks_above_more_relevant_photo(self):
        photo = dict(kind="image", title="Ocean waves beach", width=1080, height=1920)
        video = dict(kind="video", title="Ocean waves", width=1920, height=1080)
        with patch.object(visuals, "candidates", return_value=[photo, video]):
            self.assertEqual(visuals.ranked_matches("ocean waves beach", ["pixabay"], strict=True), [video, photo])

    def test_broad_video_search_runs_before_photo(self):
        beat = {"beat_id": 0, "visual_type": "stock_video", "search_query": "Atlantic swell patterns",
                "fallback_video_query": "ocean waves"}
        topic = {"id": "fixture", "title": "Ocean waves", "category": "Nature", "discovery": {"beats": [beat]}}
        clip = {"kind": "video", "file": "wave.mp4", "source": "https://example.org/wave"}
        with TemporaryDirectory(dir=shorts.ROOT) as directory, patch.object(visuals, "CACHE", Path(directory)), \
                patch.object(visuals, "secret", return_value=""), patch.object(visuals, "pexels_enabled", return_value=False), \
                patch.object(visuals, "ranked_matches", side_effect=[[], [clip]]) as rank, \
                patch.object(visuals, "select_relevant_candidates", return_value={0: 0}), patch.object(visuals, "cache", return_value=clip):
            visuals.cache_storyboard(topic)
            self.assertEqual([(call.args[0], call.kwargs["media_type"]) for call in rank.call_args_list],
                             [("Atlantic swell patterns", "video"), ("ocean waves", "video")])
            self.assertEqual(visuals.read_manifest("fixture")["beats"][0]["asset"], clip)

    def test_clip_windows_do_not_overlap_and_need_relevance(self):
        video = {"kind": "video", "path": Path("waves.mp4"), "match_text": "ocean waves shoreline"}
        still = {"kind": "image", "path": Path("photo.jpg")}
        beats = [{"beat_id": index, "search_query": query}
                 for index, query in enumerate(("ocean waves", "rip currents", "ocean shoreline", "ocean waves", "ocean waves"))]
        beats[1]["fallback_video_query"] = "ocean waves"
        planned = render.plan_video_windows({0: video, 1: still}, beats, lambda _: 16)
        self.assertEqual((planned[0]["window_start"], planned[0]["window_end"]), (0, 4))
        self.assertEqual(planned[1], still)
        self.assertNotIn(2, planned)
        self.assertEqual((planned[3]["window_start"], planned[3]["window_end"]), (4, 8))
        self.assertNotIn(4, planned)
        short = render.plan_video_windows({0: video}, beats, lambda _: 8)
        self.assertEqual(set(short), {0})

    def test_archive_providers_request_video_only(self):
        response = {"query": {"pages": []}, "collection": {"items": []}}
        with patch.object(visuals, "stock_get", return_value=response) as search:
            list(visuals.candidates("lunar surface", "wikimedia", media_type="video"))
            list(visuals.candidates("lunar surface", "nasa", media_type="video"))
        self.assertEqual(search.call_args_list[0].args[1]["gsrsearch"], "lunar surface filetype:video")
        self.assertEqual(search.call_args_list[1].kwargs["params"]["media_type"], "video")

    def test_coverr_hourly_limit_survives_midnight(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            root = Path(directory)
            with patch.object(rate_limiter, "STATE_DIR", root), patch.object(rate_limiter, "QUOTA_FILE", root / "quota.json"), \
                    patch.object(rate_limiter, "QUOTA_LOCK", root / "quota.lock"), \
                    patch.object(rate_limiter.time, "time", return_value=7200), \
                    patch.object(rate_limiter, "_today", return_value="2026-01-02"):
                rate_limiter._save_state({"date": "2026-01-01", "counts": {}, "last_called": {},
                                         "coverr_hour": [7199] * 50})
                with self.assertRaisesRegex(ValueError, "Hourly quota cap"):
                    rate_limiter.reserve_slot("coverr")


if __name__ == "__main__":
    unittest.main()
