"""Small URL helpers shared by the Cloudflare Worker and local tests."""


def request_path(absolute_url: str) -> str:
    """Extract the URL path from a Workers Request.url absolute URL."""
    without_query = absolute_url.split("?", 1)[0]
    tail = without_query.split("://", 1)[-1]
    path_tail = tail.partition("/")[2]
    return ("/" + path_tail).rstrip("/") or "/"
