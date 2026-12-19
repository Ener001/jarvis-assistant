"""Tests for the one-line hand menu entries (kav/hands.py: simple_item, trees_from_cfg, add / remove)."""
import logging
import unittest

import yaml

from kav import hands
from kav.config import DEFAULT_PATH
from kav.hands import default_items, simple_item, trees_from_cfg

CONFIG = DEFAULT_PATH


def old_trees_from_cfg(g, lang):
    """The trees_from_cfg from before this change, copied here to check that nothing changed without add / remove."""
    g = g or {}
    items = lambda v: [i for i in (v or []) if isinstance(i, dict)]  # noqa: E731
    common = items(g.get("items"))
    out = {}
    for side in ("right", "left"):
        h = g.get(side)
        out[side] = (items(h.get("items")) if isinstance(h, dict) else []) or common or default_items(lang, side)
    return out


def labels(tree):
    return [i.get("label") for i in tree]


class SimpleItemFormats(unittest.TestCase):
    def test_app_english_and_turkish(self):
        self.assertEqual(simple_item("Steam = app Steam"),
                         {"icon": "🚀", "label": "Steam",
                          "action": {"type": "tool", "name": "open_application", "args": {"name": "Steam"}}})
        item = simple_item("Spotify=aç Spotify")
        self.assertEqual(item["action"], {"type": "tool", "name": "open_application", "args": {"name": "Spotify"}})
        self.assertEqual(item["label"], "Spotify")
        self.assertEqual(simple_item("Ara = APP Chrome")["action"]["args"], {"name": "Chrome"})

    def test_emoji_is_the_icon(self):
        item = simple_item("🎮 Oyun = app Steam")
        self.assertEqual((item["icon"], item["label"]), ("🎮", "Oyun"))
        item = simple_item("🎙 Konuş = listen")
        self.assertEqual((item["icon"], item["label"]), ("🎙", "Konuş"))

    def test_urls_and_domains(self):
        self.assertEqual(simple_item("YouTube = youtube.com")["action"],
                         {"type": "tool", "name": "open_url", "args": {"url": "https://youtube.com"}})
        self.assertEqual(simple_item("Site = https://example.com/a?b=1")["action"]["args"]["url"],
                         "https://example.com/a?b=1")
        self.assertEqual(simple_item("Eski = http://a.b")["action"]["args"]["url"], "http://a.b")
        self.assertEqual(simple_item("YouTube = youtube.com")["icon"], "🌐")

    def test_ask_and_look(self):
        item = simple_item("Hava = ask hava nasıl?")
        self.assertEqual((item["icon"], item["action"]), ("💬", {"type": "prompt", "prompt": "hava nasıl?",
                                                                "with_screen": False}))
        self.assertEqual(simple_item("Hava = sor: hava nasıl")["action"]["prompt"], "hava nasıl")
        self.assertEqual(simple_item("Soru = Ask: what time")["action"]["prompt"], "what time")
        item = simple_item("Ekran = look what is this")
        self.assertEqual((item["icon"], item["action"]), ("👁", {"type": "prompt", "prompt": "what is this",
                                                                "with_screen": True}))
        self.assertEqual(simple_item("Ekran = bak: ne görüyorsun")["action"],
                         {"type": "prompt", "prompt": "ne görüyorsun", "with_screen": True})

    def test_timer(self):
        item = simple_item("Çay = timer 3")
        self.assertEqual((item["icon"], item["label"]), ("⏲", "Çay"))
        self.assertEqual(item["action"], {"type": "tool", "name": "set_timer",
                                          "args": {"seconds": 180, "label": "Çay"}})
        self.assertEqual(simple_item("Kısa = sayaç 0.5")["action"]["args"]["seconds"], 30)
        self.assertEqual(simple_item("Kısa = SAYAÇ 1,5")["action"]["args"]["seconds"], 90)

    def test_music(self):
        item = simple_item("Lo-fi = music lofi focus")
        self.assertEqual((item["icon"], item["action"]), ("🎵", {"type": "music", "query": "lofi focus",
                                                                "kind": "playlist"}))
        self.assertEqual(simple_item("Müzik = müzik türkçe pop")["action"]["query"], "türkçe pop")

    def test_listen_stop_new(self):
        self.assertEqual(simple_item("Konuş = listen"), {"icon": "🎙", "label": "Konuş", "action": {"type": "listen"}})
        self.assertEqual(simple_item("Dinle = dinle")["action"], {"type": "listen"})
        self.assertEqual(simple_item("Sus = stop"), {"icon": "✋", "label": "Sus", "action": {"type": "stop"}})
        self.assertEqual(simple_item("Dur = sus")["action"], {"type": "stop"})
        self.assertEqual(simple_item("Yeni = new"),
                         {"icon": "✨", "label": "Yeni", "action": {"type": "new_conversation"}})
        self.assertEqual(simple_item("Yeni = yeni sohbet")["action"], {"type": "new_conversation"})

    def test_keys(self):
        item = simple_item("Kırp = win+shift+s")
        self.assertEqual((item["icon"], item["action"]), ("⌨", {"type": "keys", "keys": ["win", "shift", "s"]}))
        self.assertEqual(simple_item("Ses = volumeup")["action"], {"type": "keys", "keys": ["volumeup"]})
        self.assertEqual(simple_item("Yenile = F5")["action"], {"type": "keys", "keys": ["f5"]})
        self.assertEqual(simple_item("Oynat = playpause")["action"], {"type": "keys", "keys": ["playpause"]})
        self.assertEqual(simple_item("Kopyala = ctrl + c")["action"], {"type": "keys", "keys": ["ctrl", "c"]})

    def test_dict_is_returned_unchanged(self):
        d = {"icon": "x", "label": "y", "action": {"type": "stop"}}
        self.assertIs(simple_item(d), d)

    def test_turkish_capital_dotted_i(self):
        self.assertEqual(hands._low("İ"), "i")
        self.assertEqual(simple_item("Kısa = SAYAÇ 2")["action"]["args"]["seconds"], 120)


class BadEntries(unittest.TestCase):
    def test_bad_entries_return_none_and_warn(self):
        bad = ["no equals here", " = app X", "Label =", "Label = blah blah", "Label = app",
               "Label = timer abc", "Label = timer -2", "Label = timer 0", "🎵 = app X", "Label = ctrl+notakey",
               "Label = ask", "Label = music", "Label = listen now", "Label = ", 42, None, ["a"]]
        for entry in bad:
            with self.subTest(entry=entry), self.assertLogs("kav.hands", level=logging.WARNING):
                self.assertIsNone(simple_item(entry))

    def test_bad_entry_in_config_is_skipped_others_kept(self):
        with self.assertLogs("kav.hands", level=logging.WARNING):
            tree = trees_from_cfg({"right": {"items": ["Bad = blah", "Ok = app Steam", 7]}}, "en")["right"]
        self.assertEqual(labels(tree), ["Ok"])


class TreesFromCfg(unittest.TestCase):
    def test_defaults_unchanged_tr_and_en(self):
        for lang in ("tr", "en"):
            for g in (None, {}, {"right": {"close_after_pick": True, "items": []}},
                      {"close_after_pick": True, "left": {"items": []}}):
                with self.subTest(lang=lang, g=g):
                    self.assertEqual(trees_from_cfg(g, lang), old_trees_from_cfg(g, lang))
        self.assertEqual(trees_from_cfg({}, "en")["right"], default_items("en", "right"))
        self.assertEqual(trees_from_cfg({}, "tr")["left"], default_items("tr", "left"))

    def test_config_file_gestures_give_the_built_in_menus(self):
        with open(CONFIG, encoding="utf-8") as f:
            g = yaml.safe_load(f)["gestures"]
        for lang in ("tr", "en"):
            self.assertEqual(trees_from_cfg(g, lang), old_trees_from_cfg(g, lang))
            self.assertEqual(trees_from_cfg(g, lang)["right"], default_items(lang, "right"))

    def test_items_replace_the_built_in_menu(self):
        tree = trees_from_cfg({"right": {"items": ["A = app X", {"icon": "b", "label": "B", "action": {"type": "stop"}}]}},
                              "en")
        self.assertEqual(labels(tree["right"]), ["A", "B"])
        self.assertEqual(labels(tree["left"]), labels(default_items("en", "left")))

    def test_common_items_both_hands_and_sub_ring_with_strings(self):
        g = {"items": [{"Oyunlar": ["Steam = app Steam", "Discord = app Discord"]}, "Web = youtube.com"]}
        t = trees_from_cfg(g, "en")
        for side in ("right", "left"):
            self.assertEqual(labels(t[side]), ["Oyunlar", "Web"])
        ring = t["right"][0]
        self.assertEqual((ring["icon"], ring["label"]), ("📂", "Oyunlar"))
        self.assertEqual(labels(ring["items"]), ["Steam", "Discord"])
        self.assertEqual(ring["items"][0]["action"]["args"], {"name": "Steam"})

    def test_sub_ring_icon_from_title_and_nested_strings_in_items(self):
        g = {"right": {"items": [{"🎮 Oyunlar": ["Steam = app Steam", {"Inner": ["Chat = ask hi"]}]},
                                 {"icon": "🎵", "label": "M", "items": ["X = music lofi"]}]}}
        t = trees_from_cfg(g, "en")["right"]
        self.assertEqual((t[0]["icon"], t[0]["label"]), ("🎮", "Oyunlar"))
        self.assertEqual(t[0]["items"][1]["icon"], "📂")
        self.assertEqual(t[0]["items"][1]["items"][0]["action"]["prompt"], "hi")
        self.assertEqual(t[1]["items"][0]["action"], {"type": "music", "query": "lofi", "kind": "playlist"})

    def test_remove_top_ring_only_case_insensitive(self):
        base = default_items("tr", "right")
        t = trees_from_cfg({"right": {"remove": ["BİLGİSAYAR", "not al"]}}, "tr")["right"]
        self.assertEqual(len(t), len(base) - 2)
        self.assertNotIn("Bilgisayar", labels(t))
        self.assertNotIn("Not al", labels(t))
        # the PC sub-ring's own "Kilitle" is not on the top ring, so a top-ring remove leaves it alone
        t2 = trees_from_cfg({"right": {"remove": ["Kilitle"]}}, "tr")["right"]
        self.assertEqual(labels(t2), labels(base))
        pc = next(i for i in base if i["label"] == "Bilgisayar")
        self.assertIn("Kilitle", labels(pc["items"]))

    def test_remove_left_and_english_labels(self):
        t = trees_from_cfg({"left": {"remove": ["Play/Pause", "mute"]}}, "en")
        self.assertNotIn("Play/Pause", labels(t["left"]))
        self.assertNotIn("Mute", labels(t["left"]))
        self.assertEqual(labels(t["right"]), labels(default_items("en", "right")))

    def test_add_appends_to_top_ring(self):
        base = default_items("en", "right")
        t = trees_from_cfg({"right": {"add": ["YouTube = youtube.com"]}}, "en")["right"]
        self.assertEqual(len(t), len(base) + 1)
        self.assertEqual(t[-1]["label"], "YouTube")
        self.assertEqual(t[-1]["action"]["args"]["url"], "https://youtube.com")
        self.assertEqual(t[:-1], base)

    def test_add_same_label_replaces_in_place(self):
        base = default_items("en", "right")
        t = trees_from_cfg({"right": {"add": ["ASK = ask hello there"]}}, "en")["right"]
        self.assertEqual(len(t), len(base))
        idx = labels(base).index("Ask")
        self.assertEqual(labels(t)[idx], "ASK")
        self.assertEqual(t[idx]["action"], {"type": "prompt", "prompt": "hello there", "with_screen": False})
        self.assertNotIn("items", t[idx])

    def test_add_sub_ring_and_add_with_remove(self):
        t = trees_from_cfg({"right": {"remove": ["Stop"],
                                      "add": [{"Oyunlar": ["Steam = app Steam", "Discord = app Discord"]}]}},
                           "en")["right"]
        self.assertNotIn("Stop", labels(t))
        self.assertEqual(t[-1]["label"], "Oyunlar")
        self.assertEqual(t[-1]["icon"], "📂")
        self.assertEqual(labels(t[-1]["items"]), ["Steam", "Discord"])

    def test_add_for_one_hand_leaves_the_other(self):
        t = trees_from_cfg({"left": {"add": ["YouTube = youtube.com"]}}, "en")
        self.assertEqual(labels(t["right"]), labels(default_items("en", "right")))
        self.assertEqual(t["left"][-1]["label"], "YouTube")

    def test_bad_add_entry_is_skipped(self):
        base = default_items("en", "left")
        with self.assertLogs("kav.hands", level=logging.WARNING):
            t = trees_from_cfg({"left": {"add": ["nonsense", "Ok = app Steam"]}}, "en")["left"]
        self.assertEqual(labels(t), labels(base) + ["Ok"])

    def test_config_examples_from_the_comment(self):
        g = {"right": {"add": ["YouTube = youtube.com", {"Oyunlar": ["Steam = app Steam", "Discord = app Discord"]},
                               "Hesap = app Calculator", "Hava = ask hava nasıl?", "Çay = timer 3",
                               "Lo-fi = music lofi focus", "Ekran al = win+shift+s"],
                       "remove": ["Kilitle"]}}
        t = trees_from_cfg(g, "tr")["right"]
        self.assertTrue(all(isinstance(i, dict) and "label" in i for i in t))
        self.assertIn("Oyunlar", labels(t))
        self.assertEqual(labels(t)[-7:], ["YouTube", "Oyunlar", "Hesap", "Hava", "Çay", "Lo-fi", "Ekran al"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
