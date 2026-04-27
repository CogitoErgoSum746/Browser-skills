import requests
from bs4 import BeautifulSoup
import json
import sys

class GitHubStatusExtractor:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip('/')
        self.api_url = f"{self.base_url}/api/v2/status.json"
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36'
        })

    def authenticate(self):
        # Public status page, no authentication required based on trace.
        pass

    def fetch_status_summary(self):
        """Fetches the high-level status from the API endpoint."""
        try:
            response = self.session.get(self.api_url)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f"Error fetching API status: {e}")
            return None

    def fetch_html_data(self):
        """Fetches the main page HTML to extract detailed incident history."""
        try:
            response = self.session.get(self.base_url)
            response.raise_for_status()
            return response.text
        except requests.exceptions.RequestException as e:
            print(f"Error fetching HTML data: {e}")
            return None

    def parse_incidents(self, html):
        """Parses the HTML to find past incidents."""
        if not html:
            return []
        
        soup = BeautifulSoup(html, 'html.parser')
        incidents = []
        
        # Find incident containers based on the trace structure
        incident_containers = soup.find_all('div', class_='incident-container')
        
        for container in incident_containers:
            title_elem = container.find('div', class_='incident-title')
            title = title_elem.get_text(strip=True) if title_elem else "No Title"
            
            updates = []
            update_elems = container.find_all('div', class_='update')
            for update in update_elems:
                status_tag = update.find('strong')
                status_text = status_tag.get_text(strip=True) if status_tag else ""
                
                # Extract the message text (excluding the strong tag and small tag)
                message = update.find('span', class_='whitespace-pre-wrap')
                msg_text = message.get_text(strip=True) if message else ""
                
                time_elem = update.find('small')
                timestamp = time_elem.get_text(strip=True) if time_elem else "Unknown Time"
                
                updates.append({
                    "status": status_text,
                    "message": msg_text,
                    "timestamp": timestamp
                })
            
            incidents.append({
                "title": title,
                "updates": updates
            })
            
        return incidents

    def report(self):
        print(f"--- Checking GitHub Status for: {self.base_url} ---\n")
        
        # 1. Get Summary
        summary = self.fetch_status_summary()
        if summary:
            page_name = summary.get('page', {}).get('name', 'GitHub')
            status_desc = summary.get('status', {}).get('description', 'Unknown')
            print(f"Current Overall Status ({page_name}): {status_desc}")
            print("-" * 50)

        # 2. Get Detailed Incidents
        html = self.fetch_html_data()
        incidents = self.parse_incidents(html)
        
        if not incidents:
            print("No recent incidents found.")
        else:
            print(f"Found {len(incidents)} recent incidents:\n")
            for idx, inc in enumerate(incidents, 1):
                print(f"{idx}. {inc['title']}")
                for update in inc['updates']:
                    print(f"   [{update['timestamp']}] {update['status']}: {update['message'][:150]}...")
                print()

def main():
    # Allow dynamic URL input, default to the one in the trace
    target_url = input("Enter the Status Page URL [default: https://www.githubstatus.com/]: ").strip()
    if not target_url:
        target_url = "https://www.githubstatus.com/"

    extractor = GitHubStatusExtractor(target_url)
    extractor.report()

if __name__ == "__main__":
    main()