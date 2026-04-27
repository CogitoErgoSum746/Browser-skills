import requests
from bs4 import BeautifulSoup
import json
import sys

class NextPatientBookingExtractor:
    def __init__(self, practice_id="3415"):
        """
        Initializes the extractor for a specific practice.
        Practice ID 3415 corresponds to Boutik Dermatology.
        """
        self.base_url = f"https://nextpatient.co/p/{practice_id}"
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest"
        })

    def fetch_available_slots(self, date, reason_id, entity_id):
        """
        Queries the schedule.json endpoint to get available times and booking links.
        :param date: Target date in YYYY-MM-DD format.
        :param reason_id: The ID for the visit reason (e.g., 33633).
        :param entity_id: The ID for the provider/doctor (e.g., 35004).
        """
        endpoint = f"{self.base_url}/schedule.json"
        params = {
            "day": date,
            "reason_id": reason_id,
            "entity_id": entity_id
        }
        
        try:
            print(f"[*] Requesting schedule for {date} (Reason: {reason_id}, Provider: {entity_id})...")
            response = self.session.get(endpoint, params=params)
            response.raise_for_status()
            data = response.json()
            
            if "html" not in data or not data["html"]:
                print("[!] No schedule HTML found in the response.")
                return []

            return self._parse_slots_from_html(data["html"])
        except requests.exceptions.RequestException as e:
            print(f"[!] HTTP Error: {e}")
            return []
        except json.JSONDecodeError:
            print("[!] Failed to decode JSON response from API.")
            return []

    def _parse_slots_from_html(self, html_content):
        """
        Parses the HTML table returned by the API to find slot times and links.
        """
        soup = BeautifulSoup(html_content, "html.parser")
        slots = []
        
        # Available slots are <a> tags with the class 'nextpatient-slot-time'
        slot_elements = soup.find_all("a", class_="nextpatient-slot-time")
        
        for element in slot_elements:
            time_label = element.get_text(strip=True)
            href = element.get("href")
            
            # Convert relative URLs to absolute
            if href and href.startswith("/"):
                href = f"https://nextpatient.co{href}"
            
            slots.append({
                "time": time_label,
                "booking_url": href
            })
            
        return slots

if __name__ == "__main__":
    # Configuration based on the recorded session
    # Default Reason: Benign Growth Removal (33633)
    # Default Provider: Dr. Onyeka Obioha-Lolagne (35004)
    
    print("--- Boutik Dermatology Booking Link Extractor ---")
    
    target_date = input("Enter Date (YYYY-MM-DD) [e.g., 2026-04-01]: ").strip()
    if not target_date:
        print("[!] Date is required.")
        sys.exit(1)
        
    reason_id = input("Enter Reason ID [default 33633]: ").strip() or "33633"
    provider_id = input("Enter Provider Entity ID [default 35004]: ").strip() or "35004"

    extractor = NextPatientBookingExtractor()
    results = extractor.fetch_available_slots(target_date, reason_id, provider_id)

    if results:
        print(f"\n[+] Successfully found {len(results)} available slots:\n")
        print(f"{'TIME':<15} | {'FINAL BOOKING LINK'}")
        print("-" * 80)
        for slot in results:
            print(f"{slot['time']:<15} | {slot['booking_url']}")
    else:
        print("\n[-] No available appointments found for the given criteria.")