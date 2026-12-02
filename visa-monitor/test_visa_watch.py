from html import escape
import os
from pathlib import Path
import smtplib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import visa_watch as watch

NOW = datetime(2026, 10, 12, 16, 30, tzinfo=timezone.utc)


CVS_HEADERS = ["Visa Location", "Visa Type", "Earliest Date", "Slots on Earliest Date",
               "Total Dates Available", "Last Seen At", "Relative Last Reported"]
SW_HEADERS = ["Post / Consulate", "Type", "Visa Category", "Earliest Available Date",
              "Seen At (your time)", "Actions"]


def table(headers, *rows):
    def tr(cells, tag):
        return '<tr>' + ''.join(f'<{tag}>{escape(str(v))}</{tag}>' for v in cells) + '</tr>'
    return '<table>' + tr(headers, 'th') + ''.join(tr(row, 'td') for row in rows) + '</table>'


def page(**changes):
    slot = dict(location="HYDERABAD VAC", category="H-1B (Regular)", day="25 Nov, 26",
                available=2, count=2, stamp="12 Oct 2026, 04:20 PM", relative="10 minutes ago")
    slot.update(changes)
    return table(CVS_HEADERS, list(slot.values()))


class ParserTests(unittest.TestCase):
    def test_exact_report_and_utc_conversion(self):
        report, = watch.parse_reports(page(), NOW)
        self.assertEqual(report.appointment.isoformat(), '2026-11-25')
        self.assertEqual(report.reported_at.astimezone(watch.INDIA).strftime('%H:%M %Z'), '21:50 IST')
        self.assertEqual(report.reported_at.astimezone(watch.CHICAGO).strftime('%H:%M %Z'), '11:20 CDT')

    def test_hidden_date_is_not_inferred(self):
        report, = watch.parse_reports(page(day='LOGIN'), NOW)
        self.assertIsNone(report.appointment)
        self.assertIn('December availability unconfirmed', watch.alert_copy(report)[1])

    def test_no_false_openings(self):
        cases = [dict(stamp='12 Oct 2026, 04:09 PM'), dict(stamp='12 Oct 2026, 04:31 PM'),
                 dict(stamp='1 min ago'), dict(location='HYDERABAD CONSULAR UNVERIFIED'), dict(location='CHENNAI VAC'),
                 dict(category='H-1B (Interview Waiver)'), dict(day='12 Oct, 26'), dict(day='Not available'),
                 dict(count=0)]
        for changes in cases:
            with self.subTest(changes=changes):
                self.assertEqual(watch.parse_reports(page(**changes), NOW), [])

    def test_unknown_table_fails_closed(self):
        with self.assertRaises(watch.SourceError):
            watch.parse_reports('<p>H1B Hyderabad VAC available today</p>', NOW)

    def test_slotwatch_requires_exact_location_stage_and_absolute_time(self):
        row = ['Hyderabad', 'OFC Biometrics', 'H1B', '25 Nov 2026 2 new dates',
               '12 Oct, 9:50 pm IST 10 min ago', 'Inspect']
        report, = watch.parse_reports(table(SW_HEADERS, row), NOW, watch.SLOTWATCH)
        self.assertEqual(report.dates_count, 2)
        self.assertEqual(report.reported_at, NOW - timedelta(minutes=10))
        for i, value in [(0, 'Chennai'), (1, 'Other'), (2, 'B1/B2'), (4, '10 min ago')]:
            other = row.copy()
            other[i] = value
            self.assertEqual(watch.parse_reports(table(SW_HEADERS, other), NOW, watch.SLOTWATCH), [])

    def test_dedup_ignores_relative_refresh_and_overlapping_sources(self):
        report, = watch.parse_reports(page(), NOW)
        refreshed, = watch.parse_reports(page(relative='1 min ago'), NOW)
        self.assertEqual(report.key, refreshed.key)
        self.assertTrue(watch.matches_recent(report, {'recent': [
            {'seen': report.reported_at.isoformat(), 'count': 2, 'day': None}]}))

    def test_hidden_same_count_report_needs_independent_new_evidence(self):
        first, = watch.parse_reports(page(day='LOGIN'), NOW)
        recent = {'recent': [{'seen': first.reported_at.isoformat(), 'count': first.dates_count,
                              'day': None, 'stage': first.stage, 'source': first.source,
                              'earliest_slots': first.earliest_slots}]}
        refresh, = watch.parse_reports(page(day='LOGIN', stamp='12 Oct 2026, 04:25 PM'), NOW)
        separate, = watch.parse_reports(page(day='LOGIN', stamp='12 Oct 2026, 04:26 PM', available=3), NOW)
        self.assertTrue(watch.matches_recent(refresh, recent))
        self.assertFalse(watch.matches_recent(separate, recent))
        row = ['Hyderabad', 'OFC Biometrics', 'H1B', '25 Nov 2026 2 new dates',
               '12 Oct, 9:53 pm IST 7 min ago', 'Inspect']
        duplicate, = watch.parse_reports(table(SW_HEADERS, row), NOW, watch.SLOTWATCH)
        self.assertTrue(watch.matches_recent(duplicate, recent))

    def test_both_stages_are_distinct_in_sources_delivery_and_dedup(self):
        vac, = watch.parse_reports(page(), NOW)
        interview, = watch.parse_reports(page(location='HYDERABAD'), NOW)
        row = ['Hyderabad', 'Interview', 'H1B', '25 Nov 2026 2 new dates',
               '12 Oct, 9:50 pm IST 10 min ago', 'Inspect']
        sw, = watch.parse_reports(table(SW_HEADERS, row), NOW, watch.SLOTWATCH)
        self.assertEqual(interview.stage, sw.stage)
        self.assertNotEqual(vac.stage, interview.stage)
        self.assertNotEqual(vac.key, interview.key)
        self.assertIn('consular interview', watch.spoken_copy(interview))
        self.assertFalse(watch.matches_recent(interview, {'recent': [
            {'seen': vac.reported_at.isoformat(), 'count': 2, 'day': None, 'stage': vac.stage}]}))

    def test_chicago_dst_uses_date_specific_offset(self):
        winter = datetime(2026, 11, 10, 16, tzinfo=timezone.utc)
        self.assertEqual(winter.astimezone(watch.CHICAGO).strftime('%H:%M %Z'), '10:00 CST')

    def test_retry_after_is_respected(self):
        self.assertEqual(watch.retry_delay('7200', NOW), 7200)
        self.assertGreaterEqual(watch.retry_delay('Mon, 12 Oct 2026 18:30:00 GMT', NOW), 7200)


class FakeSMTP:
    behavior = 'accept'
    calls = 0
    def __init__(self, *args, **kwargs): pass
    def ehlo(self): pass
    def login(self, *args): pass
    def mail(self, *args): return 250, b'ok'
    def rcpt(self, *args): return 250, b'ok'
    def data(self, *args):
        type(self).calls += 1
        if self.behavior == 'uncertain':
            raise smtplib.SMTPServerDisconnected('disconnect after data')
        if self.behavior == 'reject':
            return 450, b'temporary rejection'
        return 250, b'ok'
    def quit(self): raise smtplib.SMTPServerDisconnected('quit disconnected')
    def close(self): pass


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'state.json'
        self.state = watch.load_state(self.path)
        self.env = patch.dict(os.environ, {'SMTP_USERNAME': 'sender@example.com',
                              'SMTP_PASSWORD': 'test-password', 'EMAIL_TO': 'recipient@example.com'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.smtp = patch.object(watch.smtplib, 'SMTP_SSL', FakeSMTP)
        self.smtp.start()
        self.addCleanup(self.smtp.stop)
        FakeSMTP.calls = 0

    def test_acceptance_recorded_after_data_even_if_quit_fails(self):
        FakeSMTP.behavior = 'accept'
        watch.send_message(watch.compose(None, 'key'), 'key', self.state, self.path)
        self.assertEqual(watch.load_state(self.path)['reports']['key']['status'], 'accepted')
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_ambiguous_data_never_marked_accepted(self):
        FakeSMTP.behavior = 'uncertain'
        with self.assertRaises(watch.DeliveryUncertain):
            watch.send_message(watch.compose(None, 'key'), 'key', self.state, self.path)
        self.assertEqual(watch.load_state(self.path)['reports']['key']['status'], 'pending')

    def test_definite_rejection_can_retry(self):
        FakeSMTP.behavior = 'reject'
        with self.assertRaises(smtplib.SMTPException):
            watch.send_message(watch.compose(None, 'key'), 'key', self.state, self.path)
        self.assertNotIn('key', watch.load_state(self.path)['reports'])

    def test_existing_pending_report_is_not_resent(self):
        now = datetime.now(timezone.utc)
        report = watch.Report(None, now, now.isoformat(), 2)
        self.state['reports'][report.key] = {'status': 'pending'}
        watch.save_state(self.path, self.state)
        with patch.object(watch, 'fetch_document', return_value=(page(), 120, None)), patch.object(watch, 'parse_reports', return_value=[report]):
            watch.check_once(self.path, 120)
        self.assertEqual(FakeSMTP.calls, 0)

    def test_second_source_survives_403_and_pushes_once(self):
        now = datetime.now(timezone.utc)
        report = watch.Report(None, now, now.isoformat(), 2, watch.SLOTWATCH)
        def fetch(url, *_):
            return (None, 3600, 'HTTP 403') if url == watch.SOURCE else ('fixture', 120, None)
        with patch.object(watch, 'fetch_document', side_effect=fetch), patch.object(watch, 'parse_reports', return_value=[report]), patch.object(watch.audible_push, 'config'), patch.object(watch.audible_push, 'send') as send:
            self.assertTrue(watch.check_once(self.path, 120, channel='push'))
            self.assertFalse(watch.check_once(self.path, 120, channel='push'))
            send.assert_called_once()
        self.assertEqual(watch.load_state(self.path)['reports'][report.key]['status'], 'accepted')

    def test_push_requests_siren_and_priority(self):
        from urllib.parse import parse_qs
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"status":1}'
        with patch.object(watch.audible_push, 'config', return_value=('x', 'y')), patch.object(watch.audible_push, 'urlopen', return_value=response) as request:
            watch.audible_push.send('test', 'not an opening')
        payload = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(payload['sound'], ['siren'])
        self.assertEqual(payload['priority'], ['1'])

    def test_call_is_one_outbound_request_with_escaped_speech(self):
        from urllib.parse import parse_qs
        from xml.etree.ElementTree import fromstring
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.status = 201
        response.__enter__.return_value.read.return_value = ('{"sid":"CA' + 'a'*32 + '"}').encode()
        call = watch.phone_call
        with patch.object(call, 'config', return_value=('AC'+'0'*32, 'x', '+12025550100', '+12025550101')), patch.object(call, 'urlopen', return_value=response) as req:
            call.send('Hyderabad <test> & no actual opening')
        data = parse_qs(req.call_args.args[0].data.decode())
        self.assertEqual(data['To'], ['+12025550101'])
        self.assertEqual(data['Timeout'], ['20'])
        self.assertEqual(fromstring(data['Twiml'][0]).findtext('Say'), 'Hyderabad <test> & no actual opening')
        req.assert_called_once()

    def test_ambiguous_call_is_not_called_twice(self):
        now = datetime.now(timezone.utc)
        report = watch.Report(None, now, now.isoformat(), 2, watch.SLOTWATCH)
        with patch.object(watch, 'fetch_document', return_value=('fixture', 120, None)), patch.object(watch, 'parse_reports', return_value=[report]), patch.object(watch.phone_call, 'config'), patch.object(watch.phone_call, 'send', side_effect=TimeoutError) as send:
            with self.assertRaises(TimeoutError):
                watch.check_once(self.path, 120, channel='call')
            data = watch.load_state(self.path)
            data['sources'] = {}
            watch.save_state(self.path, data)
            self.assertTrue(watch.check_once(self.path, 120, channel='call'))
            send.assert_called_once()
        self.assertEqual(watch.load_state(self.path)['reports'][report.key]['status'], 'pending')


if __name__ == '__main__':
    unittest.main()
