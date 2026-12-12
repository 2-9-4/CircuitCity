import httpx
import pytest

from circuitcity.parts.downloads import DownloadCache, DownloadBlocked

URL = "https://example.com/a.pdf"


class Stream(httpx.SyncByteStream):
    def __init__(self, chunks, fail=False):
        self.chunks = chunks
        self.fail = fail

    def __iter__(self):
        yield from self.chunks
        if self.fail:
            raise httpx.ReadError("interrupted")


def test_offline_cache_and_resume(tmp_path):
    now = [100000.0]
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, headers={"ETag": '"v1"', "Content-Length": "10"},
                                  stream=Stream([b"%PDF-"], fail=True))
        assert request.headers["Range"] == "bytes=5-"
        assert request.headers["If-Range"] == '"v1"'
        return httpx.Response(206, headers={"ETag": '"v1"', "Content-Range": "bytes 5-9/10"},
                              stream=Stream([b"12345"]))

    def reopen():
        return DownloadCache(tmp_path, allowed_hosts=("example.com",), clock=lambda: now[0],
                             transport=httpx.MockTransport(handler))

    with pytest.raises(DownloadBlocked, match="OFFLINE_CACHE_MISS"):
        reopen().fetch(URL)
    with pytest.raises(DownloadBlocked, match="TRANSFER_INTERRUPTED"):
        reopen().fetch(URL, allow_network=True)
    with pytest.raises(DownloadBlocked, match="PERSISTENT_COOLDOWN"):
        reopen().fetch(URL, allow_network=True)
    assert len(calls) == 1
    now[0] += 3601
    assert reopen().fetch(URL, allow_network=True) == b"%PDF-12345"
    assert reopen().fetch(URL) == b"%PDF-12345"
    assert len(calls) == 2


@pytest.mark.parametrize("status", [403, 429])
def test_shared_persistent_stop(tmp_path, status):
    calls = []
    now = [100000.0]

    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Retry-After": "172800"})

    def cache():
        return DownloadCache(tmp_path, allowed_hosts=("example.com", "other.example"),
                             clock=lambda: now[0], transport=httpx.MockTransport(handler))

    with pytest.raises(DownloadBlocked, match=f"HTTP_{status}_STOP"):
        cache().fetch(URL, allow_network=True)
    now[0] += 86401
    with pytest.raises(DownloadBlocked, match="PERSISTENT_COOLDOWN"):
        cache().fetch("https://other.example/b.pdf", allow_network=True)
    assert len(calls) == 1


def test_interval_daily_limit_and_redirect(tmp_path):
    calls = []
    now = [100000.0]

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://other.example/test"})

    cache = DownloadCache(tmp_path, allowed_hosts=("example.com",),
                          clock=lambda: now[0], transport=httpx.MockTransport(handler))
    with pytest.raises(DownloadBlocked, match="URL_NOT_ALLOWED"):
        cache.fetch("https://other.example/a", allow_network=True)
    for i in range(20):
        with pytest.raises(DownloadBlocked, match="HTTP_302_STOP"):
            cache.fetch(f"https://example.com/{i}", allow_network=True)
        with pytest.raises(DownloadBlocked, match="REQUEST_INTERVAL"):
            cache.fetch(URL, allow_network=True)
        now[0] += 31
    with pytest.raises(DownloadBlocked, match="DAILY_REQUEST_LIMIT"):
        cache.fetch(URL, allow_network=True)
    assert len(calls) == 20


def test_parse_failure_reuses_raw_across_parts(tmp_path):
    from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, stream=Stream([b"%PDF-1.4 test"]))

    downloads = DownloadCache(tmp_path, allowed_hosts=("example.com",),
                              transport=httpx.MockTransport(handler))
    source = Source("Example", URL, "datasheet")

    def broken(_):
        raise ValueError("parser failed")

    cache = EvidenceCache(tmp_path, extractor=broken)
    assert cache.acquire(PartIdentity("Example", "A"), source,
                         fetch=lambda url: downloads.fetch(url, allow_network=True)) is None
    cache = EvidenceCache(tmp_path, extractor=lambda _: ["Ordering A B"])
    sid = cache.acquire(PartIdentity("Example", "B"), source, fetch=downloads.fetch)
    assert sid
    assert cache.acquire(PartIdentity("Example", "A"), source, fetch=downloads.fetch) == sid
    assert len(calls) == 1
    next(downloads.root.glob("*.complete")).write_bytes(b"%PDF-1.4 bad!")
    with pytest.raises(DownloadBlocked, match="BAD_CACHED_RESPONSE"):
        downloads.fetch(URL, allow_network=True)
    assert len(calls) == 1


def test_negative_response_cached_across_restart(tmp_path):
    now = [100000.0]
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(404)

    def cache():
        return DownloadCache(tmp_path, allowed_hosts=("example.com",),
                             clock=lambda: now[0], transport=httpx.MockTransport(handler))

    with pytest.raises(DownloadBlocked, match="HTTP_404_STOP"):
        cache().fetch(URL, allow_network=True)
    now[0] += 86401
    with pytest.raises(DownloadBlocked, match="CACHED_HTTP_FAILURE"):
        cache().fetch(URL, allow_network=True)
    assert len(calls) == 1
