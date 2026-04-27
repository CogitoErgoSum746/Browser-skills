#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse, urlunparse


def _bootstrap_repo_venv() -> None:
    script_path = Path(__file__).resolve()
    repo_venv_root = script_path.parents[1] / ".venv"
    repo_venv_python = repo_venv_root / "bin" / "python"

    try:
        current_prefix = Path(sys.prefix).resolve()
    except FileNotFoundError:
        current_prefix = Path(sys.prefix)

    if repo_venv_python.exists() and current_prefix != repo_venv_root.resolve():
        os.execv(str(repo_venv_python), [str(repo_venv_python), str(script_path), *sys.argv[1:]])


_bootstrap_repo_venv()

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL 1.1.1+.*")

import requests
from bs4 import BeautifulSoup


BASE_URL = "https://www.linkedin.com"
SEARCH_URL = f"{BASE_URL}/jobs/search/"
DEFAULT_KEYWORDS = [
    "AI Engineer",
    "Software Engineer",
    "Software Developer",
    "Automation Engineer",
]
DEFAULT_LOCATION = "United States"
DEFAULT_OUTPUT = "linkedin_easy_apply_jobs.json"


class WorkflowError(RuntimeError):
    pass


@dataclass(frozen=True)
class SearchConfig:
    keywords: str
    location: str
    posted_within_seconds: int
    easy_apply_only: bool


def normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/145.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }
    )
    return session


def build_search_url(config: SearchConfig) -> str:
    params = {
        "keywords": config.keywords,
        "location": config.location,
        "f_TPR": f"r{config.posted_within_seconds}",
    }
    if config.easy_apply_only:
        params["f_AL"] = "true"

    return f"{SEARCH_URL}?{urlencode(params)}"


def clean_job_link(raw_link: str) -> str:
    parsed = urlparse(raw_link)
    path = parsed.path
    return urlunparse((parsed.scheme or "https", parsed.netloc or "www.linkedin.com", path, "", "", ""))


def extract_job_id(card) -> str | None:
    entity_urn = card.get("data-entity-urn", "")
    match = re.search(r"jobPosting:(\d+)", entity_urn)
    if match:
        return match.group(1)

    link = card.select_one("a.base-card__full-link")
    if not link:
        return None

    match = re.search(r"/jobs/view/.*?-(\d+)", link.get("href", ""))
    if match:
        return match.group(1)

    return None


def parse_result_card(card, *, query: str) -> dict[str, Any] | None:
    link = card.select_one("a.base-card__full-link")
    title = card.select_one(".base-search-card__title")
    company = card.select_one(".base-search-card__subtitle")
    location = card.select_one(".job-search-card__location")
    posted = card.select_one("time")

    if not link or not title or not company:
        return None

    href = link.get("href", "").strip()
    if not href:
        return None

    company_link = company.select_one("a")
    company_name = company_link.get_text(" ", strip=True) if company_link else company.get_text(" ", strip=True)
    posted_text = posted.get_text(" ", strip=True) if posted else ""
    posted_datetime = posted.get("datetime", "").strip() if posted else ""

    return {
        "job_id": extract_job_id(card),
        "title": normalize_spaces(title.get_text(" ", strip=True)),
        "company": normalize_spaces(company_name),
        "location": normalize_spaces(location.get_text(" ", strip=True) if location else ""),
        "posted_text": normalize_spaces(posted_text),
        "posted_date": posted_datetime,
        "link": clean_job_link(href),
        "easy_apply": True,
        "query": query,
    }


class LinkedInEasyApplyExtractor:
    def __init__(self, *, location: str = DEFAULT_LOCATION, posted_within_seconds: int = 86400) -> None:
        self.session = build_session()
        self.location = location
        self.posted_within_seconds = posted_within_seconds

    def fetch_search_page(self, query: str) -> str:
        config = SearchConfig(
            keywords=query,
            location=self.location,
            posted_within_seconds=self.posted_within_seconds,
            easy_apply_only=True,
        )
        url = build_search_url(config)
        response = self.session.get(url, timeout=60)
        response.raise_for_status()
        return response.text

    def parse_jobs(self, html_content: str, *, query: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html_content, "html.parser")
        cards = soup.select("ul.jobs-search__results-list li .base-search-card")
        jobs: list[dict[str, Any]] = []

        for card in cards:
            job = parse_result_card(card, query=query)
            if job:
                jobs.append(job)

        return jobs

    @staticmethod
    def dedupe_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []

        for job in jobs:
            key = job.get("job_id") or job.get("link") or json.dumps(job, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(job)

        return deduped


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract public LinkedIn jobs using the Easy Apply filter without logging in."
    )
    parser.add_argument(
        "--keywords",
        help="Comma-separated job search keywords. Defaults to AI Engineer, Software Engineer, Software Developer, Automation Engineer.",
    )
    parser.add_argument(
        "--location",
        default=DEFAULT_LOCATION,
        help=f"LinkedIn location filter. Default: {DEFAULT_LOCATION}.",
    )
    parser.add_argument(
        "--posted-hours",
        type=int,
        default=24,
        help="Only include jobs posted within the last N hours. Default: 24.",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"JSON file to write. Default: {DEFAULT_OUTPUT}.",
    )
    return parser.parse_args()


def parse_keywords(value: str | None) -> list[str]:
    if not value or not value.strip():
        return DEFAULT_KEYWORDS[:]

    keywords = [normalize_spaces(item) for item in value.split(",")]
    return [item for item in keywords if item]


def main() -> int:
    args = parse_args()

    try:
        keywords = parse_keywords(args.keywords)
        if not keywords:
            raise WorkflowError("Provide at least one keyword.")

        posted_within_seconds = max(args.posted_hours, 1) * 3600
        extractor = LinkedInEasyApplyExtractor(
            location=normalize_spaces(args.location) or DEFAULT_LOCATION,
            posted_within_seconds=posted_within_seconds,
        )

        print("--- LinkedIn Easy Apply Job Extractor ---")
        print("[*] Using LinkedIn public jobs search. No cookie or LinkedIn login is required.")

        all_jobs: list[dict[str, Any]] = []
        for query in keywords:
            print(f"[*] Searching for: {query}...")
            html = extractor.fetch_search_page(query)
            jobs = extractor.parse_jobs(html, query=query)
            print(f"[+] Found {len(jobs)} public job cards for {query}.")
            all_jobs.extend(jobs)

        deduped_jobs = extractor.dedupe_jobs(all_jobs)
        output_path = Path(args.output).expanduser().resolve()
        output_path.write_text(json.dumps(deduped_jobs, indent=2), encoding="utf-8")

        print(f"[+] Saved {len(deduped_jobs)} jobs to {output_path}")
        if deduped_jobs:
            print(json.dumps(deduped_jobs[:10], indent=2))
        else:
            print("[!] No jobs found matching the criteria.")

        return 0
    except requests.RequestException as exc:
        print(f"[!] Network error: {exc}")
        return 1
    except WorkflowError as exc:
        print(f"[!] Error: {exc}")
        return 1
    except KeyboardInterrupt:
        print("\n[!] Cancelled.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
