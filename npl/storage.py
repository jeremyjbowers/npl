"""Static file storage for the DigitalOcean Spaces bucket behind the CDN."""

from storages.backends.s3 import S3Storage


class StaticS3Storage(S3Storage):
    """Upload every static file on every collectstatic.

    collectstatic skips a file when the bucket copy is newer than the local
    one. App Platform builds give source files an old timestamp, so the
    bucket's October 2026 npl.css always looked newer and was never
    replaced. Reporting no modified time makes collectstatic copy each file.

    delete() is a no-op so collectstatic overwrites each object in place
    instead of deleting it first; a request in between would otherwise get
    a 404 that the CDN could cache. A file removed from the repo stays in
    the bucket, which is harmless.
    """

    def get_modified_time(self, name):
        raise NotImplementedError("Always upload static files.")

    def delete(self, name):
        return None
