"""The CDN bucket storage never skips a changed static file."""

from unittest import mock

from django.test import SimpleTestCase, override_settings

from npl.storage import StaticS3Storage
from npl.templatetags.npl_tags import static_version


class StaticStorageTests(SimpleTestCase):
    def test_modified_time_is_never_reported_so_collectstatic_copies(self):
        storage = StaticS3Storage(bucket_name="test-bucket")
        with self.assertRaises(NotImplementedError):
            storage.get_modified_time("css/npl.css")

    def test_delete_does_not_remove_the_live_object(self):
        storage = StaticS3Storage(bucket_name="test-bucket")
        with mock.patch.object(StaticS3Storage, "bucket", new_callable=mock.PropertyMock) as bucket:
            storage.delete("css/npl.css")
        bucket.assert_not_called()

    def test_stylesheet_link_carries_a_content_hash(self):
        version = static_version("css/npl.css")
        self.assertRegex(version, r"^[0-9a-f]{10}$")
