import json
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_json(base_url, route, token, payload, *, timeout=12):
    base = urlsplit(base_url)
    local = base.hostname in {"127.0.0.1", "::1", "localhost"}
    if (not base.hostname or base.username is not None or base.query or base.fragment
            or (base.scheme != "https" and not (local and base.scheme == "http"))):
        raise ValueError("连接地址须使用 HTTPS，本地测试可使用回环 HTTP")
    request = Request(base_url.rstrip("/") + route, json.dumps(payload, ensure_ascii=False).encode(),
                      {"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                      method="POST")
    with build_opener(NoRedirect).open(request, timeout=timeout) as response:
        raw = response.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("集成响应超过大小限制")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("集成响应不是 JSON 对象")
    return result
