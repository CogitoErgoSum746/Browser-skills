#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse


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
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import Locator, Page, Response, sync_playwright


YC_BASE_URL = "https://www.ycombinator.com"
WORK_AT_A_STARTUP_BASE_URL = "https://www.workatastartup.com"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)
DEFAULT_COUNTRY = "United States"
HEADLESS_DEFAULT = os.getenv("PW_HEADLESS", "").strip().lower() not in {"0", "false", "no"}
SUPPORTED_FILE_SUFFIXES = {".pdf", ".doc", ".docx", ".txt", ".rtf"}
DEFAULT_SUBMIT_TIMEOUT_SECONDS = 50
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


@dataclass
class ApplicantProfile:
    first_name: str
    last_name: str
    email: str
    linkedin_url: str
    phone: str
    country: str
    city_current: str
    message: str
    resume_path: Path


@dataclass(frozen=True)
class ResolvedJob:
    input_url: str
    canonical_url: str
    job_id: str | None
    title: str


@dataclass(frozen=True)
class FieldOption:
    label: str
    selector: str
    value: str


@dataclass(frozen=True)
class ExtraField:
    key: str
    label: str
    kind: str
    selector: str
    required: bool
    multiple: bool
    options: list[FieldOption]


def normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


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


def prompt_choice(field_label: str, options: list[FieldOption], required: bool, multiple: bool = False) -> str | list[str]:
    print(f"{field_label}:")
    for index, option in enumerate(options, start=1):
        print(f"  {index}. {option.label}")

    prompt_label = "Select one or more options (comma-separated numbers)" if multiple else "Select an option"

    while True:
        raw_value = input(f"{prompt_label}: ").strip()
        if not raw_value:
            if required:
                print("[!] A selection is required.")
                continue
            return [] if multiple else ""

        parts = [part.strip() for part in raw_value.split(",") if part.strip()]

        if multiple:
            selected_labels: list[str] = []
            invalid = False
            for part in parts:
                if not part.isdigit():
                    invalid = True
                    break
                index = int(part) - 1
                if index < 0 or index >= len(options):
                    invalid = True
                    break
                selected_labels.append(options[index].label)

            if invalid:
                print("[!] Enter one or more valid option numbers.")
                continue
            return selected_labels

        if raw_value.isdigit():
            index = int(raw_value) - 1
            if 0 <= index < len(options):
                return options[index].label

        normalized = normalize_spaces(raw_value).lower()
        for option in options:
            if option.label.lower() == normalized:
                return option.label

        print("[!] Enter a valid option number.")


def prompt_yes_no(label: str, required: bool = True) -> bool:
    suffix = " [y/N]" if not required else " [y/n]"
    while True:
        value = input(f"{label}{suffix}: ").strip().lower()
        if not value and not required:
            return False
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("[!] Enter yes or no.")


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

    expanded = f"{city}, {state_name}, USA"
    if expanded != location:
        print(f"[*] Using expanded location: {expanded}")
    return expanded


def ensure_existing_file(path_value: str, label: str) -> Path:
    file_path = Path(path_value).expanduser().resolve()
    if not file_path.exists():
        raise WorkflowError(f"{label} file was not found: {file_path}")
    if not file_path.is_file():
        raise WorkflowError(f"{label} path is not a file: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix and suffix not in SUPPORTED_FILE_SUFFIXES:
        print(f"[!] Warning: {label} extension '{suffix}' is unusual for YC.")

    return file_path


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    return session


def clean_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if not parsed.scheme:
        parsed = urlparse(f"https://{url.strip()}")
    if not parsed.netloc:
        raise WorkflowError("Provide a valid Y Combinator or Work at a Startup job URL.")
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", parsed.query, ""))


def strip_query_and_fragment(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def extract_job_id_from_workatastartup_url(job_url: str) -> str:
    match = re.search(r"/jobs/(\d+)", urlparse(job_url).path)
    if not match:
        raise WorkflowError("Could not determine the Work at a Startup job ID from the URL.")
    return match.group(1)


def extract_company_slug(workatastartup_html: str, page_url: str) -> str:
    soup = BeautifulSoup(workatastartup_html, "html.parser")

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        absolute = urljoin(page_url, href)
        parsed = urlparse(absolute)
        if not parsed.netloc.endswith("workatastartup.com"):
            continue

        match = re.match(r"^/companies/([a-z0-9-]+)(?:/|$)", parsed.path)
        if match:
            return match.group(1)

    match = re.search(r"/companies/([a-z0-9-]+)", workatastartup_html, flags=re.IGNORECASE)
    if match:
        return match.group(1)

    match = re.search(
        r"&quot;company&quot;:\{.*?&quot;slug&quot;:&quot;([a-z0-9-]+)&quot;",
        workatastartup_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if match:
        return match.group(1)

    raise WorkflowError("Could not determine the company slug from the Work at a Startup job page.")


def resolve_canonical_from_company_jobs_page(session: requests.Session, company_slug: str, job_id: str) -> str:
    company_jobs_url = f"{YC_BASE_URL}/companies/{company_slug}/jobs"
    response = session.get(company_jobs_url, timeout=60)
    response.raise_for_status()

    match = re.search(
        rf"&quot;id&quot;:{re.escape(job_id)},&quot;title&quot;:&quot;.*?&quot;url&quot;:&quot;(/companies/{re.escape(company_slug)}/jobs/[^&]+)&quot;",
        response.text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if match:
        return f"{YC_BASE_URL}{match.group(1)}"

    raise WorkflowError(
        f"Could not map Work at a Startup job ID {job_id} to a canonical Y Combinator company job page."
    )


def fetch_title(session: requests.Session, url: str) -> str:
    response = session.get(url, timeout=60)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    return normalize_spaces(soup.title.get_text(" ", strip=True) if soup.title else "")


def resolve_job_url(job_url: str) -> ResolvedJob:
    session = build_session()
    cleaned = clean_url(job_url)
    parsed = urlparse(cleaned)
    host = parsed.netloc.lower()

    if host.endswith("ycombinator.com") and re.match(r"^/companies/[^/]+/jobs/[^/]+/?$", parsed.path):
        canonical_url = strip_query_and_fragment(cleaned)
        title = fetch_title(session, canonical_url)
        return ResolvedJob(input_url=cleaned, canonical_url=canonical_url, job_id=None, title=title)

    if host.endswith("workatastartup.com") and re.match(r"^/jobs/\d+/?$", parsed.path):
        job_id = extract_job_id_from_workatastartup_url(cleaned)
        response = session.get(cleaned, timeout=60)
        response.raise_for_status()
        company_slug = extract_company_slug(response.text, cleaned)
        canonical_url = resolve_canonical_from_company_jobs_page(session, company_slug, job_id)
        title = fetch_title(session, canonical_url)
        return ResolvedJob(input_url=cleaned, canonical_url=canonical_url, job_id=job_id, title=title)

    raise WorkflowError(
        "Unsupported URL. Use a public Work at a Startup job URL or a canonical "
        "https://www.ycombinator.com/companies/.../jobs/... URL."
    )


def collect_profile(args: argparse.Namespace) -> tuple[str, ApplicantProfile]:
    print("--- Y Combinator Job Application Automator ---")
    job_url = args.job_url or prompt_with_default(
        "Enter the YC Job URL (e.g., https://www.workatastartup.com/jobs/92799)"
    )

    first_name = args.first_name or prompt_with_default("First Name")
    last_name = args.last_name or prompt_with_default("Last Name", required=False)
    first_name, last_name = infer_names(first_name, last_name)

    email = args.email or prompt_with_default("Email Address")
    linkedin_url = args.linkedin_url or prompt_with_default("LinkedIn URL")
    phone = args.phone or prompt_with_default("Phone Number")
    country = args.country or prompt_with_default("Country", DEFAULT_COUNTRY)
    city_current = normalize_location(args.city_current or prompt_with_default("Current City (e.g., Tempe, AZ, USA)"), country)
    message = args.message or prompt_with_default("Cover Letter / Message")
    resume_input = args.resume_path or prompt_with_default("Full path to Resume PDF")
    resume_path = ensure_existing_file(resume_input, "Resume")

    profile = ApplicantProfile(
        first_name=first_name,
        last_name=last_name,
        email=email,
        linkedin_url=linkedin_url,
        phone=phone,
        country=country,
        city_current=city_current,
        message=message,
        resume_path=resume_path,
    )
    return job_url, profile


def get_application_form(page: Page) -> Locator:
    form = page.locator("form").filter(has=page.locator("#first_name")).first
    if form.count() == 0:
        raise WorkflowError("The Y Combinator application form did not appear.")
    return form


def open_application_form(page: Page, canonical_url: str) -> Locator:
    print(f"[*] Opening canonical YC job page: {canonical_url}")
    page.goto(canonical_url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)

    apply_link = page.locator("a:has-text('Apply to role')").first
    if apply_link.count() == 0:
        raise WorkflowError("Could not find the 'Apply to role' button on the job page.")

    print("[*] Opening the inline application form...")
    apply_link.click()

    try:
        page.wait_for_selector("#first_name", state="visible", timeout=15000)
    except PlaywrightTimeoutError as exc:
        raise WorkflowError("Y Combinator did not open the inline application form after clicking Apply.") from exc

    return get_application_form(page)


def fill_country_selector(form: Locator, country: str) -> None:
    country_input = form.locator("input[id^='react-select-'][id$='-input']").first
    if country_input.count() == 0:
        return

    if not country_input.is_visible():
        return

    country_input.click()
    country_input.fill(country)
    form.page.wait_for_timeout(750)
    country_input.press("Enter")


def fill_city_autocomplete(form: Locator, city: str) -> None:
    city_input = form.locator("#city_current")
    city_input.fill(city)
    form.page.wait_for_timeout(1200)

    suggestions = form.page.locator("[id^='PlacesAutocomplete__autocomplete-item-']")
    if suggestions.count() > 0 and suggestions.first.is_visible():
        suggestions.first.click()
        form.page.wait_for_timeout(400)
        return

    city_input.press("ArrowDown")
    form.page.wait_for_timeout(200)
    city_input.press("Enter")
    form.page.wait_for_timeout(400)


def discover_extra_fields(form: Locator) -> list[ExtraField]:
    raw_fields = form.evaluate(
        """(form) => {
            const clean = (value) => (value || "").replace(/\\s+/g, " ").trim();
            const isVisible = (el) => {
              const style = window.getComputedStyle(el);
              const rect = el.getBoundingClientRect();
              return style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0;
            };
            const buildSelector = (el) => {
              if (el.id) {
                return `#${CSS.escape(el.id)}`;
              }
              if (el.name) {
                return `${el.tagName.toLowerCase()}[name="${CSS.escape(el.name)}"]`;
              }
              return "";
            };
            const getOptionLabel = (el) => {
              if (el.id) {
                const byFor = form.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                if (byFor) {
                  return clean(byFor.textContent);
                }
              }
              const insideLabel = el.closest("label");
              if (insideLabel) {
                return clean(insideLabel.textContent);
              }
              return clean(el.parentElement ? el.parentElement.textContent : "");
            };
            const getLabel = (el) => {
              if (el.id) {
                const byFor = form.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                if (byFor) {
                  return clean(byFor.textContent);
                }
              }
              const fieldset = el.closest("fieldset");
              if (fieldset) {
                const legend = fieldset.querySelector("legend");
                if (legend) {
                  return clean(legend.textContent);
                }
              }
              const insideLabel = el.closest("label");
              if (insideLabel) {
                return clean(insideLabel.textContent);
              }
              return clean(el.getAttribute("aria-label") || el.placeholder || el.name || el.id || "");
            };

            const knownNames = new Set([
              "first_name",
              "last_name",
              "email",
              "linkedin_url",
              "city_current",
              "resume",
              "message",
            ]);
            const seen = new Set();
            const fields = [];
            const elements = [...form.querySelectorAll("input, textarea, select")].filter(isVisible);

            for (const el of elements) {
              const tag = el.tagName.toLowerCase();
              const type = (el.getAttribute("type") || "").toLowerCase();
              const id = el.id || "";
              const name = el.getAttribute("name") || "";

              if (tag === "input" && ["hidden", "file", "submit", "button", "image"].includes(type)) {
                continue;
              }
              if (knownNames.has(id) || knownNames.has(name)) {
                continue;
              }
              if (id.startsWith("react-select-")) {
                continue;
              }
              if (type === "tel") {
                continue;
              }

              if (type === "radio") {
                if (!name) {
                  continue;
                }
                const groupKey = `radio:${name}`;
                if (seen.has(groupKey)) {
                  continue;
                }
                seen.add(groupKey);
                const radios = [...form.querySelectorAll(`input[type="radio"][name="${CSS.escape(name)}"]`)].filter(isVisible);
                if (!radios.length) {
                  continue;
                }
                const label = getLabel(radios[0]);
                fields.push({
                  key: name,
                  label,
                  kind: "radio",
                  selector: "",
                  required: radios.some((radio) => radio.required) || /\\*/.test(label),
                  multiple: false,
                  options: radios.map((radio) => ({
                    label: getOptionLabel(radio),
                    selector: radio.id
                      ? `#${CSS.escape(radio.id)}`
                      : `input[type="radio"][name="${CSS.escape(name)}"][value="${CSS.escape(radio.value)}"]`,
                    value: radio.value || "",
                  })),
                });
                continue;
              }

              if (type === "checkbox") {
                const checkboxName = name || id;
                if (!checkboxName) {
                  continue;
                }
                const groupSelector = name
                  ? `input[type="checkbox"][name="${CSS.escape(name)}"]`
                  : `#${CSS.escape(id)}`;
                const checkboxes = [...form.querySelectorAll(groupSelector)].filter(isVisible);
                if (!checkboxes.length) {
                  continue;
                }
                const groupKey = `checkbox:${checkboxName}`;
                if (seen.has(groupKey)) {
                  continue;
                }
                seen.add(groupKey);

                const label = getLabel(checkboxes[0]);
                fields.push({
                  key: checkboxName,
                  label,
                  kind: checkboxes.length > 1 ? "checkbox_group" : "checkbox",
                  selector: checkboxes[0].id
                    ? `#${CSS.escape(checkboxes[0].id)}`
                    : buildSelector(checkboxes[0]),
                  required: checkboxes.some((checkbox) => checkbox.required) || /\\*/.test(label),
                  multiple: checkboxes.length > 1,
                  options: checkboxes.map((checkbox) => ({
                    label: getOptionLabel(checkbox),
                    selector: checkbox.id
                      ? `#${CSS.escape(checkbox.id)}`
                      : `input[type="checkbox"][name="${CSS.escape(checkbox.name || "")}"][value="${CSS.escape(checkbox.value || "")}"]`,
                    value: checkbox.value || "",
                  })),
                });
                continue;
              }

              const selector = buildSelector(el);
              if (!selector) {
                continue;
              }

              const label = getLabel(el);
              const required = Boolean(el.required || el.getAttribute("aria-required") === "true" || /\\*/.test(label));

              if (tag === "select") {
                const options = [...el.options]
                  .filter((option) => option.value || clean(option.textContent))
                  .map((option) => ({
                    label: clean(option.textContent),
                    selector: selector,
                    value: option.value || clean(option.textContent),
                  }));
                fields.push({
                  key: name || id || selector,
                  label,
                  kind: "select",
                  selector,
                  required,
                  multiple: Boolean(el.multiple),
                  options,
                });
                continue;
              }

              fields.push({
                key: name || id || selector,
                label,
                kind: tag === "textarea" ? "textarea" : "text",
                selector,
                required,
                multiple: false,
                options: [],
              });
            }

            return fields;
        }"""
    )

    return [
        ExtraField(
            key=item["key"],
            label=normalize_spaces(item["label"] or item["key"] or "Additional question"),
            kind=item["kind"],
            selector=item["selector"],
            required=bool(item["required"]),
            multiple=bool(item["multiple"]),
            options=[
                FieldOption(
                    label=normalize_spaces(option["label"] or option["value"] or "Option"),
                    selector=option["selector"],
                    value=option["value"],
                )
                for option in item.get("options", [])
                if normalize_spaces(option["label"] or option["value"])
            ],
        )
        for item in raw_fields
    ]


def prompt_for_extra_field(field: ExtraField) -> str | list[str] | bool:
    if field.kind in {"text", "textarea"}:
        return prompt_with_default(field.label, required=field.required)
    if field.kind == "select":
        return prompt_choice(field.label, field.options, required=field.required, multiple=field.multiple)
    if field.kind == "radio":
        return prompt_choice(field.label, field.options, required=field.required)
    if field.kind == "checkbox":
        return prompt_yes_no(field.label, required=field.required)
    if field.kind == "checkbox_group":
        return prompt_choice(field.label, field.options, required=field.required, multiple=True)
    raise WorkflowError(f"Unsupported YC question type '{field.kind}' for '{field.label}'.")


def find_option_by_label(options: list[FieldOption], label: str) -> FieldOption:
    normalized = normalize_spaces(label).lower()
    for option in options:
        if option.label.lower() == normalized:
            return option
    raise WorkflowError(f"Could not find option '{label}'.")


def fill_extra_field(form: Locator, field: ExtraField, answer: str | list[str] | bool) -> None:
    page = form.page

    if field.kind in {"text", "textarea"}:
        if not answer:
            return
        form.locator(field.selector).first.fill(str(answer))
        return

    if field.kind == "select":
        if not answer:
            return
        locator = form.locator(field.selector).first
        if field.multiple:
            selected = [find_option_by_label(field.options, label).value for label in answer]  # type: ignore[arg-type]
            locator.select_option(selected)
            return
        selected_value = find_option_by_label(field.options, str(answer)).value
        locator.select_option(value=selected_value)
        return

    if field.kind == "radio":
        selected_option = find_option_by_label(field.options, str(answer))
        form.locator(selected_option.selector).first.check()
        return

    if field.kind == "checkbox":
        locator = form.locator(field.selector).first
        if bool(answer):
            locator.check()
        else:
            locator.uncheck()
        return

    if field.kind == "checkbox_group":
        selected_labels = {normalize_spaces(label).lower() for label in answer}  # type: ignore[arg-type]
        for option in field.options:
            locator = form.locator(option.selector).first
            if option.label.lower() in selected_labels:
                locator.check()
            else:
                locator.uncheck()
        page.wait_for_timeout(200)
        return

    raise WorkflowError(f"Unsupported YC question type '{field.kind}' for '{field.label}'.")


def fill_form(form: Locator, profile: ApplicantProfile) -> list[ExtraField]:
    print("[*] Filling application fields...")
    form.locator("#first_name").fill(profile.first_name)
    form.locator("#last_name").fill(profile.last_name)
    form.locator("#email").fill(profile.email)
    form.locator("#linkedin_url").fill(profile.linkedin_url)
    fill_country_selector(form, profile.country)
    form.locator("input[type='tel']").first.fill(profile.phone)
    fill_city_autocomplete(form, profile.city_current)
    form.locator("#resume").set_input_files(str(profile.resume_path))
    form.locator("#message").fill(profile.message)
    form.page.wait_for_timeout(800)

    extra_fields = discover_extra_fields(form)
    if extra_fields:
        print(f"[*] Found {len(extra_fields)} additional field(s) on this job.")

    for field in extra_fields:
        answer = prompt_for_extra_field(field)
        fill_extra_field(form, field, answer)

    return extra_fields


def captcha_present(page: Page) -> bool:
    selectors = [
        "iframe[src*='hcaptcha']",
        "iframe[title*='hCaptcha']",
        "textarea[name='h-captcha-response']",
    ]
    return any(page.locator(selector).count() > 0 for selector in selectors)


def captcha_response_present(page: Page) -> bool:
    selectors = [
        "textarea[name='h-captcha-response']",
        "textarea[name='g-recaptcha-response']",
    ]
    for selector in selectors:
        locator = page.locator(selector).first
        if locator.count() == 0:
            continue
        value = locator.input_value().strip()
        if value:
            return True
    return False


def wait_for_manual_captcha(page: Page) -> None:
    print("[*] Y Combinator is showing hCaptcha.")
    print("[*] Solve the captcha in the browser window, then return here.")
    input("Press Enter after the captcha is solved: ")

    for _ in range(20):
        if captcha_response_present(page):
            return
        page.wait_for_timeout(500)

    print("[!] No captcha token was detected after you continued. Submitting anyway.")


def submit_application(
    page: Page,
    form: Locator,
    canonical_url: str,
    headless: bool,
    dry_run: bool,
    submit_timeout_seconds: int,
) -> dict[str, Any]:
    if dry_run:
        print("[*] Dry run enabled. Stopping at the final submit step.")
        return {
            "status": "ready_to_submit",
            "detail": "Filled the YC form and reached the final submit step.",
        }

    if captcha_present(page):
        if headless:
            raise WorkflowError(
                "Y Combinator presented hCaptcha. Real submission cannot complete headlessly. "
                "Re-run with --headed, solve the captcha, and the script will continue."
            )
        wait_for_manual_captcha(page)

    submit_button = form.locator("button:has-text('Send Message')").first
    if submit_button.count() == 0:
        submit_button = page.locator("button.inline-flex.justify-center:has-text('Send Message')").first
    if submit_button.count() == 0:
        raise WorkflowError("Could not find the final 'Send Message' button.")

    print("[*] Submitting application once...")
    print(f"[*] Waiting up to {submit_timeout_seconds} seconds for Y Combinator to respond...")

    matching_responses: list[Response] = []

    def handle_response(response: Response) -> None:
        request = response.request
        if request.method != "POST":
            return
        if strip_query_and_fragment(response.url) != strip_query_and_fragment(canonical_url):
            return
        matching_responses.append(response)

    page.on("response", handle_response)
    try:
        submit_button.click()
        deadline = time.time() + submit_timeout_seconds
        while time.time() < deadline:
            if matching_responses:
                break
            page.wait_for_timeout(250)
    finally:
        page.remove_listener("response", handle_response)

    if not matching_responses:
        raise WorkflowError(
            f"Timed out after {submit_timeout_seconds} seconds waiting for the Y Combinator submission response. "
            "The script did not retry automatically."
        )

    response = matching_responses[0]
    status_code = response.status
    body_text = response.text()

    try:
        payload = response.json()
    except Exception:
        payload = None

    if 200 <= status_code < 300:
        detail = "Submission completed."
        next_step_url = ""
        if isinstance(payload, dict) and payload.get("createProfileUrl"):
            next_step_url = str(payload["createProfileUrl"])
            detail = "Initial YC application submitted successfully."
        print(f"[+] Submission response received with HTTP {status_code}.")
        if next_step_url:
            print(f"[+] Next step: {next_step_url}")
        return {
            "status": "submitted",
            "detail": detail,
            "next_step_url": next_step_url,
            "response_json": payload,
        }

    snippet = normalize_spaces(body_text)[:400]
    raise WorkflowError(f"YC rejected the submission with HTTP {status_code}: {snippet}")


def save_failure_screenshot(page: Page, resolved_job: ResolvedJob) -> Path:
    identifier = resolved_job.job_id or str(int(time.time()))
    screenshot_path = Path("/tmp") / f"jh_103_{identifier}_failure.png"
    page.screenshot(path=str(screenshot_path), full_page=True)
    return screenshot_path


def run_application(
    resolved_job: ResolvedJob,
    profile: ApplicantProfile,
    headless: bool,
    dry_run: bool,
    submit_timeout_seconds: int,
) -> dict[str, Any]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        page = browser.new_page(viewport={"width": 1440, "height": 960}, user_agent=USER_AGENT)

        try:
            form = open_application_form(page, resolved_job.canonical_url)
            fill_form(form, profile)
            result = submit_application(
                page=page,
                form=form,
                canonical_url=resolved_job.canonical_url,
                headless=headless,
                dry_run=dry_run,
                submit_timeout_seconds=submit_timeout_seconds,
            )
            return result
        except Exception:
            screenshot_path = save_failure_screenshot(page, resolved_job)
            print(f"[*] Saved failure screenshot to {screenshot_path}")
            raise
        finally:
            browser.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Y Combinator job application automator.")
    parser.add_argument("--job-url", help="Work at a Startup or canonical Y Combinator job URL.")
    parser.add_argument("--first-name")
    parser.add_argument("--last-name")
    parser.add_argument("--email")
    parser.add_argument("--linkedin-url")
    parser.add_argument("--phone")
    parser.add_argument("--country", default="")
    parser.add_argument("--city-current")
    parser.add_argument("--message")
    parser.add_argument("--resume-path")
    parser.add_argument("--headed", action="store_true", help="Show the browser window.")
    parser.add_argument("--dry-run", action="store_true", help="Fill the form but stop before submission.")
    parser.add_argument(
        "--submit-timeout",
        type=int,
        default=DEFAULT_SUBMIT_TIMEOUT_SECONDS,
        help=f"Seconds to wait for YC to respond after clicking submit. Default: {DEFAULT_SUBMIT_TIMEOUT_SECONDS}.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        job_url, profile = collect_profile(args)
        print(f"[*] Resolving job URL: {job_url}")
        resolved_job = resolve_job_url(job_url)
        print(f"[*] Target job: {resolved_job.title or resolved_job.canonical_url}")
        if resolved_job.job_id:
            print(f"[*] Work at a Startup job ID: {resolved_job.job_id}")
        print(f"[*] Canonical YC URL: {resolved_job.canonical_url}")

        result = run_application(
            resolved_job=resolved_job,
            profile=profile,
            headless=not args.headed if args.headed else HEADLESS_DEFAULT,
            dry_run=args.dry_run,
            submit_timeout_seconds=max(5, args.submit_timeout),
        )
        print(f"[+] Result: {result['status']} - {result['detail']}")
        if result.get("next_step_url"):
            print(f"[+] Next step URL: {result['next_step_url']}")
        if result.get("response_json") is not None:
            print(json.dumps(result["response_json"], indent=2))
        return 0
    except KeyboardInterrupt:
        print("\n[!] Cancelled.")
        return 130
    except WorkflowError as exc:
        print(f"[!] Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
