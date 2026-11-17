import logging
import requests
from decouple import config
from datetime import datetime


from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import CPIData


logger = logging.getLogger(__name__)


API_URL = config("API_URL")
API_KEY = config("CPI_KEY")


class Command(BaseCommand):
    help = "Fetches the latest CPI data from the BLS API and updates the database."

    def handle(self, *args, **options):
        try:
            update_cpi_data()
            self.stdout.write(self.style.SUCCESS("Successfully updated CPI data."))
        except Exception as e:
            logger.error(f"Error updating CPI data: {e}")
            self.stderr.write(self.style.ERROR(f"Error updating CPI data: {e}"))


def fetch_cpi_data(series_ids, start_year, end_year, api_key):
    """
    Fetch CPI data for given series IDs and year range from the BLS API.

    Args:
        series_ids (list): List of BLS series IDs to fetch.
        start_year (int): Starting year.
        end_year (int): Ending year.
        api_key (str): Your BLS API key.

    Returns:
        dict: A dictionary with series IDs as keys and their data as values.
    """
    headers = {"Content-type": "application/json"}
    data = {
        "seriesid": series_ids,
        "startyear": str(start_year),
        "endyear": str(end_year),
        "registrationkey": api_key,
    }

    response = requests.post(API_URL, headers=headers, json=data, timeout=10)

    if response.status_code == 200:
        json_data = response.json()
        if json_data.get("status") == "REQUEST_NOT_PROCESSED":
            raise Exception(
                f"BLS API Error: {json_data.get('message', 'Unknown error')}"
            )
        return json_data.get("Results", {}).get("series", [])
    else:
        raise Exception(f"HTTP Error {response.status_code}: {response.text}")


@transaction.atomic
def update_cpi_data():
    """
    Fetches CPI data from the BLS API and updates the CPIData model.
    """
    series_id_to_category = {
        "CUSR0000SAH1": "housing",
        "CUSR0000SETA01": "auto",
        "CUSR0000SAF1": "food",
        "CUSR0000SAE": "energy",
    }
    series_ids = list(series_id_to_category.keys())
    current_year = datetime.now().year
    start_year = (
        current_year - 5
    )  # Fetch data for the last 5 years. The database already should have static data for the last 30 years.

    # Fetch data from the API
    series_data = fetch_cpi_data(series_ids, start_year, current_year, API_KEY)

    # Process and update the database
    cpi_data_by_year = {}
    # print(series_data)
    for series in series_data:
        series_id = series["seriesID"]
        category = series_id_to_category.get(series_id)
        if not category:
            continue

        years_processed = set()

        for item in series["data"]:
            year = int(item["year"])
            value = float(item["value"])

            if year not in years_processed:
                if year not in cpi_data_by_year:
                    cpi_data_by_year[year] = {}
                cpi_data_by_year[year][category] = value
                years_processed.add(year)
            else:
                continue

    # Update or create CPIData entries
    for year, categories in cpi_data_by_year.items():
        CPIData.objects.update_or_create(
            year=year,
            defaults={
                "housing": categories.get("housing"),
                "auto": categories.get("auto"),
                "food": categories.get("food"),
                "energy": categories.get("energy"),
            },
        )
