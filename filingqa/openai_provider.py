import http.client
import urllib.error
import urllib.request


class ProviderError(Exception):
    kind: str

    def __init__(self, kind: str, message: str = ""):
        super().__init__(message)
        self.kind = kind


class _ReturnHttpResponse(urllib.request.HTTPErrorProcessor):
    # Return all statuses before urllib dispatches redirects or other HTTP errors.
    def http_response(self, request, response):
        return response

    https_response = http_response


def post_json(
    url: str, headers: dict[str, str], body: bytes, timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_ReturnHttpResponse())
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise error.reason from None
        raise
    except http.client.HTTPException as error:
        raise OSError("no HTTP response") from error

    limit = 8 * 1024 * 1024
    with response:
        # One extra byte distinguishes a full-size body from an oversized stream.
        data = response.read(limit + 1)
        if len(data) > limit:
            raise OSError("response too large")
        return response.status, data
