"""Tests for EXSTNGIMPL-262 campaign field and helpers."""

import unittest

from sales_app.campaigns import CHECKSNAP_JUN2026, is_checksnap_campaign


class CampaignHelpersTests(unittest.TestCase):
    def test_is_checksnap_campaign(self):
        self.assertTrue(is_checksnap_campaign(CHECKSNAP_JUN2026))
        self.assertFalse(is_checksnap_campaign("2026-03-15"))
        self.assertFalse(is_checksnap_campaign(None))
        self.assertFalse(is_checksnap_campaign(""))
