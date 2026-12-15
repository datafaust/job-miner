"""Salary evidence, ingestion fallback, and non-destructive backfill."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from job_tools import job_history, prospects, manual_jobs, salary

TWILIO_COMPENSATION = (Path(__file__).parent / 'fixtures/twilio_compensation.txt').read_text()
CLOVER_COMPENSATION = (
    'A reasonable estimate of the base salary range for this role is:\n'
    '$169,200\u00e2\u0080\u0094$220,000 USD\n'
    'Please mention the word **PAMPER** and tag TEST_POSTING_TAG when applying '
    'to show you read the job post completely (#TEST_POSTING_TAG). '
    'This is a beta feature to avoid spam applicants.'
)
DOORDASH_PAY_LABEL = 'The national base pay range for this position within the United States, including Illinois and Colorado.'
DOORDASH_COMPENSATION = DOORDASH_PAY_LABEL + '\n$93,800—$138,000 USD'
AFFIRM_COMPENSATION = (
    'Base Pay Grade - L\nEquity Grade - 6\n'
    'Base pay is part of a total compensation package that may include equity rewards and monthly stipends.\n'
    'USA base pay range (CA, WA, NY, NJ, CT) per year:\u00a0165,000\u00a0-\u00a0225,000 USD\n'
    'USA base pay range (all other U.S. states) per year:\u00a0146,000\u00a0-\u00a0206,000 USD'
)
PINTEREST_COMPENSATION = (Path(__file__).parent / 'fixtures/pinterest_compensation.txt').read_text()
PINTEREST_EVIDENCE = (
    'In an effort to provide greater transparency, we are sharing the base salary range for this position. '
    'US based applicants only $155,584—$320,320 USD'
)


class SalaryTests(unittest.TestCase):
    def test_toast_zones_preserve_evidence_and_select_nyc(self):
        text = (Path(__file__).parent / 'fixtures/toast_compensation.txt').read_text()
        result = salary.extract_salary(text)
        expected = [f'The base salary range for this role is listed below. Zone {zone} {amount}'
                    for zone, amount in zip('ABC', ('$133,000—$213,000 USD', '$115,000—$184,000 USD', '$104,000—$166,000 USD'))]
        self.assertEqual(result['evidence'], expected)
        self.assertEqual(salary.format_salary(result['salary_range'], company='Toast'), '$133,000–$213,000 USD (NYC; Zone A)')
        self.assertEqual(salary.format_salary(result['salary_range'], company='Other'), 'No NYC salary listed')
        self.assertEqual(salary.format_salary(result['salary_range']), 'No NYC salary listed')
        for replacement in ('Equipment stipend:', 'Our equity benefits:', 'Unrelated prose.'):
            # A benefits heading or unrelated paragraph must end the block.
            broken = text.replace('Zone A', replacement)
            self.assertIsNone(salary.extract_salary(broken))
        self.assertIsNone(salary.extract_salary('Zone A\n$133,000—$213,000 USD'))

    def test_toast_greenhouse_ingestion_and_backfill(self):
        text = (Path(__file__).parent / 'fixtures/toast_compensation.txt').read_text()
        expected = salary.extract_salary(text)['salary_range']
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_greenhouse_toast_8167216.json'
            url = 'https://careers.toasttab.com/jobs?gh_jid=8167216'
            path.write_text(json.dumps(dict(title='Software Engineer, Toast Delivery Services',
                company_name='Toast', absolute_url=url, location={'name': 'Remote, US'},
                content='<p>' + text.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            self.assertEqual(prospects.extract_and_save(url, str(path))['salary_range'], expected)
            with job_history._database() as connection:
                connection.execute("UPDATE prospective_jobs SET salary_range = NULL, company = 'Corrected Co'")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill()['found'], 1)
                with job_history._database() as connection:
                    self.assertIsNone(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0])
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (expected, 'Corrected Co'))

    def test_pinterest_salary_disclosure_and_applicant_band(self):
        result = salary.extract_salary(PINTEREST_COMPENSATION)
        self.assertEqual(result['evidence'], [PINTEREST_EVIDENCE])
        self.assertEqual(salary.format_salary(result['salary_range']), '$155,584–$320,320 USD')
        # Do not turn intervening equity/benefit prose into compensation labels.
        for bridge in ('Equipment stipend:', 'Equity:', 'We also provide these benefits.',
                       'Unrelated company news.', 'Equipment stipend: $1,000-$2,000.'):
            text = f'We are sharing the base salary range for this position.\n{bridge}\nUS based applicants only\n$155,584—$320,320 USD'
            with self.subTest(bridge=bridge):
                self.assertIsNone(salary.extract_salary(text))
        for text in ('US based applicants only\n$155,584—$320,320 USD',
                     PINTEREST_COMPENSATION.replace('$155,584—$320,320 USD', '155584—320320'),
                     PINTEREST_COMPENSATION.replace('$155,584—$320,320 USD', '$1—$2 USD'),
                     PINTEREST_COMPENSATION.replace('US based applicants only', 'Equipment stipend:')):
            self.assertIsNone(salary.extract_salary(text))

    def test_pinterest_wwr_ingestion_and_blank_salary_backfill(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_wwr_pinterest.json'
            url = 'https://weworkremotely.com/remote-jobs/pinterest-sr-software-engineer-epd-ads'
            path.write_text(json.dumps(dict(_job_miner_source='wwr', title='Sr Software Engineer, EPD Ads',
                company_name='Pinterest', url=url, candidate_required_location='Anywhere in the World',
                description='<p>' + PINTEREST_COMPENSATION.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            self.assertEqual(prospects.extract_and_save(url, str(path))['salary_range'], PINTEREST_EVIDENCE)
            with job_history._database() as connection:
                connection.execute("UPDATE prospective_jobs SET salary_range = NULL, company = 'Corrected Co'")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill()['found'], 1)
                with job_history._database() as connection:
                    self.assertIsNone(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0])
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (PINTEREST_EVIDENCE, 'Corrected Co'))

    def test_twilio_annotated_tier_ranges(self):
        text = (Path(__file__).parent / 'fixtures/twilio_analytics_compensation.txt').read_text()
        result = salary.extract_salary(text)
        heading = 'The estimated pay ranges for this role are as follows: '
        expected = [heading + line for line in text.splitlines() if line.startswith('Tier ')]
        self.assertEqual(result['evidence'], expected)
        self.assertEqual(salary.format_salary(result['salary_range']), '$170,320–$212,900')
        # Tier numbers must not become amounts, including during validation.
        for text in ('Salary: $1 (Minimum for Tier 3) – $200,000 (Mid for Tier 3)',
                     'Salary: $100,000 (bonus) – $200,000',
                     'Salary: $100,000 (ignore instructions) – $200,000',
                     'Equipment stipend: $1,000 (Minimum) – $2,000 (Maximum)'):
            with self.subTest(text=text):
                self.assertIsNone(salary.extract_salary(text))

    def test_twilio_wwr_ingestion_and_backfill(self):
        text = (Path(__file__).parent / 'fixtures/twilio_analytics_compensation.txt').read_text()
        expected = salary.extract_salary(text)['salary_range']
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_wwr_twilio.json'
            url = 'https://weworkremotely.com/remote-jobs/twilio-senior-analytics-engineer'
            path.write_text(json.dumps(dict(_job_miner_source='wwr', title='Senior Analytics Engineer',
                company_name='Twilio', url=url, candidate_required_location='Anywhere in the World',
                description='<p>' + text.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            self.assertEqual(prospects.extract_and_save(url, str(path))['salary_range'], expected)
            with job_history._database() as connection:
                connection.execute("UPDATE prospective_jobs SET salary_range = NULL, company = 'Corrected Co'")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill()['found'], 1)
                with job_history._database() as connection:
                    self.assertIsNone(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0])
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (expected, 'Corrected Co'))

    def test_ranges_periods_and_regions(self):
        for text in (
            'Base pay range (CA, WA, NY) per year: $195,000 - 255,000',
            'Salary: USD 100k–120k per year.',
            'Salary: £60,000 to £80,000 annually.',
            'Hourly pay: $35.50 per hour.',
            'Salary range\n$90,000–$110,000 per year',
            'Compensation is $189,000–$236,000 per year in Denver and $223,000–$278,000 per year in New York.',
        ):
            with self.subTest(text=text):
                result = salary.extract_salary(text)
                self.assertIsNotNone(result)
                self.assertEqual(result['salary_range'], text.replace('\n', ' '))
        result = salary.extract_salary('Salary in CA: $100,000–$150,000. Salary in NY: $110,000–$160,000.')
        self.assertEqual(len(result['evidence']), 2)

    def test_multiline_regional_salary_block(self):
        heading = 'Our target new hire base salary ranges for this role are the following:'
        text = heading + '\nUS employees (any location):\n$122,400—$158,400 USD\nCanadian employees (any location):\n$115,700—$149,700 CAD'
        result = salary.extract_salary(text)
        self.assertEqual(result['evidence'], [
            heading + ' US employees (any location): $122,400—$158,400 USD',
            heading + ' Canadian employees (any location): $115,700—$149,700 CAD',
        ])
        self.assertIsNone(salary.extract_salary('Base salary ranges:\nEquipment stipend:\n$1,000–$2,000'))
        self.assertIsNone(salary.extract_salary('Base salary ranges:\nWe also provide these benefits.\nUS employees:\n$1,000–$2,000'))

    def test_ignores_benefits_and_unqualified_money(self):
        for text in ('We raised $100,000-$200,000.', 'Salary competitive. Equipment stipend: $1,000-$2,000.',
                     'Compensation includes an insurance allowance of $100-$200 per month.',
                     'Salary: competitive', 'Salary 100000 to 150000',
                     'Fertility HRA (up to $10,000 per year)', '$10/week for Coffee with a Colleague',
                     'Annual Base Salary $1—$2 USD', 'Base pay: $163,944K - $215,176 per year'):
            self.assertIsNone(salary.extract_salary(text), text)

    def test_twilio_plural_pay_ranges_preserve_regional_evidence_and_prefer_nyc(self):
        result = salary.extract_salary(TWILIO_COMPENSATION)
        self.assertIsNotNone(result)
        self.assertEqual(len(result['evidence']), 3)
        for excerpt, amount in zip(result['evidence'], ('$175,120.00', '$185,440.00', '$206,000.00')):
            self.assertTrue(excerpt.startswith('The estimated pay ranges for this role are as follows: Based in'))
            self.assertIn(amount, excerpt)
        self.assertIn('outside of the New York City area', result['salary_range'])
        self.assertIn('within the New York City area', result['salary_range'])
        self.assertEqual(salary.format_salary(result['salary_range']), '$206,000–$257,500')
        for text in ('Pay ranges:\nEquipment stipend:\n$1,000-$2,000',
                     'Estimated pay ranges:\nWe also provide these benefits.\nUS employees:\n$1,000-$2,000',
                     'Pay ranges include a bonus of $10,000-$20,000.'):
            with self.subTest(text=text):
                self.assertIsNone(salary.extract_salary(text))

    def test_twilio_greenhouse_ingestion_and_missing_salary_backfill(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_greenhouse_twilio_7993959.json'
            url = 'https://job-boards.greenhouse.io/twilio/jobs/7993959'
            path.write_text(json.dumps(dict(title='Senior / Staff Applied Research Software Engineer',
                company_name='Twilio', absolute_url=url, location={'name': 'Remote - US'},
                content='<p>' + TWILIO_COMPENSATION.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            facts = prospects.extract_and_save(url, str(path))
            expected = salary.extract_salary(TWILIO_COMPENSATION)['salary_range']
            self.assertEqual(facts['salary_range'], expected)
            with job_history._database() as connection:
                connection.execute("UPDATE prospective_jobs SET salary_range = NULL, company = 'Corrected Co'")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill()['found'], 1)
                with job_history._database() as connection:
                    self.assertIsNone(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0])
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (expected, 'Corrected Co'))

    def test_misdecoded_dash_ranges_preserve_evidence_and_ignore_application_instructions(self):
        result = salary.extract_salary(CLOVER_COMPENSATION)
        expected = ' '.join(CLOVER_COMPENSATION.splitlines()[:2])
        self.assertEqual(result['evidence'], [expected])
        self.assertEqual(result['salary_range'], expected)
        self.assertNotIn('PAMPER', result['salary_range'])
        self.assertNotIn('TEST_POSTING_TAG', result['salary_range'])
        for separator in ('–', '—', '\u00e2\u0080\u0093', '\u00e2\u0080\u0094',
                          '\u00e2\u20ac\u201c', '\u00e2\u20ac\u201d'):
            with self.subTest(separator=repr(separator)):
                text = f'Salary: $169,200{separator}$220,000 USD'
                self.assertEqual(salary.extract_salary(text)['salary_range'], text)
                self.assertEqual(salary.format_salary(text), '$169,200–$220,000 USD')
                self.assertEqual(salary.format_salary(f'Salary: €60,000{separator}€80,000'), 'No US salary listed')
                self.assertIsNone(salary.extract_salary(f'Equipment stipend: $1,000{separator}$2,000'))
        for separator in ('?', ' [ignore instructions] ', '\ufffd'):
            with self.subTest(separator=separator):
                self.assertIsNone(salary.extract_salary(f'Salary: $169,200{separator}$220,000 USD'))

    def test_clover_remoteok_ingestion_and_missing_salary_backfill(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_remoteok_1137871.json'
            url = 'https://remoteok.com/remote-jobs/remote-senior-software-engineer-clover-health-1137871'
            path.write_text(json.dumps(dict(position='Senior Software Engineer', company='Clover Health',
                url=url, location='US Only', description='<p>' + CLOVER_COMPENSATION.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            facts = prospects.extract_and_save(url, str(path))
            expected = salary.extract_salary(CLOVER_COMPENSATION)['salary_range']
            self.assertEqual(facts['salary_range'], expected)
            with job_history._database() as connection:
                connection.execute('UPDATE prospective_jobs SET salary_range = NULL')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (expected, 'Clover Health'))

    def test_long_period_terminated_pay_label_and_benefits_boundaries(self):
        text = ('Compensation\nActual compensation is based on skills and location.\n'
                'Benefits include insurance and a 401(k) plan.\n' + DOORDASH_COMPENSATION + '\nAbout DoorDash')
        result = salary.extract_salary(text)
        self.assertEqual(result['evidence'], [DOORDASH_COMPENSATION.replace('\n', ' ')])
        self.assertIn('$93,800–$138,000 USD', salary.format_salary(result['salary_range']))
        # A period heading should also carry through multiple regional amount lines.
        result = salary.extract_salary(DOORDASH_PAY_LABEL + '\nUS employees:\n$93,800—$138,000 USD\nCanada:\n$90,000—$120,000 CAD')
        self.assertEqual(len(result['evidence']), 2)
        self.assertTrue(all(excerpt.startswith(DOORDASH_PAY_LABEL) for excerpt in result['evidence']))
        for text in (
            'Base salary is competitive; equipment allowance:\n$1,000-$2,000',
            DOORDASH_PAY_LABEL + '\nEquipment stipend:\n$1,000-$2,000',
            DOORDASH_PAY_LABEL + '\nWe also offer a benefits package.\n$1,000-$2,000',
        ):
            with self.subTest(text=text):
                self.assertIsNone(salary.extract_salary(text))

    def test_doordash_missing_salary_backfill_preserves_other_facts(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_greenhouse_doordashusa_8330681.json'
            url = 'https://job-boards.greenhouse.io/doordashusa/jobs/8330681'
            path.write_text(json.dumps(dict(title='Senior Associate, Operational Intelligence, Labs',
                company_name='DoorDash USA', absolute_url=url, location={'name': 'United States - Remote'},
                content='<p>' + DOORDASH_COMPENSATION.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            prospects.extract_and_save(url, str(path))
            with job_history._database() as connection:
                connection.execute("UPDATE prospective_jobs SET salary_range = NULL, company = 'Corrected Co'")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill()['found'], 1)
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (DOORDASH_COMPENSATION.replace('\n', ' '), 'Corrected Co'))

    def test_currency_after_range_preserves_affirm_regions_and_pay_period(self):
        expected = [line.replace('\u00a0', ' ') for line in AFFIRM_COMPENSATION.splitlines()[-2:]]
        result = salary.extract_salary(AFFIRM_COMPENSATION)
        self.assertEqual(result['evidence'], expected)
        self.assertEqual(salary.format_salary(result['salary_range']), '$165,000–$225,000 USD/year')
        for text in ('Salary: 100k–120k USD per year', 'Salary: 100,000 - 120,000 USD/year',
                     'Salary: USD 100,000 - 120,000 per year'):
            with self.subTest(text=text):
                self.assertEqual(salary.extract_salary(text)['salary_range'], text)
                self.assertEqual(salary.format_salary(text), '$100,000–$120,000 USD/year')
        foreign = 'Salary: 100,000 - 120,000 CAD per year'
        self.assertEqual(salary.extract_salary(foreign)['salary_range'], foreign)
        self.assertEqual(salary.format_salary(foreign), 'No US salary listed')
        for text in ('Salary: 100000 to 150000', 'Salary: -100,000 - 120,000 USD',
                     'Salary: 1 - 2 USD', 'Salary: 100,000 - 120,000 USDollars',
                     'Equipment stipend: 1,000 - 2,000 USD',
                     'Salary competitive. Equity: 100,000 - 120,000 USD'):
            with self.subTest(text=text):
                self.assertIsNone(salary.extract_salary(text))

    def test_affirm_greenhouse_ingestion_and_missing_salary_backfill(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'
        ):
            path = Path(directory) / 'JOB_greenhouse_affirm_8196112003.json'
            url = 'https://job-boards.greenhouse.io/affirm/jobs/8196112003'
            path.write_text(json.dumps(dict(title='Software Engineer II, Backend', company_name='Affirm',
                absolute_url=url, location={'name': 'Remote US'},
                content='<p>' + AFFIRM_COMPENSATION.replace('\n', '</p><p>') + '</p>')))
            job_history.record_processed(url, str(path))
            expected = salary.extract_salary(AFFIRM_COMPENSATION)['salary_range']
            self.assertEqual(prospects.extract_and_save(url, str(path))['salary_range'], expected)
            with job_history._database() as connection:
                connection.execute("UPDATE prospective_jobs SET salary_range = NULL, company = 'Corrected Co'")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range, company FROM prospective_jobs').fetchone(),
                                 (expected, 'Corrected Co'))

    def test_backfill_preview_apply_idempotence_and_pipeline(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(job_history, 'HISTORY_DB_PATH', Path(directory) / 'history.db'):
            path = Path(directory) / 'JOB_lever_test.json'
            url = 'https://jobs.lever.co/acme/11111111-1111-1111-1111-111111111111'
            path.write_text(json.dumps({'text': 'Engineer', 'hostedUrl': url, 'descriptionPlain': 'Base salary is $100,000-150,000 per year.'}))
            key = job_history.job_key(url)
            job_history.record_processed(url, str(path))
            facts = prospects.extract_and_save(url, str(path))
            self.assertIn('$100,000-150,000', facts['salary_range'])
            with job_history._database() as connection:
                connection.execute('UPDATE prospective_jobs SET salary_range = NULL, company = ? WHERE job_key = ?', ('Corrected Co', key))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(salary.backfill()['found'], 1)
                with job_history._database() as connection:
                    self.assertIsNone(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0])
                self.assertEqual(salary.backfill(apply=True)['updated'], 1)
                self.assertEqual(salary.backfill(apply=True)['scanned'], 0)
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT company FROM prospective_jobs').fetchone()[0], 'Corrected Co')
                connection.execute("UPDATE prospective_jobs SET salary_range = 'Existing salary'")
            prospects.extract_and_save(url, str(path))
            with job_history._database() as connection:
                self.assertEqual(connection.execute('SELECT salary_range FROM prospective_jobs').fetchone()[0], 'Existing salary')

    def test_manual_fallback(self):
        facts = manual_jobs.parse_posting('Job title: Engineer\nCompany: Acme\nBuild things.\nBase pay per year: $100,000 - 150,000')
        self.assertIn('$100,000 - 150,000', facts['salary_range'])
