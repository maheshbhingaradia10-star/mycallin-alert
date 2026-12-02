#!/usr/bin/env python3
"""Check public Hyderabad H-1B stamping reports and dispatch email or audible push."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from public_reports import CVS, SLOTWATCH, WINDOW, VAC, cvs_rows, slotwatch_rows
import audible_push
import phone_call
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email import policy
from email.utils import format_datetime, parsedate_to_datetime, parseaddr
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import smtplib
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

SOURCE = CVS
UTC = timezone.utc
INDIA = ZoneInfo('Asia/Kolkata')
CHICAGO = ZoneInfo('America/Chicago')
MIN_INTERVAL = 120
LOG = logging.getLogger('visa_watch')


class SourceError(Exception):
    pass


class DeliveryUncertain(Exception):
    """SMTP DATA may have been accepted; automatic retries are suppressed."""


@dataclass(frozen=True)
class Report:
    appointment: date | None
    reported_at: datetime
    image_hash: str
    dates_count: int
    source: str = SOURCE
    stage: str = VAC
    earliest_slots: int | None = None

    @property
    def key(self):
        # Same screenshot is not re-alerted if the snapshot timestamp changes.
        location = 'HYDERABAD VAC' if self.stage == VAC else 'HYDERABAD CONSULAR'
        raw = f'{self.source}|{location}|H-1B (Regular)|{self.image_hash}|{self.appointment}'
        return hashlib.sha256(raw.encode()).hexdigest()


def parse_reports(document: str, now: datetime, source=SOURCE) -> list[Report]:
    parser = cvs_rows if source == SOURCE else slotwatch_rows
    try:
        return [Report(day, stamp, stamp.isoformat(), count, source, stage, slots)
                for day, stamp, count, stage, slots in parser(document, now)]
    except ValueError as error:
        raise SourceError(str(error)) from None


def load_state(path: Path):
    if not path.exists():
        return {'version': 1, 'reports': {}, 'next_fetch_at': 0}
    state = json.loads(path.read_text())
    if state.get('version') != 1 or not isinstance(state.get('reports'), dict):
        raise ValueError('invalid state; refusing to lose deduplication records')
    return state


def save_state(path: Path, state):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as output:
            json.dump(state, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def state_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def retry_delay(value, now):
    if not value:
        return 300
    try:
        return max(MIN_INTERVAL, int(value))
    except (TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                return 300
            return max(MIN_INTERVAL, int((parsed - now).total_seconds()) + 1)
        except (TypeError, ValueError, OverflowError):
            return 300


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise SourceError('unexpected source redirect')


def fetch_document(source, now, interval):
    request = urllib.request.Request(source, headers={
        'User-Agent': 'VisaAvailabilityMonitor/2.0 (personal public-report reader)',
        'Accept': 'text/html',
    })
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(request, timeout=8) as response:
            if response.status != 200 or 'text/html' not in response.headers.get('Content-Type', ''):
                return None, interval, 'unexpected content'
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                return None, interval, 'response too large'
            return raw.decode('utf-8', errors='strict'), interval, None
    except urllib.error.HTTPError as error:
        delay = interval
        if error.code in (429, 503):
            delay = max(interval, retry_delay(error.headers.get('Retry-After'), now))
        elif error.code in (401, 403):
            delay = max(interval, 3600)
        return None, delay, f'HTTP {error.code}'
    except (OSError, SourceError, UnicodeError):
        return None, interval, 'network or response failure'


def alert_copy(report):
    if report is None:
        return ('SETUP TEST: Hyderabad H-1B',
                'Siren test only. No visa appointment opening is being reported.')
    when = report.reported_at
    date_info = (f'Earliest: {report.appointment:%d %b %Y}.' if report.appointment
                 else 'Dates hidden; December availability unconfirmed.')
    return (f'Hyderabad H-1B {report.stage}',
            f'{report.dates_count} {report.stage} dates reported. {date_info} Seen '
            f'{when.astimezone(CHICAGO):%d %b %H:%M %Z} / {when.astimezone(INDIA):%d %b %H:%M %Z}. '
            f'Community report, not confirmed bookable. Source: {report.source}')


def email_config():
    user = os.environ.get('SMTP_USERNAME', '').strip()
    password = os.environ.get('SMTP_PASSWORD', '').replace(' ', '').strip()
    recipient = os.environ.get('EMAIL_TO', '').strip()
    for address in (user, recipient):
        if '\r' in address or '\n' in address or parseaddr(address)[1] != address or '@' not in address:
            raise ValueError('SMTP_USERNAME and EMAIL_TO must be individual email addresses')
    if not password:
        raise ValueError('SMTP_PASSWORD is required')
    return user, password, recipient


def compose(report: Report | None, key: str):
    user, _, recipient = email_config()
    msg = EmailMessage()
    msg['From'] = user
    msg['To'] = recipient
    msg['Date'] = format_datetime(datetime.now(UTC))
    msg['Message-ID'] = f'<visa-watch-{key}@{user.split("@", 1)[1]}>'
    title, body = alert_copy(report)
    msg['Subject'] = title
    msg.set_content(body + '\n\nOfficial booking portal: ' + audible_push.PORTAL + '\n')
    return msg


def send_message(msg, key, state, state_path):
    user, password, recipient = email_config()
    # SMTP debug logging is deliberately never enabled.
    smtp = smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=30, context=ssl.create_default_context())
    try:
        smtp.ehlo()
        smtp.login(user, password)
        code, _ = smtp.mail(user)
        if code != 250:
            raise smtplib.SMTPException('sender rejected')
        code, _ = smtp.rcpt(recipient)
        if code not in (250, 251):
            raise smtplib.SMTPException('recipient rejected')
        # Durable pending marker precedes DATA: a crash must not create duplicates.
        state['reports'][key] = {'status': 'pending', 'started_at': datetime.now(UTC).isoformat()}
        save_state(state_path, state)
        try:
            code, _ = smtp.data(msg.as_bytes(policy=policy.SMTP))
        except smtplib.SMTPDataError:
            # A definite refusal to begin DATA cannot have delivered the message.
            del state['reports'][key]
            save_state(state_path, state)
            raise
        except Exception:
            raise DeliveryUncertain('SMTP acknowledgement unknown; automatic retry suppressed') from None
        if code != 250:
            del state['reports'][key]
            save_state(state_path, state)
            raise smtplib.SMTPException('message rejected')
        state['reports'][key] = {'status': 'accepted', 'accepted_at': datetime.now(UTC).isoformat()}
        save_state(state_path, state)
        LOG.info('SMTP accepted message key=%s; inbox delivery is unverified', key[:12])
    finally:
        # QUIT errors must never change an already confirmed DATA result.
        try:
            smtp.quit()
        except Exception:
            smtp.close()


def matches_recent(report, state):
    day = report.appointment.isoformat() if report.appointment else None
    candidates = [
        (datetime.fromisoformat(item['seen']), item)
        for item in state.get('recent', [])
        if item.get('stage', VAC) == report.stage and item['count'] == report.dates_count
    ]
    candidates = [(stamp, item) for stamp, item in candidates
                  if abs(stamp - report.reported_at) <= WINDOW]
    same_source = [(stamp, item) for stamp, item in candidates
                   if item.get('source') == report.source]
    if same_source:
        stamp, latest = max(same_source, key=lambda entry: entry[0])
        if report.reported_at <= stamp:
            return True
        prior_slots = latest.get('earliest_slots')
        if day and latest['day'] and latest['day'] != day:
            return False
        # A timestamp-only refresh is not new. An increase in a visible
        # inventory count is evidence even when the dates require sign-in.
        if (prior_slots is not None and report.earliest_slots is not None
                and report.earliest_slots > prior_slots):
            return False
    return any(not item['day'] or not day or item['day'] == day
               for _, item in candidates)


def spoken_copy(report):
    if report is None:
        return 'Test only. This is your Hyderabad visa call test. No opening is being reported.'
    day = (f'Earliest reported date: {report.appointment:%B %d, %Y}.'
           if report.appointment else 'The dates are hidden.')
    return (f'Hyderabad H one B {report.stage} alert. {report.dates_count} dates reported. '
            f'{day} Availability is not confirmed. Check the official visa portal now.')


def push_report(report, key, state, state_path, channel='push'):
    provider = phone_call if channel == 'call' else audible_push
    provider.config()
    state['reports'][key] = {'status': 'pending'}
    save_state(state_path, state)
    try:
        if channel == 'call':
            provider.send(spoken_copy(report))
        else:
            provider.send(*alert_copy(report))
    except urllib.error.HTTPError as error:
        if error.code in (400, 401, 403, 429):
            del state['reports'][key]
            save_state(state_path, state)
        raise
    state['reports'][key] = {'status': 'accepted'}
    save_state(state_path, state)
    LOG.info('%s API accepted request; device delivery is unverified', channel)


def check_once(state_path: Path, interval: int, dry_run=False, channel='email'):
    with state_lock(state_path):
        state = load_state(state_path)
        now = datetime.now(UTC)
        if 'sources' not in state:
            state['sources'] = {SOURCE: state.get('next_fetch_at', 0)}
        pending = [url for url in (SOURCE, SLOTWATCH)
                   if now.timestamp() >= state['sources'].get(url, 0)]
        if not pending:
            LOG.info('Both public sources are in backoff; no availability claim made')
            return False
        succeeded = False
        total = 0
        state['recent'] = [item for item in state.get('recent', [])
                           if now - datetime.fromisoformat(item['seen']) <= 2 * WINDOW]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(fetch_document, url, now, interval): url for url in pending}
            for future in as_completed(futures):
                url = futures[future]
                document, delay, error = future.result()
                state['sources'][url] = now.timestamp() + delay
                save_state(state_path, state)
                if error:
                    LOG.warning('%s check failed: %s', 'CheckVisaSlots' if url == SOURCE else 'SlotWatch', error)
                    continue
                try:
                    observations = parse_reports(document, datetime.now(UTC), url)
                except SourceError as error:
                    LOG.warning('source format changed: %s', error)
                    continue
                succeeded = True
                total += len(observations)
                if dry_run:
                    continue
                # Do not hold a fresh alert while the other source is stalled.
                for report in observations:
                    if not timedelta(0) <= datetime.now(UTC) - report.reported_at <= WINDOW:
                        continue
                    if report.key in state['reports'] or matches_recent(report, state):
                        continue
                    try:
                        if channel in ('push', 'call'):
                            push_report(report, report.key, state, state_path, channel)
                        else:
                            send_message(compose(report, report.key), report.key, state, state_path)
                    finally:
                        if report.key in state['reports']:
                            state['recent'].append({'seen': report.reported_at.isoformat(), 'count': report.dates_count,
                                                    'stage': report.stage, 'day': report.appointment.isoformat() if report.appointment else None,
                                                    'source': report.source, 'earliest_slots': report.earliest_slots})
                            save_state(state_path, state)
        LOG.info('qualifying public reports=%d%s', total, ' (dry run)' if dry_run else '')
        return succeeded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--once', action='store_true')
    modes.add_argument('--loop', action='store_true')
    modes.add_argument('--test-email', action='store_true')
    modes.add_argument('--test-push', action='store_true')
    modes.add_argument('--test-call', action='store_true')
    parser.add_argument('--channel', choices=('email', 'push', 'call'), default=os.getenv('VISA_ALERT_CHANNEL') or 'email')
    parser.add_argument('--interval', type=int, default=120, help='seconds; minimum 120 (source publishes every 2 minutes)')
    parser.add_argument('--state', type=Path, default=Path('state/visa-watch.json'))
    parser.add_argument('--duration', type=int, default=0, help='stop looping after this many seconds; 0 runs until stopped')
    parser.add_argument('--dry-run', action='store_true', help='fetch and validate source without sending email')
    args = parser.parse_args()
    if args.interval < MIN_INTERVAL:
        parser.error('minimum interval is 120 seconds')
    if args.duration < 0:
        parser.error('duration must not be negative')
    if (args.test_email or args.test_push or args.test_call) and args.dry_run:
        parser.error('a delivery test cannot be combined with --dry-run')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if args.test_call:
        try:
            phone_call.send(spoken_copy(None))
            LOG.info('Test call accepted; confirm the phone rang and played the test')
            return 0
        except Exception as error:
            LOG.error('setup call failed (%s); call not confirmed', type(error).__name__)
            return 1
    if args.test_push:
        try:
            audible_push.send(*alert_copy(None))
            LOG.info('Siren test accepted; confirm sound on the iPhone')
            return 0
        except Exception as error:
            LOG.error('push setup test failed (%s); delivery not confirmed', type(error).__name__)
            return 1
    if args.test_email:
        try:
            with state_lock(args.state):
                state = load_state(args.state)
                key = 'setup-' + hashlib.sha256(os.urandom(32)).hexdigest()
                send_message(compose(None, key), key, state, args.state)
            return 0
        except Exception as error:
            LOG.error('setup email failed (%s); delivery not confirmed', type(error).__name__)
            return 1
    deadline = time.monotonic() + args.duration if args.duration else None
    healthy = False
    while True:
        cycle_start = time.monotonic()
        try:
            ok = check_once(args.state, args.interval, args.dry_run, args.channel)
            healthy = healthy or ok
        except Exception as error:
            if isinstance(error, SourceError):
                # SourceError contains only our fixed diagnostic strings/status codes.
                LOG.error('source check failed: %s; no availability claim made', error)
            else:
                LOG.error('check failed (%s); no availability claim made', type(error).__name__)
            if not args.loop:
                return 1
        if not args.loop:
            return 0 if healthy else 1
        sleep_for = max(0, cycle_start + args.interval - time.monotonic())
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return 0 if healthy else 1
            time.sleep(min(sleep_for, remaining))
            if time.monotonic() >= deadline:
                return 0 if healthy else 1
        else:
            time.sleep(sleep_for)


if __name__ == '__main__':
    raise SystemExit(main())
