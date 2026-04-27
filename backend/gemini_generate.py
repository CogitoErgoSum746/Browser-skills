from google import genai
from google.genai import types
import json
import dotenv
import os
import re
import tempfile
import time

from backend.config import BASE_DIR, load_config

dotenv.load_dotenv(BASE_DIR / ".env")
dotenv.load_dotenv()


MAX_BODY_CHARS = 8000
MAX_POST_DATA_CHARS = 6000
MAX_EVENTS = 120
MAX_NETWORK_REQUESTS = 35
KEY_RESPONSE_TERMS = (
    "login",
    "validateuser",
    "auth",
    "patient",
    "birth date",
    "subid",
    "subscriber",
    "overview",
    "appointment",
    "appt",
    "findslot",
    "slot",
    "sched",
    "provider",
    "operatory",
)


def get_gemini_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set. Add it to backend/.env before generating code.")
    return genai.Client(api_key=api_key)


PROMPT = """
        Act as a Senior Web Automation Engineer and Data Extraction Specialist.

        USER GOAL / CONTEXT:
        {user_goal}

        TASK:
        Analyze the provided network trace (JSON) and page structure (MD/HTML) to build a robust data extraction script or post data script.

        REASONING PROCESS (COMPLEX LOGIC THINKING):
        1. FLOW DISCOVERY: Identify the complete sequence: Login -> Redirection -> Target Page -> Data Fetch.
        2. EXTRACTION STRATEGY:
        - If the data is in an API response: Identify the endpoint, headers, and JSON keys.
        - If the data is in HTML: Identify the CSS Selectors, XPaths, or use REGEX for hidden script data/JSON-LD.
        3. DEPENDENCY TRACKING: Map dynamic tokens (CSRF, Bearer, Session IDs) from the initial requests to the final data request.
        4. EDGE CASES: Look for pagination, lazy loading, or dynamic content that needs specific headers.
        5. if posible then session token cookies instead of direct login username password if not then use login credential

        CODING STANDARDS:
        - Maintain a 'requests.Session()' for persistent cookies and headers.
        - Implement a 'DataExtractor' class with specific methods for:
            - 'authenticate()': To handle login and token storage if you use can session cookie etc then use cookies instead of login.
            - 'fetch_raw_data()': To get the HTML or JSON.
            - 'parse_data()': Use BeautifulSoup for HTML, json() for API, or 're' (Regex) for strings.
        - Add dynamic timestamp handling (Unix/ISO) as required by the trace.
        - Use the 'requests' library for HTTP requests.
        - Use 'BeautifulSoup' for HTML parsing if data present in html.
        - Use 'json' for JSON parsing if data present in json.
        - Use 're' for regex parsing if data present in strings.
        - Use 'time' for time handling.
        - And make sure dynamic perameters takes as input from terminal using input() method.
        - if you use api make sure analalyze repsonse structure for iterate response
        - error handling is must

        OUTPUT INSTRUCTIONS:
        - Return ONLY a JSON object with two keys:
            1. "logic_summary": A brief 1-sentence explanation of the method used (API vs Scraping).
            2. "python_code": The complete, production-ready Python script.
        - NO conversational text outside the JSON.
        - Prefer the exact network endpoints captured in the recording over generic page scraping when the trace already contains the target data or scheduler responses.
        - Do not hardcode patient names, IDs, or extracted values from the example recording.
        - Treat authentication as successful only after a real post-login page is reached, not merely because a 200 status code was returned.
"""


def _compact_text(text, limit):
    text = text or ""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n... [truncated {len(text) - limit} chars]"


def _goal_terms(user_goal):
    words = re.findall(r"[a-zA-Z0-9]{3,}", user_goal.lower())
    ignore = {"with", "from", "that", "this", "want", "give", "check", "first"}
    return {word for word in words if word not in ignore}


def _body_snippets(body, user_goal, limit=MAX_BODY_CHARS):
    if not isinstance(body, str):
        return body

    snippets = []
    seen = set()
    lowered = body.lower()
    for term in list(KEY_RESPONSE_TERMS) + sorted(_goal_terms(user_goal)):
        idx = lowered.find(term)
        if idx == -1:
            continue
        start = max(0, idx - 300)
        end = min(len(body), idx + 1200)
        snippet = body[start:end]
        if snippet not in seen:
            snippets.append(snippet)
            seen.add(snippet)
        if sum(len(chunk) for chunk in snippets) >= limit:
            break

    if not snippets:
        return _compact_text(body, limit)
    return _compact_text("\n\n---\n\n".join(snippets), limit)


def _score_request(request_item, user_goal):
    request = request_item.get("request") or {}
    response = request_item.get("response") or {}
    url = (request.get("url") or "").lower()
    post_data = (request.get("post_data") or "").lower()
    content_type = (response.get("content_type") or "").lower()
    body = response.get("body")
    body_preview = body.lower()[:4000] if isinstance(body, str) else str(body).lower()[:2000]

    score = 0
    for term in KEY_RESPONSE_TERMS:
        if term in url:
            score += 5
        if term in post_data:
            score += 4
        if term in body_preview:
            score += 3

    for term in _goal_terms(user_goal):
        if term in url:
            score += 6
        if term in post_data:
            score += 4
        if term in body_preview:
            score += 3

    if "json" in content_type:
        score += 2
    if "xml" in content_type:
        score += 2
    if "text/html" in content_type and any(keyword in url for keyword in ("patient", "appt", "slot", "sched")):
        score += 2

    return score


def _build_compact_trace(network_trace_path, user_goal):
    with open(network_trace_path, "r", encoding="utf-8") as handle:
        source = json.load(handle)

    compact = {
        "session_info": source.get("session_info"),
        "pages": source.get("pages"),
        "events": [],
        "network_requests": [],
        "notes": {
            "original_event_count": len(source.get("events", [])),
            "original_network_request_count": len(source.get("network_requests", [])),
            "body_truncation_chars": MAX_BODY_CHARS,
        },
    }

    for event in source.get("events", [])[:MAX_EVENTS]:
        if event.get("type") == "CONSOLE":
            continue
        compact["events"].append(
            {
                "event_id": event.get("event_id"),
                "elapsed_seconds": event.get("elapsed_seconds"),
                "type": event.get("type"),
                "details": event.get("details"),
            }
        )

    ranked_requests = sorted(
        source.get("network_requests", []),
        key=lambda item: _score_request(item, user_goal),
        reverse=True,
    )

    selected = []
    seen_signatures = set()
    for item in ranked_requests:
        score = _score_request(item, user_goal)
        if score <= 0:
            continue

        request = item.get("request") or {}
        response = item.get("response") or {}
        signature = (request.get("method"), (request.get("url") or "").split("?", 1)[0], response.get("status"))
        if signature in seen_signatures:
            continue

        seen_signatures.add(signature)
        selected.append(
            {
                "request": {
                    "method": request.get("method"),
                    "url": request.get("url"),
                    "resource_type": request.get("resource_type"),
                    "frame_url": request.get("frame_url"),
                    "post_data": _compact_text(request.get("post_data"), MAX_POST_DATA_CHARS),
                },
                "response": {
                    "status": response.get("status"),
                    "content_type": response.get("content_type"),
                    "body_excerpt": _body_snippets(response.get("body"), user_goal),
                },
            }
        )
        if len(selected) >= MAX_NETWORK_REQUESTS:
            break

    compact["network_requests"] = selected

    temp_file = tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".json",
        prefix="compact_trace_",
        delete=False,
        encoding="utf-8",
    )
    json.dump(compact, temp_file, indent=2, ensure_ascii=False)
    temp_file.close()
    return temp_file.name


def upload_file(file_path, mime_type):
    gemini_client = get_gemini_client()

    print("Uploading file to Gemini...")
    uploaded_file = gemini_client.files.upload(
        file=file_path,
        config=types.UploadFileConfig(mime_type=mime_type),
    )
    print(f"Upload complete: {uploaded_file.name}")

    while uploaded_file.state.name == "PROCESSING":
        print("Waiting for file processing...")
        time.sleep(5)
        uploaded_file = gemini_client.files.get(name=uploaded_file.name)

    if uploaded_file.state.name == "FAILED":
        raise RuntimeError(f"File processing failed: {uploaded_file.name}")
    return uploaded_file


def generate_code(network_trace, action_trace, user_goal):
    gemini_client = get_gemini_client()
    config = load_config()
    new_prompt = PROMPT.format(user_goal=user_goal)
    compact_trace_path = _build_compact_trace(network_trace, user_goal)

    try:
        network_file_obj = upload_file(compact_trace_path, "application/json")
        action_file_obj = upload_file(action_trace, "text/markdown")

        response = gemini_client.models.generate_content(
            model=config.gemini_model,
            contents=[
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_uri(
                            file_uri=network_file_obj.uri,
                            mime_type="application/json",
                        ),
                        types.Part.from_uri(
                            file_uri=action_file_obj.uri,
                            mime_type="text/markdown",
                        ),
                        types.Part.from_text(text=new_prompt),
                    ],
                )
            ],
            config=types.GenerateContentConfig(
                temperature=0.1,
                max_output_tokens=10000,
                response_mime_type="application/json",
            ),
        )
        return json.loads(response.text.strip())
    finally:
        if os.path.exists(compact_trace_path):
            os.unlink(compact_trace_path)
