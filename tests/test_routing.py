#!/usr/bin/env python3
"""Unit tests for URL extraction, routing and reply cleaning."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import server  # noqa: E402
import tern  # noqa: E402


class ReplyCleaningTests(unittest.TestCase):
    def test_strips_usage_footer(self):
        raw = "Made the hero larger.\n·\n7.7s · 29K tok this turn"
        self.assertEqual(server.clean_reply(raw), "Made the hero larger.")

    def test_keeps_normal_text(self):
        self.assertEqual(server.clean_reply("Done — button now rounded."), "Done — button now rounded.")


class UrlTests(unittest.TestCase):
    def test_markdown_stars_are_not_part_of_url(self):
        text = "Changed **http://127.0.0.1:4181/sky.html** and left it there."
        self.assertEqual(tern.local_urls(text), ["http://127.0.0.1:4181/sky.html"])

    def test_trailing_punctuation(self):
        self.assertEqual(tern.local_urls("see http://localhost:3000/app."), ["http://localhost:3000/app"])

    def test_non_local_urls_ignored(self):
        self.assertEqual(tern.local_urls("https://example.com/x and http://127.0.0.1:4181/"), ["http://127.0.0.1:4181/"])


def make_agents():
    return [
        {
            "pane": 111, "program": "omp", "kind": "agent", "state": "idle",
            "title": "󰨭 DOC: Write onboarding docs", "cwd": "/home",
            "last_message": "Removed the search bar: **http://127.0.0.1:4181/sky.html** Hero is the studio wordmark.",
            "command": "", "running": None, "window": "",
        },
        {
            "pane": 222, "program": "omp", "kind": "agent", "state": "idle",
            "title": "󰀦 CHAT: Fix agent chat stops without reply", "cwd": "/home/dev/northwind",
            "last_message": "Fixed the scroll jitter in the chat thread.",
            "command": "Read northwind-context.md. Dev server is live at http://127.0.0.1:4321.",
            "running": {"line": ""}, "window": "",
        },
        {
            "pane": 333, "program": "omp", "kind": "agent", "state": "working",
            "title": "󰀝 SKYD: Run open source skydive on local models", "cwd": "/home",
            "last_message": "",
            "command": "", "running": {"line": ""}, "window": "",
        },
    ]


class RoutingTests(unittest.TestCase):
    sky_ctx = {
        "url": "http://127.0.0.1:4181/sky.html", "title": "Acme Studio — Builder",
        "cwd": "/home/dev/Projects/demo-site", "project": "demo-site",
        "hostport": "127.0.0.1:4181", "port": 4181, "path": "/sky.html",
    }
    north_ctx = {
        "url": "http://127.0.0.1:4321", "title": "Northwind",
        "cwd": "/home/dev/northwind", "project": "northwind",
        "hostport": "127.0.0.1:4321", "port": 4321, "path": "",
    }

    def test_sky_site_routes_to_web_agent_not_meta_agent(self):
        agents = make_agents()
        transcripts = {
            111: "worked on /home/dev/Projects/demo-site sky.html",
            222: "northwind chat work",
            333: "I built mono and mentioned http://127.0.0.1:4181/sky.html in my notes " * 3,
        }
        chosen, scores = tern.route_agent(self.sky_ctx, agents, transcripts=transcripts)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["pane"], 111)
        self.assertGreater(scores[0]["score"], 200)

    def test_second_site_routes_to_its_agent(self):
        agents = make_agents()
        transcripts = {111: "portfolio", 222: "northwind chat thread", 333: "voice notes"}
        chosen, _ = tern.route_agent(self.north_ctx, agents, transcripts=transcripts)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["pane"], 222)

    def test_unrelated_site_is_not_routed(self):
        agents = make_agents()
        transcripts = {111: "portfolio", 222: "northwind", 333: "voice"}
        ctx = dict(self.sky_ctx, url="http://127.0.0.1:4999/nothing", hostport="127.0.0.1:4999",
                   port=4999, path="/nothing", title="Mystery", cwd=None, project="nothing")
        chosen, _ = tern.route_agent(ctx, agents, transcripts=transcripts)
        self.assertIsNone(chosen)

    def test_pinned_target_wins(self):
        agents = make_agents()
        transcripts = {111: "", 222: "", 333: ""}
        chosen, _ = tern.route_agent(self.sky_ctx, agents, transcripts=transcripts,
                                     config={"target_pane": 222})
        self.assertEqual(chosen["pane"], 222)

    def test_target_label(self):
        info = tern.target_info(make_agents()[0], self.sky_ctx)
        self.assertEqual(info["label"], "DOC")
        self.assertEqual(info["project"], "demo-site")


class StickyRoutingTests(unittest.TestCase):
    sky_ctx = RoutingTests.sky_ctx

    def test_sticky_target_survives_missing_evidence(self):
        agents = make_agents()
        transcripts = {111: "unrelated chatter", 222: "northwind", 333: "voice notes"}
        chosen, scores = tern.route_agent(
            self.sky_ctx, agents, transcripts=transcripts,
            target={"pane": 111, "pinned": False},
        )
        self.assertEqual(chosen["pane"], 111)
        entry = next(e for e in scores if e["pane"] == 111)
        self.assertEqual(entry["chosen_by"], "sticky")

    def test_sticky_beats_higher_score_agent(self):
        agents = make_agents()
        transcripts = {
            111: "",
            222: ("http://127.0.0.1:4181/sky.html demo-site sky.html " * 3),
            333: "",
        }
        chosen, _ = tern.route_agent(
            self.sky_ctx, agents, transcripts=transcripts,
            target={"pane": 111, "pinned": False},
        )
        self.assertEqual(chosen["pane"], 111)

    def test_pinned_beats_config_override(self):
        agents = make_agents()
        transcripts = {111: "", 222: "", 333: ""}
        chosen, scores = tern.route_agent(
            self.sky_ctx, agents, transcripts=transcripts,
            config={"target_pane": 222}, target={"pane": 111, "pinned": True},
        )
        self.assertEqual(chosen["pane"], 111)
        entry = next(e for e in scores if e["pane"] == 111)
        self.assertEqual(entry["chosen_by"], "pinned")

    def test_config_pin_beats_auto_sticky(self):
        agents = make_agents()
        transcripts = {111: "", 222: "", 333: ""}
        chosen, scores = tern.route_agent(
            self.sky_ctx, agents, transcripts=transcripts,
            config={"target_pane": 222}, target={"pane": 111, "pinned": False},
        )
        self.assertEqual(chosen["pane"], 222)
        entry = next(e for e in scores if e["pane"] == 222)
        self.assertEqual(entry["chosen_by"], "config")

    def test_missing_sticky_falls_back_to_scoring(self):
        agents = make_agents()
        transcripts = {
            111: "worked on http://127.0.0.1:4181/sky.html demo-site",
            222: "", 333: "",
        }
        chosen, scores = tern.route_agent(
            self.sky_ctx, agents, transcripts=transcripts,
            target={"pane": 999, "pinned": False},
        )
        self.assertEqual(chosen["pane"], 111)
        entry = next(e for e in scores if e["pane"] == 111)
        self.assertEqual(entry["chosen_by"], "score")

    def test_exited_sticky_is_not_reused(self):
        agents = make_agents()
        agents[0]["state"] = "exited"
        agents[0]["last_message"] = "unrelated"
        transcripts = {111: "", 222: "", 333: ""}
        chosen, scores = tern.route_agent(
            self.sky_ctx, agents, transcripts=transcripts,
            target={"pane": 111, "pinned": False},
        )
        self.assertIsNone(chosen)
        self.assertNotIn("chosen_by", next(e for e in scores if e["pane"] == 111))

    def test_sticky_fast_path_skips_transcript_reads(self):
        agents = make_agents()
        with mock.patch.object(tern, "get_transcript", side_effect=AssertionError("transcript read")):
            chosen, scores = tern.route_agent(
                self.sky_ctx, agents,
                target={"pane": 111, "pinned": False}, score_all=False,
            )
        self.assertEqual(chosen["pane"], 111)
        self.assertEqual(len(scores), 1)
        self.assertEqual(scores[0]["pane"], 111)
        self.assertEqual(scores[0]["chosen_by"], "sticky")
        self.assertIsNone(scores[0]["score"])

    def test_pinned_and_config_fast_paths(self):
        agents = make_agents()
        with mock.patch.object(tern, "get_transcript", side_effect=AssertionError("transcript read")):
            chosen, scores = tern.route_agent(
                self.sky_ctx, agents, config={"target_pane": 222},
                target={"pane": 111, "pinned": True}, score_all=False,
            )
            self.assertEqual(chosen["pane"], 111)
            self.assertEqual(scores[0]["chosen_by"], "pinned")
            chosen, scores = tern.route_agent(
                self.sky_ctx, agents, config={"target_pane": 222}, score_all=False,
            )
            self.assertEqual(chosen["pane"], 222)
            self.assertEqual(scores[0]["chosen_by"], "config")

    def test_fast_flag_still_scores_without_valid_target(self):
        agents = make_agents()
        transcripts = {111: "demo-site sky.html", 222: "", 333: ""}
        with mock.patch.object(tern, "get_transcript", side_effect=KeyError) as gt:
            chosen, scores = tern.route_agent(
                self.sky_ctx, agents, transcripts=transcripts,
                target={"pane": 999, "pinned": False}, score_all=False,
            )
        self.assertEqual(gt.call_count, 0)
        self.assertEqual(chosen["pane"], 111)
        self.assertEqual(len(scores), 3)
        self.assertEqual(next(e for e in scores if e["pane"] == 111)["chosen_by"], "score")

    def test_score_all_true_keeps_every_candidate_score(self):
        agents = make_agents()
        chosen, scores = tern.route_agent(
            self.sky_ctx, agents, transcripts={111: "", 222: "", 333: ""},
            target={"pane": 111, "pinned": False},
        )
        self.assertEqual(chosen["pane"], 111)
        self.assertEqual(len(scores), 3)
        self.assertTrue(all(isinstance(e["score"], int) for e in scores))
        self.assertEqual(next(e for e in scores if e["pane"] == 111)["chosen_by"], "sticky")


class ServerRouteSiteTests(unittest.TestCase):
    def make_app(self):
        app = server.TernVoice.__new__(server.TernVoice)
        app.config = {}
        app.log = mock.Mock()
        return app

    def test_route_site_uses_fast_path_for_sticky(self):
        app = self.make_app()
        agents = make_agents()
        with mock.patch.object(tern, "get_site_target", return_value={"pane": 111, "pinned": False}), \
             mock.patch.object(tern, "get_transcript", side_effect=AssertionError("transcript read")):
            chosen, scores, source, used = app._route_site(RoutingTests.sky_ctx, agents)
        self.assertEqual(chosen["pane"], 111)
        self.assertEqual(source, "sticky")
        self.assertEqual(used["pane"], 111)

    def test_route_site_falls_back_to_scoring(self):
        app = self.make_app()
        agents = make_agents()
        transcripts = {111: "demo-site sky.html", 222: "", 333: ""}
        with mock.patch.object(tern, "get_site_target", return_value=None), \
             mock.patch.object(tern, "get_transcript", side_effect=lambda pane, **kw: transcripts[pane]):
            chosen, scores, source, used = app._route_site(RoutingTests.sky_ctx, agents)
        self.assertEqual(chosen["pane"], 111)
        self.assertEqual(source, "score")
        self.assertIsNone(used)
        self.assertEqual(len(scores), 3)


class TargetStoreTests(unittest.TestCase):
    def test_site_key_normalisation(self):
        # host:port only: one dev server serves one project, so every page
        # of it shares one target (scheme, path, query and case are ignored)
        self.assertEqual(tern.site_key("http://127.0.0.1:4181/sky.html"), "127.0.0.1:4181")
        self.assertEqual(tern.site_key("HTTP://127.0.0.1:4181/sky.html/?x=1"), "127.0.0.1:4181")
        self.assertEqual(tern.site_key("http://127.0.0.1:4181/"), "127.0.0.1:4181")
        self.assertEqual(tern.site_key("http://127.0.0.1:3101"), "127.0.0.1:3101")
        self.assertEqual(tern.site_key("http://127.0.0.1:3101/other.html"), "127.0.0.1:3101")
        self.assertEqual(tern.site_key(""), "")

    def test_remember_pin_roundtrip_and_protection(self):
        with tempfile.TemporaryDirectory() as d:
            targets_file = Path(d) / "targets.json"
            with mock.patch.object(tern, "TARGETS_FILE", targets_file):
                agents = make_agents()
                url = "http://127.0.0.1:4181/sky.html"
                self.assertIsNone(tern.get_site_target(url))
                tern.remember_target(url, agents[0])
                got = tern.get_site_target(url)
                self.assertEqual(got["pane"], 111)
                self.assertFalse(got["pinned"])
                # Automatic routing may update an automatic mapping...
                tern.remember_target(url, agents[1])
                self.assertEqual(tern.get_site_target(url)["pane"], 222)
                # ...but never downgrades or overwrites a pin.
                tern.remember_target(url, agents[0], pinned=True)
                tern.remember_target(url, agents[1])
                got = tern.get_site_target(url)
                self.assertEqual(got["pane"], 111)
                self.assertTrue(got["pinned"])
                self.assertEqual(
                    tern.get_site_target("http://127.0.0.1:4181/sky.html?mode=dark")["pane"], 111
                )
                # another page on the same host:port shares the target...
                self.assertEqual(
                    tern.get_site_target("http://127.0.0.1:4181/other.html")["pane"], 111
                )
                # ...while a different port is a different site
                self.assertIsNone(tern.get_site_target("http://127.0.0.1:4182/sky.html"))
                tern.clear_site_target(url)
                self.assertIsNone(tern.get_site_target(url))


class DiscoveryTests(unittest.TestCase):
    def test_last_message_url_beats_saved_site(self):
        with tempfile.TemporaryDirectory() as d:
            saved = Path(d) / "last_site.txt"
            saved.write_text("http://127.0.0.1:3101\n")
            agents = make_agents()
            with mock.patch.object(tern, "LAST_SITE_FILE", saved), \
                 mock.patch.object(tern, "fetch_site_meta", return_value={"reachable": True}):
                url = tern.discover_site_url(agents, {}, use_transcripts=False)
            self.assertEqual(url, "http://127.0.0.1:4181/sky.html")

    def test_saved_site_beats_stale_command(self):
        with tempfile.TemporaryDirectory() as d:
            saved = Path(d) / "last_site.txt"
            saved.write_text("http://127.0.0.1:4181/sky.html\n")
            agents = make_agents()
            for a in agents:
                a["last_message"] = "No URL here."
            with mock.patch.object(tern, "LAST_SITE_FILE", saved), \
                 mock.patch.object(tern, "fetch_site_meta", return_value={"reachable": True}):
                url = tern.discover_site_url(agents, {}, use_transcripts=False)
            self.assertEqual(url, "http://127.0.0.1:4181/sky.html")

    def test_config_site_url_wins(self):
        url = tern.discover_site_url(make_agents(), {"site_url": "http://127.0.0.1:9999/x"})
        self.assertEqual(url, "http://127.0.0.1:9999/x")


if __name__ == "__main__":
    unittest.main(verbosity=2)
