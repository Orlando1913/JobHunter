from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


TRACKING_PARAMETERS = {
    "fbclid",
    "gclid",
    "ref",
    "source",
}


def canonicalize_job_url(url: str) -> str:
    value = (url or "").strip()
    if not value:
        return ""

    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return value

    query = [
        (key, item)
        for key, item in parse_qsl(parts.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_")
        and key.casefold() not in TRACKING_PARAMETERS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((
        parts.scheme.casefold(),
        parts.netloc.casefold(),
        path,
        urlencode(query, doseq=True),
        "",
    ))
