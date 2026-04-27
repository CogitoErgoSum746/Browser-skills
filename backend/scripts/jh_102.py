#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse, urlunparse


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

from bs4 import BeautifulSoup
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, sync_playwright


BASE_URL = "https://www.linkedin.com"
LOGIN_URL = f"{BASE_URL}/login"
PUBLIC_SEARCH_URL = f"{BASE_URL}/jobs/search/"
AUTH_SEARCH_URL = f"{BASE_URL}/jobs/search-results/"
SYSTEM_CHROME_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
DEFAULT_PROFILE_DIR = Path(__file__).resolve().parent.parent / ".browser-profiles" / "jh_102"
DEFAULT_CANDIDATE_PROFILE_PATH = (
    Path(__file__).resolve().parent.parent / ".browser-profiles" / "jh_102_candidate_profile.json"
)
DEFAULT_KEYWORDS = [
    "AI Engineer",
    "Software Engineer",
    "Software Developer",
    "Automation Engineer",
]
DEFAULT_LOCATION = "United States"
DEFAULT_OUTPUT = "linkedin_easy_apply_jobs.json"
DEFAULT_RESULTS_OUTPUT = "linkedin_easy_apply_results.json"
HEADLESS_DEFAULT = os.getenv("PW_HEADLESS", "").strip().lower() not in {"0", "false", "no"}
RESULT_WAIT_TIMEOUT_SECONDS = 25
SCROLL_PAUSE_MS = 1200
MAX_SCROLL_STEPS = 6
MAX_APPLICATION_STEPS = 12
PUBLIC_CARD_SELECTOR = "ul.jobs-search__results-list li .base-search-card"
AUTH_CARD_SELECTORS = (
    "li.scaffold-layout__list-item",
    "li.jobs-search-results__list-item",
    "div.job-card-container",
)
EMPTY_STATE_MARKERS = (
    "No matching jobs found",
    "No jobs found",
    "No results found",
    "Try adjusting your search",
)
HUMAN_CHALLENGE_MARKERS = (
    "verify you are human",
    "security verification",
    "quick security check",
    "complete the security check",
    "captcha",
)
SUPPORTED_FILE_SUFFIXES = {".pdf", ".doc", ".docx", ".txt", ".rtf"}
US_STATE_NAMES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
    "DC": "District of Columbia",
}


class WorkflowError(RuntimeError):
    pass


@dataclass(frozen=True)
class SearchConfig:
    keywords: str
    location: str
    posted_within_seconds: int
    easy_apply_only: bool


@dataclass(frozen=True)
class FieldOption:
    label: str
    selector: str


@dataclass(frozen=True)
class QuestionField:
    label: str
    key: str
    kind: str
    required: bool
    selector: str
    options: list[FieldOption]
    value: str
    multiple: bool


@dataclass
class CandidateProfile:
    first_name: str
    last_name: str
    email: str
    phone: str
    country: str
    location: str
    resume_path: Path
    cover_letter_path: Path | None
    linkedin_url: str
    website_url: str
    github_url: str
    portfolio_url: str
    answers: dict[str, Any]


def normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def normalize_answer_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def parse_keywords(value: str | None) -> list[str]:
    if not value or not value.strip():
        return DEFAULT_KEYWORDS[:]

    keywords = [normalize_spaces(item) for item in value.split(",")]
    return [item for item in keywords if item]


def prompt_with_default(label: str, default: str = "", required: bool = True) -> str:
    suffix = f" [{default}]" if default else ""

    while True:
        value = input(f"{label}{suffix}: ").strip()
        if value:
            return value
        if default:
            return default
        if not required:
            return ""
        print("[!] This field is required.")


def prompt_yes_no(label: str, default: bool | None = None) -> bool:
    suffix = ""
    if default is True:
        suffix = " [Y/n]"
    elif default is False:
        suffix = " [y/N]"
    else:
        suffix = " [y/n]"

    while True:
        value = input(f"{label}{suffix}: ").strip().lower()
        if not value and default is not None:
            return default
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("[!] Enter y or n.")


def prompt_choice(label: str, options: list[str], *, allows_multiple: bool = False) -> str | list[str]:
    print(f"{label}:")
    for index, option in enumerate(options, start=1):
        print(f"  {index}. {option}")

    prompt_label = "Select one or more options (comma-separated numbers)" if allows_multiple else "Select an option"

    while True:
        raw_value = input(f"{prompt_label}: ").strip()
        if not raw_value:
            print("[!] A selection is required.")
            continue

        parts = [part.strip() for part in raw_value.split(",") if part.strip()]
        if allows_multiple:
            selected: list[str] = []
            invalid = False
            for part in parts:
                if not part.isdigit():
                    invalid = True
                    break
                index = int(part) - 1
                if index < 0 or index >= len(options):
                    invalid = True
                    break
                selected.append(options[index])

            if invalid:
                print("[!] Enter one or more valid option numbers.")
                continue
            return selected

        if raw_value.isdigit():
            index = int(raw_value) - 1
            if 0 <= index < len(options):
                return options[index]

        normalized = normalize_spaces(raw_value).lower()
        for option in options:
            if option.lower() == normalized:
                return option

        print("[!] Enter a valid option number.")


def infer_names(first_name: str, last_name: str) -> tuple[str, str]:
    first_name = normalize_spaces(first_name)
    last_name = normalize_spaces(last_name)

    if last_name:
        return first_name, last_name

    parts = first_name.split()
    if len(parts) >= 2:
        inferred_first = parts[0]
        inferred_last = " ".join(parts[1:])
        print(f"[*] Interpreting name as First Name='{inferred_first}', Last Name='{inferred_last}'.")
        return inferred_first, inferred_last

    raise WorkflowError("Last name is required. Provide it explicitly or enter a full name in First Name.")


def normalize_location(location: str, country: str) -> str:
    location = normalize_spaces(location)
    country = normalize_spaces(country)

    if not location:
        return location

    if country.lower() not in {"united states", "united states of america", "us", "usa"}:
        return location

    match = re.match(r"^(.*?),\s*([A-Za-z]{2})$", location)
    if not match:
        return location

    city = normalize_spaces(match.group(1))
    state_code = match.group(2).upper()
    state_name = US_STATE_NAMES.get(state_code)
    if not state_name:
        return location

    expanded = f"{city}, {state_name}, United States"
    if expanded != location:
        print(f"[*] Using expanded location: {expanded}")
    return expanded


def ensure_existing_file(path_value: str, label: str) -> Path | None:
    path_value = path_value.strip()
    if not path_value:
        return None

    file_path = Path(path_value).expanduser().resolve()
    if not file_path.exists():
        raise WorkflowError(f"{label} file was not found: {file_path}")
    if not file_path.is_file():
        raise WorkflowError(f"{label} path is not a file: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix and suffix not in SUPPORTED_FILE_SUFFIXES:
        print(f"[!] Warning: {label} extension '{suffix}' is unusual for LinkedIn.")

    return file_path


def build_search_url(config: SearchConfig, *, authenticated: bool) -> str:
    params = {
        "keywords": config.keywords,
        "location": config.location,
        "f_TPR": f"r{config.posted_within_seconds}",
    }
    if config.easy_apply_only:
        params["f_AL"] = "true"
    if authenticated:
        params["origin"] = "JOB_SEARCH_PAGE_JOB_FILTER"

    base_url = AUTH_SEARCH_URL if authenticated else PUBLIC_SEARCH_URL
    return f"{base_url}?{urlencode(params)}"


def clean_job_link(raw_link: str) -> str:
    full_link = urljoin(BASE_URL, raw_link or "")
    parsed = urlparse(full_link)
    return urlunparse((parsed.scheme or "https", parsed.netloc or "www.linkedin.com", parsed.path, "", "", ""))


def _extract_job_id_from_text(value: str) -> str | None:
    text = value or ""
    match = re.search(r"jobPosting:(\d+)", text)
    if match:
        return match.group(1)

    match = re.search(r"(?<!\d)(\d{6,})(?!\d)", text)
    if match:
        return match.group(1)

    return None


def _first_text(card: Any, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = card.select_one(selector)
        if not node:
            continue
        text = normalize_spaces(node.get_text(" ", strip=True))
        if text:
            return text
    return ""


def _first_job_link(card: Any) -> str:
    for node in card.select("a[href]"):
        href = (node.get("href") or "").strip()
        if "/jobs/view/" in href:
            return href
    return ""


def extract_job_id(card: Any) -> str | None:
    for attr_name in ("data-entity-urn", "data-occludable-job-id", "data-job-id", "data-id"):
        job_id = _extract_job_id_from_text(str(card.get(attr_name, "")))
        if job_id:
            return job_id

    for node in card.select("[data-entity-urn], [data-occludable-job-id], [data-job-id], [data-id]"):
        for attr_name in ("data-entity-urn", "data-occludable-job-id", "data-job-id", "data-id"):
            job_id = _extract_job_id_from_text(str(node.get(attr_name, "")))
            if job_id:
                return job_id

    href = _first_job_link(card)
    return _extract_job_id_from_text(href)


def parse_public_result_card(card: Any, *, query: str) -> dict[str, Any] | None:
    link = card.select_one("a.base-card__full-link")
    title = card.select_one(".base-search-card__title")
    company = card.select_one(".base-search-card__subtitle")
    location = card.select_one(".job-search-card__location")
    posted = card.select_one("time")

    if not link or not title or not company:
        return None

    href = (link.get("href") or "").strip()
    if not href:
        return None

    company_link = company.select_one("a")
    company_name = company_link.get_text(" ", strip=True) if company_link else company.get_text(" ", strip=True)
    posted_text = posted.get_text(" ", strip=True) if posted else ""
    posted_datetime = (posted.get("datetime") or "").strip() if posted else ""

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
        "source": "public",
    }


def parse_authenticated_result_card(card: Any, *, query: str) -> dict[str, Any] | None:
    href = _first_job_link(card)
    title = _first_text(
        card,
        (
            ".job-card-list__title",
            ".job-card-container__link span[aria-hidden='true']",
            ".job-card-container__link strong",
            ".artdeco-entity-lockup__title",
            "a.job-card-container__link",
        ),
    )
    company = _first_text(
        card,
        (
            ".artdeco-entity-lockup__subtitle",
            ".job-card-container__company-name",
            ".job-card-container__primary-description",
        ),
    )
    location = _first_text(
        card,
        (
            ".job-card-container__metadata-item",
            ".job-card-container__metadata-wrapper li",
            ".artdeco-entity-lockup__caption",
            ".job-card-container__secondary-description",
        ),
    )
    posted_node = card.select_one("time")
    posted_text = normalize_spaces(posted_node.get_text(" ", strip=True) if posted_node else "")
    posted_datetime = (posted_node.get("datetime") or "").strip() if posted_node else ""

    if not href or not title or not company:
        return None

    return {
        "job_id": extract_job_id(card),
        "title": title,
        "company": company,
        "location": location,
        "posted_text": posted_text,
        "posted_date": posted_datetime,
        "link": clean_job_link(href),
        "easy_apply": True,
        "query": query,
        "source": "authenticated",
    }


def parse_jobs(html_content: str, *, query: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html_content, "html.parser")
    public_cards = soup.select(PUBLIC_CARD_SELECTOR)
    jobs: list[dict[str, Any]] = []

    if public_cards:
        for card in public_cards:
            job = parse_public_result_card(card, query=query)
            if job:
                jobs.append(job)
        return jobs

    seen_nodes: set[int] = set()
    for selector in AUTH_CARD_SELECTORS:
        for card in soup.select(selector):
            marker = id(card)
            if marker in seen_nodes:
                continue
            seen_nodes.add(marker)
            job = parse_authenticated_result_card(card, query=query)
            if job:
                jobs.append(job)

    return jobs


def candidate_profile_to_data(profile: CandidateProfile) -> dict[str, Any]:
    return {
        "first_name": profile.first_name,
        "last_name": profile.last_name,
        "email": profile.email,
        "phone": profile.phone,
        "country": profile.country,
        "location": profile.location,
        "resume_path": str(profile.resume_path),
        "cover_letter_path": str(profile.cover_letter_path) if profile.cover_letter_path else "",
        "linkedin_url": profile.linkedin_url,
        "website_url": profile.website_url,
        "github_url": profile.github_url,
        "portfolio_url": profile.portfolio_url,
        "answers": profile.answers,
    }


def save_candidate_profile(path: Path, profile: CandidateProfile) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(candidate_profile_to_data(profile), indent=2), encoding="utf-8")


def load_candidate_profile(path: Path) -> CandidateProfile | None:
    if not path.exists():
        return None

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"Candidate profile JSON is invalid: {path}") from exc

    try:
        resume_path = ensure_existing_file(str(data.get("resume_path", "")), "Resume")
        if resume_path is None:
            return None

        cover_letter_raw = str(data.get("cover_letter_path", "") or "")
        cover_letter_path = ensure_existing_file(cover_letter_raw, "Cover letter") if cover_letter_raw else None

        return CandidateProfile(
            first_name=normalize_spaces(str(data.get("first_name", ""))),
            last_name=normalize_spaces(str(data.get("last_name", ""))),
            email=normalize_spaces(str(data.get("email", ""))),
            phone=normalize_spaces(str(data.get("phone", ""))),
            country=normalize_spaces(str(data.get("country", DEFAULT_LOCATION))),
            location=normalize_spaces(str(data.get("location", ""))),
            resume_path=resume_path,
            cover_letter_path=cover_letter_path,
            linkedin_url=normalize_spaces(str(data.get("linkedin_url", ""))),
            website_url=normalize_spaces(str(data.get("website_url", ""))),
            github_url=normalize_spaces(str(data.get("github_url", ""))),
            portfolio_url=normalize_spaces(str(data.get("portfolio_url", ""))),
            answers=data.get("answers", {}) if isinstance(data.get("answers"), dict) else {},
        )
    except Exception as exc:
        raise WorkflowError(f"Candidate profile could not be loaded from {path}") from exc


def collect_candidate_profile(profile_path: Path) -> CandidateProfile:
    existing = load_candidate_profile(profile_path)

    first_name = prompt_with_default("First Name", existing.first_name if existing else "")
    last_name = prompt_with_default("Last Name", existing.last_name if existing else "", required=False)
    first_name, last_name = infer_names(first_name, last_name)

    email = prompt_with_default("Email", existing.email if existing else "")
    phone = prompt_with_default("Phone", existing.phone if existing else "")
    country = prompt_with_default("Country", existing.country if existing else DEFAULT_LOCATION)
    location = normalize_location(
        prompt_with_default("Location (City, State)", existing.location if existing else ""),
        country,
    )
    resume_path = ensure_existing_file(
        prompt_with_default(
            "Full path to Resume file",
            str(existing.resume_path) if existing else "",
        ),
        "Resume",
    )
    if resume_path is None:
        raise WorkflowError("A resume file is required.")

    cover_letter_default = str(existing.cover_letter_path) if existing and existing.cover_letter_path else ""
    cover_letter_path = ensure_existing_file(
        prompt_with_default("Full path to Cover Letter file", cover_letter_default, required=False),
        "Cover letter",
    )

    profile = CandidateProfile(
        first_name=first_name,
        last_name=last_name,
        email=email,
        phone=phone,
        country=country,
        location=location,
        resume_path=resume_path,
        cover_letter_path=cover_letter_path,
        linkedin_url=prompt_with_default("LinkedIn Profile", existing.linkedin_url if existing else "", required=False),
        website_url=prompt_with_default("Website URL", existing.website_url if existing else "", required=False),
        github_url=prompt_with_default("GitHub URL", existing.github_url if existing else "", required=False),
        portfolio_url=prompt_with_default("Portfolio URL", existing.portfolio_url if existing else "", required=False),
        answers=dict(existing.answers) if existing else {},
    )
    save_candidate_profile(profile_path, profile)
    print(f"[*] Saved candidate profile to {profile_path}")
    return profile


def ensure_candidate_profile(profile_path: Path, *, edit: bool = False) -> CandidateProfile:
    existing = load_candidate_profile(profile_path)
    if existing and not edit:
        print(f"[*] Using saved candidate profile: {profile_path}")
        return existing
    return collect_candidate_profile(profile_path)


class LinkedInEasyApplyAutomation:
    def __init__(
        self,
        *,
        headless: bool = HEADLESS_DEFAULT,
        profile_dir: Path = DEFAULT_PROFILE_DIR,
        reset_profile: bool = False,
        location: str = DEFAULT_LOCATION,
        posted_within_seconds: int = 86400,
        public_only: bool = False,
    ) -> None:
        self.headless = headless
        self.profile_dir = Path(profile_dir).expanduser().resolve()
        self.reset_profile = reset_profile
        self.location = location
        self.posted_within_seconds = posted_within_seconds
        self.public_only = public_only
        self._active_profile_dir: Path | None = None
        self._temporary_profile_dir: Path | None = None

    def extract_jobs(self, keywords: list[str]) -> tuple[list[dict[str, Any]], str]:
        self._prepare_profile_dir()

        with sync_playwright() as playwright:
            context = self._launch_browser_context(playwright)
            context.add_init_script(
                """
if (navigator.webdriver) {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
}
                """
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(30000)

            try:
                print(f"[*] Using browser profile: {self._active_profile_dir}")
                search_mode = self._determine_search_mode(page)
                all_jobs: list[dict[str, Any]] = []

                for query in keywords:
                    print(f"[*] Searching for: {query}...")
                    jobs, search_mode = self._extract_jobs_for_query(page, query, search_mode)
                    print(f"[+] Found {len(jobs)} job card(s) for {query}.")
                    all_jobs.extend(jobs)

                return self._dedupe_jobs(all_jobs), search_mode
            finally:
                context.close()
                self._cleanup_temporary_profile()

    def apply_to_jobs(
        self,
        jobs: list[dict[str, Any]],
        candidate_profile: CandidateProfile,
        candidate_profile_path: Path,
        *,
        limit: int,
        submit: bool,
    ) -> list[dict[str, Any]]:
        if not jobs:
            return []

        self._prepare_profile_dir()

        with sync_playwright() as playwright:
            context = self._launch_browser_context(playwright)
            context.add_init_script(
                """
if (navigator.webdriver) {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
}
                """
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(30000)

            try:
                print(f"[*] Using browser profile: {self._active_profile_dir}")
                if self.public_only:
                    raise WorkflowError("Easy Apply cannot run in --public-only mode.")
                if not self._probe_authenticated_session(page):
                    raise WorkflowError(
                        "Easy Apply requires an authenticated LinkedIn session. "
                        "Run once with --headed to sign in and save the session in the browser profile."
                    )

                results: list[dict[str, Any]] = []
                for job in jobs[: max(limit, 1)]:
                    result = self._apply_to_single_job(page, job, candidate_profile, candidate_profile_path, submit=submit)
                    print(
                        f"[{result.get('status')}] {result.get('title', 'Unknown title')} - "
                        f"{result.get('message', '')}"
                    )
                    results.append(result)
                return results
            finally:
                context.close()
                self._cleanup_temporary_profile()

    def _prepare_profile_dir(self) -> None:
        if self.reset_profile and self.profile_dir.exists():
            shutil.rmtree(self.profile_dir)

        self.profile_dir.mkdir(parents=True, exist_ok=True)

    def _launch_browser_context(self, playwright):
        try:
            context = self._launch_persistent_context(playwright, self.profile_dir)
            self._active_profile_dir = self.profile_dir
            return context
        except PlaywrightError as exc:
            if not self._is_profile_lock_error(exc):
                raise

            if self._profile_has_running_process(self.profile_dir):
                temp_profile_dir = self._create_profile_clone(self.profile_dir)
                self._temporary_profile_dir = temp_profile_dir
                self._active_profile_dir = temp_profile_dir
                print(
                    "[*] Browser profile is already in use. Launching a temporary profile clone "
                    f"at {temp_profile_dir}."
                )
                return self._launch_persistent_context(playwright, temp_profile_dir)

            self._clear_singleton_files(self.profile_dir)
            context = self._launch_persistent_context(playwright, self.profile_dir)
            self._active_profile_dir = self.profile_dir
            return context

    def _launch_persistent_context(self, playwright, profile_dir: Path):
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": self.headless,
            "ignore_default_args": ["--enable-automation"],
            "args": ["--disable-blink-features=AutomationControlled"],
            "viewport": {"width": 1440, "height": 960},
            "locale": "en-US",
        }
        if SYSTEM_CHROME_PATH.exists():
            launch_kwargs["executable_path"] = str(SYSTEM_CHROME_PATH)

        return playwright.chromium.launch_persistent_context(**launch_kwargs)

    @staticmethod
    def _is_profile_lock_error(exc: BaseException) -> bool:
        message = str(exc)
        return "ProcessSingleton" in message or "SingletonLock" in message

    @staticmethod
    def _clear_singleton_files(profile_dir: Path) -> None:
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "RunningChromeVersion"):
            path = profile_dir / name
            if path.exists() or path.is_symlink():
                path.unlink(missing_ok=True)

    @staticmethod
    def _profile_has_running_process(profile_dir: Path) -> bool:
        result = subprocess.run(
            ["ps", "aux"],
            capture_output=True,
            text=True,
            check=False,
        )
        return f"--user-data-dir={profile_dir}" in result.stdout

    def _create_profile_clone(self, source_dir: Path) -> Path:
        clone_dir = Path(tempfile.mkdtemp(prefix=f"{source_dir.name}_clone_", dir=str(source_dir.parent)))
        shutil.copytree(
            source_dir,
            clone_dir,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                "Singleton*",
                "RunningChromeVersion",
                "BrowserMetrics*",
                "Crashpad",
                "GrShaderCache",
                "GraphiteDawnCache",
                "ShaderCache",
            ),
        )
        self._clear_singleton_files(clone_dir)
        return clone_dir

    def _cleanup_temporary_profile(self) -> None:
        if self._temporary_profile_dir and self._temporary_profile_dir.exists():
            shutil.rmtree(self._temporary_profile_dir, ignore_errors=True)
        self._temporary_profile_dir = None
        self._active_profile_dir = None

    def _determine_search_mode(self, page: Page) -> str:
        if self.public_only:
            print("[*] Public-only mode enabled. Skipping LinkedIn session checks.")
            return "public"

        if self._probe_authenticated_session(page):
            print("[*] Using saved LinkedIn session.")
            return "authenticated"

        if self.headless:
            print("[*] No saved LinkedIn session found. Continuing with public search in headless mode.")
            return "public"

        print("[*] LinkedIn login is required once for this saved profile.")
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        print("[*] Finish the sign-in in the browser window, then return to the terminal.")

        for _ in range(3):
            input("Press Enter after LinkedIn sign-in is complete: ")
            if self._probe_authenticated_session(page):
                print(f"[+] Saved LinkedIn session to {self.profile_dir}")
                return "authenticated"
            print("[!] LinkedIn still appears logged out or blocked by a challenge page.")

        print("[!] Falling back to public search because this profile is still not authenticated.")
        return "public"

    def _probe_authenticated_session(self, page: Page) -> bool:
        probe_url = build_search_url(
            SearchConfig(
                keywords="Engineer",
                location=self.location,
                posted_within_seconds=self.posted_within_seconds,
                easy_apply_only=True,
            ),
            authenticated=True,
        )
        page.goto(probe_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2000)
        self._wait_for_verification_if_needed(page)
        return not self._looks_like_login_page(page)

    def _looks_like_login_page(self, page: Page) -> bool:
        current_url = page.url.lower()
        if "/uas/login" in current_url or current_url.rstrip("/").endswith("/login"):
            return True

        username_fields = ("#username", "input[name='session_key']", "input[autocomplete='username']")
        password_fields = ("#password", "input[name='session_password']", "input[type='password']")
        return self._has_any_selector(page, username_fields) and self._has_any_selector(page, password_fields)

    def _extract_jobs_for_query(self, page: Page, query: str, mode: str) -> tuple[list[dict[str, Any]], str]:
        current_mode = mode

        for attempt_mode in ([mode] + (["public"] if mode == "authenticated" else [])):
            search_url = build_search_url(
                SearchConfig(
                    keywords=query,
                    location=self.location,
                    posted_within_seconds=self.posted_within_seconds,
                    easy_apply_only=True,
                ),
                authenticated=(attempt_mode == "authenticated"),
            )
            page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2000)
            self._wait_for_verification_if_needed(page)

            if attempt_mode == "authenticated" and self._looks_like_login_page(page):
                print("[!] LinkedIn session is not available anymore. Switching to public search.")
                current_mode = "public"
                continue

            self._wait_for_results(page, attempt_mode)
            self._scroll_results(page, attempt_mode)
            jobs = parse_jobs(page.content(), query=query)
            if jobs:
                return jobs, current_mode

            if attempt_mode == "authenticated":
                print("[*] Authenticated page did not yield parsable job cards. Falling back to public search markup.")
                continue

            return [], current_mode

        return [], current_mode

    def _wait_for_results(self, page: Page, mode: str) -> None:
        deadline = time.monotonic() + RESULT_WAIT_TIMEOUT_SECONDS

        while time.monotonic() < deadline:
            if mode == "authenticated" and self._looks_like_login_page(page):
                return
            if self._count_result_nodes(page) > 0:
                return

            body_text = ""
            try:
                body_text = normalize_spaces(page.locator("body").inner_text(timeout=1000))
            except PlaywrightError:
                body_text = ""

            if any(marker in body_text for marker in EMPTY_STATE_MARKERS):
                return

            page.wait_for_timeout(1000)

    def _scroll_results(self, page: Page, mode: str) -> None:
        stable_steps = 0
        last_count = self._count_result_nodes(page)

        for _ in range(MAX_SCROLL_STEPS):
            page.evaluate(
                """
mode => {
  const selectors = mode === "authenticated"
    ? [".scaffold-layout__list-container", ".jobs-search-results-list", ".jobs-search-results-list__list"]
    : [".jobs-search__results-list", "main"];
  const container = selectors.map(selector => document.querySelector(selector)).find(Boolean);
  if (container && container.scrollHeight > container.clientHeight) {
    container.scrollTop = container.scrollHeight;
    return container.scrollHeight;
  }
  window.scrollTo(0, document.body.scrollHeight);
  return document.body.scrollHeight;
}
                """,
                mode,
            )
            page.wait_for_timeout(SCROLL_PAUSE_MS)

            current_count = self._count_result_nodes(page)
            if current_count <= last_count:
                stable_steps += 1
                if stable_steps >= 2:
                    break
            else:
                stable_steps = 0
                last_count = current_count

    def _count_result_nodes(self, page: Page) -> int:
        selectors = (PUBLIC_CARD_SELECTOR, *AUTH_CARD_SELECTORS)
        counts = [page.locator(selector).count() for selector in selectors]
        return max(counts, default=0)

    def _apply_to_single_job(
        self,
        page: Page,
        job: dict[str, Any],
        candidate_profile: CandidateProfile,
        candidate_profile_path: Path,
        *,
        submit: bool,
    ) -> dict[str, Any]:
        job_id = str(job.get("job_id") or "unknown")
        title = normalize_spaces(str(job.get("title", "")))
        company = normalize_spaces(str(job.get("company", "")))
        link = str(job.get("link", ""))

        print(f"[*] Opening job {job_id}: {title or 'Unknown title'}")

        try:
            page.goto(link, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2000)
            self._wait_for_verification_if_needed(page)

            if self._looks_like_login_page(page):
                raise WorkflowError("LinkedIn redirected back to login.")

            easy_apply_button = self._find_easy_apply_button(page)
            if easy_apply_button is None:
                return self._result_payload(job, "skipped", "Easy Apply button not found.")

            button_text = normalize_spaces(easy_apply_button.inner_text()).lower()
            if "applied" in button_text:
                return self._result_payload(job, "already_applied", "LinkedIn already shows this job as applied.")

            easy_apply_button.click()
            self._wait_for_easy_apply_modal(page)
            self._wait_for_verification_if_needed(page)

            status, message = self._complete_easy_apply(page, candidate_profile, candidate_profile_path, submit=submit)
            self._dismiss_modal_if_present(page)
            return self._result_payload(job, status, message)
        except Exception as exc:
            screenshot_path = Path(f"/tmp/jh_102_{job_id}_failure.png")
            try:
                page.screenshot(path=str(screenshot_path), full_page=True)
                message = f"{exc} Screenshot: {screenshot_path}"
            except Exception:
                message = str(exc)
            self._dismiss_modal_if_present(page)
            return self._result_payload(job, "failed", message)

    def _complete_easy_apply(
        self,
        page: Page,
        candidate_profile: CandidateProfile,
        candidate_profile_path: Path,
        *,
        submit: bool,
    ) -> tuple[str, str]:
        for step_index in range(1, MAX_APPLICATION_STEPS + 1):
            self._wait_for_easy_apply_modal(page)

            if self._application_submitted(page):
                return "submitted", "Application submitted successfully."

            fields = self._extract_modal_fields(page)
            self._fill_modal_fields(page, fields, candidate_profile, candidate_profile_path)

            action = self._next_modal_action(page)
            if action is None:
                if self._application_submitted(page):
                    return "submitted", "Application submitted successfully."

                errors = self._collect_modal_error_messages(page)
                if errors:
                    return "needs_manual_review", "; ".join(errors)
                return "needs_manual_review", "Easy Apply modal did not expose a next or submit button."

            action_label = normalize_spaces(action.inner_text())
            if not submit and "submit application" in action_label.lower():
                return "ready_to_submit", "Reached the final LinkedIn submit step."

            print(f"[*] Easy Apply step {step_index}: {action_label}")
            action.click()
            page.wait_for_timeout(2000)
            self._wait_for_verification_if_needed(page)

            if self._application_submitted(page):
                return "submitted", "Application submitted successfully."

        return "needs_manual_review", "LinkedIn Easy Apply exceeded the supported step count."

    def _wait_for_verification_if_needed(self, page: Page) -> None:
        try:
            body_text = normalize_spaces(page.locator("body").inner_text(timeout=1000)).lower()
        except PlaywrightError:
            return

        if not any(marker in body_text for marker in HUMAN_CHALLENGE_MARKERS):
            return

        if self.headless:
            raise WorkflowError(
                "LinkedIn presented a human verification challenge. "
                "Re-run with --headed, solve the challenge in Chrome, then continue."
            )

        print("[*] LinkedIn requested a human verification check.")
        while True:
            input("Press Enter after the challenge is solved in the browser window: ")
            page.wait_for_timeout(1500)
            try:
                body_text = normalize_spaces(page.locator("body").inner_text(timeout=1000)).lower()
            except PlaywrightError:
                body_text = ""
            if not any(marker in body_text for marker in HUMAN_CHALLENGE_MARKERS):
                return
            print("[!] LinkedIn still shows the verification page.")

    def _find_easy_apply_button(self, page: Page) -> Locator | None:
        candidates = (
            page.locator("a[aria-label*='Easy Apply to this job' i]"),
            page.locator("a[href*='/apply/?openSDUIApplyFlow=true']"),
            page.locator("a:has-text('Easy Apply')"),
            page.get_by_role("button", name=re.compile(r"easy apply", re.I)),
            page.locator("button.jobs-apply-button"),
            page.locator("a.jobs-apply-button"),
        )
        for locator in candidates:
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for index in range(count):
                button = locator.nth(index)
                try:
                    if button.is_visible() and button.is_enabled():
                        return button
                except PlaywrightError:
                    continue
        return None

    def _wait_for_easy_apply_modal(self, page: Page) -> Locator:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            modal = self._modal_root(page)
            if modal is not None:
                return modal
            page.wait_for_timeout(500)
        raise WorkflowError("LinkedIn Easy Apply modal did not appear.")

    def _modal_root(self, page: Page) -> Locator | None:
        selectors = (
            "#artdeco-modal-outlet [role='dialog']",
            "#artdeco-modal-outlet .jobs-easy-apply-modal",
            "#interop-outlet [role='dialog']",
            "#interop-outlet .jobs-easy-apply-modal",
        )
        for selector in selectors:
            locator = page.locator(selector)
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for index in range(count):
                modal = locator.nth(index)
                try:
                    if modal.is_visible():
                        return modal
                except PlaywrightError:
                    continue
        return None

    def _extract_modal_fields(self, page: Page) -> list[QuestionField]:
        raw_fields = page.evaluate(
            """
() => {
  const rootSelectors = [
    "#artdeco-modal-outlet [role='dialog']",
    "#artdeco-modal-outlet .jobs-easy-apply-modal",
    "#interop-outlet [role='dialog']",
    "#interop-outlet .jobs-easy-apply-modal",
  ];

  const normalize = value => (value || "").replace(/\\s+/g, " ").trim();
  const isVisible = element => {
    if (!element) return false;
    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return (
      style.display !== "none" &&
      style.visibility !== "hidden" &&
      rect.width > 0 &&
      rect.height > 0 &&
      !element.closest("[aria-hidden='true']")
    );
  };
  const root = rootSelectors
    .map(selector => document.querySelector(selector))
    .find(element => element && isVisible(element));
  if (!root) return [];

  root.querySelectorAll("[data-jh102-control],[data-jh102-group]").forEach(node => {
    delete node.dataset.jh102Control;
    delete node.dataset.jh102Group;
  });

  const textOf = node => normalize(node ? node.innerText || node.textContent || "" : "");
  const cssEscape = value => {
    if (window.CSS && typeof window.CSS.escape === "function") return window.CSS.escape(value);
    return String(value).replace(/["\\\\]/g, "\\\\$&");
  };
  const optionText = input => {
    const candidates = [];
    if (input.id) {
      const label = root.querySelector(`label[for="${cssEscape(input.id)}"]`);
      if (label) candidates.push(textOf(label));
    }
    const closestLabel = input.closest("label");
    if (closestLabel) candidates.push(textOf(closestLabel));
    if (input.parentElement) candidates.push(textOf(input.parentElement));
    candidates.push(normalize(input.value));
    return candidates.find(Boolean) || "";
  };
  const fieldLabel = element => {
    const candidates = [];
    if (element.labels && element.labels.length) {
      for (const label of Array.from(element.labels)) candidates.push(textOf(label));
    }
    if (element.id) {
      const label = root.querySelector(`label[for="${cssEscape(element.id)}"]`);
      if (label) candidates.push(textOf(label));
    }
    const closestLabel = element.closest("label");
    if (closestLabel) candidates.push(textOf(closestLabel));
    const fieldset = element.closest("fieldset");
    if (fieldset) {
      const legend = fieldset.querySelector("legend");
      if (legend) candidates.push(textOf(legend));
    }
    const wrapper = element.closest(
      ".fb-dash-form-element, .jobs-easy-apply-form-section__grouping, .jobs-easy-apply-form-element, .artdeco-form__input, .artdeco-text-input"
    );
    if (wrapper) {
      for (const selector of [
        "legend",
        "label",
        "h3",
        "h4",
        ".fb-dash-form-element__label",
        ".jobs-easy-apply-form-section__group-title",
        ".artdeco-text-input--label",
      ]) {
        const node = wrapper.querySelector(selector);
        if (node) candidates.push(textOf(node));
      }
    }
    candidates.push(
      normalize(element.getAttribute("aria-label")),
      normalize(element.getAttribute("placeholder")),
      normalize(element.name)
    );
    return candidates.find(Boolean) || "";
  };
  const isRequired = element => {
    const label = fieldLabel(element);
    return Boolean(
      element.required ||
        element.getAttribute("aria-required") === "true" ||
        /\\*/.test(label) ||
        element.closest(".fb-dash-form-element--is-required, [data-test-form-element-required]")
    );
  };

  let serial = 0;
  const fields = [];

  const pushGroup = (inputs, kind, multiple) => {
    if (!inputs.length) return;
    const groupId = `group-${serial++}`;
    const options = [];
    const selected = [];
    for (const input of inputs) {
      const controlId = String(serial++);
      input.dataset.jh102Group = groupId;
      input.dataset.jh102Control = controlId;
      const label = optionText(input);
      if (input.checked && label) selected.push(label);
      options.push({ label, selector: `[data-jh102-control="${controlId}"]` });
    }
    fields.push({
      label: fieldLabel(inputs[0]) || optionText(inputs[0]),
      kind,
      required: isRequired(inputs[0]),
      selector: `[data-jh102-group="${groupId}"]`,
      options,
      value: multiple ? selected.join(", ") : (selected[0] || ""),
      multiple,
    });
  };

  const radioGroups = new Map();
  for (const input of Array.from(root.querySelectorAll("input[type='radio']")).filter(isVisible)) {
    const key = input.name || input.id || `radio-${serial++}`;
    const group = radioGroups.get(key) || [];
    group.push(input);
    radioGroups.set(key, group);
  }
  for (const inputs of radioGroups.values()) pushGroup(inputs, "radio", false);

  const checkboxGroups = new Map();
  for (const input of Array.from(root.querySelectorAll("input[type='checkbox']")).filter(isVisible)) {
    const key = input.name || input.id || `checkbox-${serial++}`;
    const group = checkboxGroups.get(key) || [];
    group.push(input);
    checkboxGroups.set(key, group);
  }
  for (const inputs of checkboxGroups.values()) {
    if (inputs.length === 1) {
      pushGroup(inputs, "checkbox", false);
    } else {
      pushGroup(inputs, "checkbox_group", true);
    }
  }

  const controls = Array.from(root.querySelectorAll("input, textarea, select, [role='combobox']")).filter(isVisible);
  for (const control of controls) {
    if (control.matches("input[type='radio'], input[type='checkbox']")) continue;
    if (control.dataset.jh102Control) continue;

    const controlId = String(serial++);
    control.dataset.jh102Control = controlId;
    let kind = "text";
    if (control.matches("textarea")) kind = "textarea";
    else if (control.matches("select")) kind = "select";
    else if (control.matches("input[type='file']")) kind = "file";
    else if (
      control.getAttribute("role") === "combobox" ||
      control.matches("[role='combobox']") ||
      control.getAttribute("aria-autocomplete")
    ) {
      kind = "combobox";
    }

    const options =
      kind === "select"
        ? Array.from(control.options || []).map(option => ({
            label: normalize(option.textContent),
            selector: "",
          }))
        : [];
    const value =
      kind === "select" || kind === "text" || kind === "textarea" || kind === "combobox"
        ? normalize(control.value || control.textContent)
        : "";

    fields.push({
      label: fieldLabel(control),
      kind,
      required: isRequired(control),
      selector: `[data-jh102-control="${controlId}"]`,
      options,
      value,
      multiple: false,
    });
  }

  return fields;
}
            """
        )

        fields: list[QuestionField] = []
        for index, item in enumerate(raw_fields or [], start=1):
            label = normalize_spaces(str(item.get("label", ""))) or f"Question {index}"
            options = [
                FieldOption(
                    label=normalize_spaces(str(option.get("label", ""))),
                    selector=str(option.get("selector", "")),
                )
                for option in item.get("options", [])
                if normalize_spaces(str(option.get("label", "")))
            ]
            fields.append(
                QuestionField(
                    label=label,
                    key=normalize_answer_key(f"{item.get('kind', 'field')} {label}"),
                    kind=str(item.get("kind", "text")),
                    required=bool(item.get("required")),
                    selector=str(item.get("selector", "")),
                    options=options,
                    value=normalize_spaces(str(item.get("value", ""))),
                    multiple=bool(item.get("multiple")),
                )
            )
        return fields

    def _fill_modal_fields(
        self,
        page: Page,
        fields: list[QuestionField],
        candidate_profile: CandidateProfile,
        candidate_profile_path: Path,
    ) -> None:
        for field in fields:
            answer = self._resolve_field_answer(page, field, candidate_profile, candidate_profile_path)
            if answer is None:
                continue
            self._apply_answer_to_field(page, field, answer)

    def _resolve_field_answer(
        self,
        page: Page,
        field: QuestionField,
        candidate_profile: CandidateProfile,
        candidate_profile_path: Path,
    ) -> Any | None:
        if field.kind in {"text", "textarea", "select", "combobox"} and field.value:
            return None
        if field.kind in {"radio", "checkbox", "checkbox_group"} and field.value:
            return None

        guessed = self._guess_profile_answer(field, candidate_profile)
        if guessed is not None:
            return guessed

        cached = candidate_profile.answers.get(field.key)
        if cached is not None:
            matched = self._coerce_cached_answer(field, cached)
            if matched is not None:
                return matched

        if not field.required:
            return None

        print(f"[*] LinkedIn question: {field.label}")
        answer = self._prompt_for_field_answer(page, field)
        candidate_profile.answers[field.key] = answer
        save_candidate_profile(candidate_profile_path, candidate_profile)
        return answer

    def _guess_profile_answer(self, field: QuestionField, profile: CandidateProfile) -> Any | None:
        label = normalize_answer_key(field.label)

        if field.kind == "file":
            if "resume" in label:
                return str(profile.resume_path)
            if "cover letter" in label and profile.cover_letter_path:
                return str(profile.cover_letter_path)
            return None

        mapping: list[tuple[tuple[str, ...], Any]] = [
            (("first name",), profile.first_name),
            (("last name", "surname"), profile.last_name),
            (("full name",), f"{profile.first_name} {profile.last_name}"),
            (("email",), profile.email),
            (("phone", "mobile"), profile.phone),
            (("country",), profile.country),
            (("linkedin",), profile.linkedin_url),
            (("github",), profile.github_url),
            (("portfolio",), profile.portfolio_url),
            (("website", "personal site"), profile.website_url or profile.portfolio_url),
        ]

        if any(token in label for token in ("city", "location")) and "address" not in label:
            if field.kind in {"select", "combobox"} and field.options:
                return self._match_option(profile.location, field.options)
            return profile.location

        for tokens, value in mapping:
            if not value:
                continue
            if any(token in label for token in tokens):
                if field.kind in {"select", "combobox", "radio"} and field.options:
                    return self._match_option(str(value), field.options)
                return value

        return None

    @staticmethod
    def _coerce_cached_answer(field: QuestionField, cached: Any) -> Any | None:
        if field.kind == "checkbox":
            if isinstance(cached, bool):
                return cached
            if isinstance(cached, str):
                lowered = cached.strip().lower()
                if lowered in {"true", "yes", "y"}:
                    return True
                if lowered in {"false", "no", "n"}:
                    return False
            return None

        if field.kind == "checkbox_group":
            if isinstance(cached, list):
                values = [str(item) for item in cached]
                return values if values else None
            if isinstance(cached, str):
                return [cached] if cached else None
            return None

        if isinstance(cached, (str, list)):
            return cached
        return None

    @staticmethod
    def _match_option(value: str, options: list[FieldOption]) -> str | None:
        normalized = normalize_spaces(value).lower()
        if not normalized:
            return None

        for option in options:
            if option.label.lower() == normalized:
                return option.label
        for option in options:
            option_normalized = option.label.lower()
            if normalized in option_normalized or option_normalized in normalized:
                return option.label
        return None

    def _prompt_for_field_answer(self, page: Page, field: QuestionField) -> Any:
        if field.kind == "file":
            file_path = ensure_existing_file(
                prompt_with_default(f"Full path for {field.label}", required=field.required),
                field.label,
            )
            return str(file_path) if file_path else None

        option_labels = [option.label for option in field.options if option.label]
        if field.kind in {"radio", "select"} and option_labels:
            return prompt_choice(field.label, option_labels)
        if field.kind == "checkbox_group" and option_labels:
            return prompt_choice(field.label, option_labels, allows_multiple=True)
        if field.kind == "checkbox":
            return prompt_yes_no(field.label)
        if field.kind == "combobox":
            live_options = self._visible_listbox_options(page)
            merged_options = option_labels[:]
            for option in live_options:
                if option not in merged_options:
                    merged_options.append(option)
            if merged_options:
                return prompt_choice(field.label, merged_options)
            return prompt_with_default(field.label, default=field.value, required=field.required)

        return prompt_with_default(field.label, default=field.value, required=field.required)

    def _apply_answer_to_field(self, page: Page, field: QuestionField, answer: Any) -> None:
        if field.kind == "file":
            if not answer:
                return
            page.locator(field.selector).set_input_files(str(Path(str(answer)).expanduser().resolve()))
            page.wait_for_timeout(1000)
            return

        locator = page.locator(field.selector).first

        if field.kind in {"text", "textarea"}:
            locator.fill(str(answer))
            return

        if field.kind == "select":
            try:
                locator.select_option(label=str(answer))
            except PlaywrightError:
                locator.select_option(value=str(answer))
            return

        if field.kind == "combobox":
            self._select_combobox_option(page, locator, str(answer))
            return

        if field.kind == "radio":
            self._click_option_by_label(page, field, str(answer))
            return

        if field.kind == "checkbox":
            desired = bool(answer)
            if desired:
                locator.check()
            else:
                locator.uncheck()
            return

        if field.kind == "checkbox_group":
            selected_values = set(str(item) for item in answer)
            option_map = {option.label: option.selector for option in field.options}
            for option in field.options:
                option_locator = page.locator(option.selector).first
                if option.label in selected_values:
                    option_locator.check()
                else:
                    option_locator.uncheck()

    def _select_combobox_option(self, page: Page, locator: Locator, value: str) -> None:
        locator.click()
        try:
            locator.fill("")
        except PlaywrightError:
            pass
        try:
            locator.fill(value)
        except PlaywrightError:
            pass
        page.wait_for_timeout(500)

        options = page.get_by_role("option", name=value, exact=False)
        if options.count():
            options.first.click()
            page.wait_for_timeout(500)
            return

        try:
            locator.press("ArrowDown")
            page.wait_for_timeout(250)
            locator.press("Enter")
        except PlaywrightError:
            pass

    def _click_option_by_label(self, page: Page, field: QuestionField, desired_label: str) -> None:
        normalized = normalize_spaces(desired_label).lower()
        for option in field.options:
            if option.label.lower() == normalized:
                page.locator(option.selector).first.check()
                return
        for option in field.options:
            option_normalized = option.label.lower()
            if normalized in option_normalized or option_normalized in normalized:
                page.locator(option.selector).first.check()
                return
        raise WorkflowError(f"Could not find option '{desired_label}' for '{field.label}'.")

    @staticmethod
    def _visible_listbox_options(page: Page) -> list[str]:
        options: list[str] = []
        locator = page.locator("[role='option']")
        try:
            count = locator.count()
        except PlaywrightError:
            return options

        for index in range(count):
            option = locator.nth(index)
            try:
                if not option.is_visible():
                    continue
                text = normalize_spaces(option.inner_text())
            except PlaywrightError:
                continue
            if text and text not in options:
                options.append(text)
        return options

    def _next_modal_action(self, page: Page) -> Locator | None:
        modal = self._modal_root(page)
        if modal is None:
            return None

        patterns = (
            r"submit application",
            r"review your application",
            r"review application",
            r"continue to next step",
            r"next",
            r"continue",
        )
        for pattern in patterns:
            buttons = modal.get_by_role("button", name=re.compile(pattern, re.I))
            try:
                count = buttons.count()
            except PlaywrightError:
                continue
            for index in range(count):
                button = buttons.nth(index)
                try:
                    if button.is_visible() and button.is_enabled():
                        return button
                except PlaywrightError:
                    continue
        return None

    def _application_submitted(self, page: Page) -> bool:
        texts = []
        modal = self._modal_root(page)
        if modal is not None:
            try:
                texts.append(normalize_spaces(modal.inner_text()).lower())
            except PlaywrightError:
                pass
        try:
            texts.append(normalize_spaces(page.locator("body").inner_text(timeout=1000)).lower())
        except PlaywrightError:
            pass

        return any(
            marker in text
            for text in texts
            for marker in (
                "application submitted",
                "your application was sent",
                "application sent",
                "you applied",
            )
        )

    def _collect_modal_error_messages(self, page: Page) -> list[str]:
        modal = self._modal_root(page)
        if modal is None:
            return []

        messages: list[str] = []
        selectors = (
            ".artdeco-inline-feedback__message",
            "[id*='error']",
            "[aria-live='assertive']",
        )
        for selector in selectors:
            locator = modal.locator(selector)
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for index in range(count):
                item = locator.nth(index)
                try:
                    text = normalize_spaces(item.inner_text())
                except PlaywrightError:
                    continue
                if text and text not in messages:
                    messages.append(text)
        return messages

    def _dismiss_modal_if_present(self, page: Page) -> None:
        modal = self._modal_root(page)
        if modal is None:
            return

        for pattern in (r"done", r"dismiss", r"close"):
            buttons = modal.get_by_role("button", name=re.compile(pattern, re.I))
            try:
                count = buttons.count()
            except PlaywrightError:
                continue
            for index in range(count):
                button = buttons.nth(index)
                try:
                    if button.is_visible():
                        button.click()
                        page.wait_for_timeout(500)
                        return
                except PlaywrightError:
                    continue

    @staticmethod
    def _result_payload(job: dict[str, Any], status: str, message: str) -> dict[str, Any]:
        payload = dict(job)
        payload["status"] = status
        payload["message"] = message
        return payload

    @staticmethod
    def _has_any_selector(page: Page, selectors: tuple[str, ...]) -> bool:
        for selector in selectors:
            try:
                if page.locator(selector).count() > 0:
                    return True
            except PlaywrightError:
                continue
        return False

    @staticmethod
    def _dedupe_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []

        for job in jobs:
            key = str(job.get("job_id") or job.get("link") or json.dumps(job, sort_keys=True))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(job)

        return deduped


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Extract LinkedIn Easy Apply jobs with a saved Chrome profile. "
            "With --apply, the same script can walk the Easy Apply modal, cache answers, and submit applications."
        )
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
        help=f"JSON file to write extracted jobs to. Default: {DEFAULT_OUTPUT}.",
    )
    parser.add_argument(
        "--profile-dir",
        default=str(DEFAULT_PROFILE_DIR),
        help="Directory used for the persistent browser profile.",
    )
    parser.add_argument(
        "--candidate-profile",
        default=str(DEFAULT_CANDIDATE_PROFILE_PATH),
        help="JSON file used to cache candidate details and answers for LinkedIn Easy Apply.",
    )
    parser.add_argument(
        "--edit-candidate-profile",
        action="store_true",
        help="Prompt to update the saved candidate profile before applying.",
    )
    parser.add_argument(
        "--results-output",
        default=DEFAULT_RESULTS_OUTPUT,
        help=f"JSON file to write application results to when --apply is used. Default: {DEFAULT_RESULTS_OUTPUT}.",
    )
    parser.add_argument(
        "--reset-profile",
        action="store_true",
        help="Delete the saved browser profile before starting.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Open a visible Chrome window. Use this once if you want to save a LinkedIn login in the profile.",
    )
    parser.add_argument(
        "--public-only",
        action="store_true",
        help="Skip saved-profile LinkedIn login checks and use public jobs search only.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="After extracting jobs, open Easy Apply jobs, answer questions, and submit.",
    )
    parser.add_argument(
        "--apply-limit",
        type=int,
        default=1,
        help="Maximum number of jobs to apply to when --apply is used. Default: 1.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fill the Easy Apply flow and stop at the final submit step instead of submitting.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        keywords = parse_keywords(args.keywords)
        if not keywords:
            raise WorkflowError("Provide at least one keyword.")

        automation = LinkedInEasyApplyAutomation(
            headless=not args.headed if args.headed else HEADLESS_DEFAULT,
            profile_dir=Path(args.profile_dir),
            reset_profile=args.reset_profile,
            location=normalize_spaces(args.location) or DEFAULT_LOCATION,
            posted_within_seconds=max(args.posted_hours, 1) * 3600,
            public_only=args.public_only,
        )

        print("--- LinkedIn Easy Apply Job Extractor ---")
        jobs, search_mode = automation.extract_jobs(keywords)

        output_path = Path(args.output).expanduser().resolve()
        output_path.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
        print(f"[+] Saved {len(jobs)} unique job(s) to {output_path}")

        if not args.apply:
            if search_mode == "public" and not args.public_only:
                print("[*] Run once with --headed if you want to save a LinkedIn login for future authenticated searches.")
            return 0

        if search_mode != "authenticated":
            raise WorkflowError(
                "Easy Apply needs an authenticated LinkedIn session. "
                "Run this script once with --headed, sign in, then run it again."
            )

        candidate_profile_path = Path(args.candidate_profile).expanduser().resolve()
        candidate_profile = ensure_candidate_profile(
            candidate_profile_path,
            edit=args.edit_candidate_profile,
        )

        print("[*] Starting LinkedIn Easy Apply automation...")
        results = automation.apply_to_jobs(
            jobs,
            candidate_profile,
            candidate_profile_path,
            limit=max(args.apply_limit, 1),
            submit=not args.dry_run,
        )
        results_output_path = Path(args.results_output).expanduser().resolve()
        results_output_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"[+] Saved {len(results)} application result(s) to {results_output_path}")

        submitted = sum(1 for item in results if item.get("status") == "submitted")
        ready = sum(1 for item in results if item.get("status") == "ready_to_submit")
        failed = sum(1 for item in results if item.get("status") == "failed")
        skipped = sum(1 for item in results if item.get("status") == "skipped")
        already_applied = sum(1 for item in results if item.get("status") == "already_applied")
        manual_review = sum(1 for item in results if item.get("status") == "needs_manual_review")
        print(
            "[*] Result summary: "
            f"submitted={submitted}, ready_to_submit={ready}, failed={failed}, "
            f"skipped={skipped}, already_applied={already_applied}, needs_manual_review={manual_review}"
        )
        return 0
    except KeyboardInterrupt:
        print("\n[!] Cancelled.")
        return 1
    except WorkflowError as exc:
        print(f"[!] Error: {exc}")
        return 1
    except PlaywrightError as exc:
        print(f"[!] Playwright error: {exc}")
        return 1
    except Exception as exc:
        print(f"[!] Unexpected error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
