"""上网查：搜索 + 抓页面正文（D62）。

为什么要它：模型遇到没见过的文件格式、想找现成的工具或库，得能像人一样
先查再说，而不是凭训练时的印象编一个库名出来。

边界：
- 只允许 http/https；不跟到内网地址（避免被诱导去扫家里的路由器）；
- 超时、限制响应大小，失败降级成一句话，不抛 500；
- 搜索结果不缓存太久，避免同一句话反复请求。
"""
import html as html_lib
import ipaddress
import re
import socket
import time
from urllib.parse import quote, urlparse

import requests

TIMEOUT_SECONDS = 15
MAX_BYTES = 1024 * 1024
MAX_TEXT_CHARS = 6000
CACHE_SECONDS = 600

_search_cache = {}
_fetch_cache = {}

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


class WebError(RuntimeError):
    """上网失败；消息直接给用户看。"""


def _proxies():
    """上网走哪个代理：只认 WEB_PROXY，空着就直连。

    刻意不继承 LLM_PROXY：那是用户自己机器的代理，不该变成小马的依赖。
    地址写成 `127.0.0.1:10808` 也认；设 WEB_PROXY=none 强制直连。
    """
    from config import WEB_PROXY

    value = str(WEB_PROXY or "").strip()
    if not value or value.lower() in ("none", "off", "0", "direct"):
        return None
    if "://" not in value:
        value = "http://" + value
    return {"http": value, "https": value}


def proxies():
    """给别的适配器复用同一套代理口径（官方文档也走 WEB_PROXY）。"""
    return _proxies()


def _is_private_host(host):
    """内网/环回地址不抓：提示词注入不该能把家里网络扫一遍。"""
    try:
        info = ipaddress.ip_address(host)
    except ValueError:
        return False
    return info.is_private or info.is_loopback or info.is_link_local


def is_public_url(url):
    """公网 http(s) 才返回真：内网字面量、以及解析到内网的域名都算不公网。

    查 DNS 是为了挡住「域名看着像官网、其实指向 192.168.x」这种绕法；
    解析不出来时不拦（交给 requests 报错），否则 DNS 抖一下就把正常链接拒了。
    """
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname
    if _is_private_host(host):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True
    return not any(_is_private_host(info[4][0]) for info in infos)


def _strip_html(html):
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", html)
    text = re.sub(r"<[^>]+>", "", html)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _decode(raw, response):
    """把页面字节解成文字：Content-Type → UTF-8 → GB18030 依次试。

    requests 在响应头没写 charset 时会把 `response.encoding` 默认成 ISO-8859-1，
    gov.cn 这类中文站立刻变成「å½å¡é¢」；而 GBK 老站又必须按 gb18030 解。
    两头都踩过，所以这里显式试，不直接用 `response.text`。
    """
    declared = ""
    match = re.search(
        r"charset=([\w-]+)", response.headers.get("Content-Type", ""), re.I
    )
    if match:
        declared = match.group(1).strip().lower()

    candidates = []
    if declared and declared not in ("iso-8859-1", "latin-1"):
        candidates.append(declared)
    candidates += ["utf-8", "gb18030"]
    for encoding in candidates:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def fetch(url, max_chars=MAX_TEXT_CHARS):
    """抓一个页面，返回去掉标签的正文。"""
    url = str(url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise WebError("只支持 http/https 地址")
    if _is_private_host(parsed.hostname):
        raise WebError("内网地址不抓")

    cached = _fetch_cache.get(url)
    if cached and time.time() - cached[0] < CACHE_SECONDS:
        return cached[1]

    try:
        response = requests.get(
            url, headers=_HEADERS, timeout=TIMEOUT_SECONDS, stream=True,
            allow_redirects=True, proxies=_proxies(),
        )
    except requests.RequestException as exc:
        raise WebError("抓取失败：%s" % str(exc)[:160])

    if response.status_code >= 400:
        raise WebError("对方返回 %d，打不开这个地址" % response.status_code)
    content_type = response.headers.get("Content-Type", "")
    chunks = []
    total = 0
    try:
        for chunk in response.iter_content(65536):
            chunks.append(chunk)
            total += len(chunk)
            if total >= MAX_BYTES:
                break
    finally:
        response.close()
    raw = b"".join(chunks)
    text = _decode(raw, response)
    if "html" in content_type.lower() or "<html" in text[:500].lower():
        text = _strip_html(text)
    text = text.strip()
    if not text:
        text = "（页面没有可读正文）"
    if len(text) > max_chars:
        text = text[:max_chars] + "\n…（已截断）"
    _fetch_cache[url] = (time.time(), text)
    return text


def _search_bing(query, n):
    """必应中国站：国内直连可用，结果页结构稳定。"""
    url = "https://cn.bing.com/search?q=" + quote(query) + "&setlang=zh-CN"
    try:
        response = requests.get(
            url, headers=_HEADERS, timeout=TIMEOUT_SECONDS, proxies=_proxies()
        )
    except requests.RequestException as exc:
        raise WebError("搜索失败：%s" % str(exc)[:160])
    if response.status_code >= 400:
        raise WebError("搜索服务返回 %d" % response.status_code)

    results = []
    for block in re.findall(r'<li class="b_algo".*?</li>', response.text, re.S):
        match = re.search(
            r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S
        )
        if not match:
            continue
        snippet_match = re.search(
            r'<p[^>]*class="[^"]*b_lineclamp[^"]*"[^>]*>(.*?)</p>', block, re.S
        ) or re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        results.append({
            "title": _strip_html(match.group(2)),
            "url": match.group(1),
            "snippet": _strip_html(snippet_match.group(1)) if snippet_match else "",
        })
        if len(results) >= n:
            break
    return results


def _search_baidu(query, n):
    """百度：中文地方公告比必应全（必应常把 site: 和长查询吞掉）。

    结果是 baidu.com/link 跳转地址，web_fetch 会跟到原站；标题够选哪条，
    摘要拿不到就留空，不拿推广位凑数。
    """
    url = "https://www.baidu.com/s?wd=" + quote(query) + "&ie=utf-8&rn=%d" % n
    try:
        response = requests.get(
            url, headers=_HEADERS, timeout=TIMEOUT_SECONDS, proxies=_proxies()
        )
    except requests.RequestException as exc:
        raise WebError("搜索失败：%s" % str(exc)[:160])
    if response.status_code >= 400:
        raise WebError("搜索服务返回 %d" % response.status_code)
    # 百度被限流时会回一个 2KB 的「安全验证」壳，不是结果页。
    if len(response.text) < 10000:
        raise WebError("百度要安全验证")

    results = []
    seen = set()
    pattern = re.compile(
        r'<h3[^>]*class="[^"]*t[^"]*"[^>]*>(.*?)</h3>', re.S
    )
    for match in pattern.finditer(response.text):
        title_html = match.group(1)
        href = re.search(r'href="([^"]+)"', title_html)
        if not href or href.group(1).startswith("javascript:"):
            continue
        title = _strip_html(title_html)
        if not title or title in seen:
            continue
        seen.add(title)
        snippet_match = re.search(
            r'class="[^"]*c-abstract[^"]*"[^>]*>(.*?)</div>',
            response.text[match.end():match.end() + 2000], re.S,
        )
        results.append({
            "title": title,
            "url": href.group(1),
            "snippet": _strip_html(snippet_match.group(1)) if snippet_match else "",
        })
        if len(results) >= n:
            break
    return results


def _search_google(query, n):
    """Google 可编程搜索（Custom Search JSON API）。

    Google 的网页版现在只回 JS 壳，服务器上抓不到结果；要接 Google 只能走
    官方 API。没配 key/cx 就返回空，由上层继续换引擎，不拖慢普通搜索。
    """
    try:
        from config import GOOGLE_SEARCH_CX, GOOGLE_SEARCH_KEY
    except ImportError:
        return []
    key = str(GOOGLE_SEARCH_KEY or "").strip()
    cx = str(GOOGLE_SEARCH_CX or "").strip()
    if not key or not cx:
        return []

    try:
        response = requests.get(
            "https://www.googleapis.com/customsearch/v1",
            params={"key": key, "cx": cx, "q": query, "num": n, "hl": "zh-CN"},
            headers=_HEADERS, timeout=min(TIMEOUT_SECONDS, 10), proxies=_proxies(),
        )
    except requests.RequestException as exc:
        raise WebError("搜索失败：%s" % str(exc)[:160])
    if response.status_code >= 400:
        raise WebError("搜索服务返回 %d" % response.status_code)
    try:
        data = response.json()
    except ValueError:
        raise WebError("Google 搜索结果不是 JSON")

    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("link") or ""),
            "snippet": str(item.get("snippet") or ""),
        }
        for item in (data.get("items") or [])[:n]
        if item.get("link")
    ]


def _search_ddg(query, n):
    """DuckDuckGo 的免密钥 HTML 版；被限流时返回空，由上层换引擎。"""
    url = "https://html.duckduckgo.com/html/?q=" + quote(query)
    try:
        response = requests.get(
            url, headers=_HEADERS, timeout=TIMEOUT_SECONDS, proxies=_proxies()
        )
    except requests.RequestException as exc:
        raise WebError("搜索失败：%s" % str(exc)[:160])
    if response.status_code >= 400:
        raise WebError("搜索服务返回 %d" % response.status_code)

    results = []
    pattern = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)',
        re.S,
    )
    for match in pattern.finditer(response.text):
        href, title_html, rest = match.group(1), match.group(2), match.group(3)
        snippet_match = re.search(
            r'class="result__snippet"[^>]*>(.*?)</a>', rest, re.S
        )
        results.append({
            "title": _strip_html(title_html),
            "url": href,
            "snippet": _strip_html(snippet_match.group(1)) if snippet_match else "",
        })
        if len(results) >= n:
            break
    return results


def search(query, n=5):
    """搜网页，返回 [{title, url, snippet}]。

    先必应（国内可直连）；配了 Google CSE 就再试 Google；然后百度（中文
    地方公告更全）；最后 DuckDuckGo。都拿不到就如实报错，不要编一个
    「网上说……」出来。
    """
    query = str(query or "").strip()
    if not query:
        raise WebError("没有要搜的内容")
    n = max(1, min(int(n or 5), 10))

    cached = _search_cache.get(query)
    if cached and time.time() - cached[0] < CACHE_SECONDS:
        return cached[1][:n]

    results = []
    last_error = None
    for engine in (_search_bing, _search_google, _search_baidu, _search_ddg):
        try:
            results = engine(query, n)
        except WebError as exc:
            last_error = exc
            continue
        if results:
            break
    if not results:
        raise WebError(str(last_error) if last_error else "没搜到结果")
    _search_cache[query] = (time.time(), results)
    return results


def format_results(results):
    """给模型看的搜索结果；只给事实，不下结论。"""
    lines = []
    for index, item in enumerate(results, 1):
        lines.append("%d. %s\n   %s" % (index, item["title"], item["url"]))
        if item.get("snippet"):
            lines.append("   %s" % item["snippet"])
    return "\n".join(lines)
