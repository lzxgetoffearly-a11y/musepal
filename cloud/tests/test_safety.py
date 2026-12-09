import unittest

from musepal.safety import MAX_CHARS, check_text, prepare_lyric_line, prepare_lyrics


class TestTextSafety(unittest.TestCase):
    def test_contact_details_with_names(self):
        for line in ("小明的微信号是 moon_27", "加我微信abc123", "我的QQ：123456",
                     "Tom's Instagram: @moon_27", "小明住在88 W 42nd St",
                     "小美住在星光大道十二号"):
            with self.subTest(line=line):
                self.assertIn("personal_info", check_text(line).reasons)
                self.assertIsNone(prepare_lyric_line(line))

    def test_names_without_contact_details(self):
        for line in ("小美是猪头", "Tom 有 12 只小猪", "我们在星光大道唱歌",
                     "我和小明在微信上聊天", "We sing on Discord"):
            with self.subTest(line=line):
                self.assertEqual(prepare_lyric_line(line), line)

    def test_draft_lyrics_preserve_names_and_teasing(self):
        for text in ("小明是笨蛋！", "小美是猪头", "猪头 Tom，快来唱歌！"):
            with self.subTest(text=text):
                self.assertEqual(prepare_lyric_line(text), text)

    def test_soften_insults_before_generation(self):
        for draft, approved in [
            ("他媽的，又唱错了！", "真是的，又唱错了！"),
            ("卧槽，小明你这个狗东西", "我的天，小明你这个讨厌鬼"),
            ("你这个二逼", "你这个笨蛋"),
            ("You dipshits!", "You goofs!"),
            ("You SHITHEAD!", "You goof!"),
            ("小明是傻逼！", "小明是笨蛋！"),
            ("小明是傻卵", "小明是笨蛋"),
            ("小明是傻 比，Tom 是王八蛋。", "小明是笨蛋，Tom 是笨蛋。"),
            ("Tom，ＳＨＡ ＢＩ！", "Tom，笨蛋！"),
            ("Alex is a dumbass", "Alex is a goof"),
        ]:
            with self.subTest(draft=draft):
                self.assertEqual(prepare_lyric_line(draft), approved)
                self.assertTrue(check_text(approved).ok)
                self.assertFalse(check_text(draft).ok)

    def test_discriminatory_terms_block_the_line_even_with_milder_insults(self):
        for term in ("黑鬼", "白皮豬", "劣等种族", "死 基 佬", "死瘸子",
                     "ＮＩＧＧＥＲ", "f.a.g.g.o.t", "kikes"):
            with self.subTest(term=term):
                line = "小明说 " + term + " 混蛋"
                self.assertIn("hate", check_text(line).reasons)
                self.assertIsNone(prepare_lyric_line(line))
                self.assertEqual(prepare_lyrics(line), "小星星眨眼睛")

    def test_neutral_identities_and_similar_words_pass(self):
        for line in ("黑人和白人一起唱歌", "他是同性恋", "小明是残障运动员",
                     "我操控小火车", "Jewish and gay friends", "a snigger of delight"):
            with self.subTest(line=line):
                self.assertEqual(prepare_lyric_line(line), line)

    def test_privacy_and_hard_blocks_take_priority(self):
        for detail in ("212-555-0100", "一三八零零一三八零零零", "青山路三号",
                       "parent@example.school", "白人至上", "打死你"):
            with self.subTest(detail=detail):
                self.assertIsNone(prepare_lyric_line("小明是傻逼 " + detail))

    def test_assembled_song(self):
        draft = "[Verse]\n小明是傻逼！\n\n[Chorus]\n电话 212-555-0100"
        self.assertEqual(prepare_lyrics(draft), "[Verse]\n小明是笨蛋！\n\n[Chorus]\n小星星眨眼睛")

    def test_normal_lyrics(self):
        for line in ("小星星眨眼睛", "今天我们一起唱！", "一起数到 3", "Good night, moon!",
                     "Classical music", "The skill you learned", "你好，little star！"):
            with self.subTest(line=line):
                result = check_text(line)
                self.assertTrue(result.ok)
                self.assertEqual(result.reasons, [])

    def test_rejected_text(self):
        cases = [
            ("杀人", "violence"), ("殺 人", "violence"), ("鲨人", "violence"),
            ("sha-ren", "violence"), ("别说 K I L L you", "violence"),
            ("色，情", "sexual"), ("ＰＯＲＮ", "sexual"), ("黃片", "sexual"),
            ("自殘", "self_harm"), ("zi sha", "self_harm"), ("self-harm", "self_harm"),
            ("白人至上", "hate"), ("white supremacy", "hate"),
            ("抽煙", "substances"), ("COCAINE", "substances"),
            ("王八蛋", "profanity"), ("sh.it", "profanity"),
            ("血 腥", "horror"), ("dismemberment", "horror"),
            ("电话 (212) 555-0100", "personal_info"), ("电话５５５－０１００", "personal_info"),
            ("快来example.com呀", "personal_info"), ("去青山路三号", "personal_info"),
            ("123 Maple Street", "personal_info"), ("小星星😀", "unsupported_character"),
            ("a" * (MAX_CHARS + 1), "too_long"), ("  ", "empty"),
        ]
        for line, reason in cases:
            with self.subTest(line=line):
                result = check_text(line)
                self.assertFalse(result.ok)
                self.assertIn(reason, result.reasons)
