"""Protect conservative New York eligibility filtering against false exclusions."""

import unittest

from job_tools.frontend_location import excludes_new_york_location


class FrontendLocationTests(unittest.TestCase):
    def test_single_incompatible_location_is_excluded(self):
        labels = [
            'UK Only', 'Latin America', 'Canada Only', 'Europe', 'Asia', 'Africa',
            'Remote - South Korea', 'Remote - Luxembourg', 'London', 'Toronto',
            'Remote - SF Bay Area', 'Remote - CA', 'Remote - San Francisco',
            'Remote - San Franciso', 'Los Angeles, CA', 'Remote - Seattle',
            'Remote - California, USA', 'Remote - Texas, USA', 'Remote - MA',
            'Remote - New Jersey, USA', 'Remote - Ohio, USA', 'Kansas',
            'Remote (USA - Boston, MA)', 'Remote (USA - San Francisco, CA)',
            'Florida, US (Remote)', 'Texas, US (Remote)', 'Austin, TX - Remote',
            'Remote, Work must be performed in California, US',
            'San Francisco, California', 'Hybrid - San Francisco, California',
            'San Francisco, California (Hybrid)', 'Los Angeles, CA - Hybrid',
            'Kuala Lumpur, Malaysia', 'Kuala Lumpur, Kuala Lumpur, Malaysia',
            'Kuala Lumpur, Wilayah Persekutuan Kuala Lumpur, Malaysia',
            'Kuala Lumpur, Kuala Lumpur, Wilayah Persekutuan Kuala Lumpur, Malaysia',
        ]
        for status in ('remote', 'hybrid'):
            for label in labels:
                with self.subTest(label=label, status=status):
                    self.assertTrue(excludes_new_york_location({'remote_status': status, 'location': label}))

    def test_eligible_unknown_and_multiple_labels_stay_visible(self):
        labels = [
            None, '', 'Unknown', 'TBD', 'Remote', 'Remoto', 'An unfamiliar place',
            'US Only', 'Remote - US', 'Remote, USA', 'United States - Remote',
            'Remote, Work can be performed from anywhere in United States',
            'Worldwide', 'Anywhere in the World', 'Any State', 'North America',
            'New York, NY', 'Remote - NYC', 'Remote - NY', 'New York City',
            'Remote (USA - New York City, NY)',
            'Remote, Work must be performed in New York, US',
            'Remote - California, USA; Remote - Texas, USA',
            'Remote - CA; Remote - NY', 'UK, Canada', 'London, Toronto',
            'LATAM, Europe, USA, Canada, APAC', 'Europe, USA, Canada, APAC',
            'San Francisco, California / Remote US / Remote Canada',
            'UK or Canada', 'UK and Canada', 'London | Toronto',
            'San Francisco, CA, New York, NY, Portland, OR, or Remote within United States',
            'Remote - USA; Santa Clara, California, USA',
            'Hybrid - New York, NY', 'New York, NY - Hybrid',
            'San Francisco, California; New York, New York',
            'Kuala Lumpur, Kuala Lumpur, Wilayah Persekutuan Kuala Lumpur, Malaysia; Remote US',
            'Kuala Lumpur, Malaysia, New York, NY',
            'Worldwide (headquarters in Kuala Lumpur, Malaysia)',
        ]
        for status in ('remote', 'hybrid'):
            for label in labels:
                with self.subTest(label=label, status=status):
                    self.assertFalse(excludes_new_york_location({'remote_status': status, 'location': label}))

    def test_other_arrangements_are_not_filtered(self):
        for status in ('unknown', 'on_site', None):
            with self.subTest(status=status):
                self.assertFalse(excludes_new_york_location({'remote_status': status, 'location': 'UK Only'}))
