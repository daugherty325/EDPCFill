import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from mtg_upscaler import UpscaleCache, UpscaleError, _valid_upscale


class UpscaleValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Windows TEMP may use an 8.3 alias. Match the cache's resolved keys.
        root = Path(self.temp.name).resolve()
        self.cache = UpscaleCache(root)
        self.source = root / "card.png"
        Image.new("RGB", (40, 60), (80, 120, 160)).save(self.source)
        self.output = self.cache.output_path(self.source)
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(_valid_upscale.cache_clear)

    def record_output(self, color, size=(80, 120)):
        Image.new("RGBA", size, color).save(self.output, lossless=True)
        self.cache._record(self.source, self.output)

    def test_cached_blank_corrupt_and_wrong_size_outputs_fall_back(self):
        for color, size in (((0, 0, 0, 0), (80, 120)),
                            ((0, 0, 0, 255), (80, 120)),
                            ((80, 120, 160, 255), (40, 60))):
            with self.subTest(color=color, size=size):
                self.record_output(color, size)
                self.assertEqual(self.cache.cached_path(self.source), self.source)
        self.output.write_bytes(b"not an image")
        self.assertEqual(self.cache.cached_path(self.source), self.source)

    def test_good_and_legitimately_black_outputs_are_preserved(self):
        self.record_output((80, 120, 160, 255))
        self.assertEqual(self.cache.cached_path(self.source), self.output)
        Image.new("RGB", (40, 60), "black").save(self.source)
        self.record_output((0, 0, 0, 255))
        self.assertEqual(self.cache.cached_path(self.source), self.output)

    def test_display_hints_skip_decoding_but_print_validation_still_rejects_blank_output(self):
        self.record_output((0, 0, 0, 0))
        with patch("mtg_upscaler._valid_upscale", side_effect=AssertionError("Pixel decoding during fetch")):
            self.assertEqual(self.cache.cached_paths_for_display([self.source])[self.source], self.output)
        self.assertEqual(self.cache.cached_path(self.source), self.source)

    def test_repaired_output_invalidates_validation_cache(self):
        self.record_output((0, 0, 0, 0))
        self.assertEqual(self.cache.cached_path(self.source), self.source)
        self.record_output((80, 120, 160, 255))
        self.assertEqual(self.cache.cached_path(self.source), self.output)

    def test_gpu_success_with_blank_output_is_not_recorded(self):
        def gpu_run(command, **kwargs):
            output_dir = Path(command[command.index("-o") + 1])
            Image.new("RGBA", (80, 120), (0, 0, 0, 0)).save(
                output_dir / "00000_card.webp", lossless=True)
            process = unittest.mock.Mock()
            process.poll.return_value = 0
            process.returncode = 0
            return process

        with patch("mtg_upscaler.subprocess.Popen", side_effect=gpu_run):
            self.assertEqual(self.cache._run_batch([self.source]), {})
        self.assertFalse(self.output.exists())
        self.assertEqual(self.cache.stats()["count"], 0)

    def test_alpha_is_removed_from_gpu_input_and_restored_after_inference(self):
        original = Image.new('RGBA', (40, 60), (80, 120, 160, 255))
        original.putpixel((0, 0), (0, 0, 0, 0))
        original.save(self.source)
        def gpu_run(command, **kwargs):
            input_dir = Path(command[command.index('-i') + 1])
            output_dir = Path(command[command.index('-o') + 1])
            with Image.open(input_dir / '00000_card.png') as staged:
                self.assertEqual(staged.mode, 'RGB')
                self.assertEqual(staged.getpixel((20, 30)), (80, 120, 160))
            Image.new('RGB', (80, 120), (90, 130, 170)).save(
                output_dir / '00000_card.webp', lossless=True)
            process = unittest.mock.Mock()
            process.poll.return_value = 0
            process.returncode = 0
            return process
        with patch('mtg_upscaler.subprocess.Popen', side_effect=gpu_run):
            result = self.cache._run_batch([self.source])
        self.assertEqual(result[self.source], self.output)
        with Image.open(self.output) as output:
            self.assertEqual(output.getpixel((40, 60)), (90, 130, 170, 255))
            self.assertEqual(output.getpixel((0, 0))[3], 0)
        with Image.open(self.source) as saved:
            self.assertEqual(saved.mode, 'RGBA')
            self.assertEqual(saved.getpixel((0, 0))[3], 0)

    def test_missing_outputs_retry_then_block(self):
        with patch.object(UpscaleCache, "available", new_callable=unittest.mock.PropertyMock,
                          return_value=True), patch.object(self.cache, "_run_batch", return_value={}) as run:
            with self.assertRaisesRegex(UpscaleError, "after 3 attempts"):
                self.cache.ensure_batch([self.source])
            self.assertEqual(run.call_count, 3)
            self.assertFalse(run.call_args_list[0].kwargs['conservative'])
            self.assertTrue(run.call_args_list[1].kwargs['conservative'])

    def test_retry_recovers_valid_ai_output(self):
        attempts = []
        def run(sources, **kwargs):
            attempts.append(sources)
            if len(attempts) == 2:
                self.record_output((80, 120, 160, 255))
            return {}
        with patch.object(UpscaleCache, "available", new_callable=unittest.mock.PropertyMock,
                          return_value=True), patch.object(self.cache, "_run_batch", side_effect=run):
            result = self.cache.ensure_batch([self.source])
        self.assertEqual(len(attempts), 2)
        self.assertEqual(result[self.source], self.output)

    def test_retry_keeps_successes_and_only_retries_failed_cards(self):
        other = self.source.with_name('other.png')
        Image.new('RGB', (40, 60), (100, 80, 60)).save(other)
        attempts = []
        def run(sources, **kwargs):
            attempts.append(sources[:])
            for source in ([self.source] if len(attempts) == 1 else sources):
                output = self.cache.output_path(source)
                Image.new('RGB', (80, 120), (100, 80, 60)).save(output, lossless=True)
                self.cache._record(source, output)
            return {}
        with patch.object(UpscaleCache, 'available', new_callable=unittest.mock.PropertyMock,
                          return_value=True), patch.object(self.cache, '_run_batch', side_effect=run):
            result = self.cache.ensure_batch([self.source, other])
        self.assertEqual(attempts, [[self.source, other], [other]])
        self.assertTrue(all(source != output for source, output in result.items()))

    def test_failed_preparation_names_card_and_does_not_publish_original(self):
        import mtg_art_picker_web as web
        job_id = 'strict-ai-test'
        job = {'cache_dir': str(self.cache.cache_dir), 'print_image_paths': {},
               'option_sources': {'card': {'card_id': 'card', 'display_name': 'Example Card',
                                            'cache_path': str(self.source)}}}
        web.JOBS[job_id] = job
        self.addCleanup(web.JOBS.pop, job_id, None)
        client = unittest.mock.Mock()
        client.upscaler = self.cache
        with patch.object(web.core, 'ScryfallClient', return_value=client), \
                patch.object(self.cache, 'ensure_batch', side_effect=UpscaleError('GPU failed')):
            with self.assertRaisesRegex(UpscaleError, 'Example Card'):
                web.prepare_selected({'job_id': job_id, 'print_items': [{'preference_id': 'card'}]})
        self.assertEqual(job['print_image_paths'], {})

    def test_print_export_rejects_original_and_blank_upscale(self):
        import mtg_art_picker_web as web
        job = {'cache_dir': str(self.cache.cache_dir),
               'option_sources': {'card': {'display_name': 'Example Card', 'cache_path': str(self.source)}},
               'print_image_paths': {'card': str(self.source)}}
        payload = {'print_items': [{'preference_id': 'card'}]}
        with self.assertRaisesRegex(ValueError, 'valid AI upscale required'):
            web.selected_print_items(payload, job)
        self.record_output((0, 0, 0, 0))
        job['print_image_paths']['card'] = str(self.output)
        with self.assertRaisesRegex(ValueError, 'valid AI upscale required'):
            web.selected_print_items(payload, job)
        self.record_output((80, 120, 160, 255))
        self.assertEqual(web.selected_print_items(payload, job)[0]['source'], self.output)


if __name__ == "__main__":
    unittest.main()
