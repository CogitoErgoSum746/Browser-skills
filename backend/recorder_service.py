import json
import hashlib
import asyncio
from datetime import datetime
from playwright.async_api import async_playwright
import os

class LLMRecorderService:
    def __init__(self, *, headless=False, launch_args=None):
        self.session_start = None
        self.events = []
        self.pages_data = {}
        self.network_requests = []
        self.dom_snapshots = []
        self.event_counter = 0
        self.browser = None
        self.context = None
        self.active_pages = []
        self.user_goal = ""
        self.is_recording = False
        self.playwright = None
        self.headless = headless
        self.launch_args = launch_args or []

    def add_event(self, event_type, details):
        self.event_counter += 1
        event = {
            "event_id": self.event_counter,
            "timestamp": datetime.now().isoformat(),
            "elapsed_seconds": (datetime.now() - self.session_start).total_seconds() if self.session_start else 0,
            "type": event_type,
            "details": details
        }
        self.events.append(event)

    async def setup_page_listeners(self, page, page_id):
        page.on("framenavigated", lambda frame: 
            self.add_event("NAVIGATION", {
                "page_id": page_id,
                "url": frame.url,
                "is_main_frame": frame == page.main_frame
            }) if frame == page.main_frame else None
        )

        async def handle_request(request):
            try:
                post_data = request.post_data
                request_data = {
                    "type": "request",
                    "timestamp": datetime.now().isoformat(),
                    "page_id": page_id,
                    "request_id": id(request),
                    "method": request.method,
                    "url": request.url,
                    "resource_type": request.resource_type,
                    "headers": dict(request.headers),
                    "post_data": post_data,
                    "is_navigation_request": request.is_navigation_request(),
                    "frame_url": request.frame.url if request.frame else None
                }
                return request_data
            except:
                return None

        async def handle_response(response):
            try:
                request_data = await handle_request(response.request)
                response_body = None
                try:
                    content_type = response.headers.get("content-type", "")
                    if "application/json" in content_type or "application/vnd.api+json" in content_type:
                        response_body = await response.json()
                    elif "text" in content_type:
                        response_body = await response.text()
                except:
                    pass

                response_data = {
                    "type": "response",
                    "timestamp": datetime.now().isoformat(),
                    "url": response.url,
                    "status": response.status,
                    "status_text": response.status_text,
                    "headers": dict(response.headers),
                    "content_type": response.headers.get("content-type"),
                    "body": response_body
                }
                self.network_requests.append({
                    "request": request_data,
                    "response": response_data
                })                
            except Exception as e:
                pass

        page.on("response", handle_response)
        page.on("console", lambda msg:
            self.add_event("CONSOLE", {
                "page_id": page_id,
                "type": msg.type,
                "text": msg.text
            })
        )

    async def capture_dom_snapshot(self, reason="manual"):
        if not self.active_pages:
            return
        
        for p_info in self.active_pages:
            page = p_info['page']
            page_id = p_info['id']
            try:
                html = await page.content()
                snapshot = {
                    "timestamp": datetime.now().isoformat(),
                    "page_id": page_id,
                    "url": page.url,
                    "title": await page.title(),
                    "reason": reason,
                    "html": html,
                    "html_hash": hashlib.md5(html.encode()).hexdigest()
                }
                self.dom_snapshots.append(snapshot)
                self.add_event("DOM_SNAPSHOT", {
                    "page_id": page_id,
                    "reason": reason,
                    "html_size": len(html),
                    "html_hash": snapshot["html_hash"]
                })
            except Exception as e:
                print(f"⚠️ Could not capture DOM: {e}")

    async def inject_listeners(self, page, page_id):
        try:
            await page.evaluate("""
                (page_id) => {
                    function getSelector(el) {
                        if (el.id) return `#${el.id}`;
                        if (el.className && typeof el.className === 'string') {
                            const classes = el.className.trim().split(/\\s+/).slice(0, 2).join('.');
                            if (classes) return `${el.tagName.toLowerCase()}.${classes}`;
                        }
                        return el.tagName.toLowerCase();
                    }

                    document.addEventListener('click', (e) => {
                        const target = e.target;
                        const selector = getSelector(target);
                        const info = {
                            tag: target.tagName,
                            id: target.id,
                            class: target.className,
                            text: target.innerText?.substring(0, 100),
                            href: target.href,
                            type: target.type
                        };
                        window.py_capture_event('CLICK', { selector, info, page_url: window.location.href });
                    }, true);
                    
                    document.addEventListener('input', (e) => {
                        const target = e.target;
                        const selector = getSelector(target);
                        const info = {
                            tag: target.tagName,
                            id: target.id,
                            name: target.name,
                            type: target.type,
                            placeholder: target.placeholder
                        };
                        window.py_capture_event('INPUT', { 
                            selector, 
                            value: target.value,
                            info,
                            page_url: window.location.href
                        });
                    }, true);
                }
            """, page_id)
        except Exception as e:
            print(f"⚠️ Could not inject listeners: {e}")

    async def start_session(self, user_goal):
        self.user_goal = user_goal
        self.session_start = datetime.now()
        self.is_recording = True
        self.events = []
        self.network_requests = []
        self.dom_snapshots = []
        self.pages_data = {}
        self.active_pages = []
        
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(
            headless=self.headless,
            args=self.launch_args,
        )
        self.context = await self.browser.new_context(viewport={'width': 1280, 'height': 720})
        
        await self.context.expose_binding("py_capture_event", lambda source, event_type, details: 
            self.add_event(event_type, details)
        )

        async def handle_new_page(page):
            page_id = f"page_{len(self.pages_data) + 1}"
            self.active_pages.append({"id": page_id, "page": page})
            self.pages_data[page_id] = {
                "url": page.url,
                "opened_at": datetime.now().isoformat()
            }
            self.add_event("PAGE_OPEN", {"page_id": page_id, "url": page.url})
            await self.setup_page_listeners(page, page_id)
            await self.inject_listeners(page, page_id)
            page.on("load", lambda: asyncio.create_task(self.inject_listeners(page, page_id)))

        self.context.on("page", handle_new_page)
        
        page = await self.context.new_page()
        return True

    async def stop_session(self, output_dir, filename=None):
        if not self.is_recording:
            return None
        
        self.is_recording = False
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base_name = filename if filename else f"recording_{timestamp}"
        
        # Filter network requests
        network_trace = []
        for req in self.network_requests:
            res = req.get("response")
            if not res: continue
            ct = res.get("content_type")
            if not ct or any(x in ct for x in ["text/css", "image", "javascript", "font"]):
                continue
            network_trace.append(req)

        export_data = {
            "session_info": {
                "user_goal": self.user_goal,
                "start_time": self.session_start.isoformat(),
                "end_time": datetime.now().isoformat(),
                "duration_seconds": (datetime.now() - self.session_start).total_seconds(),
                "total_events": len(self.events)
            },
            "pages": self.pages_data,
            "events": self.events,
            "network_requests": network_trace,
            "dom_snapshots": self.dom_snapshots
        }
        
        os.makedirs(output_dir, exist_ok=True)
        json_file = os.path.join(output_dir, f"{base_name}.json")
        with open(json_file, 'w', encoding='utf-8') as f:
            json.dump(export_data, f, indent=2, ensure_ascii=False)
        
        # Generate Markdown Report (Simpler version for Gemini)
        report_file = os.path.join(output_dir, f"{base_name}.md")
        report = [f"# Session Report: {self.user_goal}\n"]
        for event in self.events:
            report.append(f"### {event['type']} at {event['elapsed_seconds']:.2f}s\n")
            report.append(f"```json\n{json.dumps(event['details'], indent=2)}\n```\n")
        
        with open(report_file, 'w', encoding='utf-8') as f:
            f.write("".join(report))

        await self.browser.close()
        await self.playwright.stop()
        
        return json_file, report_file
