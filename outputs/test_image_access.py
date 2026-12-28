import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

import mtg_art_picker_web as web


class ImageAccessTests(unittest.TestCase):
    def test_failed_download_identifies_card_and_recovery_without_upscaling(self):
        errors = [
            (urllib.error.HTTPError('https://cards.scryfall.io/test', 403, 'Forbidden', {}, None), 'HTTP 403'),
            (urllib.error.URLError('offline'), 'Check your connection'),
        ]
        with tempfile.TemporaryDirectory() as directory:
            web.JOBS['access-test'] = {
                'cache_dir': directory,
                'option_sources': {'test': {
                    'card_id': 'test', 'display_name': 'Fastbond', 'set_code': 'leb',
                    'collector_number': '193', 'png_url': 'https://cards.scryfall.io/test',
                    'cache_path': str(Path(directory) / 'missing.png'),
                }},
            }
            try:
                for error, message in errors:
                    with self.subTest(message=message):
                        client = Mock()
                        client._download_png.side_effect = error
                        with patch.object(web.core, 'ScryfallClient', return_value=client):
                            with self.assertRaisesRegex(ValueError, 'Fastbond.*' + message):
                                web.prepare_selected({'job_id': 'access-test', 'print_items': [{'preference_id': 'test'}]})
                        client.upscaler.ensure_batch.assert_not_called()
            finally:
                web.JOBS.pop('access-test', None)


    def test_thumbnail_endpoint_caches_timestamped_images_and_preserves_original(self):
        import io
        import urllib.parse
        from PIL import Image

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'image.png'
            Image.new('RGB', (976, 1360), (40, 90, 150)).save(source)
            stamp = source.stat().st_mtime_ns
            web.JOBS['thumbnail-test'] = {'image_paths': {'art': str(source)}}
            handler = object.__new__(web.Handler)
            handler.send_bytes = Mock()
            try:
                query = urllib.parse.urlparse(f'/api/image?job=thumbnail-test&id=art&thumbnail=1&mtime={stamp}')
                handler.send_image(query)
                data, mime, headers = handler.send_bytes.call_args.args
                self.assertEqual(headers['Cache-Control'], 'private, max-age=86400')
                self.assertEqual(mime, 'image/png')
                with Image.open(io.BytesIO(data)) as image:
                    self.assertEqual(image.size, (488, 680))
                handler.send_image(urllib.parse.urlparse('/api/image?job=thumbnail-test&id=art'))
                data, _, headers = handler.send_bytes.call_args.args
                self.assertEqual(data, source.read_bytes())
                self.assertEqual(headers['Cache-Control'], 'no-store')
            finally:
                web.JOBS.pop('thumbnail-test', None)
                web.build_thumbnail_image.cache_clear()
                web.build_preview_image.cache_clear()
