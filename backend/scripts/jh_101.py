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
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import Page, sync_playwright


JOB_APP_URL_TEMPLATE = "https://job-boards.greenhouse.io/embed/job_app?for=airbnb&token={job_id}"
SUBMIT_URL_TEMPLATE = "https://boards.greenhouse.io/embed/airbnb/jobs/{job_id}"
DEFAULT_COUNTRY = "United States"
SUPPORTED_FILE_SUFFIXES = {".pdf", ".doc", ".docx", ".txt", ".rtf"}
HEADLESS_DEFAULT = os.getenv("PW_HEADLESS", "").strip().lower() not in {"0", "false", "no"}
BASIC_FIELD_NAMES = {
    "first_name",
    "last_name",
    "email",
    "phone",
    "candidate_location",
    "resume",
    "resume_text",
    "cover_letter",
    "cover_letter_text",
}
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
class PromptField:
    label: str
    field_name: str
    field_type: str
    required: bool
    options: list[str]


@dataclass
class ApplicantProfile:
    job_id: str
    first_name: str
    last_name: str
    email: str
    country: str
    phone: str
    location: str
    resume_path: Path
    cover_letter_path: Path | None
    answers: dict[str, str | list[str]]


def normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def normalize_job_id(value: str) -> str:
    match = re.search(r"(\d{5,})", value)
    if not match:
        raise WorkflowError("Could not determine the Airbnb job ID.")
    return match.group(1)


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
        }
    )
    return session


def extract_loader_data(html: str) -> dict[str, Any]:
    marker = "window.__remixContext = "
    start = html.find(marker)
    if start == -1:
        raise WorkflowError("Could not find Greenhouse form metadata in the job page.")

    start += len(marker)
    end = html.find(";</script>", start)
    if end == -1:
        raise WorkflowError("Could not parse the Greenhouse form metadata block.")

    try:
        payload = json.loads(html[start:end])
        return payload["state"]["loaderData"]["routes/embed.job_app"]
    except (json.JSONDecodeError, KeyError) as exc:
        raise WorkflowError("Greenhouse form metadata format changed and could not be parsed.") from exc


def fetch_job_configuration(job_id: str) -> dict[str, Any]:
    url = JOB_APP_URL_TEMPLATE.format(job_id=job_id)
    response = build_session().get(url, timeout=60)
    response.raise_for_status()

    loader_data = extract_loader_data(response.text)
    if not loader_data.get("jobPost"):
        raise WorkflowError(f"Greenhouse did not return a public application form for job {job_id}.")
    return loader_data


def build_prompt_fields(job_post: dict[str, Any]) -> list[PromptField]:
    prompts: list[PromptField] = []

    for question in job_post.get("questions", []):
        label = normalize_spaces(question.get("label", ""))
        required = bool(question.get("required"))

        for field in question.get("fields", []):
            field_name = field.get("name", "")
            field_type = field.get("type", "")

            if field_name in BASIC_FIELD_NAMES:
                continue

            should_prompt = required
            if field_type == "input_text" and "linkedin" in label.lower():
                should_prompt = True
            if field_type == "input_file" and "cover letter" in label.lower():
                should_prompt = True

            if not should_prompt:
                continue

            options = [normalize_spaces(option.get("label", "")) for option in field.get("values", [])]
            prompts.append(
                PromptField(
                    label=label,
                    field_name=field_name,
                    field_type=field_type,
                    required=required,
                    options=[option for option in options if option],
                )
            )
            break

    return prompts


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


def prompt_choice(field: PromptField) -> str | list[str]:
    print(f"{field.label}:")
    for index, option in enumerate(field.options, start=1):
        print(f"  {index}. {option}")

    allows_multiple = field.field_type == "multi_value_multi_select"
    prompt_label = "Select one or more options (comma-separated numbers)" if allows_multiple else "Select an option"

    while True:
        raw_value = input(f"{prompt_label}: ").strip()
        if not raw_value:
            if field.required:
                print("[!] A selection is required.")
                continue
            return [] if allows_multiple else ""

        parts = [part.strip() for part in raw_value.split(",") if part.strip()]
        if allows_multiple:
            selected: list[str] = []
            invalid = False
            for part in parts:
                if not part.isdigit():
                    invalid = True
                    break
                index = int(part) - 1
                if index < 0 or index >= len(field.options):
                    invalid = True
                    break
                selected.append(field.options[index])

            if invalid:
                print("[!] Enter one or more valid option numbers.")
                continue
            return selected

        if raw_value.isdigit():
            index = int(raw_value) - 1
            if 0 <= index < len(field.options):
                return field.options[index]

        normalized = normalize_spaces(raw_value).lower()
        for option in field.options:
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
        print(f"[!] Warning: {label} extension '{suffix}' is unusual for Greenhouse.")

    return file_path


def collect_profile(job_post: dict[str, Any], prompts: list[PromptField], job_id: str) -> ApplicantProfile:
    print(f"[*] Applying to: {job_post.get('title', 'Unknown title')}")
    print(f"[*] Job location: {normalize_spaces(job_post.get('job_post_location', 'Unknown'))}")

    first_name = prompt_with_default("First Name")
    last_name = prompt_with_default("Last Name", required=False)
    first_name, last_name = infer_names(first_name, last_name)

    answers: dict[str, str | list[str]] = {}

    email = prompt_with_default("Email")
    phone = prompt_with_default("Phone")
    country = prompt_with_default("Country", DEFAULT_COUNTRY)
    location = normalize_location(prompt_with_default("Location (City, State)"), country)
    resume_path = ensure_existing_file(prompt_with_default("Full path to Resume file"), "Resume")
    if resume_path is None:
        raise WorkflowError("A resume file is required.")

    cover_letter_path: Path | None = None

    for field in prompts:
        normalized_label = field.label.lower()

        if field.field_type == "input_file" and "cover letter" in normalized_label:
            cover_letter_path = ensure_existing_file(
                prompt_with_default("Full path to Cover Letter file", required=False),
                "Cover letter",
            )
            continue

        if field.field_type in {"input_text", "textarea"}:
            required = field.required
            value = prompt_with_default(field.label, required=required)
            if value:
                answers[field.field_name] = value
            continue

        if field.field_type in {"multi_value_single_select", "multi_value_multi_select"}:
            answers[field.field_name] = prompt_choice(field)
            continue

        if field.required:
            raise WorkflowError(
                f"Required question '{field.label}' uses unsupported field type '{field.field_type}'."
            )

    return ApplicantProfile(
        job_id=job_id,
        first_name=first_name,
        last_name=last_name,
        email=email,
        country=country,
        phone=phone,
        location=location,
        resume_path=resume_path,
        cover_letter_path=cover_letter_path,
        answers=answers,
    )


def selector_id(field_name: str) -> str:
    trimmed = field_name.removesuffix("[]")
    if trimmed == "candidate_location":
        return "candidate-location"
    return trimmed


def fill_text_field(page: Page, field_name: str, value: str) -> None:
    field_id = selector_id(field_name)
    locator = page.locator(f"input#{field_id}, textarea#{field_id}")
    locator.first.wait_for(state="visible", timeout=10000)
    locator.first.fill(value)


def select_react_option(page: Page, field_name: str, value: str) -> None:
    field_id = selector_id(field_name)
    locator = page.locator(f"#{field_id}")
    locator.wait_for(state="visible", timeout=10000)
    locator.click()
    locator.fill(value)

    option = page.get_by_role("option", name=value, exact=False)
    try:
        option.first.wait_for(state="visible", timeout=5000)
        option.first.click()
    except PlaywrightTimeoutError:
        locator.press("ArrowDown")
        page.wait_for_timeout(250)
        locator.press("Enter")

    page.wait_for_timeout(500)


def select_react_options(page: Page, field_name: str, values: list[str]) -> None:
    for value in values:
        select_react_option(page, field_name, value)


def upload_file(page: Page, field_name: str, file_path: Path) -> None:
    field_id = selector_id(field_name)
    page.locator(f"input#{field_id}").set_input_files(str(file_path))
    page.get_by_text(file_path.name, exact=False).first.wait_for(state="visible", timeout=30000)


def fill_application_form(page: Page, profile: ApplicantProfile) -> None:
    fill_text_field(page, "first_name", profile.first_name)
    fill_text_field(page, "last_name", profile.last_name)
    fill_text_field(page, "email", profile.email)
    select_react_option(page, "country", profile.country)
    fill_text_field(page, "phone", profile.phone)
    select_react_option(page, "candidate_location", profile.location)
    upload_file(page, "resume", profile.resume_path)

    if profile.cover_letter_path:
        upload_file(page, "cover_letter", profile.cover_letter_path)

    for field_name, answer in profile.answers.items():
        if isinstance(answer, list):
            if answer:
                select_react_options(page, field_name, answer)
            continue

        if not answer:
            continue

        if field_name.startswith("question_") and page.locator(f"#{selector_id(field_name)}").count():
            role = page.locator(f"#{selector_id(field_name)}").get_attribute("role")
            if role == "combobox":
                select_react_option(page, field_name, answer)
                continue

        fill_text_field(page, field_name, answer)


def collect_error_messages(page: Page) -> list[str]:
    messages: list[str] = []

    for locator in page.locator("[id$='-error']").all():
        try:
            text = normalize_spaces(locator.inner_text())
        except Exception:
            continue
        if text and text not in messages:
            messages.append(text)

    return messages


def wait_for_submit_response(page: Page, submit_url: str):
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url == submit_url,
        timeout=120000,
    ) as submit_response_info:
        page.get_by_role("button", name="Submit application").click()
    return submit_response_info.value


def parse_json_response_text(response) -> dict[str, Any] | None:
    try:
        return json.loads(response.text())
    except Exception:
        return None


def prompt_security_code(recipient: str | None) -> str:
    recipient_text = recipient or "your email address"

    while True:
        code = input(
            f"Enter the 8-character security code sent to {recipient_text}: "
        ).strip()
        if re.fullmatch(r"[A-Za-z0-9]{8}", code):
            return code
        print("[!] Enter the full 8-character code from the Greenhouse email.")


def fill_security_code(page: Page, code: str) -> None:
    for index, character in enumerate(code):
        locator = page.locator(f"#security-input-{index}")
        locator.wait_for(state="visible", timeout=10000)
        locator.fill(character)


def handle_captcha_email_verification(page: Page, submit_url: str, initial_response) -> Any:
    response = initial_response
    recipient: str | None = None

    for attempt in range(3):
        payload = parse_json_response_text(response) or {}
        security_inputs_visible = (
            page.locator("#security-input-0").count() > 0
            and page.locator("#security-input-0").first.is_visible()
        )

        if response.status == 200:
            return response

        if response.status == 428 and payload.get("code") == "captcha-failed":
            recipient = payload.get("security_code_recipient") or recipient
            print("[*] Greenhouse requested email verification before submission.")
        elif not security_inputs_visible:
            return response

        code = prompt_security_code(recipient)
        fill_security_code(page, code)
        print("[*] Retrying submission with security code...")
        response = wait_for_submit_response(page, submit_url)

        retry_payload = parse_json_response_text(response) or {}
        message = retry_payload.get("message")
        if message:
            print(f"[!] Verification was not accepted: {message}")

    raise WorkflowError("Greenhouse rejected the emailed security code after multiple attempts.")


def submit_application(profile: ApplicantProfile, *, headless: bool, dry_run: bool) -> None:
    app_url = JOB_APP_URL_TEMPLATE.format(job_id=profile.job_id)
    submit_url = SUBMIT_URL_TEMPLATE.format(job_id=profile.job_id)
    captured_submit: dict[str, Any] = {}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(viewport={"width": 1440, "height": 2200})
        page = context.new_page()

        if dry_run:
            def handle_submit(route, request) -> None:
                captured_submit["url"] = request.url
                captured_submit["post_data"] = request.post_data or ""
                route.fulfill(status=200, content_type="application/json", body="null")

            page.route(f"**/embed/airbnb/jobs/{profile.job_id}", handle_submit)

        try:
            print(f"[*] Opening Greenhouse application for job {profile.job_id}...")
            page.goto(app_url, wait_until="domcontentloaded", timeout=60000)
            page.locator("#first_name").wait_for(state="visible", timeout=45000)
            page.wait_for_timeout(2500)

            print("[*] Filling application form...")
            fill_application_form(page, profile)

            print("[*] Submitting application...")
            submit_response = wait_for_submit_response(page, submit_url)

            if dry_run:
                if not captured_submit.get("post_data"):
                    raise WorkflowError("Dry run did not reach the final Greenhouse submit request.")
                print("[+] Dry run reached the final Greenhouse submit request successfully.")
                return

            if submit_response.status == 428:
                submit_response = handle_captcha_email_verification(page, submit_url, submit_response)

            if submit_response.status != 200:
                response_text = submit_response.text()
                raise WorkflowError(
                    f"Greenhouse rejected the submission with HTTP {submit_response.status}: {response_text[:500]}"
                )

            try:
                page.wait_for_url(re.compile(r".*/confirmation\?for=airbnb&token=.*"), timeout=60000)
            except PlaywrightTimeoutError as exc:
                errors = collect_error_messages(page)
                if errors:
                    raise WorkflowError(f"Submission did not complete. Page errors: {' | '.join(errors)}") from exc
                raise WorkflowError("Submission response returned 200, but the confirmation page never loaded.") from exc

            print("[+] Application submitted successfully.")
        except Exception:
            debug_path = Path("/tmp") / f"jh_101_{profile.job_id}_failure.png"
            try:
                page.screenshot(path=str(debug_path), full_page=True)
                print(f"[*] Saved failure screenshot to {debug_path}")
            except Exception:
                pass
            raise
        finally:
            browser.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply to an Airbnb role through the live Greenhouse form.")
    parser.add_argument("--job-id", help="Airbnb job ID or full job URL.")
    parser.add_argument("--dry-run", action="store_true", help="Fill the form and stop at the final submit request.")
    parser.add_argument("--headed", action="store_true", help="Run with a visible browser window.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        raw_job_id = args.job_id or prompt_with_default("Enter Airbnb Job ID (e.g., 6757302)")
        job_id = normalize_job_id(raw_job_id)
        loader_data = fetch_job_configuration(job_id)
        job_post = loader_data["jobPost"]
        prompt_fields = build_prompt_fields(job_post)
        profile = collect_profile(job_post, prompt_fields, job_id)
        submit_application(profile, headless=not args.headed and HEADLESS_DEFAULT, dry_run=args.dry_run)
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
