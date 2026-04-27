import requests
from bs4 import BeautifulSoup
import json

class BoutikDermatologyExtractor:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'X-Requested-With': 'XMLHttpRequest'
        })
        # Practice ID found in the network trace
        self.practice_id = "3415"

    def get_availability(self, start_date, reason_id, entity_id):
        """
        Fetches availability from the NextPatient API.
        :param start_date: Format YYYY-MM-DD
        :param reason_id: The ID for the visit reason (e.g., 33633)
        :param entity_id: The ID for the provider/doctor (e.g., 35004)
        """
        url = f"https://nextpatient.co/p/{self.practice_id}/schedule.json"
        params = {
            'day': start_date,
            'reason_id': reason_id,
            'entity_id': entity_id
        }

        try:
            response = self.session.get(url, params=params)
            response.raise_for_status()
            data = response.json()

            if 'html' not in data:
                print("No schedule data found in response.")
                return []

            return self.parse_schedule_html(data['html'])

        except Exception as e:
            print(f"Error fetching data: {e}")
            return []

    def parse_schedule_html(self, html_content):
        soup = BeautifulSoup(html_content, 'html.parser')
        schedule = {}

        # Extract headers (Dates)
        headers = soup.find_all('th', class_='nextpatient-schedule-day-cell')
        dates = [header.get_text(strip=True) for header in headers]

        # Extract slots
        slot_columns = soup.find_all('td', class_='nextpatient-schedule-day-slots')

        for i, column in enumerate(slot_columns):
            if i < len(dates):
                date_str = dates[i]
                slots = []
                time_links = column.find_all('a', class_='nextpatient-slot-time')
                for link in time_links:
                    slots.append(link.get_text(strip=True))
                
                if not slots:
                    none_avail = column.find('div', class_='none-available')
                    if none_avail:
                        slots = ["None Available"]
                
                schedule[date_str] = slots

        return schedule

if __name__ == "__main__":
    extractor = BoutikDermatologyExtractor()

    print("--- Boutik Dermatology Availability Finder ---")
    # Example inputs based on trace:
    # Reason ID 33633 = Benign Growth Removal
    # Entity ID 35004 = Dr. Onyeka Obioha-Lolagne
    
    target_date = input("Enter start date (YYYY-MM-DD, e.g., 2026-04-02): ")
    visit_reason_id = input("Enter Visit Reason ID (e.g., 33633): ")
    provider_id = input("Enter Provider/Entity ID (e.g., 35004): ")

    print(f"\nFetching slots starting from {target_date}...\n")
    results = extractor.get_availability(target_date, visit_reason_id, provider_id)

    if results:
        for date, slots in results.items():
            print(f"Date: {date}")
            print(f"Slots: {', '.join(slots)}")
            print("-" * 20)
    else:
        print("No availability found or invalid parameters provided.")