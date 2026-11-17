from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from sales_app.utils.hud_fha_limits import (
    GSE_LIMITS_CONFIG,
    HudChumsParseError,
    attach_fha_loan_limits_to_users,
    attach_loan_limit_badges_to_users,
    is_plausible_loan_limit,
    is_valid_county_fips,
    is_valid_state_abbrev,
    lookup_conventional_loan_limit,
    lookup_fha_loan_limit,
    normalize_zip_code,
    parse_hud_limit_line,
    parse_hud_limits_file,
    parse_zcta_county_file,
    probe_hud_chums_layout,
    validate_parsed_limits_index,
)

SAMPLE_HUD_FHA_LINE = (
    "3108031084LOS ANGELES-LONG BEACH-ANAHEIM, CA                "
    "203B H13000001249125159937519332002402625CA037CALIFORNIA                "
    "LOS ANGELES COU        2026010113000002025"
)

SAMPLE_HUD_GSE_LINE = (
    "3108031084LOS ANGELES-LONG BEACH-ANAHEIM, CA                "
    "GSE  H13000001249125159937519332002402625CA037CALIFORNIA                "
    "LOS ANGELES            2026010113000002025"
)

SAMPLE_GSE_BASELINE_LINE = (
    "2642000000HOUSTON-PASADENA-THE WOODLANDS, TX                "
    "GSE  S03750000832750106625012888001601750TX201TEXAS                     "
    "HARRIS                 2026010103820002023"
)

SAMPLE_GSE_NY_HIGH_COST_LINE = (
    "3562035614NEW YORK-NEWARK-JERSEY CITY, NY-NJ                "
    "GSE  H09960001209750154897518722252326875NY061NEW YORK                  "
    "NEW YORK               2025010111380002024"
)

SAMPLE_ZCTA_CSV = """ZCTA5,STATE,COUNTY,GEOID,ZPOPPCT
90210,06,037,06037,100
78701,48,453,48453,100
77001,48,201,48201,100
10001,36,061,36061,100
"""


class HudFhaLimitsParsingTests(SimpleTestCase):
    def test_parse_hud_fha_limit_line(self):
        parsed = parse_hud_limit_line(SAMPLE_HUD_FHA_LINE)
        self.assertEqual(parsed, ("CA", "037", 1249125))

    def test_parse_hud_gse_limit_line(self):
        parsed = parse_hud_limit_line(SAMPLE_HUD_GSE_LINE, config=GSE_LIMITS_CONFIG)
        self.assertEqual(parsed, ("CA", "037", 1249125))

    def test_parse_hud_limits_file(self):
        index = parse_hud_limits_file(SAMPLE_HUD_FHA_LINE + "\n", validate=False)
        self.assertEqual(index[("CA", "037")], 1249125)

    def test_parse_gse_limits_file_spot_check_counties(self):
        text = "\n".join(
            [
                SAMPLE_GSE_BASELINE_LINE,
                SAMPLE_HUD_GSE_LINE,
                SAMPLE_GSE_NY_HIGH_COST_LINE,
            ]
        )
        index = parse_hud_limits_file(text, config=GSE_LIMITS_CONFIG, validate=False)
        self.assertEqual(index[("TX", "201")], 832750)
        self.assertEqual(index[("CA", "037")], 1249125)
        self.assertEqual(index[("NY", "061")], 1209750)

    def test_parse_zcta_county_file(self):
        mapping = parse_zcta_county_file(SAMPLE_ZCTA_CSV)
        self.assertEqual(mapping[("90210", "CA")], "037")
        self.assertEqual(mapping[("78701", "TX")], "453")
        self.assertEqual(mapping[("77001", "TX")], "201")
        self.assertEqual(mapping[("10001", "NY")], "061")

    def test_field_validators(self):
        self.assertTrue(is_valid_state_abbrev("CA"))
        self.assertFalse(is_valid_state_abbrev("5C"))
        self.assertFalse(is_valid_state_abbrev("XX"))
        self.assertTrue(is_valid_county_fips("037"))
        self.assertFalse(is_valid_county_fips("A03"))
        self.assertTrue(is_plausible_loan_limit(832750))
        self.assertFalse(is_plausible_loan_limit(49999))
        self.assertFalse(is_plausible_loan_limit(4_000_000))

    def test_parse_rejects_misaligned_line(self):
        shifted = "X" * 73 + "1249125" + "X" * 21 + "5C" + "A03" + "X" * 20
        self.assertIsNone(parse_hud_limit_line(shifted))

    def test_probe_accepts_known_sample_lines(self):
        text = "\n".join([SAMPLE_HUD_FHA_LINE] * 12)
        self.assertTrue(probe_hud_chums_layout(text))

    def test_probe_rejects_shifted_layout(self):
        text = "\n".join(["X" * 120] * 12)
        self.assertFalse(probe_hud_chums_layout(text))

    def test_validate_parsed_index_requires_minimum_counties(self):
        with self.assertRaises(HudChumsParseError):
            validate_parsed_limits_index({("CA", "037"): 1249125}, source="test")

    def test_parse_hud_limits_file_rejects_bad_layout(self):
        with self.assertRaises(HudChumsParseError):
            parse_hud_limits_file("not a hud file\n", source="test")

    def test_normalize_zip_code(self):
        self.assertEqual(normalize_zip_code("90210-1234"), "90210")
        self.assertEqual(normalize_zip_code(""), "")
        self.assertEqual(normalize_zip_code("01720"), "01720")
        # Truncated values must not be blind-padded without ZCTA×state
        self.assertEqual(normalize_zip_code("1720"), "")
        self.assertEqual(normalize_zip_code(601), "")

    def test_lookup_fha_loan_limit(self):
        limits = {("CA", "037"): 1249125}
        zcta = {("90210", "CA"): "037"}
        self.assertEqual(
            lookup_fha_loan_limit("CA", "90210", limits_index=limits, zcta_map=zcta),
            1249125,
        )
        self.assertIsNone(
            lookup_fha_loan_limit("CA", "00000", limits_index=limits, zcta_map=zcta)
        )

    def test_lookup_pads_truncated_zip_only_with_zcta_state_match(self):
        limits = {("MA", "017"): 832750}
        zcta = {("01720", "MA"): "017"}
        self.assertEqual(
            lookup_fha_loan_limit("MA", "1720", limits_index=limits, zcta_map=zcta),
            832750,
        )
        # Wrong state → no blind pad into a fake county lookup
        self.assertIsNone(
            lookup_fha_loan_limit("TX", "1720", limits_index=limits, zcta_map=zcta)
        )
        self.assertIsNone(
            lookup_fha_loan_limit("MA", "1720", limits_index=limits, zcta_map={})
        )

    def test_lookup_conventional_loan_limit(self):
        limits = {("TX", "201"): 832750, ("NY", "061"): 1209750}
        zcta = {("77001", "TX"): "201", ("10001", "NY"): "061"}
        self.assertEqual(
            lookup_conventional_loan_limit(
                "TX", "77001", limits_index=limits, zcta_map=zcta
            ),
            832750,
        )
        self.assertEqual(
            lookup_conventional_loan_limit(
                "NY", "10001", limits_index=limits, zcta_map=zcta
            ),
            1209750,
        )

    @patch("sales_app.utils.hud_fha_limits.latest_levels_for_users", return_value={1: 3})
    def test_attach_fha_loan_limits_to_users(self, _mock_levels):
        class _User:
            user_id = 1
            state = "CA"
            zip_code = "90210"
            fha_loan_limit = None
            conventional_loan_limit = None

        user = _User()
        limits = {("CA", "037"): 1249125}
        zcta = {("90210", "CA"): "037"}
        with patch(
            "sales_app.utils.hud_fha_limits.get_fha_limits_index", return_value=limits
        ), patch(
            "sales_app.utils.hud_fha_limits.get_gse_limits_index",
            return_value={("CA", "037"): 832750},
        ), patch(
            "sales_app.utils.hud_fha_limits.get_zcta_county_map", return_value=zcta
        ):
            attach_fha_loan_limits_to_users([user])
        self.assertEqual(user.fha_loan_limit, 1249125)
        self.assertEqual(user.conventional_loan_limit, 832750)

    @patch("sales_app.utils.hud_fha_limits.latest_levels_for_users", return_value={2: 6})
    def test_attach_conventional_loan_limit_to_users(self, _mock_levels):
        class _User:
            user_id = 2
            state = "TX"
            zip_code = "77001"
            fha_loan_limit = None
            conventional_loan_limit = None

        user = _User()
        limits = {("TX", "201"): 832750}
        zcta = {("77001", "TX"): "201"}
        with patch(
            "sales_app.utils.hud_fha_limits.get_fha_limits_index", return_value={}
        ), patch(
            "sales_app.utils.hud_fha_limits.get_gse_limits_index", return_value=limits
        ), patch(
            "sales_app.utils.hud_fha_limits.get_zcta_county_map", return_value=zcta
        ):
            attach_loan_limit_badges_to_users([user])
        self.assertIsNone(user.fha_loan_limit)
        self.assertEqual(user.conventional_loan_limit, 832750)

    @patch("sales_app.utils.hud_fha_limits.parse_hud_limits_file")
    @patch("sales_app.utils.hud_fha_limits.cache")
    @patch("sales_app.utils.hud_fha_limits._fetch_text")
    def test_get_fha_limits_index_caches(self, mock_fetch, mock_cache, mock_parse):
        from sales_app.utils.hud_fha_limits import get_fha_limits_index

        mock_cache.get.return_value = None
        mock_fetch.return_value = SAMPLE_HUD_FHA_LINE + "\n"
        mock_parse.return_value = {("CA", "037"): 1249125}
        index = get_fha_limits_index()
        self.assertEqual(index[("CA", "037")], 1249125)
        mock_cache.set.assert_called_once()

    @override_settings(
        HUD_GSE_LIMITS_URL="https://example.test/gse-limits.txt",
        ZCTA_COUNTY_URL="https://example.test/zcta.txt",
    )
    @patch("sales_app.utils.hud_fha_limits.parse_hud_limits_file")
    @patch("sales_app.utils.hud_fha_limits.cache")
    @patch("sales_app.utils.hud_fha_limits._fetch_text")
    def test_get_gse_limits_index_caches(self, mock_fetch, mock_cache, mock_parse):
        from sales_app.utils.hud_fha_limits import get_gse_limits_index

        mock_cache.get.return_value = None
        mock_fetch.return_value = SAMPLE_GSE_BASELINE_LINE + "\n"
        mock_parse.return_value = {("TX", "201"): 832750}
        index = get_gse_limits_index()
        self.assertEqual(index[("TX", "201")], 832750)
        mock_cache.set.assert_called_once()
