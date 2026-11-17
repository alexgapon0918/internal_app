"""Build the fair-lending reference table from Census ACS 5-year data (BR-11).

The Census API now needs a (free) key, so download the JSON yourself:

    https://api.census.gov/data/<vintage>/acs/acs5?get=NAME,B03002_001E,B03002_003E&for=county:*&key=<your key>

then:

    python manage.py build_acs_county_csv acs.json --vintage 2023 --source-url "<the URL without the key>"

It writes sales_app/data/acs_county_demographics_<vintage>.csv with the
vintage and source URL as header comments. B03002_001E is total population
and B03002_003E is "not Hispanic or Latino: white alone"; their ratio is the
non-Hispanic white share (majority-minority below 0.50).
"""

import json
import os

from django.core.management.base import BaseCommand, CommandError

from sales_app.routing.fair_lending import DATA_DIR

STATE_FIPS = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT",
    "10": "DE", "11": "DC", "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL",
    "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD",
    "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE",
    "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND",
    "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD",
    "47": "TN", "48": "TX", "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV",
    "55": "WI", "56": "WY", "72": "PR",
}  # fmt: skip
SUFFIXES = (
    " County",
    " Parish",
    " Borough",
    " Census Area",
    " Municipality",
    " Municipio",
)


def county_name(full_name):
    """ "Harris County, Texas" -> "Harris" (same form the importer stores)."""
    name = full_name.split(",")[0].strip()
    for suffix in SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


class Command(BaseCommand):
    help = (
        "Convert a Census ACS county JSON download into the fair-lending reference CSV."
    )

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--vintage", required=True)
        parser.add_argument("--source-url", required=True)
        parser.add_argument("--output-dir", default=DATA_DIR)

    def handle(self, *args, **opts):
        if "key=" in opts["source_url"]:
            raise CommandError("Leave the API key out of --source-url.")
        with open(opts["path"]) as fh:
            try:
                data = json.load(fh)
            except json.JSONDecodeError as exc:
                raise CommandError("Not a Census API JSON response.") from exc
        header, rows = data[0], data[1:]
        idx = {
            name: header.index(name)
            for name in ("NAME", "B03002_001E", "B03002_003E", "state", "county")
        }
        out = os.path.join(
            opts["output_dir"], f"acs_county_demographics_{opts['vintage']}.csv"
        )
        written = 0
        with open(out, "w", newline="") as fh:
            fh.write(f"# vintage: ACS 5-year {opts['vintage']}\n")
            fh.write(f"# source: {opts['source_url']}\n")
            fh.write("state,county_fips,county,total_population,nh_white_share\n")
            for row in rows:
                state = STATE_FIPS.get(row[idx["state"]])
                total = int(row[idx["B03002_001E"]] or 0)
                if not state or total <= 0:
                    continue
                share = int(row[idx["B03002_003E"]] or 0) / total
                name = county_name(row[idx["NAME"]]).replace('"', "")
                fh.write(
                    f'{state},{row[idx["state"]]}{row[idx["county"]]},"{name}",{total},{share:.4f}\n'
                )
                written += 1
        self.stdout.write(f"Wrote {written} counties to {out}.")
