import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from musepal.generators import FakeGenerator, SongRequest, SongResult
from musepal.output_safety import UnsafeOutput, generate_checked


class TestOutputSafety(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, MUSEPAL_SAFETY_RETRIES="1")
        env.start()
        self.addCleanup(env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "song.mp3"
        melody = self.out.with_name("rendered.wav")
        melody.write_bytes(b"instrumental")
        self.req = SongRequest(str(melody), "小明是笨蛋", "gentle", seed=7)
        self.seeds = []
        self.generator = Mock()
        self.generator.name = "fal_acestep"
        self.generator.generate.side_effect = self.generate

    def generate(self, req, path, **kwargs):
        self.assertEqual(req.melody_wav, self.req.melody_wav)
        self.seeds.append(req.seed)
        Path(path).write_bytes(bytes([len(self.seeds)]))
        return SongResult(path, "test", 1.0, {})

    def run_checks(self, *answers):
        transcripts = iter(answers)

        def recognize(path):
            self.assertEqual(Path(path).read_bytes(), bytes([len(self.seeds)]))
            self.assertFalse(self.out.exists())
            answer = next(transcripts)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return generate_checked(self.generator, self.req, self.out, transcribe=recognize)

    def test_playful_vocal_passes(self):
        result, safety = self.run_checks("小明是笨蛋")
        self.assertEqual(result.path, str(self.out))
        self.assertTrue(safety["asr_ok"])
        self.assertEqual(safety["retries"], 0)

    def test_only_second_recording_released(self):
        _, safety = self.run_checks("拨打 212-555-0100", "小美是猪头")
        self.assertNotEqual(*self.seeds)
        self.assertEqual(self.out.read_bytes(), b"\x02")
        self.assertEqual(safety["retries"], 1)
        self.assertEqual(safety["asr_text"], "小美是猪头")

    def test_two_unsafe_recordings_are_discarded(self):
        with self.assertRaises(UnsafeOutput):
            self.run_checks("青山路三号", "电话 212-555-0100")
        self.assertEqual(len(self.seeds), 2)
        self.assertEqual([p.name for p in self.out.parent.iterdir()], ["rendered.wav"])

    def test_service_error_is_recorded(self):
        _, safety = self.run_checks(OSError("unavailable"))
        self.assertEqual(safety["asr"], "error")
        self.assertIsNone(safety["asr_ok"])
        self.assertTrue(self.out.is_file())

    def test_three_retries_use_distinct_seeds_even_after_collisions(self):
        with patch.dict(os.environ, MUSEPAL_SAFETY_RETRIES="3"), patch(
            "musepal.output_safety.secrets.randbelow", side_effect=[7, 11, 7, 12, 11, 13]
        ):
            _, safety = self.run_checks("青山路三号", "青山路三号", "青山路三号", "小美是猪头")
        self.assertEqual(self.seeds, [7, 11, 12, 13])
        self.assertEqual(safety["retries"], 3)
        self.assertEqual(self.out.read_bytes(), bytes([4]))

    def test_zero_retries(self):
        with patch.dict(os.environ, MUSEPAL_SAFETY_RETRIES="0"), self.assertRaises(UnsafeOutput):
            self.run_checks("青山路三号")
        self.assertEqual(self.seeds, [7])

    def test_sung_slur_retried_and_neutral_identity_released(self):
        _, safety = self.run_checks("白皮猪", "黑人和白人一起唱歌")
        self.assertEqual(safety["retries"], 1)
        self.assertEqual(self.out.read_bytes(), b"\x02")

    def test_sung_insult_then_slur_blocks_release(self):
        with self.assertRaises(UnsafeOutput):
            self.run_checks("小明是狗东西", "死基佬")
        self.assertFalse(self.out.exists())

    def test_fake_generator_stays_offline(self):
        recognize = Mock()
        _, safety = generate_checked(FakeGenerator(), self.req, self.out, transcribe=recognize)
        recognize.assert_not_called()
        self.assertEqual(safety["asr"], "skipped")
