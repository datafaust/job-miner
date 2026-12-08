"""Compact salary display prefers NY and preserves evidence in storage."""
import unittest
from job_tools.salary import format_salary
from job_tools import job_history
from tests import test_job_web


class SalaryDisplayTests(unittest.TestCase):
    def test_regional_preference(self):
        heading = 'Our target new hire base salary ranges for this role are the following: '
        text = heading + 'US employees (any location): $122,400—$158,400 USD | ' + heading + 'Canadian employees (any location): $115,700—$149,700 CAD'
        self.assertEqual(format_salary(text), '$122,400–$158,400 USD')
        self.assertEqual(format_salary('US: $100k-$140k/year | New York: $120k-$160k/year'), '$120,000–$160,000/year')
        self.assertEqual(format_salary('Compensation is $100k-$140k per year in Denver and $120k-$160k per year in San Francisco and New York.'), '$120,000–$160,000/year')
        self.assertEqual(format_salary('US: $100k-$140k | Outside of New York: $90k-$110k'), '$100,000–$140,000')

    def test_units_and_ambiguous_regions(self):
        self.assertEqual(format_salary('$35.50 per hour'), '$35.50/hour')
        self.assertEqual(format_salary('USD 100k–120k annually'), '$100,000–$120,000 USD/year')
        self.assertEqual(format_salary('$6,250/month'), '$6,250/month')
        self.assertEqual(format_salary('California: $100k-$140k | Washington: $110k-$150k'), 'No NYC salary listed')
        self.assertEqual(format_salary('Canada: $100k-$140k CAD'), 'No US salary listed')
        self.assertEqual(format_salary('Competitive'), 'Competitive')
        self.assertEqual(format_salary(None), '—')
        self.assertEqual(format_salary('$100,000 - $120,000 (Adzuna estimate)'), '$100,000–$120,000 (Adzuna estimate)')

    def test_nyc_precedes_state_and_national_bands(self):
        for city in ('NYC', 'New York City', 'Manhattan', 'Brooklyn'):
            value = f'NY: $100k-$150k | {city}: $140k-$180k | US: $90k-$130k'
            self.assertEqual(format_salary(value), '$140,000–$180,000', city)
        value = 'New York (outside of NYC): $100k-$140k | New York (within the NYC area): $140k-$180k'
        self.assertEqual(format_salary(value), '$140,000–$180,000')
        value = 'California (outside of San Francisco), New York: $140k-$180k | US: $90k-$130k'
        self.assertEqual(format_salary(value), '$140,000–$180,000')

    def test_nearby_references_are_labeled_and_do_not_override_applicable_pay(self):
        nearby = 'New Jersey: $110k-$150k | Connecticut: $90k-$130k | California: $150k-$200k'
        self.assertEqual(format_salary(nearby), '$110,000–$150,000 (New Jersey; nearby reference, NYC pay not listed)')
        self.assertEqual(format_salary(nearby + ' | US: $100k-$140k'), '$100,000–$140,000')
        self.assertEqual(format_salary(nearby + ' | Salary: $100k-$140k'), '$100,000–$140,000')
        for label in ('New York (outside of NYC)', 'Upstate New York', 'New York (excluding NYC)', 'New York excluding NYC'):
            value = label + ': $90k-$130k | US: $100k-$140k'
            self.assertEqual(format_salary(value), '$100,000–$140,000', label)
        self.assertEqual(format_salary('US excluding NYC: $90k-$130k'), 'No NYC salary listed')
        self.assertEqual(format_salary('Texas: $90k-$130k | MA: $100k-$140k'), 'No NYC salary listed')


class SalaryDisplayWebTests(unittest.TestCase):
    setUp = test_job_web.JobWebTests.setUp
    save_idealist = test_job_web.JobWebTests.save_idealist

    def test_toast_company_context_selects_zone_a_on_both_pages(self):
        from pathlib import Path
        from job_tools.salary import extract_salary
        text = (Path(__file__).parent / 'fixtures/toast_compensation.txt').read_text()
        original = extract_salary(text)['salary_range']
        key = self.save_idealist('c' * 32, 'Toast Job')
        with job_history._database() as connection:
            connection.execute('UPDATE prospective_jobs SET salary_range=?, company=? WHERE job_key=?',
                               (original, 'Toast', key))
        for route in ('/', f'/jobs/{key}'):
            page = self.client.get(route)
            self.assertEqual(page.status_code, 200)
            self.assertIn('$133,000–$213,000 USD (NYC; Zone A)'.encode(), page.data)
            self.assertNotIn('$115,000–$184,000'.encode(), page.data)
            self.assertNotIn('$104,000–$166,000'.encode(), page.data)
        with job_history._database() as connection:
            self.assertEqual(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0], original)

    def test_list_and_detail_show_only_nyc_band(self):
        key = self.save_idealist('b' * 32, 'Regional Pay Job')
        original = 'NY: $100k-$150k | NYC: $140k-$180k | California: $120k-$170k'
        with job_history._database() as connection:
            connection.execute('UPDATE prospective_jobs SET salary_range=? WHERE job_key=?', (original, key))
        for route in ('/', f'/jobs/{key}'):
            page = self.client.get(route)
            self.assertEqual(page.status_code, 200)
            self.assertIn('$140,000–$180,000'.encode(), page.data)
            self.assertNotIn('$100,000–$150,000'.encode(), page.data)
            self.assertNotIn('$120,000–$170,000'.encode(), page.data)
        with job_history._database() as connection:
            self.assertEqual(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0], original)

    def test_shared_formatter_does_not_change_saved_evidence(self):
        key = self.save_idealist('a' * 32, 'Important Job')
        original = 'Base salary ranges: US employees: $122,400—$158,400 USD | Base salary ranges: Canadian employees: $115,700—$149,700 CAD'
        with job_history._database() as connection:
            connection.execute('UPDATE prospective_jobs SET salary_range=? WHERE job_key=?', (original, key))
        for route in ('/', f'/jobs/{key}'):
            page = self.client.get(route)
            self.assertEqual(page.status_code, 200)
            self.assertIn('$122,400–$158,400 USD'.encode(), page.data)
            self.assertNotIn(b'Canadian employees', page.data)
        with job_history._database() as connection:
            self.assertEqual(connection.execute('SELECT salary_range FROM prospective_jobs WHERE job_key=?', (key,)).fetchone()[0], original)
