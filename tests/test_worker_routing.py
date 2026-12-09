import unittest

from worker_utils import request_path


class WorkerRequestPathTests(unittest.TestCase):
    def test_root_url(self):
        self.assertEqual(request_path("https://example.workers.dev/"), "/")

    def test_root_url_without_trailing_slash(self):
        self.assertEqual(request_path("https://example.workers.dev"), "/")

    def test_smoke_path(self):
        self.assertEqual(request_path("https://example.workers.dev/smoke"), "/smoke")

    def test_query_string_is_not_part_of_path(self):
        self.assertEqual(
            request_path("https://example.workers.dev/smoke?debug=1"),
            "/smoke",
        )

    def test_trailing_slash_is_normalized(self):
        self.assertEqual(request_path("https://example.workers.dev/smoke/"), "/smoke")


if __name__ == "__main__":
    unittest.main()
