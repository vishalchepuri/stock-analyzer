"""The internet side: fetch a job post from a link, and search for new jobs.

It knows nothing about MCP or LLMs. Like ticket_api.py in the course, it has two errors:

    WebRefused - the site answered, and the answer is no (bad link, 404, blocked, not a job page)
    WebDown    - there was no proper answer (timeout, connection error, 5xx)

Sources (JOB_SOURCE):
    live (default)  real web pages, and the free Remotive API for search (remote jobs, no key)
    fake            built-in sample job posts, no network (tests and offline demos)

JOB_SOURCE_FAILS=N makes the next N calls fail with WebDown, to show a failure in the video.

Safety: only http and https links, no user:password in links, and never a private or local
address (127.0.0.1, 192.168.x.x, cloud metadata ...), also not after a redirect. Pages are
read up to 2 MB.
"""

from __future__ import annotations

import html
import ipaddress
import json
import logging
import os
import re
import socket
import threading
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx2

log = logging.getLogger("job_web")

MAX_BYTES = 2_000_000
TIMEOUT = float(os.environ.get("JOB_WEB_TIMEOUT", "15"))
USER_AGENT = "Mozilla/5.0 (compatible; job-tracker-mcp/1.0; personal job search assistant)"
SEARCH_URL = "https://remotive.com/api/remote-jobs"
TRACKING_PARAMS = re.compile(r"^(utm_.*|ref|refid|trk|trackingid|gclid|fbclid|src|source)$", re.I)

transport: httpx2.BaseTransport | None = None  # tests put a MockTransport here


class WebRefused(Exception):
    """The site answered, and the answer is no."""


class WebDown(Exception):
    """No proper answer. We do not know what is on the page."""


fail_next = int(os.environ.get("JOB_SOURCE_FAILS", "0"))
_fail_lock = threading.Lock()


def _maybe_fail() -> None:
    global fail_next
    with _fail_lock:
        if fail_next > 0:
            fail_next -= 1
            raise WebDown("simulated outage (JOB_SOURCE_FAILS)")


def source_name() -> str:
    return os.environ.get("JOB_SOURCE", "live").strip().lower() or "live"


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------
def normalize_url(url: str) -> str:
    """Same job, same key: lower-case host, no #fragment, no tracking parameters, no trailing slash."""
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING_PARAMS.match(k)])
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def resolve(host: str) -> list[str]:
    """All addresses of a host name. Tests replace this so they need no DNS."""
    try:
        return [info[4][0] for info in socket.getaddrinfo(host, None)]
    except socket.gaierror as e:
        raise WebRefused(f"the site {host} could not be found (check the link; if it is right, the internet connection may be down)") from e


def check_url(url: str) -> str:
    """Refuse links that are not a normal public web page."""
    url = url.strip()
    while url and (url[0] in "<\"'(" or url[-1] in ">\"'.,;:!)"):  # links pasted inside a sentence
        url = url[1:] if url[0] in "<\"'(" else url[:-1]
    try:
        parts = urlsplit(url)
    except ValueError as e:
        raise WebRefused("this is not a valid link") from e
    if parts.scheme not in ("http", "https"):
        raise WebRefused("only http and https links are allowed")
    if not parts.hostname:
        raise WebRefused("the link has no site name")
    if parts.username or parts.password:
        raise WebRefused("links with a user name or password in them are not allowed")
    host = parts.hostname.lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise WebRefused("local addresses are not allowed")
    try:
        literal = [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        literal = None
    if literal is not None or source_name() != "fake":
        for ip in literal or [ipaddress.ip_address(a.split("%")[0]) for a in resolve(host)]:
            if not ip.is_global or ip.is_multicast:
                raise WebRefused("this link points to a private or local network address, which is not allowed")
    return url


# ---------------------------------------------------------------------------
# Fetch and read a job post
# ---------------------------------------------------------------------------
def fetch_job(url: str) -> dict:
    """Fetch one job post and return {"url", "title", "company", "location", "description", "posted", "valid_through", "expired"}."""
    url = check_url(url)
    _maybe_fail()
    if source_name() == "fake":
        return _fake_fetch(url)
    page, final_url, content_type = _download(url)
    if "pdf" in content_type:
        raise WebRefused("the link is a PDF, not a web page")
    if not any(kind in content_type for kind in ("html", "text", "json", "xml")) and content_type:
        raise WebRefused(f"the link is not a web page ({content_type})")
    job = parse_job(page, final_url)
    if len(job["description"]) < 300:
        raise WebRefused(
            "the page has almost no job text; it probably needs JavaScript or a login (LinkedIn and Naukri often do this)"
        )
    return job


def _download(url: str) -> tuple[str, str, str]:
    """GET with our own redirect loop, so every hop is checked against private addresses."""
    with httpx2.Client(transport=transport, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"}) as client:
        for _hop in range(6):
            try:
                with client.stream("GET", url, follow_redirects=False) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise WebRefused("the site sent a redirect with no address")
                        url = check_url(urljoin(url, location))
                        continue
                    _check_status(response.status_code)
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise WebRefused("the page is larger than 2 MB")
                    encoding = response.encoding or "utf-8"
                    return body.decode(encoding, errors="replace"), url, response.headers.get("content-type", "").lower()
            except httpx2.TimeoutException as e:
                raise WebDown(f"no answer within {TIMEOUT:.0f} seconds") from e
            except httpx2.TransportError as e:
                raise WebDown(f"{type(e).__name__}: {e}") from e
        raise WebRefused("too many redirects")


def _check_status(status: int) -> None:
    if status in (404, 410):
        raise WebRefused(f"the page does not exist (HTTP {status}); the job may have been removed")
    if status in (401, 403, 429, 999):
        raise WebRefused(f"the site refused automated access (HTTP {status})")
    if status >= 500:
        raise WebDown(f"the site has a problem (HTTP {status})")
    if status >= 400:
        raise WebRefused(f"the site answered HTTP {status}")


class _TextParser(HTMLParser):
    """Visible text of a page, without scripts, styles, menus and footers."""

    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "svg", "form", "button", "iframe"}
    BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "section", "article", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self.in_title = False
        self.meta: dict[str, str] = {}
        self.ld_json: list[str] = []
        self.in_ld = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and (attrs.get("type") or "").lower() == "application/ld+json":
            self.in_ld = True
            self.ld_json.append("")
        if tag in self.SKIP:
            self.skip += 1
        if tag == "title":
            self.in_title = True
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key and attrs.get("content"):
                self.meta[key] = attrs["content"]
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "script" and self.in_ld:
            self.in_ld = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self.in_title = False
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_ld:
            self.ld_json[-1] += data
        elif self.in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)

    def text(self) -> str:
        joined = "".join(self.parts)
        lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in joined.splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(markup: str) -> str:
    parser = _TextParser()
    parser.feed(markup)
    return parser.text()


def _find_job_posting(node):
    if isinstance(node, list):
        for item in node:
            found = _find_job_posting(item)
            if found:
                return found
    elif isinstance(node, dict):
        kind = node.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            return node
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                found = _find_job_posting(node[key])
                if found:
                    return found
    return None


def _place(posting: dict) -> str:
    places = posting.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    names = []
    for place in places:
        address = (place or {}).get("address") or {}
        if isinstance(address, str):
            names.append(address)
            continue
        bits = [address.get("addressLocality"), address.get("addressRegion"), address.get("addressCountry")]
        bits = [b.get("name") if isinstance(b, dict) else b for b in bits]
        names.append(", ".join(b for b in bits if b))
    if posting.get("jobLocationType") == "TELECOMMUTE":
        names.append("Remote")
    return "; ".join(n for n in names if n)


def _date(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return value[:10] if re.match(r"\d{4}-\d{2}-\d{2}", value) else None


def parse_job(markup: str, url: str) -> dict:
    """Read a job page. Prefer the JobPosting data that most job sites embed; fall back to the page text."""
    parser = _TextParser()
    parser.feed(markup)
    posting = None
    for block in parser.ld_json:
        try:
            posting = _find_job_posting(json.loads(block))
        except json.JSONDecodeError:
            continue
        if posting:
            break

    if posting:
        org = posting.get("hiringOrganization") or {}
        company = org.get("name") if isinstance(org, dict) else str(org)
        description = html_to_text(html.unescape(str(posting.get("description") or "")))
        title = str(posting.get("title") or "")
        location = _place(posting)
        posted, valid = _date(posting.get("datePosted")), _date(posting.get("validThrough"))
    else:
        company = parser.meta.get("og:site_name", "")
        description = parser.text()
        title = parser.meta.get("og:title") or parser.title
        location, posted, valid = "", None, None

    expired = bool(valid and valid < date.today().isoformat())
    return {
        "url": url,
        "title": re.sub(r"\s+", " ", title).strip()[:200] or "Untitled job",
        "company": re.sub(r"\s+", " ", company or "").strip()[:120] or urlsplit(url).hostname or "",
        "location": location[:200],
        "description": description[:20000],
        "posted": posted,
        "valid_through": valid,
        "expired": expired,
    }


# ---------------------------------------------------------------------------
# Search for new jobs (Remotive: free, no key, remote jobs only)
# ---------------------------------------------------------------------------
def search_jobs(query: str, limit: int = 5) -> list[dict]:
    _maybe_fail()
    if source_name() == "fake":
        return _fake_search(query, limit)
    try:
        with httpx2.Client(transport=transport, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}) as client:
            response = client.get(SEARCH_URL, params={"search": query, "limit": max(limit * 3, 10)})
    except httpx2.TimeoutException as e:
        raise WebDown(f"no answer within {TIMEOUT:.0f} seconds") from e
    except httpx2.TransportError as e:
        raise WebDown(f"{type(e).__name__}: {e}") from e
    _check_status(response.status_code)
    try:
        jobs = response.json().get("jobs", [])
    except (ValueError, AttributeError) as e:
        raise WebDown("the job search answered with something that is not JSON") from e
    results = []
    for job in jobs[:limit]:
        results.append(
            {
                "title": job.get("title", ""),
                "company": job.get("company_name", ""),
                "location": job.get("candidate_required_location") or "Remote",
                "url": job.get("url", ""),
                "posted": _date(job.get("publication_date")),
                "tags": [str(t) for t in (job.get("tags") or [])][:10],
            }
        )
    return results


# ---------------------------------------------------------------------------
# Fake source: sample job posts, no network
# ---------------------------------------------------------------------------
FAKE_JOBS = {
    "https://jobs.example.com/aws-developer-bengaluru": {
        "title": "AWS Developer (Serverless)",
        "company": "Example Cloud Pvt Ltd",
        "location": "Bengaluru, India (Hybrid)",
        "posted": "2026-12-20",
        "valid_through": "2027-02-28",
        "description": (
            "We are looking for an AWS Developer with 2+ years of experience building serverless applications.\n"
            "Requirements: Python, AWS Lambda, API Gateway, DynamoDB, S3, CloudFormation or Terraform, Git, REST APIs.\n"
            "Nice to have: Docker, CI/CD with GitHub Actions, CloudWatch monitoring, AWS Developer Associate certification.\n"
            "You will design event-driven services, write unit tests, and work with the product team in agile sprints."
        ),
    },
    "https://jobs.example.com/backend-java-hyderabad": {
        "title": "Backend Engineer, Java",
        "company": "Sample Fintech Ltd",
        "location": "Hyderabad, India",
        "posted": "2026-12-10",
        "valid_through": "2027-01-31",
        "description": (
            "Backend engineer with 3+ years of experience. Requirements: Java, Spring Boot, Microservices, Kafka, "
            "PostgreSQL, Kubernetes, Docker, AWS. Nice to have: Redis, gRPC. You will build payment APIs with high "
            "availability and write clean, tested code. Strong SQL and system design skills are a must."
        ),
    },
    "https://jobs.example.com/genai-engineer-remote": {
        "title": "GenAI Engineer",
        "company": "Demo AI Labs",
        "location": "Remote (India)",
        "posted": "2026-12-27",
        "valid_through": "2027-03-15",
        "description": (
            "Build LLM agents and RAG pipelines. Requirements: Python, LLM APIs (OpenAI, Gemini or Claude), "
            "MCP servers, vector databases, FastAPI, prompt engineering, evaluation. Nice to have: AWS Bedrock, "
            "LangChain, Docker. 1+ years of experience with generative AI in production."
        ),
    },
    "https://jobs.example.com/old-react-role": {
        "title": "React Developer",
        "company": "Old Postings Co",
        "location": "Pune, India",
        "posted": "2026-06-01",
        "valid_through": "2026-07-01",
        "description": (
            "React developer with 2+ years of experience. Requirements: JavaScript, TypeScript, React, Redux, HTML, "
            "CSS, REST APIs, Jest. This posting closed in July 2026 and stays here to show an expired job."
        ),
    },
}


def _fake_fetch(url: str) -> dict:
    key = normalize_url(url)
    job = FAKE_JOBS.get(key)
    if job is None:
        raise WebRefused("the page does not exist (HTTP 404); the job may have been removed")
    expired = job["valid_through"] < date.today().isoformat()
    return {"url": key, **job, "expired": expired}


def _fake_search(query: str, limit: int) -> list[dict]:
    words = [w for w in query.lower().split() if len(w) > 1]
    found = []
    for url, job in FAKE_JOBS.items():
        text = f"{job['title']} {job['description']}".lower()
        if job["valid_through"] >= date.today().isoformat() and any(w in text for w in words):
            found.append({"title": job["title"], "company": job["company"], "location": job["location"],
                          "url": url, "posted": job["posted"], "tags": []})
    return found[:limit]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
