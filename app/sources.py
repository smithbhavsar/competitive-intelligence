"""Resolve demo inputs to curated public URLs. Never fetch a caller-provided URL."""

import ipaddress
import json
import re
import socket
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SITES = json.loads(Path(__file__).with_name("sites.json").read_text())
AGENT = "CompetitiveResearchDemo/1.0"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=90)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Company(Strict):
    name: Text
    website: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_site(self):
        if any(ord(ch) < 32 for ch in self.name):
            raise ValueError("Use a single line for the company name.")
        if not self.website:
            if not self.description:
                raise ValueError("Supply a website or description.")
            return self
        for host, site in SITES.items():
            if self.website.lower() in (f"https://{host}", f"https://{host}/"):
                if self.name.casefold() != site["name"].casefold():
                    raise ValueError("Use the matching company name in GET /research/sites.")
                self.name = site["name"]
                self.website = "https://" + host
                return self
        raise ValueError("Use an approved HTTPS origin from GET /research/sites.")


class AnalysisInput(Strict):
    company: Company
    competitors: list[Company] = Field(min_length=2, max_length=2)
    priorities: list[Text] = Field(default_factory=list, max_length=6)
    recipient: str = Field(
        max_length=254, pattern=r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)+$"
    )

    @model_validator(mode="after")
    def check_group(self):
        if any(not c.website for c in self.competitors):
            raise ValueError("Each competitor needs an approved website.")
        if len({c.name.casefold() for c in [self.company, *self.competitors]}) != 3:
            raise ValueError("Select three distinct companies.")
        return self


def mailbox(email):
    name, host = email.lower().split("@")
    if host in ("gmail.com", "googlemail.com"):
        return name.split("+")[0].replace(".", "") + "@gmail.com"
    return email.lower()


def public_host(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return bool(addresses) and all(ipaddress.ip_address(a[4][0]).is_global for a in addresses)


def permission(origin):
    """Fail closed on robots errors or unsupported restrictions."""
    host = urlsplit(origin).hostname
    if host not in SITES or origin != "https://" + host:
        return None
    try:
        if not public_host(host):
            return None
        with httpx.stream(
            "GET",
            origin + "/robots.txt",
            timeout=5,
            follow_redirects=False,
            headers={"User-Agent": AGENT},
            trust_env=False,
        ) as response:
            if response.status_code in (404, 410):
                rules = ""
            elif response.status_code != 200:
                return None
            else:
                data = bytearray()
                for part in response.iter_bytes(chunk_size=16384):
                    data.extend(part)
                    if len(data) > 512000:
                        return None
                rules = data.decode("utf-8-sig", errors="replace")
        # A final /* denies the whole subtree. Convert it to the equivalent
        # literal prefix for RobotFileParser. Fail closed on other wildcards.
        rules = re.sub(r"(?im)^(disallow:[ \t]*/[^\s*#$]*/)\*[ \t]*(?=\r?$|#)", r"\1", rules)
        if re.search(
            r"(?im)^\s*disallow\s*:[^#\n]*[\*$]|^\s*content-signal:.*ai-input\s*=\s*no|<html", rules
        ):
            return None
        parser = RobotFileParser()
        parser.parse(rules.splitlines())
        if (parser.crawl_delay(AGENT) or 0) > 1 or parser.request_rate(AGENT):
            return None
        return parser
    except (OSError, httpx.HTTPError, ValueError):
        return None


def plan(request):
    pages = []
    for company in [request.company, *request.competitors]:
        if not company.website:
            continue
        rules = permission(company.website)
        for purpose, path in SITES[urlsplit(company.website).hostname]["pages"].items():
            url = company.website + path
            allowed = rules is not None and rules.can_fetch(AGENT, url)
            pages.append(
                {
                    "source_id": f"S{len(pages) + 1}",
                    "company": company.name,
                    "purpose": purpose,
                    "url": url,
                    "status": "pending"
                    if allowed
                    else "policy_unavailable"
                    if rules is None
                    else "robots_denied",
                }
            )
    return pages
