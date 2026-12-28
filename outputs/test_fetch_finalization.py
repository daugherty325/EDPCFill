import unittest
from pathlib import Path
from unittest.mock import patch

import mtg_art_picker as core
import mtg_art_picker_web as web


class FetchFinalizationTests(unittest.TestCase):
    def test_display_preparation_leaves_progress_lock_free_and_skips_pixel_validation(self):
        class Upscaler:
            def cached_paths_for_display(self, sources):
                acquired = web.JOBS_LOCK.acquire(blocking=False)
                if not acquired:
                    raise AssertionError("Progress polling is blocked during cache lookup")
                web.JOBS_LOCK.release()
                return {source: source for source in sources}

            def cached_path(self, source):
                raise AssertionError("Fetching should not validate every print image")

        class Client:
            upscaler = Upscaler()

            def fetch_options(self, name, callback, **kwargs):
                return [core.ArtOption(
                    card_id="card", oracle_id="oracle", display_name=name, printed_name=name,
                    set_code="tst", set_name="Test", collector_number="1", released_at="2020-01-01",
                    artist="Artist", png_url="", cache_path=Path("missing.png"),
                )]

        job_id = "finalization-regression"
        web.JOBS[job_id] = {"state": "running", "log": []}
        original_serializer = web.slot_to_json

        def serialize(*args):
            acquired = web.JOBS_LOCK.acquire(blocking=False)
            self.assertTrue(acquired, "Progress polling is blocked during serialization")
            web.JOBS_LOCK.release()
            return original_serializer(*args)

        try:
            with patch.object(web, "SELECT_FIRST_MODE", True), patch.object(web.core, "ScryfallClient", return_value=Client()), patch.object(web, "slot_to_json", side_effect=serialize):
                web.run_fetch_job(job_id, core.parse_deck_list("1 Fyndhorn Elves"), {"cache_dir": "."}, ordering={"use_saved_preferences": False})
            self.assertEqual(web.JOBS[job_id]["state"], "done", web.JOBS[job_id]["status"])
            self.assertEqual(web.JOBS[job_id]["done"], 1)
        finally:
            web.JOBS.pop(job_id, None)


if __name__ == "__main__":
    unittest.main()
